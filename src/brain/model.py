"""Normalized data model shared by every source."""

from dataclasses import dataclass, field


@dataclass
class Comment:
    author: str
    created: str
    body: str


@dataclass
class Item:
    source: str
    id: str
    project: str
    type: str
    title: str
    body: str
    status: str
    people: list[str]
    created: str
    updated: str
    url: str
    comments: list[Comment] = field(default_factory=list)
    refs: list[str] = field(default_factory=list)
    # Small structured facts a source knows exactly (e.g. a pull request's
    # source branch and commit hashes). Never raw API JSON.
    meta: dict[str, str] = field(default_factory=dict)
