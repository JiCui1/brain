import json
from pathlib import Path

import httpx

from brain.config import Config, Project
from brain.http import HttpClient
from brain.sources.basecamp import BasecampSource
from brain.sources.donedone import DoneDoneSource, done_date
from brain.sources.bitbucket import BitbucketSource
from brain.sources.jira import JiraSource, adf_to_text
from brain.sources.notion import BODY_LIMIT, NotionSource


FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / name).read_text())


def config():
    return Config(
        home=Path("."),
        projects={"website": Project("website", jira=["ACME"], bitbucket=["repo"])},
    )


def test_jira_sync_pages_comments_refs_and_since(monkeypatch):
    monkeypatch.setenv("JIRA_BASE_URL", "https://jira.test")
    requests = []
    page = fixture("jira/search-page.json")

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/search/jql"):
            if request.content and json.loads(request.content).get("nextPageToken"):
                return httpx.Response(200, json={"issues": []})
            return httpx.Response(200, json=page)
        return httpx.Response(200, json=fixture("jira/comments.json"))

    source = JiraSource(config(), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))))
    items = list(source.sync(["ACME"], "2026-11-01T00:00:00+00:00"))

    assert items[0].project == "website"
    assert items[0].body == "Description ACME-8"
    assert items[0].comments[0].body == "A comment"
    assert items[0].refs == ["ACME-1", "ACME-7", "ACME-8"]
    assert 'updated >= "2026/10/31 00:00"' in json.loads(requests[0].content)["jql"]
    assert len([request for request in requests if request.url.path.endswith("/search/jql")]) == 2


def test_adf_flattening_preserves_paragraphs():
    assert adf_to_text({
        "type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "one"}]},
            {"type": "paragraph", "content": [{"type": "text", "text": "two"}]},
        ],
    }) == "one\ntwo"


def test_bitbucket_sync_tolerates_deleted_branch_and_diff_truncates(monkeypatch):
    monkeypatch.setenv("BITBUCKET_WORKSPACE", "work")
    requests = []

    def handler(request):
        requests.append(request)
        path = request.url.path
        if path.endswith("/pullrequests"):
            return httpx.Response(200, json=fixture("bitbucket/pullrequests.json"))
        if path.endswith("/comments"):
            return httpx.Response(200, json=fixture("bitbucket/comments.json"))
        if path.endswith("/commits"):
            return httpx.Response(404)
        if path.endswith("/diffstat"):
            return httpx.Response(200, json={"values": [
                {"new": {"path": "src/app.py"}},
                {"new": None, "old": {"path": "src/removed.py"}},
            ]})
        if path.endswith("/diff"):
            return httpx.Response(200, text="123456")
        raise AssertionError(path)

    source = BitbucketSource(config(), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))))
    item = next(source.sync(["repo"], "2026-11-01T00:00:00+00:00"))

    assert item.project == "website"
    assert item.comments[0].body == "src/app.py: Review note"
    assert item.refs == ["ACME-8", "ACME-9", "feature/ACME-8-flow"]
    assert "Files:\n- src/app.py\n- src/removed.py" in item.body
    assert source.diff("repo#42", 5) == "1234…"
    assert "updated_on" in requests[0].url.params["q"]


def test_bitbucket_discover_follows_next_page(monkeypatch):
    monkeypatch.setenv("BITBUCKET_WORKSPACE", "work")

    def handler(request):
        if request.url.params.get("page") == "2":
            return httpx.Response(200, json={"values": [{"slug": "two", "name": "Two"}]})
        return httpx.Response(200, json={
            "values": [{"slug": "one", "name": "One"}],
            "next": "https://api.bitbucket.org/2.0/repositories/work?page=2",
        })

    source = BitbucketSource(config(), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))))
    assert source.discover() == [("one", "One"), ("two", "Two")]


