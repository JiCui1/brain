# brain

`brain` is a small local cache of recent work from Jira, Bitbucket, DoneDone,
Basecamp, and Notion. It gives coding agents compact keyword search without
storing raw API responses, diffs, or attachments.

## Set up from scratch

1. Install [uv](https://docs.astral.sh/uv/) and clone this repository.
2. From the repository, install the project:

   ```sh
   uv sync
   mkdir -p ~/.brain
   cp config.example.toml ~/.brain/config.toml
   ```

3. Edit `~/.brain/config.toml`. A project has a stable local name, optional
   aliases, and the IDs each service uses:

   ```toml
   [projects.acme-website]
   aliases = ["acme", "acme-co"]
   jira = ["ACME"]
   bitbucket = ["acme-website"]
   donedone = [12345]
   basecamp = [67890]
   notion = ["a-notion-page-or-database-id"]
   ```

   Settings such as `retention_days`, `live_cache_days`, and `max_db_mb` also
   belong in this file. `BRAIN_HOME` can point at a different data directory.

4. Copy `.env.example` to `~/.brain/.env` and fill in only the credentials for
   services you use. The file is loaded locally and must not be committed.
5. For Basecamp, install the official
   [basecamp CLI](https://github.com/basecamp/cli), then run
   `basecamp auth login`. Set `BASECAMP_ACCOUNT_ID` if it offers more than one
   account.
6. For Notion, create an [internal integration](https://www.notion.so/my-integrations),
   put its secret in `NOTION_TOKEN`, and share pages or databases with that
   integration through Notion's **Connections** menu. Notion is treated as
   company-wide documentation: it is not synced, and every search that is not
   scoped with `--project` also searches Notion live (results show project
   `docs`). Search hits list titles; `brain get notion-<id>` fetches a page.
   Mapping a page or database ID under a project's `notion = [...]` is still
   supported if you want it cached.
7. Run `uv run brain discover` to find the source project IDs available to
   your credentials, then add them to the project map. Run the initial sync:

   ```sh
   uv run brain sync
   uv run brain status
   ```

8. On macOS, install the schedule: a sync every 30 minutes, Monday to Friday,
   from 08:00 to 18:30. It writes the agent but deliberately does not invoke
   `launchctl`; run the printed command yourself:

   ```sh
   uv run brain schedule install
   ```

   After upgrading `brain`, re-run `uv run brain schedule install` to refresh the plist,
   then reload it with `launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/com.brain.sync.plist`
   followed by the printed `launchctl bootstrap` command.

## CLI reference

```sh
brain projects
brain discover [source]
brain sync [source] [project]
brain status
brain schedule install
brain schedule remove
brain schedule status
brain search "login timeout" [--project acme] [--source jira] [--since ISO] [--limit N] [--live]
brain get ACME-805 [--max-chars 2000] [--comments 10] [--diff]
brain related ACME-805
brain recent acme [--days 7] [--source jira]
brain prune
```

`search` checks the local cache first. Live search of project sources runs when
the cache has no match or with `--live`; DoneDone has no search API, so its
slow title scan runs only with `--live`.

`sync` continues after individual source failures and exits non-zero only when
every attempted source failed. `status` reports the last run, per-source
success/error state, database limit, and sources that have been stale for more
than two days.

## Credentials

- Jira Cloud: `JIRA_BASE_URL`, `JIRA_EMAIL`, and `JIRA_API_TOKEN`.
- Bitbucket Cloud: `BITBUCKET_WORKSPACE`, `BITBUCKET_EMAIL`, and
  `BITBUCKET_API_TOKEN` with repository and pull-request read access.
- DoneDone Classic: `DONEDONE_BASE_URL`, `DONEDONE_USERNAME`, and
  `DONEDONE_API_TOKEN`.
- Basecamp: authenticate the CLI as above; optionally set
  `BASECAMP_ACCOUNT_ID`.
- Notion: `NOTION_TOKEN`, plus explicitly shared page/database IDs.

## Agent integrations

Register the MCP server with Claude Code (replace `<repo path>`):

```sh
claude mcp add --scope user brain -- uv --directory <repo path> run brain-mcp
```

For OpenCode, add:

```json
{
  "mcp": {
    "servers": {
      "brain": {
        "type": "local",
        "command": ["uv", "--directory", "<repo path>", "run", "brain-mcp"]
      }
    }
  }
}
```

## Storage and cleanup

Data lives in `~/.brain/brain.db` by default. Content older than
`retention_days` is converted to metadata-only stubs; references and titles
remain searchable. Items fetched with `--live` are cached and similarly
stubbed after `live_cache_days`. `max_db_mb` is a hard pressure limit: pruning
stubs oldest full items until the SQLite file fits where possible. Run
`brain prune` at any time to apply these policies manually.

Scheduled sync output and errors go to `~/.brain/logs/sync.log`. Brain rotates
this log by size, retaining approximately the most recent 1 MB.

## Troubleshooting

- Run `brain discover <source>` to confirm credentials and find service IDs.
- Run `brain status` after a sync; its error and stale-source lines identify
  sources needing attention.
- Confirm Notion content was shared with the integration, not merely visible
  to your personal account.
- Confirm the Basecamp CLI is logged in with `basecamp auth login`.
- Run `brain schedule status`; after installation, run the displayed
  `launchctl bootstrap` command. After wake, launchd runs missed calendar
  slots once, and it never starts a second sync while one is still running.
- Run tests with `uv run pytest`.
