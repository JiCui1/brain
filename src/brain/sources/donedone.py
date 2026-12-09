"""DoneDone Classic v2 source adapter."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from html import unescape

import httpx

from ..config import Config, load_config
from ..http import HttpClient
from ..model import Comment, Item
from ..refs import extract_references
from .base import Source

_TAG = re.compile(r"<[^>]+>")
_DATE = re.compile(r"/Date\(([-+]?\d+)")
_PAGE = 50
_NUMBER = ("order_number", "number", "Number", "issue_number", "IssueNumber")
_UPDATED = ("last_updated_on", "last_updated", "last_updated_date", "LastUpdatedDate", "updated_at")
_CREATED = ("created_on", "created", "Created", "created_date", "CreatedDate")


class DoneDoneSource(Source):
    """Fetch issues from the legacy DoneDone Classic API."""

    name = "donedone"
    slow_search = True

    def __init__(self, config: Config | None = None, client: HttpClient | None = None) -> None:
        self.config = config or load_config()
        self.base_url = os.environ.get("DONEDONE_BASE_URL", "").rstrip("/")
        self.api_url = f"{self.base_url}/issuetracker/api/v2"
        self.client = client or HttpClient(httpx.Client(auth=(
            os.environ.get("DONEDONE_USERNAME", ""), os.environ.get("DONEDONE_API_TOKEN", ""),
        )))
        self._projects: dict[str, str] = {}

    @classmethod
    def is_configured(cls) -> bool:
        return all(os.environ.get(name) for name in (
            "DONEDONE_BASE_URL", "DONEDONE_USERNAME", "DONEDONE_API_TOKEN",
        ))

    def discover(self) -> list[tuple[str, str]]:
        response = self.client.get(f"{self.api_url}/projects.json")
        response.raise_for_status()
        projects = _records(response.json(), "projects")
        self._projects = {
            str(_value(project, "id", "project_id", "ProjectId")):
            str(_value(project, "name", "project_name", "ProjectName", "title", "Title", default=""))
            for project in projects
        }
        return [(project_id, name) for project_id, name in self._projects.items()]

    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        for project_id in map(str, project_ids):
            for issue in self._issues(project_id):
                updated = done_date(_value(issue, *_UPDATED, default=""))
                if updated and updated < since:
                    break
                number = _value(issue, *_NUMBER)
                if number is None:
                    continue
                yield self._item(self._detail(project_id, number), project_id, summary=issue)

    def fetch(self, item_id: str) -> Item | None:
        try:
            project_ref, number = item_id.rsplit("#", 1)
        except ValueError:
            return None
        project_id = project_ref if project_ref.isdigit() else self._project_id(project_ref)
        if project_id is None:
            return None
        response = self.client.get(f"{self.api_url}/projects/{project_id}/issues/{number}.json")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return self._item(response.json(), project_id)

    def search(self, query: str, project_ids: list[str | int], limit: int) -> list[Item]:
        """Classic has no usable search API, so filter issue-list titles locally."""
        matches: list[Item] = []
        wanted = query.casefold()
        for project_id in map(str, project_ids):
            for issue in self._issues(project_id):
                title = str(_value(issue, "title", "Title", default=""))
                if wanted not in title.casefold():
                    continue
                number = _value(issue, *_NUMBER)
                if number is None:
                    continue
                matches.append(self._item(
                    self._detail(project_id, number), project_id, summary=issue,
                ))
                if len(matches) >= limit:
                    return matches
        return matches

    def _issues(self, project_id: str) -> Iterator[dict]:
        """Yield a project's issues, most recently updated first, page by page."""
        skip = 0
        while True:
            response = self.client.get(
                f"{self.api_url}/projects/{project_id}/issues/all.json",
                params={"sort": 5, "skip": skip, "take": _PAGE},
            )
            response.raise_for_status()
            page = _records(response.json(), "issues")
            yield from page
            if len(page) < _PAGE:
                return
            skip += _PAGE

    def _detail(self, project_id: str, number: object) -> object:
        response = self.client.get(f"{self.api_url}/projects/{project_id}/issues/{number}.json")
        response.raise_for_status()
        return response.json()

    def _project_id(self, project_name: str) -> str | None:
        for project in self.config.projects.values():
            if project.name.casefold() == project_name.casefold():
                ids = project.ids(self.name)
                if len(ids) == 1:
                    return str(ids[0])
        if not self._projects:
            self.discover()
        return next(
            (project_id for project_id, name in self._projects.items()
             if name.casefold() == project_name.casefold()),
            None,
        )

    def _item(self, issue: object, project_id: str, summary: dict | None = None) -> Item:
        data = issue if isinstance(issue, dict) else {}
        nested = _value(data, "issue", "Issue")
        if isinstance(nested, dict):
            data = nested
        summary = summary or {}
        number = _value(data, *_NUMBER, default=_value(summary, *_NUMBER))
        title = str(_value(data, "title", "Title", default=_value(summary, "title", "Title", default="")))
        body = _text(data)
        comments: list[Comment] = []
        for entry in _records(_value(data, "histories", "history", "History", default=[]), "histories"):
            text = _text(entry) or str(_value(entry, "action", "Action", default=""))
            status = _name(_value(entry, "new_status", "NewStatus", "status", "Status"))
            if status:
                text = f"{text}\nStatus changed to {status}" if text else f"Status changed to {status}"
            if text:
                comments.append(Comment(
                    author=_name(_value(entry, "creator", "author", "Author", "user_name",
                                        "UserName", default="Unknown")),
                    created=done_date(_value(entry, "created_on", "date", "Date", "created_at",
                                             "CreatedAt", default="")),
                    body=text,
                ))
        created = done_date(_value(data, *_CREATED, default=_value(summary, *_CREATED, default="")))
        updated = done_date(_value(data, *_UPDATED, default=_value(summary, *_UPDATED, default="")))
        if not updated and comments:
            updated = max(comment.created for comment in comments)
        status = _name(_value(data, "status", "Status", "status_name", "StatusName",
                              default=_value(summary, "status", default="")))
        people = [
            _name(person) for person in (
                _value(data, "fixer", "assigned_to", "AssignedTo", "assignee", "Assignee"),
                _value(data, "tester"),
                _value(data, "creator", "created_by", "CreatedBy", "Creator"),
            ) if person
        ]
        refs = extract_references("\n".join([title, body, *(comment.body for comment in comments)]))
        return Item(
            source=self.name, id=f"{project_id}#{number}",
            project=self.config.project_for_source_id(self.name, project_id),
            type=str(_value(data, "issue_type", "IssueType", "type", "Type", default="Issue")),
            title=title, body=body, status=status, people=list(dict.fromkeys(people)),
            created=created, updated=updated,
            url=str(_value(data, "url", "Url", "issue_url", "IssueUrl",
                           default=f"{self.base_url}/issuetracker/projects/{project_id}/issues/{number}")),
            comments=comments, refs=refs,
        )