def test_http_client_retries_rate_limits(monkeypatch):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"Retry-After": "0"}) if calls == 1 else httpx.Response(200)

    monkeypatch.setattr("brain.http.time.sleep", lambda delay: None)
    client = HttpClient(httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.get("https://example.test").status_code == 200
    assert calls == 2


def test_donedone_sync_stops_at_since_and_converts_dates(monkeypatch):
    monkeypatch.setenv("DONEDONE_BASE_URL", "https://donedone.test")
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path.endswith("/issues/all.json"):
            return httpx.Response(200, json=fixture("donedone/issues.json"))
        if request.url.path.endswith("/issues/12.json"):
            return httpx.Response(200, json=fixture("donedone/issue-12.json"))
        raise AssertionError(request.url.path)

    source = DoneDoneSource(
        Config(home=Path("."), projects={"website": Project("website", donedone=[1])}),
        HttpClient(httpx.Client(transport=httpx.MockTransport(handler))),
    )
    items = list(source.sync(["1"], "2026-11-18T00:00:00+00:00"))

    assert [item.id for item in items] == ["1#12"]
    item = items[0]
    assert item.project == "website"
    assert item.refs == ["ACME-12", "ACME-13"]
    assert item.status == "Open"
    assert item.people == ["Grace", "Ada"]
    assert item.updated == "2026-11-18T00:00:00+00:00"
    assert [(c.author, c.body) for c in item.comments] == [("Ada", "Looks good")]
    assert requests[0].url.params["skip"] == "0"
    assert done_date("/Date(1352351481160)/") == "2012-11-08T05:11:21.160000+00:00"
    assert len(requests) == 2


def test_http_client_retries_donedone_rate_limit(monkeypatch):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(409, headers={"Retry-After": "0"}) if calls == 1 else httpx.Response(200)

    monkeypatch.setattr("brain.http.time.sleep", lambda delay: None)
    client = HttpClient(httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.get("https://example.test").status_code == 200
    assert calls == 2


def test_basecamp_maps_comments_to_their_parent(monkeypatch):
    responses = {
        "message": fixture("basecamp/message.json"),
        "comment": fixture("basecamp/comment.json"),
    }

    def run(command, **kwargs):
        recording_type = command[command.index("list") + 1]
        archived = command[command.index("--status") + 1] == "archived"
        return type("Result", (), {
            "stdout": json.dumps([] if archived else responses.get(recording_type, [])),
        })()

    monkeypatch.setattr("brain.sources.basecamp.subprocess.run", run)
    monkeypatch.setattr("brain.sources.basecamp.shutil.which", lambda name: "/bin/basecamp")
    source = BasecampSource(
        Config(home=Path("."), projects={"website": Project("website", basecamp=[9])}),
    )
    items = list(source.sync(["9"], "2026-11-01T00:00:00+00:00"))

    assert len(items) == 1
    assert items[0].id == "bc-100"
    assert items[0].comments[0].body == "Reply ACME-13"
    assert items[0].refs == ["ACME-12", "ACME-13"]


def test_basecamp_missing_cli_is_a_clear_sync_error(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr("brain.sources.basecamp.subprocess.run", missing)
    monkeypatch.setattr("brain.sources.basecamp.shutil.which", lambda name: "/bin/basecamp")
    source = BasecampSource(
        Config(home=Path("."), projects={"website": Project("website", basecamp=[9])}),
    )
    try:
        next(source.sync(["9"], "2026-11-01T00:00:00+00:00"))
    except RuntimeError as error:
        assert "Basecamp CLI is not installed" in str(error)
    else:
        raise AssertionError("missing CLI did not raise a clear error")


def test_basecamp_runs_cli_found_outside_path(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return type("Result", (), {"stdout": "[]"})()

    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setattr("brain.sources.basecamp.subprocess.run", run)
    monkeypatch.setattr("brain.sources.basecamp.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "brain.sources.basecamp.os.path.exists",
        lambda path: path == "/opt/homebrew/bin/basecamp",
    )
    source = BasecampSource(
        Config(home=Path("."), projects={"website": Project("website", basecamp=[9])}),
    )

    assert list(source.sync(["9"], "2026-11-01T00:00:00+00:00")) == []
    assert commands
    assert all(command[0] == "/opt/homebrew/bin/basecamp" for command in commands)
    assert commands[0][1:3] == ["--json", "--quiet"]


def test_basecamp_not_found_anywhere_shows_searched_path(monkeypatch):
    def run(*args, **kwargs):
        raise AssertionError("basecamp must not be run when it is not found")

    monkeypatch.setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
    monkeypatch.setattr("brain.sources.basecamp.subprocess.run", run)
    monkeypatch.setattr("brain.sources.basecamp.shutil.which", lambda name: None)
    monkeypatch.setattr("brain.sources.basecamp.os.path.exists", lambda path: False)
    source = BasecampSource(
        Config(home=Path("."), projects={"website": Project("website", basecamp=[9])}),
    )
    try:
        next(source.sync(["9"], "2026-11-01T00:00:00+00:00"))
    except RuntimeError as error:
        assert "not found on PATH" in str(error)
        assert "/usr/bin:/bin:/usr/sbin:/sbin" in str(error)
        assert "basecamp auth login" in str(error)
    else:
        raise AssertionError("missing CLI did not raise a clear error")


def test_notion_page_sync_flattens_nested_blocks_and_tolerates_comment_access(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "token")
    requests = []

    def handler(request):
        requests.append(request)
        if request.url.path == "/v1/databases/root-page":
            return httpx.Response(400, json={"code": "validation_error"})
        if request.url.path == "/v1/pages/root-page":
            return httpx.Response(200, json=fixture("notion/page.json"))
        if request.url.path == "/v1/blocks/root-page/children":
            return httpx.Response(200, json=fixture("notion/blocks.json"))
        if request.url.path == "/v1/blocks/toggle/children":
            return httpx.Response(200, json=fixture("notion/nested-blocks.json"))
        if request.url.path == "/v1/pages/child-page":
            return httpx.Response(404)
        if request.url.path == "/v1/comments":
            return httpx.Response(403)
        raise AssertionError(request.url.path)

    source = NotionSource(
        Config(home=Path("."), projects={"website": Project("website", notion=["root-page"])}),
        HttpClient(httpx.Client(transport=httpx.MockTransport(handler))),
    )
    items = list(source.sync(["root-page"], "2026-11-01T00:00:00+00:00"))

    assert len(items) == 1
    assert items[0].project == "website"
    assert items[0].body == (
        "Status: In progress\nOwner: Ada\nDue: 2026-12-01\n\n"
        "Top level\nDetails\n[x] Nested ACME-13\n[Image: diagram]"
    )
    assert items[0].comments == []
    assert items[0].refs == ["ACME-12", "ACME-13"]
    assert any(request.url.path == "/v1/comments" for request in requests)


def test_notion_database_query_pages_and_sends_since_filter(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "token")
    queries = []

    def handler(request):
        if request.url.path == "/v1/databases/db-1" and request.method == "GET":
            return httpx.Response(200, json={"object": "database", "id": "db-1"})
        if request.url.path == "/v1/databases/db-1/query":
            queries.append(json.loads(request.content))
            if len(queries) == 1:
                return httpx.Response(200, json={
                    "results": [fixture("notion/database-page.json")],
                    "has_more": True, "next_cursor": "next",
                })
            return httpx.Response(200, json={"results": [], "has_more": False})
        if request.url.path == "/v1/blocks/database-row/children":
            return httpx.Response(200, json={"results": [], "has_more": False})
        if request.url.path == "/v1/comments":
            return httpx.Response(403)
        raise AssertionError(request.url.path)

    source = NotionSource(
        Config(home=Path("."), projects={"website": Project("website", notion=["db-1"])}),
        HttpClient(httpx.Client(transport=httpx.MockTransport(handler))),
    )
    items = list(source.sync(["db-1"], "2026-11-20T00:00:00+00:00"))

    assert [item.id for item in items] == ["notion-database-row"]
    assert items[0].body == "State: Open"
    assert queries[0]["filter"]["last_edited_time"]["on_or_after"] == "2026-11-20T00:00:00+00:00"
    assert queries[1]["start_cursor"] == "next"


def test_notion_body_truncation_is_noted(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "token")
    long_text = "x" * (BODY_LIMIT + 1)

    def handler(request):
        if request.url.path == "/v1/blocks/page/children":
            return httpx.Response(200, json={"results": [{
                "id": "long", "type": "paragraph",
                "paragraph": {"rich_text": [{"plain_text": long_text}]},
            }], "has_more": False})
        raise AssertionError(request.url.path)

    source = NotionSource(
        Config(home=Path(".")), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))),
    )
    body, truncated = source._body("page")

    assert truncated
    assert body == "x" * BODY_LIMIT


def test_http_client_follows_redirects():
    def handler(request):
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://example.test/end"})
        return httpx.Response(200, json={"ok": True})

    client = HttpClient(httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.get("https://example.test/start").json() == {"ok": True}


def test_http_client_retries_network_errors(monkeypatch):
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200)

    monkeypatch.setattr("brain.http.time.sleep", lambda delay: None)
    client = HttpClient(httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.get("https://example.test").status_code == 200
    assert calls == 2


def test_notion_search_returns_hits_without_fetching_blocks(monkeypatch):
    monkeypatch.setenv("NOTION_TOKEN", "test-token")
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/v1/search":
            return httpx.Response(200, json={"results": [
                {"object": "page", "id": "doc-1", "url": "https://notion.test/doc-1",
                 "last_edited_time": "2026-11-01T00:00:00.000Z", "parent": {"type": "workspace"},
                 "properties": {"title": {"type": "title", "title": [{"plain_text": "Deploy guide"}]}}},
                {"object": "database", "id": "db-1"},
            ]})
        raise AssertionError(request.url.path)

    source = NotionSource(
        Config(home=Path("."), projects={}), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))),
    )
    hits = source.search("deploy", [], 5)

    assert [(hit.id, hit.title, hit.project) for hit in hits] == [("notion-doc-1", "Deploy guide", "docs")]
    assert paths == ["/v1/search"]


