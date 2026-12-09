"""Common interface and lazy registry for service sources."""

from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from collections.abc import Iterator

from ..model import Item


class Source(ABC):
    """A live service adapter.  Adapters yield only normalized items."""

    name: str
    #: Searched live across the whole workspace instead of per mapped project
    #: (e.g. company-wide documentation that does not belong to one project).
    workspace_wide: bool = False
    #: Live search is slow (e.g. scans every issue); run it only on explicit request.
    slow_search: bool = False

    @classmethod
    def is_configured(cls) -> bool:
        """Whether the adapter has the credentials it needs to start."""
        return False

    @abstractmethod
    def discover(self) -> list[tuple[str, str]]:
        """Return service project ids and their display names."""

    @abstractmethod
    def sync(self, project_ids: list[str | int], since: str) -> Iterator[Item]:
        """Yield changed items for the supplied service projects."""

    @abstractmethod
    def fetch(self, item_id: str) -> Item | None:
        """Fetch one complete, live item."""

    @abstractmethod
    def search(
        self, query: str, project_ids: list[str | int], limit: int
    ) -> list[Item]:
        """Search live items; returned items may omit comments."""


_SOURCE_CLASSES = {
    "jira": ("brain.sources.jira", "JiraSource"),
    "bitbucket": ("brain.sources.bitbucket", "BitbucketSource"),
    "donedone": ("brain.sources.donedone", "DoneDoneSource"),
    "basecamp": ("brain.sources.basecamp", "BasecampSource"),
    "notion": ("brain.sources.notion", "NotionSource"),
}


def get_source(name: str) -> Source | None:
    """Return a configured source without importing unconfigured adapters.

    Adapters opt in by exposing ``is_configured()``.  This keeps optional API
    dependencies and credentials out of normal local-query startup.
    """

    try:
        module_name, class_name = _SOURCE_CLASSES[name]
    except KeyError:
        raise ValueError(f"Unknown source: {name}") from None
    module = importlib.import_module(module_name)
    source_class = getattr(module, class_name, None)
    if source_class is None or not source_class.is_configured():
        return None
    return source_class()
