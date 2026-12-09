# Progress

## Status
All planned core, source, scheduling, and documentation milestones are complete.

## Milestones

- [x] 1 Core
- [x] 2 Query/CLI/MCP
- [x] 3 Jira+Bitbucket
- [x] 4 DoneDone+Basecamp
- [x] 5 Notion
- [x] 6 Scheduling+docs

## Done

- 2026-11-17: Added core project layout, configuration aliases, SQLite/FTS store,
  pruning, reference extraction, basic CLI, and tests.
- 2026-11-17: Added compact query formatting, CLI and MCP query tools, source
  interface, and sync orchestration.
- 2026-11-17: Added Jira Cloud and Bitbucket Cloud adapters with incremental
  sync, live fetch/search, pagination, comments, cross-service references, and
  live-only pull-request diffs.
- 2026-11-17: Added DoneDone Classic and Basecamp adapters with incremental
  sync, comments, references, and graceful rate-limit/CLI failures.
- 2026-11-17: Added Notion page and database sync with block flattening,
  comments, incremental database queries, and live fetch/search.
- 2026-11-17: Added daily macOS launchd schedule generation, sync health
  reporting, failure exit status, log rotation, and complete setup documentation.
- 2026-11-17: Fixed DoneDone sync skipping issues keyed by `Number` and corrected
  the `/Date()/` conversion test expectation; full suite passes (26 tests).
- 2026-11-17: Verified live sync against real accounts and fixed issues the
  fixtures missed: Jira JQL date format (ISO matched nothing), DoneDone field
  names/paths/pagination (`order_number`, `last_updated_on`, `histories`,
  `/projects/{id}/issues/{n}.json`, `skip`/`take`), Bitbucket diffstat redirects
  and deleted-file entries, and Notion's 400 response for page IDs.
- 2026-11-17: Added HTTP retries on network errors; Notion switched to workspace-wide live search; live results deduped
  against cache; slow DoneDone search made opt-in.
- 2026-11-18: Migrated MCP server to mcp 2.x `MCPServer` (FastMCP import made it
  fail at startup), pinned `mcp>=2.3,<3`, added an MCP tool-registration test,
  and quoted FTS terms so keys like `ACME-805` no longer raise SQLite errors.
  Registered with Claude Code (user scope) and OpenCode (global config).
- 2026-11-30: Added MCP tools so agents can add projects: `discover` (filtered
  by query words, marks ids already mapped) and `add_project` (validates name,
  alias, and id conflicts, appends a block to config.toml keeping comments,
  backs up to config.toml.bak, then runs the project's first sync). Notion is
  excluded since it is not project-mapped. 48 tests pass.
- 2026-11-30: Split projects into an allow list and a sync list via a per-project
  `sync` flag (missing = true). Unfiltered `brain sync` (the schedule) skips
  `sync = false` projects; naming one still syncs it. On-demand projects are
  always searched live, `recent` calls the source's `sync(ids, since)` live
  without storing, and they are ignored by stale-sync warnings. Added
  `brain set-sync <project> on|off` and the `set_sync` MCP tool (edits only
  that project's section; turning on runs a first sync). `add_project` now
  defaults to on-demand. 56 tests pass.
- 2026-11-30: Completed list management in MCP/CLI: `projects(which)` filters
  to `sync` or `on-demand`; `remove_project` (MCP) deletes the project's
  config section (backup kept) and, unless `keep_cache`, its cached items and
  sync state. 59 tests pass.
- 2026-11-27: Bitbucket items now carry `item_meta` (new table): source/target
  branch, source/merge commit, all commit hashes, approved_by,
  changes_requested_by; sync fetches each pull request for its reviewers.
  Other local tools can read these to follow pull requests.
- 2026-11-28: Changed the launchd schedule from once daily to every 30 minutes,
  Monday to Friday, 08:00–18:30 (110 calendar slots); removed `--hour`.
- 2026-12-09: `get` (CLI and MCP) accepts pasted links: Bitbucket PR, Jira
  browse/selectedIssue, Basecamp recording, DoneDone issue, and Notion page URLs
  are parsed to ids (`refs.parse_item_link`) and fetched live from the matching
  source only. `--diff` now uses the parsed id. 61 tests pass.
- 2026-12-09: Prepared for a public repo: replaced client names, project ids,
  and the Bitbucket workspace in docs, examples, and tests with placeholders
  (acme, globex, example-workspace); removed per-client config notes; added an
  MIT LICENSE. Real mappings live only in `~/.brain/config.toml`. 61 tests pass.

## Decisions

- FTS5 before embeddings.
- 180-day retention with stubs.
- Data lives in `~/.brain`.
- No raw JSON, diffs, or attachments are stored.
- Agent output is compact plain text.
- Live source calls are lazy and only attempted for configured adapters.

## Known issues / TODO

- Jira Cloud uses the v3 `search/jql` endpoint and its opaque page token.
- Bitbucket may return 404 for data associated with deleted branches; those
  supplemental PR details are skipped.
- Notion is company-wide docs: not synced or project-mapped; unscoped searches
  query it live (project `docs`) and hits omit page bodies until `get`.
- DoneDone live search is opt-in (`--live`) because it scans every issue title.
- DoneDone item IDs are `<donedone project id>#<issue number>` (e.g. `75793#1812`)
  so QA/UAT projects under one brain project do not collide.
- Jira sync steps back one day from `since` because JQL dates use the Jira
  user's time zone; re-synced issues are upserted.
- DoneDone Classic has no usable search endpoint, so live search filters issue
  titles from the configured projects.
- Basecamp search and fetch depend on the installed CLI version providing its
  `recordings search` and `recordings show` commands.

## Next

Consider semantic/embedding search (for example sqlite-vec) if FTS keyword
search misses relevant work, and add adapters only when there is a supported
service need.
