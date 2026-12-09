from brain.refs import extract_references


def test_extract_references():
    text = (
        "Fix acme-805 on branch feature/ACME-805-thing; see repo#123 and "
        "https://api.bitbucket.org/2.0/repositories/team/repo/pull-requests/124"
    )
    assert extract_references(text) == ["ACME-805", "repo#123", "repo#124"]


def test_jira_like_noise_is_documented_syntax_only():
    assert "UTF-8" in extract_references("file is UTF-8")


def test_parse_item_link():
    from brain.refs import parse_item_link

    cases = {
        "https://bitbucket.org/example-workspace/acme-website/pull-requests/3520":
            ("bitbucket", "acme-website#3520"),
        " https://bitbucket.org/team/Repo/pull-requests/7/diff ": ("bitbucket", "repo#7"),
        "https://acme.atlassian.net/browse/acme-805": ("jira", "ACME-805"),
        "https://acme.atlassian.net/jira/software/projects/ACME/boards/1?selectedIssue=ACME-9":
            ("jira", "ACME-9"),
        "https://3.basecamp.com/111/buckets/222/todos/333#__recording_444":
            ("basecamp", "bc-333"),
        "https://acme.mydonedone.com/issuetracker/projects/22222/issues/12":
            ("donedone", "22222#12"),
        "https://www.notion.so/acme/Some-Page-0123456789abcdef0123456789ABCDEF?pvs=4":
            ("notion", "notion-01234567-89ab-cdef-0123-456789abcdef"),
        "ACME-805": (None, "ACME-805"),
        "repo#12": (None, "repo#12"),
        "https://example.com/unknown": (None, "https://example.com/unknown"),
    }
    for text, expected in cases.items():
        assert parse_item_link(text) == expected, text
