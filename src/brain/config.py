"""Configuration loaded from the local brain home directory."""

from __future__ import annotations

import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

SOURCES = ("jira", "bitbucket", "donedone", "basecamp", "notion")
# Sources a project maps to; Notion is company-wide docs and stays unmapped.
MAPPED_SOURCES = ("jira", "bitbucket", "donedone", "basecamp")
_NUMERIC_SOURCES = ("donedone", "basecamp")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass
class Settings:
    retention_days: int = 180
    live_cache_days: int = 30
    max_db_mb: int = 200
    get_max_chars: int = 4000
    search_limit: int = 10


@dataclass
class Project:
    name: str
    aliases: list[str] = field(default_factory=list)
    jira: list[str | int] = field(default_factory=list)
    bitbucket: list[str | int] = field(default_factory=list)
    donedone: list[str | int] = field(default_factory=list)
    basecamp: list[str | int] = field(default_factory=list)
    notion: list[str | int] = field(default_factory=list)
    # True: on the sync list (scheduled sync). False: allow list only; queried live.
    sync: bool = True

    def ids(self, source: str) -> list[str | int]:
        if source not in SOURCES:
            raise ValueError(f"Unknown source: {source}")
        return getattr(self, source)


@dataclass
class Config:
    home: Path
    settings: Settings = field(default_factory=Settings)
    projects: dict[str, Project] = field(default_factory=dict)

    @property
    def db_path(self) -> Path:
        return self.home / "brain.db"

    def resolve_project(self, name: str) -> str:
        wanted = str(name).casefold()
        for project in self.projects.values():
            candidates = [project.name, *project.aliases]
            candidates.extend(str(value) for source in SOURCES for value in project.ids(source))
            if any(wanted == candidate.casefold() for candidate in candidates):
                return project.name
        known = ", ".join(sorted(self.projects)) or "(none configured)"
        raise ValueError(f"Unknown project '{name}'. Known projects: {known}")

    def project_for_source_id(self, source: str, project_id: str | int) -> str:
        if source not in SOURCES:
            raise ValueError(f"Unknown source: {source}")
        wanted = str(project_id).casefold()
        for project in self.projects.values():
            if any(wanted == str(value).casefold() for value in project.ids(source)):
                return project.name
        known = ", ".join(sorted(self.projects)) or "(none configured)"
        raise ValueError(
            f"Unknown {source} project id '{project_id}'. Known projects: {known}"
        )

    # Explicit alias for callers that prefer a lookup-oriented name.
    resolve_source_project = project_for_source_id
    reverse_lookup = project_for_source_id

    @classmethod
    def load(cls, home: Path | str | None = None) -> "Config":
        return load_config(home)


def load_config(home: Path | str | None = None) -> Config:
    brain_home = Path(home or os.environ.get("BRAIN_HOME", "~/.brain")).expanduser()
    load_dotenv(brain_home / ".env", override=False)
    path = brain_home / "config.toml"
    raw: dict = {}
    if path.exists():
        with path.open("rb") as config_file:
            raw = tomllib.load(config_file)

    settings = Settings(**raw.get("settings", {}))
    projects = {
        name: Project(name=name, **values)
        for name, values in raw.get("projects", {}).items()
    }
    return Config(home=brain_home, settings=settings, projects=projects)


