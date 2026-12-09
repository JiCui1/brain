"""Allow-list projects are queried live; only sync-list projects are scheduled."""

from datetime import datetime, timedelta, timezone

import pytest

from brain import query
from brain.config import add_project, load_config, set_project_sync
from brain.model import Item
from brain.store import Store
from brain.sync import sync

CONFIG = """[projects.active]
aliases = ["act"]
bitbucket = ["active-repo"]

[projects.quiet]   # rarely touched
aliases = ["qt"]
bitbucket = ["quiet-repo"]
sync = false
"""


def item(project, number, days_ago=0, title="Fix login"):
    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    return Item(
        source="bitbucket", id=f"{project}-repo#{number}", project=project,
        type="pull_request", title=title, body="", status="OPEN", people=[],
        created=when, updated=when, url=f"https://example.test/{project}/{number}",
    )


class FakeBitbucket:
    def __init__(self):
        self.synced, self.searched = [], []

    def sync(self, project_ids, since):
        self.synced.append(project_ids)
        project = "quiet" if project_ids == ["quiet-repo"] else "active"
        yield item(project, 1)
        yield item(project, 2, days_ago=30)

    def search(self, query, project_ids, limit):
        self.searched.append(project_ids)
        return [item("quiet", 3, title="Fix login live")] if "quiet-repo" in project_ids else []

    def fetch(self, item_id):
        return None


@pytest.fixture
def bitbucket(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(CONFIG)
    fake = FakeBitbucket()
    lookup = lambda name: fake if name == "bitbucket" else None
    monkeypatch.setattr("brain.sync.get_source", lookup)
    monkeypatch.setattr("brain.query.get_source", lookup)
    return fake


def test_config_defaults_existing_projects_to_sync(bitbucket):
    config = load_config()
    assert config.projects["active"].sync is True
    assert config.projects["quiet"].sync is False


def test_scheduled_sync_skips_allow_list_only_projects(bitbucket):
    assert sync() == {"bitbucket:active": "ok"}
    assert sync(project_filter="qt") == {"bitbucket:quiet": "ok"}


def test_search_goes_live_for_allow_list_projects(bitbucket):
    sync()  # caches active#1, so the unscoped search has a cache hit
    out = query.search("login")
    assert "active-repo#1" in out
    assert "live · quiet-repo#3" in out
    assert bitbucket.searched == [["quiet-repo"]]


def test_recent_is_live_for_allow_list_projects(bitbucket):
    out = query.recent("qt", days=7)
    assert out.splitlines()[0].startswith("live · quiet-repo#1 · bitbucket · quiet")
    assert "quiet-repo#2" not in out  # older than the window


def test_staleness_ignores_allow_list_projects(bitbucket):
    config = load_config()
    with Store(config) as store:
        store.record_sync("bitbucket", "quiet", "2020-01-01T00:00:00+00:00", None)
        store.record_sync("bitbucket", "active", datetime.now(timezone.utc).isoformat(), None)
        assert store.stale_sources("2026-01-01") == []


def test_set_project_sync_edits_only_that_section(bitbucket, tmp_path):
    assert set_project_sync(tmp_path, "qt", True) == "quiet"
    assert set_project_sync(tmp_path, "act", False) == "active"
    text = (tmp_path / "config.toml").read_text()
    assert "[projects.quiet]   # rarely touched" in text
    assert text.count("sync = ") == 2
    config = load_config()
    assert config.projects["quiet"].sync is True
    assert config.projects["active"].sync is False
    assert (tmp_path / "config.toml.bak").exists()


def test_set_sync_tool_runs_first_sync(bitbucket):
    out = query.set_sync("quiet", True).splitlines()
    assert out == ["quiet · sync: added to scheduled sync", "bitbucket:quiet · ok",
                   "items · bitbucket=2"]
    assert query.set_sync("missing", True).startswith("error: Unknown project")


def test_add_project_defaults_to_on_demand(bitbucket, tmp_path):
    out = query.add_project("new-site", bitbucket=["new-repo"])
    assert out.splitlines()[0] == "added new-site · on-demand · aliases=- · bitbucket=new-repo"
    assert load_config().projects["new-site"].sync is False
    assert "projects · " not in query.projects()
    assert "new-site · on-demand" in query.projects()


def test_projects_filters_by_list(bitbucket):
    assert query.projects("sync").splitlines()[0].startswith("active · sync")
    assert "quiet" not in query.projects("sync")
    assert query.projects("on-demand").splitlines()[0].startswith("quiet · on-demand")
    assert query.projects("bogus").startswith("error:")


def test_remove_project_drops_section_and_cache(bitbucket, tmp_path):
    (tmp_path / "config.toml").write_text(
        "[projects.active]\nbitbucket = [\"active-repo\"]\n\n"
        "# the quiet one\n[projects.quiet]\nbitbucket = [\"quiet-repo\"]\nsync = false\n"
    )
    sync()
    out = query.remove_project("active")
    assert out == "removed active · deleted 2 cached items"
    assert (tmp_path / "config.toml").read_text() == (
        "# the quiet one\n[projects.quiet]\nbitbucket = [\"quiet-repo\"]\nsync = false\n"
    )
    assert list(load_config().projects) == ["quiet"]
    assert "active-repo" not in query.search("login")
    with Store(load_config()) as store:
        assert store.count_by_source("active") == {}
    assert query.remove_project("active").startswith("error: Unknown project")


def test_remove_project_can_keep_cache(bitbucket):
    sync()
    assert query.remove_project("act", keep_cache=True) == "removed active · cached items kept"
    with Store(load_config()) as store:
        assert store.count_by_source("active") == {"bitbucket": 2}
