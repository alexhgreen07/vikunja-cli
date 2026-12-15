# pyvikunja CLI — Library, Testing & Development

Python library and CLI for the [Vikunja](https://vikunja.io) v2 task management API.

## Library API

Full programmatic API for the `pyvikunja` library.

### Installation

No installation needed — `requests` is the only dependency. The library is importable from the repo root:

```bash
PYTHONPATH=. python3 -c "from pyvikunja import VikunjaClient"
```

### Constructor

```python
from pyvikunja import VikunjaClient, load_config
config = load_config()
client = VikunjaClient(
    base_url=config["base_url"],
    token=config["token"],
    tls_verify=config.get("tls_verify", True),
)
```

**Environment variable overrides:** `VIKUNJA_BASE_URL`, `VIKUNJA_TOKEN`, `VIKUNJA_DEFAULT_PROJECT`, `VIKUNJA_USERNAME`, `VIKUNJA_PASSWORD`, `VIKUNJA_TLS_VERIFY`

**TLS verification:** ON by default. For local/self-signed deployments only, opt out with `"tls_verify": false` in the config file or `VIKUNJA_TLS_VERIFY=false` (accepts `true/false/1/0/yes/no/on/off`).

### Projects

```python
# List all projects
projects = client.list_projects()

# Get a single project by name or ID
proj = client.get_project("Inbox")
proj = client.get_project(1)

# Create a project
client.create_project("My Project", "Description")

# Delete a project
client.delete_project(1)

# Delete all tasks in a project (returns deleted IDs)
deleted = client.delete_all_tasks_in_project("Inbox")
```

### Tasks

```python
# List tasks in a project
tasks = client.list_tasks("Inbox")
tasks = client.list_tasks("Inbox", per_page=1000, expand=["subtasks"])

# Get a single task
task = client.get_task(42)
task = client.get_task(42, expand=["subtasks", "buckets"])

# Create a task
# Priority is 0-5 only: 0=unset, 1=low, 2=medium, 3=high, 4=urgent, 5=do-now
task = client.create_task("Inbox", "New task", description="Details", Priority=2, due_date="2026-09-01")

# Update a task (partial update via PATCH)
client.update_task(42, done=True, description="Updated")
client.update_task(42, due_date="2027-01-01") # plain dates auto-converted to ISO

# Delete a task (soft delete)
client.delete_task(42)

# Convenience: set done status
client.set_done(42, True) # mark done
client.set_done(42, False) # mark undone
```

### Relations

```python
# Add a relation: task A blocks task B
client.add_relation(A, B, "blocking")
# Vikunja stores bidirectionally: A→B (blocking), B→A (blocked)

# Remove a relation
client.remove_relation(A, B, "blocking")

# Read relations via expand
task = client.get_task(A, expand=["subtasks"])
# task["related_tasks"] contains (all keys from queried task's perspective):
# {
# "subtask": [...], # tasks this task is a subtask of
# "parenttask": [...], # tasks that are subtasks of this task
# "blocking": [...], # tasks this task blocks
# "blocked": [...], # tasks blocking this task
# "related": [...],
# "duplicateof": null,
# "duplicates": [...],
# "precedes": [...],
# "follows": [...],
# "copiedfrom": null,
# "copiedto": [...],
# }
```

**Direction semantics:** The relation kind in `related_tasks` is **from the queried task's perspective**. After `add_relation(A, B, "blocking")` (A blocks B):
- Querying A: `related_tasks["blocking"]` contains B (things A blocks)
- Querying B: `related_tasks["blocked"]` contains A (A blocks B)

(In particular, `related_tasks["blocked"]` lists the tasks that **block the queried task** — its blockers. Verified against the live API and consistent with `cli.py` RELATION_LABELS.)

### Labels

```python
# List / create / update / delete labels (labels are global, not per-project)
labels = client.list_labels()
label = client.create_label("important", description="...", hex_color="#ff5500")
label = client.update_label(label["id"], title="new-name")
client.delete_label(label["id"])

# Resolve a label by numeric id or title (case-insensitive)
label = client.resolve_label("important")

# Attach / detach / list labels on a task
client.add_label_to_task(task_id, label["id"]) # raises VikunjaHTTPError 400 if already attached
labels = client.get_task_labels(task_id)
client.remove_label_from_task(task_id, label["id"])

# Replace the full label set on a task
client.set_task_labels_bulk(task_id, [l1, l2])
```

**Route notes (Vikunja v2, verified against OpenAPI spec + live API):**
attach is `POST /tasks/{task}/labels` with `{"label_id": N}`; detach is
`DELETE /tasks/{task}/labels/{label}`; full-set replace is
`PUT /tasks/{task}/labels/bulk` (expects full label objects — the client
resolves IDs for you). `PUT /tasks/{task}/labels` without `/bulk` returns 405.

### Comments

```python
# Add a comment
client.add_comment(42, "Fixed!")

# List comments — full ascending pagination walk, with optional
# page / order ("asc"|"desc") / search (server `s` param)
comments = client.list_comments(42)
newest_first = client.list_comments(42, order="desc")
hits = client.list_comments(42, search="cycle completed")

# Newest-N tail — ONE desc request, no full walk.
# Over-fetches 4×n (floor 64, cap 1000) and re-sorts client-side by
# (created, id) descending: `created` is SECOND-granular on the live
# server and order_by=desc keeps same-second ties in id-ASCENDING order,
# so a bare per_page=n page-1 fetch can report the OLDEST same-second
# comment as newest (live-container provenance, P7). Returns [] for n<=0.
tail = client.latest_comments(42, 7)

# Edit a comment (PUT /tasks/{task}/comments/{comment}, returns updated comment)
updated = client.update_comment(42, comment_id, "Corrected text")

# Delete a comment (DELETE /tasks/{task}/comments/{comment}, 204 No Content;
# raises VikunjaHTTPError 404 if the comment is missing or belongs to
# another task)
client.delete_comment(42, comment_id)
```

Note: scoped API tokens need `tasks_comments` permissions `update` /
`delete` for these to be authorized (the test-env setup script grants
`read_all, read_one, create, update, delete`).

### Views & Buckets (Kanban)

```python
# List views (boards) for a project
views = client.list_views("Inbox")

# Get a single view
view = client.get_view("Inbox", view_id)

# List buckets with tasks embedded
buckets = client.list_buckets("Inbox", view_id)
# Returns: [{id, title, position, tasks: [...], ...}, ...]

# Get a specific bucket with tasks
bucket = client.get_bucket("Inbox", view_id, bucket_id)

# List tasks in a specific bucket
tasks = client.list_bucket_tasks("Inbox", view_id, bucket_id)
# Returns: [{id, title, done, bucket_id, ...}, ...]

# Move a task between buckets (drives status transitions)
result = client.move_task("Inbox", view_id, target_bucket_id, task_id)
# result = {"task": {...}, "bucket_id": ..., "project_id": ...}
# Moving to done_bucket_id auto-marks task done=True
# Moving out of done_bucket_id auto-marks task done=False
```

### Utility

```python
# Test connection and auth
info = client.test_connection()
# info = {"health": "OK", "projects_count": N, "projects": [...], "authenticated": True}

# Get current user
user = client.whoami()
# user = {"username": "admin", ...}

# Close HTTP session
client.close()

# Version
from pyvikunja import __version__
print(__version__) # "0.1.0"
```

### Exceptions

| Exception | When raised |
|---|---|
| `VikunjaError` | General API error |
| `VikunjaAuthError` | Authentication/authorization failed (status 401/403) |
| `VikunjaHTTPError` | Other HTTP error responses |

All exceptions have a `status_code` and `message` attribute.

---

## Testing

Three-layer testing strategy for the pyvikunja CLI and library. All tests are run via pytest.

### Test Layers

| Layer | File | Server | Docker | Tests | Purpose |
|-------|------|--------|--------|-------|---------|
| **1 — CLI** | `test_cli.py` | No | No | 133 | CLI arg parsing & dispatch |
| **2 — Contract** | `test_contracts.py` | No | No | 116 | Response shape compatibility |
| **3 — Integration** | `test_integration.py` | Yes | Optional | 80 | Live API CRUD, buckets, relations |
| **4 — Unit** | `test_unit.py` | No | No | 179 | Client methods, config, helpers |

### Quick Start

```bash
# Navigate to the scripts directory
cd scripts

# All tests (unit + contract + CLI — no server needed)
python3 tests/run_tests.py

# With Docker test instance for full suite (unit + integration)
bash run_all_tests.sh

# Unit tests only (fastest)
python3 tests/run_tests.py

# Integration tests only (requires running test server)
python3 tests/run_tests.py --integration
```

### Docker Test Instance

A dedicated, ephemeral Vikunja test instance can be spun up automatically. It uses SQLite and is exposed on host port **18082** (the container's internal Vikunja port 3456 stays untouched).

**Recommended workflow:**

```bash
# One-shot: start container → run user → run all tests → tear down
bash run_all_tests.sh

# Quick mode (no Docker, unit tests only)
bash run_all_tests.sh --quick
```

**Manual Docker management:**

```bash
# Start (run from the repo root)
python3 setup_vikunja_test_env.sh

# Tests will run with VIKUNJA_TEST_TOKEN set from the repo-root .vikunja-test.env

# Stop and clean up
docker compose -f docker-compose.test.yml down -v
rm -f .vikunja-test.env
```

### Configuration

The integration tests connect to the test container via these environment variables:

| Variable | Default | Purpose |
|----------|---------|---------|
| `VIKUNJA_TEST_BASE_URL` | `http://localhost:18082/api/v2` | Test server URL |
| `VIKUNJA_TEST_TOKEN` | *(required)* | API token (auto-generated by `setup_vikunja_test_env.sh`) |

The setup script creates a `test-ci` user (password: `test123`) and generates a scoped API token. The token is saved to `.vikunja-test.env` at the **repo root** (`run_all_tests.sh` / `setup_vikunja_test_env.sh` resolve it as `$PROJECT_DIR/.vikunja-test.env`). This file is git-ignored.

### Container Details

| Setting | Value |
|---------|-------|
| Image | `vikunja/vikunja:latest` |
| Database | SQLite (`/data/vikunja.db`) |
| Port | 18082 → 3456 |
| Container name | `vikunja-test` |
| User | `0:0` (root, to satisfy Vikunja's file permission checks) |
| Volumes | `vikunja-test-data:/data` |
| Health check | `/app/vikunja/vikunja healthcheck` (CMD format — the image has no `/bin/sh`) |

### Fixture Management

Record fresh fixtures from a running server:
```bash
python3 tests/update_fixtures.py
```

This fetches every API endpoint and saves the raw JSON response to `tests/fixtures/`.

### Test Selection

```bash
# All tests (default)
python3 tests/run_tests.py

# Integration tests only
python3 tests/run_tests.py --integration

# Run a specific test class
python3 tests/run_tests.py TestIntegrationTaskCRUD

# Verbose output
python3 tests/run_tests.py -v
```

### Test Isolation

- **Unit/Contract/CLI tests**: Zero network calls. Run against `MockClient` with local fixture data.
- **Integration tests**: Connect exclusively to `localhost:18082` (the Docker test container). Never touch production.
- **Production config file** (`~/.config/vikunja-cli/config.json`) is **never** used by integration tests. Credentials come only from `VIKUNJA_TEST_*` environment variables.

### Test Results

```bash
# All tests (unit + contract + CLI + integration)
$ python3 tests/run_tests.py --integration
551 collected — 548 passed, 3 skipped
```

Zero failures; the 3 skips are build-dependent `skipTest` guards in `test_integration.py` (features absent from the test-container build), so the skip count is expected, not a regression. Counters re-verified by a full `run_all_tests.sh` Docker run 2026-10-16. The bucket move integration tests (`TestIntegrationBucketOps`) are self-contained — a `setUpClass` method seeds test tasks when the Kanban buckets are empty, ensuring all three move tests run reliably on every fresh container.

---

## File Structure

```
vikunja-cli/
├── README.md              # consumer-facing usage
├── README-dev.md          # this file
├── LICENSE
├── requirements.txt
├── cli.py                 # CLI entry point (argparse)
├── run_all_tests.sh       # one-shot runner: Docker up -> all tests -> teardown
├── setup_vikunja_test_env.sh  # Docker-only setup; writes repo-root .vikunja-test.env
├── docker-compose.test.yml    # ephemeral test-instance compose file
├── pyvikunja/             # Python library
│   ├── __init__.py
│   ├── client.py          # VikunjaClient - HTTP surface (tasks, buckets, views, labels...)
│   ├── config.py          # config loading (~/.config/vikunja-cli/)
│   ├── users.py           # users cache + human/bot classification (users.json)
│   └── board.py           # shared kanban board mechanics: unblock_scan,
│                          # verified moves, claim-format contract, BOT_USER
└── tests/
    ├── conftest.py            # pytest configuration, markers, skip logic
    ├── integration_test_base.py  # shared base class for integration tests
    ├── mocks.py               # MockClient for unit tests
    ├── record_fixtures.py     # fixture recording utilities
    ├── run_tests.py           # Python standalone test runner (primary entry point)
    ├── test_cli.py            # CLI argument parsing and dispatch tests
    ├── test_contracts.py      # contract/shape validation tests
    ├── test_integration.py    # live server integration tests
    ├── test_negative_routes.py  # documented negative API route pins
    ├── test_unit.py           # unit tests for client methods
    └── update_fixtures.py     # fixture update utility
```
