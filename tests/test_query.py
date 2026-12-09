from datetime import datetime, timedelta, timezone

from brain import query
from brain.config import load_config
from brain.model import Comment, Item
from brain.store import Store


def make_item(item_id="ACME-805", body="Useful body text"):
    now = datetime.now(timezone.utc).isoformat()
    return Item(
        source="jira", id=item_id, project="acme-website", type="Task",
        title="Useful title", body=body, status="Open", people=["Ada"],
        created=now, updated=now, url=f"https://example.test/{item_id}",
        comments=[Comment("Ada", now, "A useful comment")], refs=["OTHER-1"],
    )


def configure(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(
        """
[projects.acme-website]
aliases = ["acme"]
jira = ["ACME"]
"""
    )


def test_search_and_get_compact_output(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with Store(load_config()) as store:
        store.upsert(make_item(body="x" * 200))

    output = query.search("Useful", project="acme")
    assert output.splitlines()[0].startswith(
        "ACME-805 · jira · acme-website · Open · "
    )
    assert len(output.splitlines()[1]) <= 160

    output = query.get("ACME-805", max_chars=10, comments=0)
    assert "https://example.test/ACME-805" in output
    assert "(truncated: 190 more chars, 1 older comments;" in output


def test_get_and_search_fall_back_to_live_source(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    live = make_item("ACME-999")

    class FakeSource:
        def fetch(self, item_id):
            return live if item_id == live.id else None

        def search(self, text, project_ids, limit):
            assert project_ids == ["ACME"]
            return [live]

    monkeypatch.setattr(query, "get_source", lambda name: FakeSource() if name == "jira" else None)
    assert query.get("ACME-999").startswith("ACME-999 · jira")
    assert query.search("missing").startswith("live · ACME-999 · jira")


def test_stale_source_note(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    stale = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    with Store(load_config()) as store:
        store.record_sync("jira", "acme-website", stale, None)

    assert query.projects().endswith("(stale sources: jira; last sync over 2 days ago)")


def test_workspace_docs_are_searched_live_unless_project_scoped(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    with Store(load_config()) as store:
        store.upsert(make_item())
    doc = Item(
        source="notion", id="notion-abc", project="docs", type="Page",
        title="Useful onboarding guide", body="", status="", people=[],
        created="2026-11-01T00:00:00+00:00", updated="2026-11-01T00:00:00+00:00",
        url="https://notion.test/abc",
    )
    calls = []

    class FakeDocs:
        workspace_wide = True

        def search(self, text, project_ids, limit):
            calls.append(project_ids)
            return [doc]

    class FakeJira:
        def search(self, text, project_ids, limit):
            raise AssertionError("cached hits should not trigger a live Jira search")

    sources = {"notion": FakeDocs(), "jira": FakeJira()}
    monkeypatch.setattr(query, "get_source", sources.get)

    lines = query.search("Useful").splitlines()
    assert lines[0].startswith("ACME-805 · jira")
    assert any(line.startswith("live · notion-abc · notion · docs") for line in lines)
    assert calls == [[]]

    assert "notion-abc" not in query.search("Useful", project="acme")
    assert calls == [[]]


def test_slow_sources_only_search_live_on_request(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text('[projects.website]\ndonedone = [1]\n')
    calls = []

    class SlowSource:
        slow_search = True

        def search(self, text, project_ids, limit):
            calls.append(project_ids)
            return []

    monkeypatch.setattr(query, "get_source", lambda name: SlowSource() if name == "donedone" else None)
    query.search("nothing cached")
    assert calls == []
    query.search("nothing cached", live=True)
    assert calls == [[1]]


def test_get_accepts_pasted_link_and_uses_its_source(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc).isoformat()
    pr = Item(
        source="bitbucket", id="acme-website#3520", project="acme-website",
        type="PR", title="Relocate toggle", body="body", status="OPEN", people=[],
        created=now, updated=now,
        url="https://bitbucket.org/example-workspace/acme-website/pull-requests/3520",
    )
    asked: list[tuple[str, str]] = []

    class FakeSource:
        def __init__(self, name):
            self.name = name

        def fetch(self, item_id):
            asked.append((self.name, item_id))
            return pr if self.name == "bitbucket" and item_id == pr.id else None

        def diff(self, item_id, max_chars):
            return f"diff of {item_id}"

    monkeypatch.setattr(query, "get_source", FakeSource)
    output = query.get(pr.url, diff=True)
    assert output.startswith("acme-website#3520 · bitbucket")
    assert "diff of acme-website#3520" in output
    assert asked == [("bitbucket", "acme-website#3520")]
    # Now cached: a second paste is served from the store without a live fetch.
    assert query.get(pr.url).startswith("acme-website#3520 · bitbucket")
    assert len(asked) == 1
