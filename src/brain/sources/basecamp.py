"""Basecamp source adapter using the official ``basecamp`` command-line client."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from html import unescape
import re

from ..config import Config, load_config
from ..model import Comment, Item
from ..refs import extract_references
from .base import Source

_TAG = re.compile(r"<[^>]+>")
_TYPES = ("message", "document", "todo", "card", "upload", "comment")
# Homebrew locations, checked when PATH is minimal (for example under launchd).
_FALLBACK_PATHS = ("/opt/homebrew/bin/basecamp", "/usr/local/bin/basecamp")


class BasecampSource(Source):
    """Read Basecamp recordings without storing the CLI's raw response."""

    name = "basecamp"

    def __init__(self, config: Config | None = None) -> None:
        self.config = config or load_config()
        self.account_id = os.environ.get("BASECAMP_ACCOUNT_ID", "")
        self._executable: str | None = None

    @classmethod
    def is_configured(cls) -> bool:
        # Authentication is managed by ``basecamp auth login`` rather than env vars.
        # Return true so a missing executable is recorded in sync_state.
        return True

    def discover(self) -> list[tuple[str, str]]:
        return [
            (str(_value(project, "id")), str(_value(project, "name", default="")))
            for project in self._run("projects", "list")
        ]

    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        for project_id in map(str, project_ids):
            items: dict[str, Item] = {}
            pending_comments: list[dict] = []
            for recording_type in _TYPES:
                for status in ("active", "archived"):
                    for recording in self._run(
                        "recordings", "list", recording_type, "--in", project_id,
                        "--status", status, "--all",
                    ):
                        if not _at_or_after(str(_value(recording, "updated_at", default="")), since):
                            continue
                        if recording_type == "comment":
                            pending_comments.append(recording)
                            continue
                        item = self._item(recording, project_id)
                        items[item.id] = item
            for comment in pending_comments:
                parent_id = _parent_id(comment)
                if parent_id is None:
                    continue
                item_id = f"bc-{parent_id}"
                parent = items.get(item_id)
                if parent is None:
                    parent = self._stub(comment, project_id, parent_id)
                    items[item_id] = parent
                parent.comments.append(_comment(comment))
                parent.refs = list(dict.fromkeys(
                    [*parent.refs, *extract_references(parent.comments[-1].body)]
                ))
            yield from items.values()

    def fetch(self, item_id: str) -> Item | None:
        if not item_id.startswith("bc-"):
            return None
        try:
            records = self._run("recordings", "show", item_id.removeprefix("bc-"))
        except subprocess.CalledProcessError:
            return None
        if not records:
            return None
        recording = records[0] if isinstance(records, list) else records
        project_id = str(_value(recording, "bucket", "project_id", default=""))
        if isinstance(_value(recording, "bucket"), dict):
            project_id = str(_value(_value(recording, "bucket"), "id", default=""))
        if not project_id:
            return None
        return self._item(recording, project_id)

    def search(self, query: str, project_ids: list[str | int], limit: int) -> list[Item]:
        """Use the CLI search command when installed versions provide it."""
        found: list[Item] = []
        for project_id in map(str, project_ids):
            try:
                records = self._run("recordings", "search", query, "--in", project_id)
            except subprocess.CalledProcessError:
                return found
            for recording in records:
                if str(_value(recording, "type", default="")).casefold() == "comment":
                    continue
                found.append(self._item(recording, project_id))
                if len(found) >= limit:
                    return found
        return found

    def _run(self, *args: str) -> list[dict]:
        command = [self._basecamp(), "--json", "--quiet"]
        if self.account_id:
            command.extend(["--account", self.account_id])
        try:
            result = subprocess.run(
                [*command, *args], check=True, capture_output=True, text=True,
            )
        except FileNotFoundError as error:
            raise RuntimeError(
                "Basecamp CLI is not installed; install it and run 'basecamp auth login'."
            ) from error
        data = json.loads(result.stdout or "[]")
        return data if isinstance(data, list) else [data]

    def _basecamp(self) -> str:
        if self._executable is None:
            self._executable = shutil.which("basecamp") or next(
                (path for path in _FALLBACK_PATHS if os.path.exists(path)), None,
            )
        if self._executable is None:
            raise RuntimeError(
                "Basecamp CLI was not found on PATH "
                f"({os.environ.get('PATH', '')}); install it and run 'basecamp auth login'."
            )
        return self._executable

    def _item(self, recording: dict, project_id: str) -> Item:
        title = str(_value(recording, "title", "subject", "name", default=""))
        body = html_to_text(str(_value(recording, "content", "description", "body", default="")))
        people = [
            str(_value(creator, "name", "email_address", default=""))
            for creator in [_value(recording, "creator", "created_by")]
            if isinstance(creator, dict) and _value(creator, "name", "email_address")
        ]
        return Item(
            source=self.name, id=f"bc-{_value(recording, 'id')}",
            project=self.config.project_for_source_id(self.name, project_id),
            type=str(_value(recording, "type", "recording_type", default="Recording")).replace("_", " ").title(),
            title=title, body=body, status=str(_value(recording, "status", default="")),
            people=people, created=str(_value(recording, "created_at", default="")),
            updated=str(_value(recording, "updated_at", default="")),
            url=str(_value(recording, "url", "app_url", default="")),
            refs=extract_references("\n".join([title, body])),
        )

    def _stub(self, comment: dict, project_id: str, parent_id: str) -> Item:
        parent = _value(comment, "parent")
        return Item(
            source=self.name, id=f"bc-{parent_id}",
            project=self.config.project_for_source_id(self.name, project_id),
            type=str(_value(parent, "type", default="Recording")).replace("_", " ").title(),
            title=str(_value(parent, "title", "name", default="(older recording)")),
            body="", status="", people=[], created="", updated="",
            url=str(_value(parent, "url", "app_url", default="")),
        )


def _value(record: object, *names: str, default: object = None) -> object:
    if not isinstance(record, dict):
        return default
    for name in names:
        if name in record and record[name] is not None:
            return record[name]
    return default


def _parent_id(comment: dict) -> str | None:
    parent = _value(comment, "parent")
    value = _value(parent, "id") if isinstance(parent, dict) else _value(
        comment, "parent_id", "parent_recording_id",
    )
    return str(value) if value is not None else None


def _comment(recording: dict) -> Comment:
    creator = _value(recording, "creator", "created_by")
    author = _value(creator, "name", "email_address", default="Unknown")
    return Comment(
        author=str(author),
        created=str(_value(recording, "created_at", default="")),
        body=html_to_text(str(_value(recording, "content", "body", default=""))),
    )


def _at_or_after(value: str, since: str) -> bool:
    return not value or value.replace("Z", "+00:00") >= since.replace("Z", "+00:00")


def html_to_text(value: str) -> str:
    return unescape(_TAG.sub("", value)).strip()
