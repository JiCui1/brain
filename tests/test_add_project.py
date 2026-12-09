"""Adding projects through config and the agent-facing discover/add_project tools."""

from datetime import datetime, timezone

import pytest

from brain import query
from brain.config import add_project, load_config
from brain.model import Item

EXISTING = """# my comment
[projects.acme-website]
aliases = ["acme"]
jira = ["ACME"]
bitbucket = ["acme-website"]
donedone = [75793]          # Website QA
basecamp = []
notion = []
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("BRAIN_HOME", str(tmp_path))
    (tmp_path / "config.toml").write_text(EXISTING)
    return tmp_path


def test_add_project_appends_and_keeps_existing_text(home):
    project = add_project(
        home, "Globex-Website", ["GX", "globex"],
        bitbucket=["globex-corp-website"], donedone=["22222"], basecamp=[11111111],
    )

    assert project.donedone == [22222]
    text = (home / "config.toml").read_text()
    assert text.startswith(EXISTING.rstrip("\n"))
    assert (home / "config.toml.bak").read_text() == EXISTING
    config = load_config(home)
    assert config.resolve_project("gx") == "globex-website"
    assert config.projects["globex-website"].basecamp == [11111111]
    assert config.projects["globex-website"].jira == []


@pytest.mark.parametrize(
    "name, aliases, ids, message",
    [
        ("acme-website", [], {"jira": ["X"]}, "already used"),
        ("new-site", ["ACME"], {"jira": ["X"]}, "already used"),
        ("new-site", [], {"donedone": [75793]}, "already mapped"),
        ("new-site", [], {}, "at least one"),
        ("new site!", [], {"jira": ["X"]}, "Invalid project name"),
        ("new-site", [], {"basecamp": ["abc"]}, "numeric"),
    ],
)
def test_add_project_rejects_conflicts_and_bad_input(home, name, aliases, ids, message):
    with pytest.raises(ValueError, match=message):
        add_project(home, name, aliases, **ids)
    assert (home / "config.toml").read_text() == EXISTING


class FakeSource:
    def __init__(self, projects):
        self.projects = projects

    def discover(self):
        return self.projects

    def sync(self, project_ids, since):
        now = datetime.now(timezone.utc).isoformat()
        yield Item(
            source="bitbucket", id="globex-corp-website#1", project="globex-website",
            type="pull_request", title="First PR", body="", status="OPEN", people=[],
            created=now, updated=now, url="https://example.test/pr/1",
        )


def test_discover_filters_and_marks_mapped(home, monkeypatch):
    sources = {
        "bitbucket": FakeSource([
            ("globex-corp-website", "globex-corp-website"),
            ("acme-website", "acme-website"),
        ]),
        "basecamp": FakeSource([("11111111", "Globex Corp - Website")]),
    }
    monkeypatch.setattr("brain.query.get_source", sources.get)

    out = query.discover("globex corp")
    assert "bitbucket · globex-corp-website · globex-corp-website" in out
    assert "basecamp · 11111111 · Globex Corp - Website" in out
    assert "acme" not in out
    assert "jira · not configured" in out

    mapped = query.discover("acme", source="bitbucket")
    assert mapped == "bitbucket · acme-website · acme-website · mapped to acme-website"


def test_add_project_tool_writes_config_and_syncs(home, monkeypatch):
    monkeypatch.setattr(
        "brain.sync.get_source", lambda name: FakeSource([]) if name == "bitbucket" else None,
    )

    out = query.add_project(
        "globex-website", ["gx"], bitbucket=["globex-corp-website"], sync=True,
    )

    assert out.splitlines() == [
        "added globex-website · sync · aliases=gx · bitbucket=globex-corp-website",
        "bitbucket:globex-website · ok",
        "items · bitbucket=1",
    ]
    assert load_config(home).projects["globex-website"].sync is True
    assert query.add_project("other", ["gx"], jira=["OT"]) == (
        "error: 'gx' is already used by project globex-website"
    )
