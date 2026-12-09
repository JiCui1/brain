"""Small SQLite store for normalized work items."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import Config, Settings
from .model import Item

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    project TEXT NOT NULL,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    people TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    updated TEXT NOT NULL,
    url TEXT NOT NULL,
    is_stub INTEGER NOT NULL DEFAULT 0,
    fetched_live INTEGER NOT NULL DEFAULT 0,
    last_accessed TEXT
);
CREATE TABLE IF NOT EXISTS comments (
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    author TEXT NOT NULL,
    created TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (item_id, position)
);
CREATE TABLE IF NOT EXISTS refs (
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    ref TEXT NOT NULL,
    PRIMARY KEY (item_id, ref)
);
CREATE TABLE IF NOT EXISTS item_meta (
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (item_id, key)
);
CREATE TABLE IF NOT EXISTS sync_state (
    source TEXT NOT NULL,
    project TEXT NOT NULL,
    last_synced_at TEXT,
    last_error TEXT,
    PRIMARY KEY (source, project)
);
CREATE TABLE IF NOT EXISTS sync_runs (
    started_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS item_fts USING fts5(
    item_id UNINDEXED, title, body, comments
);
CREATE INDEX IF NOT EXISTS items_source_idx ON items(source);
CREATE INDEX IF NOT EXISTS items_updated_idx ON items(updated);
"""


