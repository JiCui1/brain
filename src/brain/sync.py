"""Sync configured sources into the local store."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging

from .config import SOURCES, Config, load_config
from .sources.base import get_source
from .store import Store

logger = logging.getLogger(__name__)


def sync(
    config: Config | None = None, source_filter: str | None = None,
    project_filter: str | None = None,
) -> dict[str, str]:
    """Sync configured sources, recording errors without stopping others.

    Without a project filter only sync-list projects (``sync = true``) run;
    naming a project syncs it even when it is on the allow list only.
    """
    config = config or load_config()
    now = datetime.now(timezone.utc)
    results: dict[str, str] = {}
    logger.info("Starting sync")
    with Store(config) as store:
        store.record_run(_timestamp(now))
        for project in config.projects.values():
            if project_filter:
                if project.name != config.resolve_project(project_filter):
                    continue
            elif not project.sync:
                continue
            for source_name in SOURCES:
                if source_filter and source_name != source_filter:
                    continue
                ids = project.ids(source_name)
                if not ids:
                    continue
                source = get_source(source_name)
                if source is None:
                    continue
                key = f"{source_name}:{project.name}"
                since = store.last_synced(source_name, project.name) or _timestamp(
                    now - timedelta(days=config.settings.retention_days)
                )
                try:
                    for item in source.sync(ids, since):
                        store.upsert(item)
                    store.record_sync(source_name, project.name, _timestamp(now), None)
                    results[key] = "ok"
                    logger.info("Sync completed for %s", key)
                except Exception as error:
                    store.record_sync(source_name, project.name, None, str(error))
                    results[key] = f"error: {error}"
                    logger.exception("Sync failed for %s", key)
        store.prune(now)
    logger.info("Sync finished: %s", ", ".join(f"{key}={value}" for key, value in results.items()))
    return results


def discover(
    config: Config | None = None, source_filter: str | None = None,
) -> dict[str, list[tuple[str, str]]]:
    """List projects visible to each configured source."""
    config = config or load_config()
    return {
        name: source.discover()
        for name in SOURCES
        if (not source_filter or name == source_filter) and (source := get_source(name)) is not None
    }


def _timestamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