def test_bitbucket_meta_has_branches_commits_and_reviews(monkeypatch, tmp_path):
    from brain.store import Store

    monkeypatch.setenv("BITBUCKET_WORKSPACE", "work")
    listed = {"values": [{
        "id": 7, "title": "Fix", "description": "", "state": "MERGED",
        "source": {"branch": {"name": "agent/T12"}, "commit": {"hash": "abc123def456"}},
        "destination": {"branch": {"name": "main"}},
        "merge_commit": {"hash": "fedcba987654"},
        "created_on": "2026-11-01T00:00:00+00:00", "updated_on": "2026-11-02T00:00:00+00:00",
        "links": {"html": {"href": "https://bitbucket.org/work/repo/pull-requests/7"}},
    }]}
    detail = {**listed["values"][0], "participants": [
        {"user": {"display_name": "Ada"}, "approved": True, "state": "approved"},
        {"user": {"display_name": "Bo"}, "approved": False, "state": "changes_requested"},
        {"user": {"display_name": "Cy"}, "approved": False, "state": None},
    ]}

    def handler(request):
        path = request.url.path
        if path.endswith("/pullrequests"):
            return httpx.Response(200, json=listed)
        if path.endswith("/pullrequests/7"):
            return httpx.Response(200, json=detail)
        if path.endswith("/commits"):
            return httpx.Response(200, json={"values": [{"hash": "a" * 40, "message": "one"}, {"hash": "b" * 40, "message": "two"}]})
        if path.endswith("/comments") or path.endswith("/diffstat"):
            return httpx.Response(200, json={"values": []})
        raise AssertionError(path)

    source = BitbucketSource(config(), HttpClient(httpx.Client(transport=httpx.MockTransport(handler))))
    item = next(source.sync(["repo"], "2026-11-01T00:00:00+00:00"))

    assert item.people == ["Ada", "Bo", "Cy"]
    assert item.meta == {
        "source_branch": "agent/T12", "target_branch": "main",
        "source_commit": "abc123def456", "merge_commit": "fedcba987654",
        "commits": "a" * 40 + "\n" + "b" * 40,
        "approved_by": "Ada", "changes_requested_by": "Bo",
    }
    with Store(tmp_path / "brain.db") as store:
        store.upsert(item)
        assert store.meta("repo#7")["source_branch"] == "agent/T12"
        item.meta = {"source_branch": "agent/T12"}
        store.upsert(item)
        assert store.meta("repo#7") == {"source_branch": "agent/T12"}
        store.stub("repo#7")
        assert store.meta("repo#7") == {"source_branch": "agent/T12"}