class Store:
    def __init__(
        self, config: Config | Path | str, settings: Settings | None = None
    ) -> None:
        # Projects whose sync age matters for staleness; None means all of them.
        self.scheduled_projects: list[str] | None = None
        if isinstance(config, Config):
            self.path = config.db_path
            self.settings = config.settings
            self.scheduled_projects = [p.name for p in config.projects.values() if p.sync]
        else:
            self.path = Path(config)
            self.settings = settings or Settings()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript(SCHEMA)
        self.connection.commit()

    def close(self) -> None:
        self.connection.close()

    def delete_project(self, project: str) -> int:
        """Remove a project's cached items and sync state; returns items removed."""
        with self.connection:
            self.connection.execute(
                "DELETE FROM item_fts WHERE item_id IN (SELECT id FROM items WHERE project = ?)",
                (project,),
            )
            removed = self.connection.execute(
                "DELETE FROM items WHERE project = ?", (project,)
            ).rowcount
            self.connection.execute("DELETE FROM sync_state WHERE project = ?", (project,))
        return removed

    def count_by_source(self, project: str) -> dict[str, int]:
        rows = self.connection.execute(
            "SELECT source, COUNT(*) FROM items WHERE project = ? GROUP BY source ORDER BY source",
            (project,),
        ).fetchall()
        return {row[0]: row[1] for row in rows}

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def upsert(self, item: Item) -> None:
        people = "\n".join(item.people)
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO items
                    (id, source, project, type, title, body, status, people,
                     created, updated, url, is_stub, fetched_live, last_accessed)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, NULL)
                ON CONFLICT(id) DO UPDATE SET
                    source=excluded.source, project=excluded.project, type=excluded.type,
                    title=excluded.title, body=excluded.body, status=excluded.status,
                    people=excluded.people, created=excluded.created,
                    updated=excluded.updated, url=excluded.url, is_stub=0,
                    fetched_live=0, last_accessed=NULL
                """,
                (
                    item.id, item.source, item.project, item.type, item.title, item.body,
                    item.status, people, item.created, item.updated, item.url,
                ),
            )
            self.connection.execute("DELETE FROM comments WHERE item_id = ?", (item.id,))
            self.connection.execute("DELETE FROM refs WHERE item_id = ?", (item.id,))
            self.connection.execute("DELETE FROM item_meta WHERE item_id = ?", (item.id,))
            self.connection.execute("DELETE FROM item_fts WHERE item_id = ?", (item.id,))
            self.connection.executemany(
                "INSERT INTO item_meta (item_id, key, value) VALUES (?, ?, ?)",
                [(item.id, key, value) for key, value in item.meta.items() if value],
            )
            self.connection.executemany(
                "INSERT INTO comments (item_id, position, author, created, body) VALUES (?, ?, ?, ?, ?)",
                [
                    (item.id, position, comment.author, comment.created, comment.body)
                    for position, comment in enumerate(item.comments)
                ],
            )
            self.connection.executemany(
                "INSERT INTO refs (item_id, ref) VALUES (?, ?)",
                [(item.id, reference) for reference in dict.fromkeys(item.refs)],
            )
            self.connection.execute(
                "INSERT INTO item_fts (item_id, title, body, comments) VALUES (?, ?, ?, ?)",
                (
                    item.id,
                    item.title,
                    item.body,
                    "\n".join(comment.body for comment in item.comments),
                ),
            )

    def stub(self, item_id: str) -> bool:
        """Discard content while preserving the metadata and references."""
        with self.connection:
            row = self.connection.execute(
                "SELECT title FROM items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None:
                return False
            self.connection.execute(
                "UPDATE items SET body = '', is_stub = 1, fetched_live = 0 WHERE id = ?",
                (item_id,),
            )
            self.connection.execute("DELETE FROM comments WHERE item_id = ?", (item_id,))
            self.connection.execute("DELETE FROM item_fts WHERE item_id = ?", (item_id,))
            self.connection.execute(
                "INSERT INTO item_fts (item_id, title, body, comments) VALUES (?, ?, '', '')",
                (item_id, row["title"]),
            )
        return True

    def search(
        self, query: str, limit: int | None = None, project: str | None = None,
        source: str | None = None, since: str | None = None,
    ) -> list[sqlite3.Row]:
        terms = fts_terms(query)
        if not terms:
            return []
        clauses = ["item_fts MATCH ?"]
        values: list[Any] = [terms]
        for column, value in (("items.project", project), ("items.source", source)):
            if value is not None:
                clauses.append(f"{column} = ?")
                values.append(value)
        if since is not None:
            clauses.append("items.updated >= ?")
            values.append(since)
        values.append(limit or self.settings.search_limit)
        return self.connection.execute(
            f"""
            SELECT items.* FROM item_fts
            JOIN items ON items.id = item_fts.item_id
            WHERE {' AND '.join(clauses)}
            ORDER BY bm25(item_fts), items.updated DESC
            LIMIT ?
            """,
            values,
        ).fetchall()

    def item(self, item_id: str) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM items WHERE id = ?", (item_id,)
        ).fetchone()

    def meta(self, item_id: str) -> dict[str, str]:
        rows = self.connection.execute(
            "SELECT key, value FROM item_meta WHERE item_id = ? ORDER BY key", (item_id,)
        ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    def comments(self, item_id: str) -> list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT * FROM comments WHERE item_id = ? ORDER BY created DESC, position DESC",
            (item_id,),
        ).fetchall()

    def related(self, reference: str) -> list[sqlite3.Row]:
        return self.connection.execute(
            """
            SELECT DISTINCT items.* FROM items
            LEFT JOIN refs ON refs.item_id = items.id
            WHERE lower(items.id) = lower(?) OR lower(refs.ref) = lower(?)
            ORDER BY items.source, items.updated DESC
            """,
            (reference, reference),
        ).fetchall()

    def recent(
        self, project: str, since: str, source: str | None = None
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM items WHERE project = ? AND updated >= ?"
        values: list[str] = [project, since]
        if source:
            sql += " AND source = ?"
            values.append(source)
        return self.connection.execute(sql + " ORDER BY updated DESC", values).fetchall()

    def record_sync(
        self, source: str, project: str, synced_at: str | None, error: str | None
    ) -> None:
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO sync_state (source, project, last_synced_at, last_error)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(source, project) DO UPDATE SET
                    last_synced_at=COALESCE(excluded.last_synced_at, sync_state.last_synced_at),
                    last_error=excluded.last_error
                """,
                (source, project, synced_at, error),
            )

    def record_run(self, started_at: str) -> None:
        with self.connection:
            self.connection.execute("INSERT INTO sync_runs (started_at) VALUES (?)", (started_at,))

    def last_synced(self, source: str, project: str) -> str | None:
        row = self.connection.execute(
            "SELECT last_synced_at FROM sync_state WHERE source = ? AND project = ?",
            (source, project),
        ).fetchone()
        return row["last_synced_at"] if row else None

    def stale_sources(self, cutoff: str) -> list[str]:
        """Sources with a sync-list project that has not synced since ``cutoff``."""
        rows = self.connection.execute(
            """
            SELECT source, project FROM sync_state
            WHERE last_synced_at IS NULL OR last_synced_at < ?
            ORDER BY source
            """,
            (cutoff,),
        ).fetchall()
        scheduled = self.scheduled_projects
        return list(dict.fromkeys(
            row["source"] for row in rows if scheduled is None or row["project"] in scheduled
        ))

    def mark_live_fetched(self, item_id: str, accessed_at: datetime | None = None) -> None:
        timestamp = _timestamp(accessed_at or datetime.now(timezone.utc))
        with self.connection:
            self.connection.execute(
                "UPDATE items SET fetched_live = 1, last_accessed = ? WHERE id = ?",
                (timestamp, item_id),
            )

    def touch(self, item_id: str, accessed_at: datetime | None = None) -> None:
        """Record a local read without treating the item as a live cache entry."""
        timestamp = _timestamp(accessed_at or datetime.now(timezone.utc))
        with self.connection:
            self.connection.execute(
                "UPDATE items SET last_accessed = ? WHERE id = ?",
                (timestamp, item_id),
            )

    def prune(self, now: datetime | str | None = None) -> dict[str, int]:
        now = now or datetime.now(timezone.utc)
        if isinstance(now, str):
            now = datetime.fromisoformat(now.replace("Z", "+00:00"))
        retention_cutoff = _timestamp(now - timedelta(days=self.settings.retention_days))
        live_cutoff = _timestamp(now - timedelta(days=self.settings.live_cache_days))
        old_ids = self.connection.execute(
            "SELECT id FROM items WHERE is_stub = 0 AND updated < ?", (retention_cutoff,)
        ).fetchall()
        live_ids = self.connection.execute(
            """
            SELECT id FROM items
            WHERE is_stub = 0 AND fetched_live = 1
              AND (last_accessed IS NULL OR last_accessed < ?)
            """,
            (live_cutoff,),
        ).fetchall()
        stubbed = 0
        seen: set[str] = set()
        for row in [*old_ids, *live_ids]:
            if row["id"] not in seen and self.stub(row["id"]):
                seen.add(row["id"])
                stubbed += 1

        oversized = 0
        max_bytes = self.settings.max_db_mb * 1024 * 1024
        # File pages are only released by VACUUM, so check after each candidate.
        if self._db_size() > max_bytes:
            candidates = self.connection.execute(
                "SELECT id FROM items WHERE is_stub = 0 ORDER BY updated ASC"
            ).fetchall()
            for row in candidates:
                if self.stub(row["id"]):
                    oversized += 1
                    stubbed += 1
                self.connection.execute("VACUUM")
                if self._db_size() <= max_bytes:
                    break
        self.connection.execute("VACUUM")
        return {
            "stubbed": stubbed,
            "old": len({row["id"] for row in old_ids}),
            "live_cache": len({row["id"] for row in live_ids} - {row["id"] for row in old_ids}),
            "size_limit": oversized,
            "db_bytes": self._db_size(),
        }

    def status(self) -> dict[str, Any]:
        sources = self.connection.execute(
            """
            SELECT source, COUNT(*) AS items, SUM(is_stub) AS stubs
            FROM items GROUP BY source ORDER BY source
            """
        ).fetchall()
        sync_rows = self.connection.execute(
            "SELECT source, project, last_synced_at, last_error FROM sync_state ORDER BY source, project"
        ).fetchall()
        last_run = self.connection.execute(
            "SELECT started_at FROM sync_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        source_state: dict[str, dict[str, str | None]] = {}
        for row in sync_rows:
            state = source_state.setdefault(
                row["source"], {"source": row["source"], "last_success": None, "last_error": None}
            )
            if row["last_synced_at"] and (
                state["last_success"] is None or row["last_synced_at"] > state["last_success"]
            ):
                state["last_success"] = row["last_synced_at"]
            if row["last_error"]:
                state["last_error"] = row["last_error"]
        return {
            "db_bytes": self._db_size(),
            "sources": [dict(row) for row in sources],
            "sync_state": [dict(row) for row in sync_rows],
            "source_state": list(source_state.values()),
            "last_run": last_run["started_at"] if last_run else None,
        }

    def _db_size(self) -> int:
        # Include the WAL file if a future caller enables WAL mode.
        return sum(
            candidate.stat().st_size
            for candidate in (self.path, Path(f"{self.path}-wal"))
            if candidate.exists()
        )


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def fts_terms(query: str) -> str:
    """Quote each word so FTS5 treats input as text, not query syntax.

    Without this, keys such as ``ACME-805`` or ``feature/x:y`` raise
    ``no such column`` or syntax errors. Words are ANDed together.
    """
    return " ".join('"' + word.replace('"', '""') + '"' for word in query.split())