def add_project(
    home: Path | str | None, name: str, aliases: list[str] | None = None,
    sync: bool = False, **source_ids: list[str | int] | None,
) -> Project:
    """Append a project to config.toml after validating it against existing ones.

    Existing text and comments are kept; the previous file is copied to
    ``config.toml.bak`` before the new one replaces it.
    """
    config = load_config(home)
    unknown = set(source_ids) - set(MAPPED_SOURCES)
    if unknown:
        raise ValueError(f"Unknown source(s): {', '.join(sorted(unknown))}")
    name = name.strip().lower()
    if not _NAME.match(name):
        raise ValueError(
            f"Invalid project name '{name}': use lowercase letters, digits, and hyphens"
        )
    aliases = list(dict.fromkeys(a.strip().lower() for a in aliases or [] if a.strip()))
    ids: dict[str, list[str | int]] = {}
    for source in MAPPED_SOURCES:
        values = [str(v).strip() for v in source_ids.get(source) or [] if str(v).strip()]
        if source in _NUMERIC_SOURCES:
            if not all(v.isdigit() for v in values):
                raise ValueError(f"{source} ids must be numeric: {values}")
            ids[source] = [int(v) for v in dict.fromkeys(values)]
        else:
            ids[source] = list(dict.fromkeys(values))
    if not any(ids.values()):
        raise ValueError("Give at least one source project id (see the discover tool)")

    taken = {}
    for project in config.projects.values():
        for label in (project.name, *project.aliases):
            taken[label.casefold()] = project.name
    for label in (name, *aliases):
        if label in taken:
            raise ValueError(f"'{label}' is already used by project {taken[label]}")
    for source, values in ids.items():
        for value in values:
            for project in config.projects.values():
                if str(value).casefold() in (str(v).casefold() for v in project.ids(source)):
                    raise ValueError(
                        f"{source} id {value} is already mapped to project {project.name}"
                    )

    lines = [f"[projects.{name}]", f"aliases = {json.dumps(aliases)}"]
    lines += [f"{source} = {json.dumps(ids[source])}" for source in MAPPED_SOURCES]
    lines.append("notion = []")
    lines.append(f"sync = {'true' if sync else 'false'}")
    block = "\n".join(lines) + "\n"

    path = config.home / "config.toml"
    existing = path.read_text() if path.exists() else ""
    _write_config(path, existing.rstrip("\n") + ("\n\n" if existing.strip() else "") + block)
    return Project(name=name, aliases=aliases, sync=sync, **ids)


def set_project_sync(home: Path | str | None, project: str, sync: bool) -> str:
    """Move a project on or off the sync list by setting ``sync`` in its section."""
    config = load_config(home)
    name = config.resolve_project(project)
    path = config.home / "config.toml"
    lines = path.read_text().splitlines(keepends=True)
    start, end = _section(lines, name, path)
    value = f"sync = {'true' if sync else 'false'}\n"
    key = re.compile(r"^\s*sync\s*=")
    existing = next((i for i in range(start + 1, end) if key.match(lines[i])), None)
    if existing is not None:
        lines[existing] = value
    else:
        # Insert after the section's last non-blank line so spacing is kept.
        last = max((i for i in range(start, end) if lines[i].strip()), default=start)
        if not lines[last].endswith("\n"):
            lines[last] += "\n"
        lines.insert(last + 1, value)
    _write_config(path, "".join(lines))
    return name


def remove_project(home: Path | str | None, project: str) -> str:
    """Delete a project's section from config.toml, keeping everything else."""
    config = load_config(home)
    name = config.resolve_project(project)
    path = config.home / "config.toml"
    lines = path.read_text().splitlines(keepends=True)
    start, end = _section(lines, name, path)
    # Comments directly above the next section belong to it, not to this one.
    while end > start + 1 and lines[end - 1].lstrip().startswith("#"):
        end -= 1
    del lines[start:end]
    text = re.sub(r"\n{3,}", "\n\n", "".join(lines)).strip("\n")
    _write_config(path, text + "\n" if text else "")
    return name


def _section(lines: list[str], name: str, path: Path) -> tuple[int, int]:
    header = re.compile(rf"^\s*\[\s*projects\.{re.escape(name)}\s*\]\s*(#.*)?$")
    start = next((i for i, line in enumerate(lines) if header.match(line)), None)
    if start is None:
        raise ValueError(f"Could not find [projects.{name}] in {path}")
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")),
        len(lines),
    )
    return start, end


def _write_config(path: Path, text: str) -> None:
    """Validate, back up the current file, and atomically replace config.toml."""
    tomllib.loads(text)  # refuse to write a config that would not load
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name("config.toml.bak"))
    temporary = path.with_name("config.toml.tmp")
    temporary.write_text(text)
    os.replace(temporary, path)
