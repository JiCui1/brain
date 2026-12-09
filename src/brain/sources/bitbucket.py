"""Bitbucket Cloud source adapter."""

from __future__ import annotations

import os
from collections.abc import Iterator

import httpx

from ..config import Config, load_config
from ..http import HttpClient
from ..model import Comment, Item
from ..refs import extract_references
from .base import Source


class BitbucketSource(Source):
    name = "bitbucket"

    def __init__(self, config: Config | None = None, client: HttpClient | None = None) -> None:
        self.config = config or load_config()
        self.workspace = os.environ.get("BITBUCKET_WORKSPACE", "")
        self.base_url = "https://api.bitbucket.org/2.0"
        self.client = client or HttpClient(httpx.Client(
            auth=(os.environ.get("BITBUCKET_EMAIL", ""), os.environ.get("BITBUCKET_API_TOKEN", "")),
        ))

    @classmethod
    def is_configured(cls) -> bool:
        return all(os.environ.get(name) for name in ("BITBUCKET_WORKSPACE", "BITBUCKET_EMAIL", "BITBUCKET_API_TOKEN"))

    def discover(self) -> list[tuple[str, str]]:
        return [(repo["slug"], repo["name"]) for repo in self._pages(f"repositories/{self.workspace}")]

    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        for repo in map(str, project_ids):
            query = f'updated_on >= "{since}"'
            for pull_request in self._pages(
                f"repositories/{self.workspace}/{repo}/pullrequests",
                params={"state": "ALL", "q": query},
            ):
                yield self._item(repo, pull_request, detailed=True)

    def fetch(self, item_id: str) -> Item | None:
        try:
            repo, number = item_id.rsplit("#", 1)
        except ValueError:
            return None
        response = self.client.get(f"{self.base_url}/repositories/{self.workspace}/{repo}/pullrequests/{number}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return self._item(repo, response.json(), detailed=True)

    def search(self, query: str, project_ids: list[str | int], limit: int) -> list[Item]:
        result: list[Item] = []
        escaped = query.replace('"', '\\"')
        for repo in map(str, project_ids):
            for pull_request in self._pages(
                f"repositories/{self.workspace}/{repo}/pullrequests",
                params={"state": "ALL", "q": f'title ~ "{escaped}" OR description ~ "{escaped}"'},
            ):
                result.append(self._item(repo, pull_request))
                if len(result) >= limit:
                    return result
        return result

    def diff(self, item_id: str, max_chars: int) -> str | None:
        try:
            repo, number = item_id.rsplit("#", 1)
        except ValueError:
            return None
        response = self.client.get(
            f"{self.base_url}/repositories/{self.workspace}/{repo}/pullrequests/{number}/diff"
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        text = response.text
        return text if len(text) <= max_chars else text[:max_chars - 1].rstrip() + "…"

    def _pages(self, path: str, params: dict[str, str] | None = None) -> Iterator[dict]:
        url = f"{self.base_url}/{path}"
        while url:
            response = self.client.get(url, params=params)
            response.raise_for_status()
            page = response.json()
            yield from page.get("values", [])
            url = page.get("next")
            params = None

    def _item(self, repo: str, pull_request: dict, detailed: bool = False) -> Item:
        number = pull_request["id"]
        title = pull_request.get("title", "")
        description = pull_request.get("description") or ""
        source_branch = pull_request.get("source", {}).get("branch", {}).get("name", "")
        body_parts = [description]
        comments: list[Comment] = []
        commits: list[dict] = []
        diffstat: list[dict] = []
        if detailed and "participants" not in pull_request:
            # The list endpoint leaves out reviewers; the pull request itself has them.
            pull_request = {**pull_request, **self._detail(repo, number)}
        if detailed:
            comments = self._comments(repo, number)
            commits = self._optional_pages(
                f"repositories/{self.workspace}/{repo}/pullrequests/{number}/commits"
            )
            diffstat = self._optional_pages(
                f"repositories/{self.workspace}/{repo}/pullrequests/{number}/diffstat"
            )
            if commits:
                body_parts.append("Commits:\n" + "\n".join(f"- {commit.get('message', '').splitlines()[0]}" for commit in commits))
            paths = [
                (entry.get("new") or {}).get("path") or (entry.get("old") or {}).get("path")
                for entry in diffstat
            ]
            if paths:
                body_parts.append("Files:\n" + "\n".join(f"- {path}" for path in paths if path))
        text = "\n".join(body_parts)
        commit_text = "\n".join(commit.get("message", "") for commit in commits)
        refs = extract_references("\n".join([title, description, source_branch, commit_text]))
        if source_branch:
            refs.append(source_branch)
        return Item(
            source=self.name, id=f"{repo}#{number}",
            project=self.config.project_for_source_id(self.name, repo), type="Pull request",
            title=title, body=text, status=pull_request.get("state", ""),
            people=[participant.get("user", {}).get("display_name", "") for participant in pull_request.get("participants", []) if participant.get("user", {}).get("display_name")],
            created=pull_request.get("created_on", ""), updated=pull_request.get("updated_on", ""),
            url=pull_request.get("links", {}).get("html", {}).get("href", ""),
            comments=comments, refs=list(dict.fromkeys(refs)),
            meta=self._meta(pull_request, commits),
        )

    def _detail(self, repo: str, number: int) -> dict:
        response = self.client.get(f"{self.base_url}/repositories/{self.workspace}/{repo}/pullrequests/{number}")
        if response.status_code == 404:
            return {}
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _meta(pull_request: dict, commits: list[dict]) -> dict[str, str]:
        """Exact facts for tools matching work to pull requests."""
        participants = pull_request.get("participants") or []

        def names(match) -> str:
            return "\n".join(
                participant.get("user", {}).get("display_name", "")
                for participant in participants
                if match(participant) and participant.get("user", {}).get("display_name")
            )

        return {
            "source_branch": ((pull_request.get("source") or {}).get("branch") or {}).get("name", ""),
            "target_branch": ((pull_request.get("destination") or {}).get("branch") or {}).get("name", ""),
            "source_commit": ((pull_request.get("source") or {}).get("commit") or {}).get("hash", ""),
            "merge_commit": (pull_request.get("merge_commit") or {}).get("hash", ""),
            "commits": "\n".join(commit.get("hash", "") for commit in commits if commit.get("hash")),
            "approved_by": names(lambda participant: participant.get("approved")),
            "changes_requested_by": names(lambda participant: participant.get("state") == "changes_requested"),
        }

    def _comments(self, repo: str, number: int) -> list[Comment]:
        comments: list[Comment] = []
        for comment in self._optional_pages(
            f"repositories/{self.workspace}/{repo}/pullrequests/{number}/comments"
        ):
            if comment.get("deleted"):
                continue
            body = comment.get("content", {}).get("raw", "")
            path = comment.get("inline", {}).get("path")
            if path:
                body = f"{path}: {body}"
            comments.append(Comment(
                author=comment.get("user", {}).get("display_name", "Unknown"),
                created=comment.get("created_on", ""), body=body,
            ))
        return comments

    def _optional_pages(self, path: str) -> list[dict]:
        """Treat deleted-branch supplemental endpoints as absent."""
        try:
            return list(self._pages(path))
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 404:
                return []
            raise
