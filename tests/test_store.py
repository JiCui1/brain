from datetime import datetime, timedelta, timezone

from brain.config import Settings
from brain.model import Comment, Item
from brain.store import Store


def item(updated: str) -> Item:
    return Item(
        source="jira", id="ACME-805", project="acme-website", type="Task",
        title="Useful title", body="body text", status="Open", people=["Ada"],
        created=updated, updated=updated, url="https://example.test/ACME-805",
        comments=[Comment(author="Ada", created=updated, body="needle comment")],
        refs=["OTHER-1"],
    )


def test_upsert_fts_and_stub(tmp_path):
    with Store(tmp_path / "brain.db") as store:
        work = item("2026-11-17T00:00:00+00:00")
        store.upsert(work)
        assert [row["id"] for row in store.search("needle")] == ["ACME-805"]
        assert store.stub(work.id)
        row = store.connection.execute("SELECT * FROM items WHERE id = ?", (work.id,)).fetchone()
        assert row["body"] == ""
        assert row["title"] == "Useful title"
        assert row["url"] == work.url
        assert store.connection.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == 0
        assert store.connection.execute("SELECT ref FROM refs").fetchone()[0] == "OTHER-1"


def test_prune_stubs_old_items_and_size_limit(tmp_path):
    now = datetime(2026, 11, 17, tzinfo=timezone.utc)
    settings = Settings(retention_days=180, max_db_mb=0)
    with Store(tmp_path / "brain.db", settings) as store:
        old = item((now - timedelta(days=181)).isoformat())
        store.upsert(old)
        summary = store.prune(now)
        row = store.connection.execute("SELECT is_stub FROM items").fetchone()
        assert row[0] == 1
        assert summary["stubbed"] == 1


def test_search_treats_punctuation_as_text(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    from brain.config import load_config
    from brain.model import Item
    from brain.store import Store

    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    now = datetime.now(timezone.utc).isoformat()
    item = Item(
        source="jira", id="ACME-805", project="p", type="Task", title="Send test emails",
        body='Branch feature/ACME-805 "quoted" note', status="Open", people=[],
        created=now, updated=now, url="https://example.test/ACME-805",
    )
    with Store(load_config()) as store:
        store.upsert(item)
        for text in ("ACME-805", "feature/ACME-805", '"quoted', "test: emails", "NOT", "  "):
            store.search(text)
        assert [row["id"] for row in store.search("ACME-805")] == ["ACME-805"]
