"""MCP tools exposing the same compact output as the CLI."""

from mcp.server.mcpserver import MCPServer

from . import query as query_layer

mcp = MCPServer("brain")


@mcp.tool()
def search(
    query: str, project: str | None = None, source: str | None = None,
    since: str | None = None, limit: int | None = None, live: bool = False,
) -> str:
    """Search cached work items plus live company docs (Notion).

    Project accepts aliases such as ``acme``; a project-scoped search skips
    Notion. Notion hits list titles only; call ``get`` on a ``notion-...`` id
    for the page content.
    """
    return query_layer.search(query, project, source, since, limit, live)


@mcp.tool()
def get(
    item_id: str, max_chars: int | None = None, comments: int = 5, diff: bool = False,
) -> str:
    """Show a work item, fetching its live detail if needed.

    item_id may be an id (ACME-805, repo#12, bc-123) or a pasted Bitbucket,
    Jira, Basecamp, DoneDone, or Notion link.
    """
    return query_layer.get(item_id, max_chars, comments, diff)


@mcp.tool()
def related(ref: str) -> str:
    """Find work items related to an issue key or branch name."""
    return query_layer.related(ref)


@mcp.tool()
def recent(project: str, days: int = 7, source: str | None = None) -> str:
    """Show recently changed items. Project accepts aliases such as ``acme``."""
    return query_layer.recent(project, days, source)


@mcp.tool()
def projects(which: str | None = None) -> str:
    """List brain's projects: name, list, aliases, and source project ids.

    Every project is on the allow list (queryable). Each line says ``sync``
    (also on the scheduled sync list) or ``on-demand`` (allow list only,
    queried live). Pass ``which="sync"`` or ``which="on-demand"`` to filter.
    """
    return query_layer.projects(which)


@mcp.tool()
def discover(query: str | None = None, source: str | None = None) -> str:
    """Find remote projects in Jira, Bitbucket, DoneDone, and Basecamp to add to brain.

    ``query`` matches all of its words against each project's id and name,
    ignoring case and punctuation (``globex corp`` matches ``globex-corp-website``).
    Results already in brain say which project they are mapped to. Use this
    before ``add_project`` to find the ids; searching e.g. the client name as
    well as the project name helps when services name projects differently.
    """
    return query_layer.discover(query, source)


@mcp.tool()
def add_project(
    name: str, aliases: list[str] | None = None, jira: list[str] | None = None,
    bitbucket: list[str] | None = None, donedone: list[int] | None = None,
    basecamp: list[int] | None = None, sync: bool = False,
) -> str:
    """Add a project to brain's allow list, optionally also its sync list.

    Allow-list projects are queried live on demand (``search``/``recent`` call
    the services). ``sync=True`` also puts the project on the scheduled sync
    list and runs its first sync; ask the user whether it is an active project.

    ``name`` is a lowercase hyphenated slug such as ``globex-website``;
    ``aliases`` are short names such as ``gx``. Source ids come from
    ``discover``: Jira project keys, Bitbucket repo slugs, DoneDone and
    Basecamp numeric project ids. Confirm the mapping with the user before
    calling. Existing names, aliases, or ids are rejected rather than changed.
    A first sync can take a minute or two for large Basecamp projects.
    """
    return query_layer.add_project(name, aliases, jira, bitbucket, donedone, basecamp, sync)


@mcp.tool()
def set_sync(project: str, sync: bool) -> str:
    """Move a project onto (``sync=True``) or off the scheduled sync list.

    Off the list it stays queryable live on demand. Moving it on runs a first
    sync. ``projects`` shows each project's mode (sync or on-demand).
    """
    return query_layer.set_sync(project, sync)


@mcp.tool()
def remove_project(project: str, keep_cache: bool = False) -> str:
    """Remove a project from the allow list, which also takes it off the sync list.

    Deletes its section from config.toml (backed up to config.toml.bak) and,
    unless ``keep_cache``, its cached items. To keep a project queryable but
    stop scheduled syncing, use ``set_sync(project, False)`` instead. Confirm
    with the user before calling.
    """
    return query_layer.remove_project(project, keep_cache)


def main() -> None:
    mcp.run(transport="stdio")
