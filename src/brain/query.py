"""Compact, plain-text query output for the CLI and MCP server."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Iterable

from . import config as config_module
from .config import MAPPED_SOURCES, SOURCES, Config, load_config
from .model import Item
from .refs import parse_item_link
from .sources.base import get_source
from .store import Store


def search(
    query: str, project: str | None = None, source: str | None = None,
    since: str | None = None, limit: int | None = None, live: bool = False,
) -> str:
    config = load_config()
    project = config.resolve_project(project) if project else None
    with Store(config) as store:
        rows = store.search(query, limit, project, source, since)
        # Project-mapped sources go live only on request or when the cache has no
        # match; workspace-wide sources (company docs) are never cached, so they
        # are always searched live unless the query is scoped to a project.
        errors: list[str] = []
        live_items = _live_search(
            config, query, project, source, limit,
            workspace_only=not (live or not rows), explicit=live, errors=errors,
        )
        cached = {row["id"] for row in rows}
        live_items = [item for item in live_items if item.id not in cached]
        lines = [_summary(row, live=False) for row in rows]
        lines.extend(_item_summary(item, live=True) for item in live_items)
        lines.extend(errors)
        return _finish(lines, store)


def get(
    item_id: str, max_chars: int | None = None, comments: int = 5, diff: bool = False,
) -> str:
    config = load_config()
    max_chars = max_chars if max_chars is not None else config.settings.get_max_chars
    link_source, item_id = parse_item_link(item_id)
    with Store(config) as store:
        row = store.item(item_id)
        if row is None or row["is_stub"]:
            source_name = row["source"] if row else link_source
            item = _fetch_live(config, source_name, item_id)
            if item is None:
                return _finish([f"{item_id}: not found"], store)
            store.upsert(item)
            store.mark_live_fetched(item.id)
            row = store.item(item.id)
        else:
            store.touch(item_id)
        assert row is not None
        comment_rows = store.comments(row["id"])
        lines = [_header(row), row["url"]]
        body = row["body"]
        lines.extend(_truncate(body, max_chars).splitlines() or [""])
        for comment in comment_rows[:comments]:
            text = _one_line(comment["body"], 160)
            lines.append(f"{comment['author']} · {_date(comment['created'])} · {text}")
        more_body = max(0, len(body) - max_chars)
        older = max(0, len(comment_rows) - comments)
        if more_body or older:
            parts = []
            if more_body:
                parts.append(f"{more_body:,} more chars")
            if older:
                parts.append(f"{older} older comments")
            lines.append(
                f"(truncated: {', '.join(parts)}; call get with max_chars/comments to see more)"
            )
        if diff:
            source = get_source(row["source"])
            get_diff = getattr(source, "diff", None) if source else None
            value = get_diff(row["id"], max_chars) if get_diff else None
            lines.extend(["diff:", value or "(diff unavailable)"])
        return _finish(lines, store)


def related(ref: str) -> str:
    config = load_config()
    with Store(config) as store:
        rows = store.related(ref)
        lines: list[str] = []
        current = None
        for row in rows:
            if row["source"] != current:
                current = row["source"]
                lines.append(f"{current}:")
            lines.append(_header(row))
        return _finish(lines, store)


def recent(project: str, days: int = 7, source: str | None = None) -> str:
    config = load_config()
    canonical = config.resolve_project(project)
    since = _timestamp(datetime.now(timezone.utc) - timedelta(days=days))
    with Store(config) as store:
        if config.projects[canonical].sync:
            return _finish([_header(row) for row in store.recent(canonical, since, source)], store)
        # Allow-list-only projects are not synced, so ask the services directly.
        items: list[Item] = []
        errors: list[str] = []
        for name in MAPPED_SOURCES:
            ids = config.projects[canonical].ids(name)
            client = get_source(name) if ids and (not source or name == source) else None
            if client is None:
                continue
            try:
                items.extend(item for item in client.sync(ids, since) if item.updated >= since)
            except Exception as error:
                errors.append(f"(live {name} failed: {error})")
        items.sort(key=lambda item: item.updated, reverse=True)
        return _finish([_header(item, live=True) for item in items] + errors, store)


def projects(which: str | None = None) -> str:
    """List projects; ``which`` is ``sync`` or ``on-demand`` to show one list."""
    if which not in (None, "sync", "on-demand"):
        return f"error: which must be 'sync' or 'on-demand', not '{which}'"
    config = load_config()
    lines = []
    for project in config.projects.values():
        if which and project.sync != (which == "sync"):
            continue
        aliases = ",".join(project.aliases) or "-"
        ids = " ".join(
            f"{source}={','.join(map(str, project.ids(source)))}"
            for source in SOURCES if project.ids(source)
        )
        mode = "sync" if project.sync else "on-demand"
        lines.append(
            f"{project.name} · {mode} · aliases={aliases}" + (f" · {ids}" if ids else "")
        )
    with Store(config) as store:
        return _finish(lines, store)


def discover(query: str | None = None, source: str | None = None) -> str:
    """List remote projects that can be mapped, marking ones already in brain."""
    config = load_config()
    if source and source not in MAPPED_SOURCES:
        return f"Unknown source '{source}'. Choose from: {', '.join(MAPPED_SOURCES)}"
    words = [_squash(word) for word in re.split(r"[^0-9A-Za-z]+", query or "") if word]
    lines = []
    for name in MAPPED_SOURCES:
        if source and name != source:
            continue
        adapter = get_source(name)
        if adapter is None:
            lines.append(f"{name} · not configured")
            continue
        try:
            found = adapter.discover()
        except Exception as error:
            lines.append(f"{name} · error: {error}")
            continue
        for project_id, title in found:
            haystack = _squash(f"{project_id} {title}")
            if not all(word in haystack for word in words):
                continue
            try:
                mapped = f" · mapped to {config.project_for_source_id(name, project_id)}"
            except ValueError:
                mapped = ""
            lines.append(f"{name} · {project_id} · {title}{mapped}")
    return "\n".join(lines) or "No matching projects."


def add_project(
    name: str, aliases: list[str] | None = None, jira: list[str] | None = None,
    bitbucket: list[str] | None = None, donedone: list[int] | None = None,
    basecamp: list[int] | None = None, sync: bool = False,
) -> str:
    """Add a project to the allow list; ``sync`` also puts it on the sync list."""

    config = load_config()
    try:
        project = config_module.add_project(
            config.home, name, aliases, sync, jira=jira, bitbucket=bitbucket,
            donedone=donedone, basecamp=basecamp,
        )
    except ValueError as error:
        return f"error: {error}"
    ids = " ".join(
        f"{source}={','.join(map(str, project.ids(source)))}"
        for source in MAPPED_SOURCES if project.ids(source)
    )
    mode = "sync" if project.sync else "on-demand"
    lines = [
        f"added {project.name} · {mode} · aliases={','.join(project.aliases) or '-'} · {ids}"
    ]
    if project.sync:
        lines.extend(_first_sync(project.name))
    else:
        lines.append("on-demand: search and recent query the services live")
    return "\n".join(lines)


def set_sync(project: str, sync: bool) -> str:
    """Move a project onto (with a first sync) or off the sync list."""
    try:
        name = config_module.set_project_sync(None, project, sync)
    except ValueError as error:
        return f"error: {error}"
    if not sync:
        return f"{name} · on-demand: dropped from scheduled sync; queries go live"
    return "\n".join([f"{name} · sync: added to scheduled sync", *_first_sync(name)])


def remove_project(project: str, keep_cache: bool = False) -> str:
    """Remove a project from the allow list (and so the sync list too)."""
    try:
        name = config_module.remove_project(None, project)
    except ValueError as error:
        return f"error: {error}"
    if keep_cache:
        return f"removed {name} · cached items kept"
    with Store(load_config()) as store:
        removed = store.delete_project(name)
    return f"removed {name} · deleted {removed} cached items"


def _first_sync(name: str) -> list[str]:
    from .sync import sync as run_sync

    results = run_sync(load_config(), project_filter=name)
    lines = [f"{key} · {value}" for key, value in results.items()]
    with Store(load_config()) as store:
        counts = store.count_by_source(name)
    lines.append("items · " + (" ".join(f"{s}={n}" for s, n in counts.items()) or "0"))
    return lines


def _squash(value: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", value.casefold())


def _live_search(
    config: Config, query: str, project: str | None, source: str | None, limit: int | None,
    workspace_only: bool = False, explicit: bool = False, errors: list[str] | None = None,
) -> list[Item]:
    limit = limit or config.settings.search_limit
    mapped: list[Item] = []
    workspace: list[Item] = []
    names = (source,) if source else SOURCES
    for name in names:
        client = get_source(name)
        if client is None:
            continue
        try:
            if getattr(client, "workspace_wide", False):
                if project is None:
                    workspace.extend(
                        client.search(query, _project_ids(config, name, None), limit)
                    )
            elif explicit or not getattr(client, "slow_search", False):
                # Allow-list-only projects have no cache, so they are always live.
                ids = _project_ids(config, name, project, on_demand_only=workspace_only)
                if ids:
                    mapped.extend(client.search(query, ids, limit))
        except Exception as error:
            if errors is not None:
                errors.append(f"(live {name} search failed: {error})")
    return mapped[:limit] + workspace[:limit]


def _fetch_live(config: Config, source: str | None, item_id: str) -> Item | None:
    names: Iterable[str] = (source,) if source else SOURCES
    for name in names:
        client = get_source(name)
        if client:
            item = client.fetch(item_id)
            if item:
                return item
    return None


def _project_ids(
    config: Config, source: str, project: str | None, on_demand_only: bool = False,
) -> list[str | int]:
    projects = [config.projects[project]] if project else list(config.projects.values())
    return [
        item for value in projects if not (on_demand_only and value.sync)
        for item in value.ids(source)
    ]


def _summary(row: object, live: bool = False) -> str:
    return _item_summary(row, live)


def _item_summary(item: object, live: bool = False) -> str:
    line = _header(item, live)
    value = lambda key: item[key] if hasattr(item, "__getitem__") else getattr(item, key)
    snippet = _one_line(value("body"), 160)
    return f"{line}\n{snippet}" if snippet else line


def _header(item: object, live: bool = False) -> str:
    value = lambda key: item[key] if hasattr(item, "__getitem__") else getattr(item, key)
    prefix = "live · " if live else ""
    fields = [value("id"), value("source"), value("project"), value("status"),
              _date(value("updated")), value("title")]
    return prefix + " · ".join(str(field) for field in fields if field)


def _finish(lines: list[str], store: Store) -> str:
    cutoff = _timestamp(datetime.now(timezone.utc) - timedelta(days=2))
    stale = store.stale_sources(cutoff)
    if stale:
        lines.append(f"(stale sources: {', '.join(stale)}; last sync over 2 days ago)")
    return "\n".join(lines)


def _date(value: str) -> str:
    return value[:10]


def _one_line(value: str, maximum: int) -> str:
    return _truncate(" ".join(value.split()), maximum)


def _truncate(value: str, maximum: int) -> str:
    return value if len(value) <= maximum else value[: maximum - 1].rstrip() + "…"


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