def _value(record: object, *names: str, default: object = None) -> object:
    if not isinstance(record, dict):
        return default
    for name in names:
        if name in record and record[name] is not None:
            return record[name]
    return default


def _records(value: object, key: str) -> list[dict]:
    if isinstance(value, list):
        return [entry for entry in value if isinstance(entry, dict)]
    if isinstance(value, dict):
        entries = _value(value, key, key.title(), default=[])
        return _records(entries, key) if entries is not value else []
    return []


def done_date(value: object) -> str:
    """Convert DoneDone's ``/Date(epoch-ms)/`` values to UTC ISO timestamps."""
    if not value:
        return ""
    match = _DATE.search(str(value))
    if not match:
        return str(value)
    return datetime.fromtimestamp(int(match.group(1)) / 1000, timezone.utc).isoformat()


def _name(value: object) -> str:
    """Return a display name from DoneDone's ``{"id", "name"}`` objects or plain strings."""
    if isinstance(value, dict):
        return str(_value(value, "name", "Name", default=""))
    return str(value) if value else ""


def _text(record: object) -> str:
    markdown = _value(record, "description_markdown", "DescriptionMarkdown")
    if markdown:
        return str(markdown).replace("\r\n", "\n").strip()
    html = _value(record, "description_html", "DescriptionHtml", "description", "Description",
                  "text", "Text", "comment", "Comment")
    return html_to_text(str(html or ""))


def html_to_text(value: str) -> str:
    return unescape(_TAG.sub("", value)).strip()
