"""Command-line entry point."""

from __future__ import annotations

import argparse
import logging
from logging.handlers import RotatingFileHandler

from .config import SOURCES, load_config
from . import query
from .store import Store
from .sync import discover, sync
from . import schedule


def main() -> None:
    parser = argparse.ArgumentParser(prog="brain")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("status", help="show local store status")
    projects_command = subcommands.add_parser("projects", help="show configured projects")
    projects_command.add_argument("which", nargs="?", choices=["sync", "on-demand"])
    subcommands.add_parser("prune", help="discard stale item text")
    set_sync = subcommands.add_parser(
        "set-sync", help="move a project on or off the scheduled sync list"
    )
    set_sync.add_argument("project")
    set_sync.add_argument("mode", choices=["on", "off"])
    sync_command = subcommands.add_parser(
        "sync", help="sync sync-list projects (or the named project)"
    )
    sync_command.add_argument("source", nargs="?")
    sync_command.add_argument("project", nargs="?")
    schedule_command = subcommands.add_parser("schedule", help="manage the scheduled macOS sync")
    schedule_actions = schedule_command.add_subparsers(dest="schedule_command", required=True)
    schedule_actions.add_parser(
        "install", help="write the launchd agent (every 30 min, Mon–Fri 08:00–18:30)"
    )
    schedule_actions.add_parser("remove", help="delete the launchd agent")
    schedule_actions.add_parser("status", help="show whether the launchd agent is installed")
    discover_command = subcommands.add_parser("discover", help="list available source projects")
    discover_command.add_argument("source", nargs="?")
    search = subcommands.add_parser("search", help="search local items")
    search.add_argument("query")
    search.add_argument("--project")
    search.add_argument("--source")
    search.add_argument("--since")
    search.add_argument("--limit", type=int)
    search.add_argument("--live", action="store_true")
    get = subcommands.add_parser("get", help="show an item")
    get.add_argument("item_id")
    get.add_argument("--max-chars", type=int)
    get.add_argument("--comments", type=int, default=5)
    get.add_argument("--diff", action="store_true")
    related = subcommands.add_parser("related", help="find linked items")
    related.add_argument("ref")
    recent = subcommands.add_parser("recent", help="show recently updated items")
    recent.add_argument("project")
    recent.add_argument("--days", type=int, default=7)
    recent.add_argument("--source")
    args = parser.parse_args()
    config = load_config()

    if args.command == "projects":
        print(query.projects(args.which))
        return
    if args.command == "set-sync":
        output = query.set_sync(args.project, args.mode == "on")
        print(output)
        if output.startswith("error:"):
            raise SystemExit(1)
        return
    if args.command == "search":
        print(query.search(args.query, args.project, args.source, args.since, args.limit, args.live))
        return
    if args.command == "get":
        print(query.get(args.item_id, args.max_chars, args.comments, args.diff))
        return
    if args.command == "related":
        print(query.related(args.ref))
        return
    if args.command == "recent":
        print(query.recent(args.project, args.days, args.source))
        return
    if args.command == "sync":
        _configure_sync_logging(config)
        results = sync(config, args.source, args.project)
        print("\n".join(
            f"{key} · {value}" for key, value in results.items()
        ))
        if results and not any(value == "ok" for value in results.values()):
            raise SystemExit(1)
        return
    if args.command == "discover":
        for source, projects in discover(config, args.source).items():
            for project_id, name in projects:
                print(f"{source} · {project_id} · {name}")
        return
    if args.command == "schedule":
        if args.schedule_command == "install":
            path = schedule.install(config.home)
            print(f"installed={path}")
            print(schedule.bootstrap_command(path))
        elif args.schedule_command == "remove":
            path = schedule.remove()
            print(f"removed={path}")
            print(schedule.bootout_command(path))
        else:
            path = schedule.plist_path()
            print(f"installed={path.exists()} path={path}")
        return

    with Store(config) as store:
        if args.command == "prune":
            summary = store.prune()
            print(" ".join(f"{key}={value}" for key, value in summary.items()))
            return
        status = store.status()
        print(f"last_run={status['last_run'] or 'never'}")
        print(f"db_bytes={status['db_bytes']} max_db_mb={config.settings.max_db_mb}")
        items = {source["source"]: source for source in status["sources"]}
        states = {source["source"]: source for source in status["source_state"]}
        configured = {
            source
            for project in config.projects.values()
            for source in SOURCES
            if project.ids(source)
        }
        for source_name in sorted(set(items) | set(states) | configured):
            source = items.get(source_name, {})
            state = states.get(source_name, {})
            success = state.get("last_success") or "never"
            error = state.get("last_error") or "none"
            print(
                f"{source_name}: items={source.get('items', 0)} stubs={source.get('stubs', 0)} "
                f"last_success={success} last_error={error}"
            )
            if _is_stale(state.get("last_success")):
                print(f"hint: {source_name} has not synced in over 2 days")


def _configure_sync_logging(config) -> None:
    log_path = config.home / "logs" / "sync.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("brain")
    if not any(getattr(handler, "baseFilename", None) == str(log_path) for handler in logger.handlers):
        handler = RotatingFileHandler(log_path, maxBytes=512 * 1024, backupCount=1)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def _is_stale(timestamp: str | None) -> bool:
    if timestamp is None:
        return True
    from datetime import datetime, timedelta, timezone

    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")) < (
        datetime.now(timezone.utc) - timedelta(days=2)
    )
