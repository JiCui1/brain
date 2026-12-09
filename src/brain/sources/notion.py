"""Notion REST API source adapter."""

from __future__ import annotations

import os
from collections.abc import Iterator

import httpx

from ..config import Config, load_config
from ..http import HttpClient
from ..model import Comment, Item
from ..refs import extract_references
from .base import Source

API_URL = "https://api.notion.com/v1"
BODY_LIMIT = 20_000


class NotionSource(Source):
    """Read pages and database rows explicitly shared with an integration."""

    name = "notion"
    workspace_wide = True

    def __init__(self, config: Config | None = None, client: HttpClient | None = None) -> None:
        self.config = config or load_config()
        self.client = client or HttpClient(httpx.Client(headers={
            "Authorization": f"Bearer {os.environ.get('NOTION_TOKEN', '')}",
            "Notion-Version": "2022-06-28",
        }))

    @classmethod
    def is_configured(cls) -> bool:
        return bool(os.environ.get("NOTION_TOKEN"))

    def discover(self) -> list[tuple[str, str]]:
        results: list[tuple[str, str]] = []
        cursor: str | None = None
        while True:
            payload: dict[str, object] = {"page_size": 100}
            if cursor:
                payload["start_cursor"] = cursor
            response = self.client.post(f"{API_URL}/search", json=payload)
            response.raise_for_status()
            page = response.json()
            for result in page.get("results", []):
                if result.get("object") not in {"page", "database"}:
                    continue
                kind = result["object"]
                results.append((result["id"], f"{_title(result) or '(untitled)'} ({kind})"))
            cursor = page.get("next_cursor") if page.get("has_more") else None
            if not cursor:
                return results

    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        for root_id in map(str, project_ids):
            project = self.config.project_for_source_id(self.name, root_id)
            root = self._retrieve(root_id)
            if root is not None and root.get("object") == "database":
                yield from self._database_items(root_id, project, since)
            else:
                page = root or self._page(root_id)
                if page is not None:
                    yield from self._page_tree(page, project, since)

    def fetch(self, item_id: str) -> Item | None:
        if not item_id.startswith("notion-"):
            return None
        page = self._page(item_id.removeprefix("notion-"))
        if page is None:
            return None
        return self._item(page, self._project_for_page(page), comments=self._comments(page["id"]))

    def search(self, query: str, project_ids: list[str | int], limit: int) -> list[Item]:
        payload = {"query": query, "page_size": min(limit, 100)}
        response = self.client.post(f"{API_URL}/search", json=payload)
        response.raise_for_status()
        roots = {str(root_id) for root_id in project_ids}
        items: list[Item] = []
        for result in response.json().get("results", []):
            if result.get("object") != "page":
                continue
            project = self._project_for_page(result, roots)
            items.append(self._hit(result, project))
            if len(items) >= limit:
                break
        return items

    def _database_items(self, database_id: str, project: str, since: str) -> Iterator[Item]:
        cursor: str | None = None
        while True:
            payload: dict[str, object] = {
                "page_size": 100,
                "filter": {
                    "timestamp": "last_edited_time",
                    "last_edited_time": {"on_or_after": since},
                },
            }
            if cursor:
                payload["start_cursor"] = cursor
            response = self.client.post(f"{API_URL}/databases/{database_id}/query", json=payload)
            response.raise_for_status()
            result = response.json()
            for page in result.get("results", []):
                yield self._item(page, project, comments=self._comments(page["id"]))
            cursor = result.get("next_cursor") if result.get("has_more") else None
            if not cursor:
                return

    def _page_tree(self, page: dict, project: str, since: str) -> Iterator[Item]:
        if _at_or_after(page.get("last_edited_time", ""), since):
            yield self._item(page, project, comments=self._comments(page["id"]))
        for child_id in self._child_page_ids(page["id"]):
            child = self._page(child_id)
            if child is not None:
                yield from self._page_tree(child, project, since)

    def _retrieve(self, notion_id: str) -> dict | None:
        response = self.client.get(f"{API_URL}/databases/{notion_id}")
        # Notion answers 400 validation_error when the ID is a page, not a database.
        if response.status_code in {400, 404}:
            return self._page(notion_id)
        response.raise_for_status()
        return response.json()

    def _page(self, page_id: str) -> dict | None:
        response = self.client.get(f"{API_URL}/pages/{page_id}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    def _child_page_ids(self, block_id: str) -> Iterator[str]:
        for block in self._blocks(block_id):
            if block.get("type") == "child_page":
                yield block["id"]
            elif block.get("has_children"):
                yield from self._child_page_ids(block["id"])

    def _blocks(self, block_id: str) -> Iterator[dict]:
        cursor: str | None = None
        while True:
            params: dict[str, object] = {"page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            response = self.client.get(f"{API_URL}/blocks/{block_id}/children", params=params)
            response.raise_for_status()
            page = response.json()
            yield from page.get("results", [])
            cursor = page.get("next_cursor") if page.get("has_more") else None
            if not cursor:
                return

    def _comments(self, page_id: str) -> list[Comment]:
        comments: list[Comment] = []
        cursor: str | None = None
        while True:
            params: dict[str, object] = {"block_id": page_id, "page_size": 100}
            if cursor:
                params["start_cursor"] = cursor
            response = self.client.get(f"{API_URL}/comments", params=params)
            if response.status_code == 403:
                return []
            response.raise_for_status()
            result = response.json()
            comments.extend(
                Comment(
                    author=comment.get("created_by", {}).get("id", "Unknown"),
                    created=comment.get("created_time", ""),
                    body=_rich_text(comment.get("rich_text", [])),
                )
                for comment in result.get("results", [])
            )
            cursor = result.get("next_cursor") if result.get("has_more") else None
            if not cursor:
                return comments

    def _item(self, page: dict, project: str, comments: list[Comment]) -> Item:
        body, truncated = self._body(page["id"])
        properties = page.get("properties", {})
        header, status, people = _property_header(properties)
        if header:
            body = f"{header}\n\n{body}".rstrip()
        if truncated:
            body = f"{body}\n\n[Body truncated at {BODY_LIMIT:,} characters]".strip()
        title = _title(page)
        refs = extract_references("\n".join([title, body, *(comment.body for comment in comments)]))
        return Item(
            source=self.name, id=f"notion-{page['id']}", project=project, type="Page",
            title=title or "(untitled)", body=body, status=status, people=people,
            created=page.get("created_time", ""), updated=page.get("last_edited_time", ""),
            url=page.get("url", f"https://www.notion.so/{page['id'].replace('-', '')}"),
            comments=comments, refs=refs,
        )

    def _hit(self, page: dict, project: str) -> Item:
        """A search result without block content; ``fetch`` returns the full page."""
        header, status, people = _property_header(page.get("properties", {}))
        return Item(
            source=self.name, id=f"notion-{page['id']}", project=project, type="Page",
            title=_title(page) or "(untitled)", body=header, status=status, people=people,
            created=page.get("created_time", ""), updated=page.get("last_edited_time", ""),
            url=page.get("url", f"https://www.notion.so/{page['id'].replace('-', '')}"),
        )

    def _body(self, page_id: str) -> tuple[str, bool]:
        parts: list[str] = []
        truncated = False

        def append(text: str) -> None:
            nonlocal truncated
            if truncated or not text:
                return
            current = sum(len(part) for part in parts) + max(len(parts) - 1, 0)
            remaining = BODY_LIMIT - current
            if len(text) > remaining:
                parts.append(text[:remaining].rstrip())
                truncated = True
            else:
                parts.append(text)

        def visit(parent_id: str) -> None:
            for block in self._blocks(parent_id):
                if truncated:
                    return
                append(_block_text(block))
                if block.get("has_children") and block.get("type") != "child_page":
                    visit(block["id"])

        visit(page_id)
        return "\n".join(part for part in parts if part).strip(), truncated

    def _project_for_page(self, page: dict, roots: set[str] | None = None) -> str:
        roots = roots or {
            str(root_id) for project in self.config.projects.values() for root_id in project.ids(self.name)
        }
        candidates = [str(page.get("id", ""))]
        parent = page.get("parent", {})
        if isinstance(parent, dict):
            candidates.extend(str(parent.get(key, "")) for key in ("database_id", "page_id"))
        for candidate in candidates:
            if candidate in roots:
                try:
                    return self.config.project_for_source_id(self.name, candidate)
                except ValueError:
                    break
        return "docs"


def _at_or_after(value: str, since: str) -> bool:
    return not value or value.replace("Z", "+00:00") >= since.replace("Z", "+00:00")


def _rich_text(value: object) -> str:
    if not isinstance(value, list):
        return ""
    return "".join(str(part.get("plain_text", "")) for part in value if isinstance(part, dict))


def _title(record: dict) -> str:
    if record.get("object") == "database":
        return _rich_text(record.get("title", []))
    for property_value in record.get("properties", {}).values():
        if property_value.get("type") == "title":
            return _rich_text(property_value.get("title", []))
    return ""


def _property_header(properties: object) -> tuple[str, str, list[str]]:
    if not isinstance(properties, dict):
        return "", "", []
    lines: list[str] = []
    status = ""
    people: list[str] = []
    for name, value in properties.items():
        if not isinstance(value, dict):
            continue
        kind = value.get("type")
        if kind in {"status", "select"}:
            selected = value.get(kind) or {}
            text = selected.get("name", "") if isinstance(selected, dict) else ""
            if text:
                status = status or text
                lines.append(f"{name}: {text}")
        elif kind == "people":
            names = [
                person.get("name") or person.get("id", "")
                for person in value.get("people", []) if isinstance(person, dict)
            ]
            people.extend(name for name in names if name)
            if names:
                lines.append(f"{name}: {', '.join(names)}")
        elif kind == "date":
            date = value.get("date") or {}
            if isinstance(date, dict) and date.get("start"):
                dates = " – ".join(str(date[key]) for key in ("start", "end") if date.get(key))
                lines.append(f"{name}: {dates}")
    return "\n".join(lines), status, list(dict.fromkeys(people))


def _block_text(block: dict) -> str:
    kind = block.get("type", "")
    value = block.get(kind, {})
    if not isinstance(value, dict):
        return ""
    text = _rich_text(value.get("rich_text", []))
    if kind in {"bulleted_list_item", "numbered_list_item"}:
        return f"- {text}" if text else ""
    if kind == "to_do":
        return f"[{'x' if value.get('checked') else ' '}] {text}".rstrip()
    if kind in {"image", "file", "embed", "video", "pdf", "bookmark"}:
        caption = _rich_text(value.get("caption", []))
        return f"[{kind.capitalize()}{': ' + caption if caption else ''}]"
    if kind in {
        "paragraph", "heading_1", "heading_2", "heading_3", "code", "quote",
        "callout", "toggle",
    }:
        return text
    return ""
