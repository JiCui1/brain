# brain

## Purpose

`brain` keeps a small local, searchable cache of recent work from supported services
for use by the CLI and local coding agents.

## Architecture

Data flows as `sources -> Item -> store -> query -> CLI/MCP`. Sources normalize
service responses into `Item`; the store owns SQLite and FTS; query formatting belongs
only in `query.py`.

## File map

- `config.py`: BRAIN_HOME configuration and project aliases
- `model.py`: shared `Item` and `Comment` shapes
- `store.py`: SQLite storage, FTS, stubbing, and pruning
- `refs.py`: reference extraction
- `sources/`: service adapters
- `sync.py`, `query.py`, `cli.py`, `mcp_server.py`: orchestration and interfaces
- `schedule.py`: macOS launchd plist generation only; never invokes `launchctl`

## Conventions

- Sources only yield `Item` objects.
- Keep output formatting in `query.py`, not sources or storage.
- Never store raw API JSON, diffs, or attachments.
- Tests use saved or hand-written fixtures and never call real APIs.
- Never read, create, or commit real credentials.
- Data and secrets live in `BRAIN_HOME` (default `~/.brain`).
- `brain sync` must isolate failures by source/project and record sync state.
- Keep CLI output compact plain text; status formatting belongs in `cli.py`.
- Schedule installation only writes/removes `~/Library/LaunchAgents/com.brain.sync.plist`
  and prints the command for the user to run.

## Local setup and verification

- Install dependencies with `uv sync`; run tests with `uv run pytest`.
- Copy `config.example.toml` to `~/.brain/config.toml`; put credentials only in
  `~/.brain/.env`. Never inspect or create real credentials.
- Use `brain discover` to find remote project IDs before adding a project map.
- Tests must use temp `BRAIN_HOME`, fake sources, and fixtures. They must not
  call a network API or `launchctl`.

To add a source, implement an adapter under `sources/` that yields normalized Items,
add its configuration aliases, fixture-based tests, and wire it into sync later.

Run tests with `uv run pytest`.

**Read `progress.md` first and update it when you finish a task.**
