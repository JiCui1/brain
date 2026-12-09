"""Extract cross-service references from plain text."""

from __future__ import annotations

import re

JIRA_KEY = re.compile(r"(?<![A-Z0-9])[A-Z][A-Z0-9]+-\d+\b", re.IGNORECASE)
PR_SHORT = re.compile(r"\b([a-z0-9][a-z0-9._-]*)#(\d+)\b", re.IGNORECASE)
PR_URL = re.compile(
    r"https?://[^/\s]+/(?:(?:2\.0/)?repositories/[^/\s]+/|[^/\s]+/)([^/\s?#]+)/pull-requests/(\d+)",
    re.IGNORECASE,
)


def extract_references(text: str) -> list[str]:
    """Return references in first-seen order.

    Jira-looking keys are intentionally syntax-only; strings such as ``UTF-8`` may
    be noise until a configured Jira project-key filter is available.
    """
    found: list[tuple[int, str]] = []
    found.extend((match.start(), match.group(0).upper()) for match in JIRA_KEY.finditer(text))
    found.extend(
        (match.start(), f"{match.group(1).lower()}#{match.group(2)}")
        for match in PR_SHORT.finditer(text)
    )
    found.extend(
        (match.start(), f"{match.group(1).lower()}#{match.group(2)}")
        for match in PR_URL.finditer(text)
    )
    result: list[str] = []
    for _, reference in sorted(found):
        if reference not in result:
            result.append(reference)
    return result


JIRA_LINK = re.compile(
    r"/browse/([A-Z][A-Z0-9]+-\d+)|[?&]selectedIssue=([A-Z][A-Z0-9]+-\d+)", re.IGNORECASE
)
DONEDONE_LINK = re.compile(r"/projects/(\d+)/issues/(\d+)", re.IGNORECASE)
BASECAMP_LINK = re.compile(r"basecamp\.com/\d+/buckets/\d+/[a-z_]+/(\d+)", re.IGNORECASE)
NOTION_LINK = re.compile(r"notion\.(?:so|site)/.*?([0-9a-f]{32})(?:[?#]|$)", re.IGNORECASE)


def parse_item_link(text: str) -> tuple[str | None, str]:
    """Turn a pasted service link into ``(source, item id)``.

    Anything that is not a recognised link is returned unchanged with no source,
    so plain ids such as ``ACME-805`` or ``repo#12`` keep working.
    """
    value = text.strip().strip("<>")
    if not re.match(r"https?://", value, re.IGNORECASE):
        return None, value
    if match := PR_URL.search(value):
        return "bitbucket", f"{match.group(1).lower()}#{match.group(2)}"
    if match := BASECAMP_LINK.search(value):
        return "basecamp", f"bc-{match.group(1)}"
    if match := NOTION_LINK.search(value):
        raw = match.group(1).lower()
        page = f"{raw[:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:]}"
        return "notion", f"notion-{page}"
    if match := JIRA_LINK.search(value):
        return "jira", (match.group(1) or match.group(2)).upper()
    if match := DONEDONE_LINK.search(value):
        return "donedone", f"{match.group(1)}#{match.group(2)}"
    return None, value
