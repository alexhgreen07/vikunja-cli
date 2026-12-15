# vikunja-cli

A Python client library and CLI for the [Vikunja](https://vikunja.io) v2 task
management API, built for agentic workflows: every command outputs JSON by
default, with optional human-readable tables.

- **Library:** `pyvikunja` — a `VikunjaClient` covering projects, views,
  buckets, tasks, relations, comments, labels, and users, plus shared kanban
  board mechanics (`pyvikunja.board`) for pipeline-style workflows.
- **CLI:** `cli.py` — the same surface as a command-line tool with stable
  exit codes (0 success, 1 API error, 2 usage error).

## Requirements

- Python 3.10+
- `requests` (the only dependency)
- A Vikunja instance with API v2 enabled

## Setup

No packaging step needed — clone the repo and run from it:

```bash
git clone https://github.com/alexhgreen07/vikunja-cli.git
cd vikunja-cli
python3 cli.py --help
```

To use the library programmatically:

```python
import sys
sys.path.insert(0, "/path/to/vikunja-cli")

from pyvikunja import VikunjaClient, load_config

config = load_config()
client = VikunjaClient(
    base_url=config["base_url"],
    token=***"token"],
    tls_verify=config.get("tls_verify", True),
)
projects = client.list_projects()
```

## Configuration

Configuration is loaded from (highest precedence first):

1. Explicit `config_path` argument / `--config` CLI flag
2. Environment variables
3. Config file: `$VIKUNJA_CONFIG_DIR/config.json`, default
   `~/.config/vikunja-cli/config.json`
4. Built-in defaults

### Config file keys

```json
{
  "base_url": "http://localhost:3456/api/v2",
  "web_url": null,
  "token": "***",
  "username": null,
  "password": null,
  "default_project": "Inbox",
  "bot_user": null,
  "executor_job_id": null,
  "tls_verify": true,
  "timeout": [3.05, 30]
}
```

| Key | Meaning |
| --- | --- |
| `base_url` | API v2 root of your Vikunja instance |
| `web_url` | Optional browser-facing origin used only to build human-clickable task/board URLs; API traffic never uses it |
| `token` | API token (sent as `Authorization: vika ...`) |
| `username` / `password` | Fallback JWT login when no token is set |
| `default_project` | Project used when a command does not specify one |
| `bot_user` | Username of the bot/agent account on the board (used by `pyvikunja.board` for attribution) |
| `executor_job_id` | Optional identifier of whatever scheduler job drives your board; the library takes no dependency on any scheduler |
| `tls_verify` | TLS certificate verification; set `false` only for local/self-signed deployments |
| `timeout` | HTTP timeout as `[connect, read]` seconds, or a scalar; `null` disables |

### Environment overrides

`VIKUNJA_BASE_URL`, `VIKUNJA_WEB_URL`, `VIKUNJA_TOKEN`, `VIKUNJA_USERNAME`,
`VIKUNJA_PASSWORD`, `VIKUNJA_DEFAULT_PROJECT`, `VIKUNJA_TLS_VERIFY`,
`VIKUNJA_TIMEOUT` (`"2,15"` or `12`), `VIKUNJA_CONFIG_DIR`,
`VIKUNJA_BOT_USER`, `VIKUNJA_EXECUTOR_JOB_ID`.

Keep the config file mode `0600` — it contains your API token. The CLI never
prints the token (`config show` masks it).

## CLI usage

```bash
python3 cli.py auth test                     # verify credentials
python3 cli.py config show                   # masked config summary

python3 cli.py project list                  # JSON out
python3 cli.py project list --format human   # table out
python3 cli.py project create --title "New Project"

python3 cli.py task create --title "Fix bug" --priority 2
python3 cli.py task list --limit 20
python3 cli.py task get 42
python3 cli.py task done 42
python3 cli.py task move 42 --bucket 7

python3 cli.py comment add 42 --text "Done"
python3 cli.py label list
```

Global flags: `--config PATH`, `--format json|human`, `--timeout SECONDS`.
Run `python3 cli.py <command> --help` for the full surface.

## Library highlights

```python
client = VikunjaClient(base_url=..., token=***)

# Projects / views / buckets
client.list_projects()
client.get_project("Inbox")          # by name or id
client.list_views(project_id)
client.list_buckets(project_id, view_id)

# Tasks
client.create_task("Fix bug", project="Inbox", priority=2)
client.list_tasks(project="Inbox", limit=50)
client.get_task(42, expand=["subtasks", "relations"])
client.set_done(42, True)
client.move_task(project, view_id, bucket_id, 42)

# Relations / comments / labels
client.add_relation(parent_id, child_id, "subtask")
client.add_comment(42, "Working on it")
client.list_comments(42)

# Board mechanics (for pipeline workflows)
from pyvikunja.board import unblock_scan, make_claim_comment, BOT_USER
result = unblock_scan(client, "Inbox")   # move mechanically-ready Waiting tasks to To-Do
```

Error handling: `VikunjaError` base class, with `VikunjaHTTPError`
(`status_code`, `body`), `VikunjaAuthError`, and `VikunjaNotFoundError`.
Every request carries a bounded `(connect, read)` timeout so a hung server
raises instead of blocking forever.

## Testing

Unit and contract tests need no server:

```bash
python3 -m pytest tests/test_unit.py tests/test_contracts.py tests/test_cli.py -q
```

Integration tests run against an ephemeral Docker Vikunja container:

```bash
./run_all_tests.sh            # full: docker container + all tests
./run_all_tests.sh --quick    # unit only, no docker
```

Or point the suite at any instance:

```bash
export VIKUNJA_TEST_BASE_URL="http://localhost:3456/api/v2"
export VIKUNJA_TEST_TOKEN="***"
python3 -m pytest tests/test_integration.py --run-integration -q
```

Integration tests create a dedicated test project and tear down everything
they create. They never touch a production config.

Fixture-recording helpers (`tests/record_fixtures.py`,
`tests/update_fixtures.py`) regenerate the canned API responses used by the
mock client. Fixtures in this repo are synthetic.

## Development docs

See [README-dev.md](README-dev.md) for architecture notes, the mock client,
and contributor guidance.

## License

MIT — see [LICENSE](LICENSE).
