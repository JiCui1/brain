from datetime import datetime, timezone

from brain.config import load_config
from brain.model import Item
from brain.sync import sync
from brain.store import Store
import pytest


def test_sync_records_errors_and_continues(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        """
[projects.acme-website]
jira = ["ACME"]
bitbucket = ["acme-website"]
"""
    )

    class Jira:
        def sync(self, project_ids, since):
            now = datetime.now(timezone.utc).isoformat()
            yield Item(
                source="jira", id="ACME-805", project="acme-website",
                type="Task", title="Useful title", body="", status="Open", people=[],
                created=now, updated=now, url="https://example.test/ACME-805",
            )

    class Broken:
        def sync(self, project_ids, since):
            raise RuntimeError("unavailable")

    monkeypatch.setattr(
        "brain.sync.get_source",
        lambda name: Jira() if name == "jira" else Broken() if name == "bitbucket" else None,
    )
    result = sync()

    assert result["jira:acme-website"] == "ok"
    assert result["bitbucket:acme-website"] == "error: unavailable"
    with Store(load_config()) as store:
        state = store.status()["sync_state"]
    assert state[0]["last_error"] == "unavailable"
    assert state[1]["last_synced_at"] is not None


def test_cli_sync_exits_nonzero_when_every_source_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        """
[projects.acme-website]
jira = ["ACME"]
"""
    )

    class Broken:
        def sync(self, project_ids, since):
            raise RuntimeError("unavailable")

    monkeypatch.setattr("brain.sync.get_source", lambda name: Broken() if name == "jira" else None)
    monkeypatch.setattr("sys.argv", ["brain", "sync"])

    from brain.cli import main

    with pytest.raises(SystemExit, match="1"):
        main()


def test_status_reports_sync_health_and_stale_source(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        """
[settings]
max_db_mb = 25

[projects.acme-website]
jira = ["ACME"]
"""
    )
    with Store(load_config()) as store:
        store.record_run("2026-11-17T10:00:00+00:00")
        store.record_sync("jira", "acme-website", "2026-11-14T10:00:00+00:00", "unavailable")

    monkeypatch.setattr("sys.argv", ["brain", "status"])
    from brain.cli import main

    main()
    output = capsys.readouterr().out
    assert "last_run=2026-11-17T10:00:00+00:00" in output
    assert "max_db_mb=25" in output
    assert "jira: " in output
    assert "last_success=2026-11-14T10:00:00+00:00 last_error=unavailable" in output
    assert "hint: jira has not synced in over 2 days" in output
