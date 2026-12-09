"""Jira Cloud source adapter."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import httpx

from ..config import Config, load_config
from ..http import HttpClient
from ..model import Comment, Item
from ..refs import extract_references
from .base import Source

FIELDS = [
    "summary", "description", "status", "issuetype", "assignee", "reporter",
    "created", "updated", "parent", "labels", "issuelinks",
]


class JiraSource(Source):
    name = "jira"

    def __init__(self, config: Config | None = None, client: HttpClient | None = None) -> None:
        self.config = config or load_config()
        self.base_url = os.environ.get("JIRA_BASE_URL", "").rstrip("/")
        self.client = client or HttpClient(httpx.Client(
            auth=(os.environ.get("JIRA_EMAIL", ""), os.environ.get("JIRA_API_TOKEN", "")),
        ))

    @classmethod
    def is_configured(cls) -> bool:
        return all(os.environ.get(name) for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN"))

    def discover(self) -> list[tuple[str, str]]:
        projects: list[tuple[str, str]] = []
        token: str | None = None
        while True:
            params = {"maxResults": 100}
            if token:
                params["nextPageToken"] = token
            response = self.client.get(
                f"{self.base_url}/rest/api/3/project/search", params=params
            )
            response.raise_for_status()
            page = response.json()
            projects.extend((project["key"], project["name"]) for project in page.get("values", []))
            token = page.get("nextPageToken")
            if not token:
                return projects

    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        projects = ", ".join(str(project_id) for project_id in project_ids)
        jql = f'project in ({projects}) AND updated >= "{jql_date(since)}" ORDER BY updated ASC'
        token: str | None = None
        while True:
            payload: dict[str, object] = {"jql": jql, "fields": FIELDS, "maxResults": 100}
            if token:
                payload["nextPageToken"] = token
            response = self.client.post(f"{self.base_url}/rest/api/3/search/jql", json=payload)
            response.raise_for_status()
            page = response.json()
            for issue in page.get("issues", []):
                yield self._item(issue, comments=self._comments(issue["key"]))
            token = page.get("nextPageToken")
            if not token:
                return

    def fetch(self, item_id: str) -> Item | None:
        response = self.client.get(
            f"{self.base_url}/rest/api/3/issue/{item_id}", params={"fields": ",".join(FIELDS)}
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        issue = response.json()
        return self._item(issue, comments=self._comments(issue["key"]))

    def search(self, query: str, project_ids: list[str | int], limit: int) -> list[Item]:
        projects = ", ".join(str(project_id) for project_id in project_ids)
        response = self.client.post(
            f"{self.base_url}/rest/api/3/search/jql",
            json={"jql": f'text ~ "{query}" AND project in ({projects})', "fields": FIELDS, "maxResults": limit},
        )
        response.raise_for_status()
        return [self._item(issue) for issue in response.json().get("issues", [])]

    def _comments(self, key: str) -> list[Comment]:
        comments: list[Comment] = []
        start_at = 0
        while True:
            response = self.client.get(
                f"{self.base_url}/rest/api/3/issue/{key}/comment",
                params={"startAt": start_at, "maxResults": 100},
            )
            response.raise_for_status()
            page = response.json()
            comments.extend(
                Comment(
                    author=comment.get("author", {}).get("displayName", "Unknown"),
                    created=comment.get("created", ""),
                    body=adf_to_text(comment.get("body")),
                )
                for comment in page.get("comments", [])
            )
            start_at += len(page.get("comments", []))
            if start_at >= page.get("total", 0) or not page.get("comments"):
                return comments

    def _item(self, issue: dict, comments: list[Comment] | None = None) -> Item:
        fields = issue["fields"]
        description = adf_to_text(fields.get("description"))
        parent = fields.get("parent") or {}
        project_id = issue.get("fields", {}).get("project", {}).get("key") or issue["key"].split("-", 1)[0]
        linked_keys = [
            link[side]["key"]
            for link in fields.get("issuelinks", [])
            for side in ("inwardIssue", "outwardIssue")
            if link.get(side, {}).get("key")
        ]
        refs = ([parent["key"]] if parent.get("key") else []) + linked_keys + extract_references(
            "\n".join([fields.get("summary", ""), description])
        )
        return Item(
            source=self.name, id=issue["key"], project=self.config.project_for_source_id(self.name, project_id),
            type=fields.get("issuetype", {}).get("name", "Issue"), title=fields.get("summary", ""),
            body=description, status=fields.get("status", {}).get("name", ""),
            people=[
                person["displayName"] for person in (fields.get("assignee"), fields.get("reporter"))
                if person and person.get("displayName")
            ],
            created=fields.get("created", ""), updated=fields.get("updated", ""),
            url=f"{self.base_url}/browse/{issue['key']}", comments=comments or [],
            refs=list(dict.fromkeys(refs)),
        )


def adf_to_text(value: object) -> str:
    """Flatten Atlassian Document Format without retaining structured API data."""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ""
    if value.get("type") == "text":
        return value.get("text", "")
    if value.get("type") == "hardBreak":
        return "\n"
    text = "".join(adf_to_text(child) for child in value.get("content", []))
    if value.get("type") in {"paragraph", "heading", "listItem"} and text:
        return f"{text}\n"
    return text.rstrip("\n") if value.get("type") == "doc" else text


def jql_date(value: str) -> str:
    """Format an ISO timestamp for JQL, which rejects ISO offsets silently.

    JQL interprets dates in the Jira user's time zone, so step back a day to
    avoid missing updates; re-synced issues are upserted idempotently.
    """
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (moment.astimezone(timezone.utc) - timedelta(days=1)).strftime("%Y/%m/%d %H:%M")

