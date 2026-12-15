#!/usr/bin/env python3
"""Regenerate all fixture JSON files from the live Vikunja server.

Usage:
    python3 update_fixtures.py # regenerate all fixtures
    python3 update_fixtures.py <output_dir> # custom output directory
    python3 update_fixtures.py --help # show help

The script connects to the configured Vikunja server and captures
real API responses for each supported endpoint, saving them as
pretty-printed JSON files in the fixtures directory.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import sys
import urllib3

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PKG_DIR = os.path.join(_SCRIPT_DIR, "..")
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

from pyvikunja.client import VikunjaClient, VikunjaError, VikunjaHTTPError # noqa: E402
from pyvikunja.config import load_config # noqa: E402

# Suppress urllib3 HTTPS warnings when using self-signed certs locally
try:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except AttributeError:
    pass

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_FIXTURES_DIR = os.path.join(_SCRIPT_DIR, "fixtures")

# ---------------------------------------------------------------------------
# Output helpers
# ---------------------------------------------------------------------------


def save_fixture(out_dir: str, name: str, data) -> str:
    """Save a single fixture JSON file. Returns the file path."""
    path = os.path.join(out_dir, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
        f.write("\n")
    size = len(json.dumps(data, default=str))
    print(f" {name}.json ({size} bytes)")
    return path


# ---------------------------------------------------------------------------
# Fixture collection functions
# ---------------------------------------------------------------------------


def fetch_health(client: VikunjaClient) -> dict:
    """GET /health + auth check summary."""
    return client.test_connection()


def fetch_whoami(client: VikunjaClient) -> dict:
    """GET /user/me (via whoami)."""
    return client.whoami()


def fetch_projects(client: VikunjaClient) -> list:
    """GET /projects — all projects."""
    return client.list_projects()


def fetch_project_by_name(client: VikunjaClient, project_name: str) -> dict:
    """GET /projects — lookup by title."""
    return client.get_project(project_name)


def fetch_project_by_id(client: VikunjaClient, project_id: int) -> dict:
    """GET /projects/{id} — lookup by ID (via list + filter)."""
    return client.get_project(project_id)


def fetch_views(client: VikunjaClient, proj_id: int) -> list:
    """GET /projects/{pid}/views — all views for a project."""
    return client.list_views(proj_id)


def fetch_view(client: VikunjaClient, proj_id: int, view_id: int) -> dict:
    """GET /projects/{pid}/views/{vid} — single view."""
    return client.get_view(proj_id, view_id)


def fetch_buckets(client: VikunjaClient, proj_id: int, view_id: int) -> list:
    """GET /projects/{pid}/views/{vid}/buckets/tasks — all buckets."""
    return client.list_buckets(proj_id, view_id)


def fetch_bucket_with_tasks(
    client: VikunjaClient, proj_id: int, view_id: int, bucket_id: int,
) -> dict:
    """GET /projects/{pid}/views/{vid}/buckets/tasks — single bucket with tasks."""
    return client.get_bucket(proj_id, view_id, bucket_id)


def fetch_tasks(client: VikunjaClient, proj_id: int) -> list:
    """GET /projects/{pid}/tasks — all tasks (paginated)."""
    return client.list_tasks(proj_id, per_page=100)


def fetch_tasks_with_expand(client: VikunjaClient, proj_id: int) -> list:
    """GET /projects/{pid}/tasks?expand=subtasks — tasks with subtask relations."""
    try:
        return client.list_tasks(proj_id, per_page=100, expand=["subtasks"])
    except Exception:
        # API may not support expand on this endpoint
        return client.list_tasks(proj_id, per_page=100)


def fetch_task_by_id(client: VikunjaClient, task_id: int) -> dict:
    """GET /tasks/{id} — single task via task endpoint."""
    return client.get_task(task_id)


def fetch_task_direct(client: VikunjaClient, task_id: int) -> dict:
    """GET /tasks/{id} — single task via direct endpoint."""
    return client.get_task(task_id)


def fetch_task_relations(client: VikunjaClient, task_id: int) -> dict:
    """GET /tasks/{id}?expand=subtasks — task with relation data."""
    try:
        return client.get_task(task_id, expand=["subtasks"])
    except VikunjaError:
        return {"error": "relations not supported"}


def fetch_task_comments(client: VikunjaClient, task_id: int) -> list:
    """GET /tasks/{id}/comments — comments on a task."""
    try:
        return client.list_comments(task_id)
    except VikunjaError as e:
        return {"error": str(e)}


def fetch_task_create(client: VikunjaClient, proj_id: int) -> dict:
    """POST /projects/{pid}/tasks — create and immediately delete."""
    task = client.create_task(proj_id, "Fixture creation test", priority=5)
    # Clean up immediately so we don't leave test data behind
    try:
        client.delete_task(task["id"])
    except Exception:
        pass
    return task


def fetch_task_update(client: VikunjaClient, task_id: int) -> dict:
    """PATCH /tasks/{id} — update and revert."""
    updated = client.update_task(task_id, done=True, Priority=9)
    # Revert done flag
    try:
        client.update_task(task_id, done=False, Priority=5)
    except Exception:
        pass
    return updated


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------


def discover_resources(client: VikunjaClient):
    """Discover project, Kanban view, buckets, and a sample task.

    Returns a dict with the resolved resources, or None for optional ones.
    """
    resources = {}

    # Resolve project ID
    proj = client.get_project("Inbox")
    resources["project"] = proj
    resources["proj_id"] = proj["id"]

    # Resolve Kanban view & buckets
    views = client.list_views(resources["proj_id"])
    kanban = next((v for v in views if v.get("view_kind") == "kanban"), None)
    if kanban:
        resources["kanban_view"] = kanban
        resources["view_id"] = kanban["id"]
        buckets = client.list_buckets(resources["proj_id"], resources["view_id"])
        resources["buckets"] = buckets
        resources["bucket_by_name"] = {b["title"]: b for b in buckets}
    else:
        resources["kanban_view"] = None
        resources["view_id"] = None
        resources["buckets"] = []
        resources["bucket_by_name"] = {}

    # Get a sample task to exercise lookup/relations/comments
    all_tasks = client.list_tasks(resources["proj_id"], per_page=10)
    resources["sample_task"] = all_tasks[0] if all_tasks else None

    return resources


def run(update_dir: str | None = None, dry_run: bool = False) -> None:
    """Fetch all endpoints and save raw JSON as fixture files.

    Args:
        update_dir: Output directory for fixtures (default: tests/fixtures/).
        dry_run: Print what would be saved without writing files.
    """
    if dry_run:
        out_dir = update_dir or _FIXTURES_DIR
        print(f"[dry run] would save fixtures to {out_dir}\n")

    # Connect to server
    config = load_config()
    client = VikunjaClient(
        base_url=config.get("base_url"),
        token=config.get("token"),
)

    out_dir = update_dir or _FIXTURES_DIR
    os.makedirs(out_dir, exist_ok=True)

    # Discover Kanban view, buckets, and sample task
    resources = discover_resources(client)
    proj_id = resources["proj_id"]
    view_id = resources["view_id"]
    buckets = resources["buckets"]
    bucket_by_name = resources["bucket_by_name"]
    sample_task = resources["sample_task"]

    # ------------------------------------------------------------------
    # Collect fixtures (with graceful fallbacks)
    # ------------------------------------------------------------------
    fixtures: dict[str, object] = {}

    # --- Core / core-lookup endpoints ---
    print(" Collecting fixtures...")

    try:
        fixtures["health"] = fetch_health(client)
    except Exception as e:
        print(f" ! health: {e}")
        fixtures["health"] = {"error": str(e)}

    try:
        fixtures["whoami"] = fetch_whoami(client)
    except Exception as e:
        print(f" ! whoami: {e}")
        fixtures["whoami"] = {"error": str(e)}

    try:
        fixtures["projects"] = fetch_projects(client)
    except Exception as e:
        print(f" ! projects: {e}")
        fixtures["projects"] = {"error": str(e)}

    try:
        fixtures["project_by_name"] = fetch_project_by_name(client, "Inbox")
    except Exception as e:
        print(f" ! project_by_name: {e}")
        fixtures["project_by_name"] = {"error": str(e)}

    try:
        fixtures["project_by_id"] = fetch_project_by_id(client, 1)
    except Exception as e:
        print(f" ! project_by_id: {e}")
        fixtures["project_by_id"] = {"error": str(e)}

    try:
        fixtures["tasks"] = fetch_tasks(client, proj_id)
    except Exception as e:
        print(f" ! tasks: {e}")
        fixtures["tasks"] = []

    try:
        fixtures["tasks_with_expand"] = fetch_tasks_with_expand(client, proj_id)
    except Exception as e:
        print(f" ! tasks_with_expand: {e}")
        fixtures["tasks_with_expand"] = fixtures.get("tasks", [])

    try:
        fixtures["create_task"] = fetch_task_create(client, proj_id)
    except Exception as e:
        print(f" ! create_task: {e}")
        fixtures["create_task"] = {"error": str(e)}

    # --- Kanban view / bucket endpoints ---
    if view_id:
        try:
            fixtures["views"] = fetch_views(client, proj_id)
        except Exception as e:
            print(f" ! views: {e}")
            fixtures["views"] = {"error": str(e)}

        try:
            fixtures["view"] = fetch_view(client, proj_id, view_id)
        except Exception as e:
            print(f" ! view: {e}")
            fixtures["view"] = {"error": str(e)}

        try:
            fixtures["buckets"] = fetch_buckets(client, proj_id, view_id)
        except Exception as e:
            print(f" ! buckets: {e}")
            fixtures["buckets"] = []

        # Record bucket with tasks (To-Do bucket or first available)
        todo_bucket = bucket_by_name.get("To-Do") or buckets[0]
        if todo_bucket:
            try:
                fixtures["bucket_with_tasks"] = fetch_bucket_with_tasks(
                    client, proj_id, view_id, todo_bucket["id"]
)
            except Exception as e:
                print(f" ! bucket_with_tasks: {e}")
                fixtures["bucket_with_tasks"] = {"error": str(e)}

    # --- Task-specific endpoints ---
    if sample_task:
        task_id = sample_task["id"]

        try:
            fixtures["task_by_id"] = fetch_task_by_id(client, task_id)
        except Exception as e:
            print(f" ! task_by_id: {e}")
            fixtures["task_by_id"] = {"error": str(e)}

        try:
            fixtures["task_direct"] = fetch_task_direct(client, task_id)
        except Exception as e:
            print(f" ! task_direct: {e}")
            fixtures["task_direct"] = {"error": str(e)}

        try:
            fixtures["task_update"] = fetch_task_update(client, task_id)
        except Exception as e:
            print(f" ! task_update: {e}")
            fixtures["task_update"] = {"error": str(e)}

        try:
            fixtures["task_relations"] = fetch_task_relations(client, task_id)
        except Exception as e:
            print(f" ! task_relations: {e}")
            fixtures["task_relations"] = {"error": str(e)}

        try:
            fixtures["task_comments"] = fetch_task_comments(client, task_id)
        except Exception as e:
            print(f" ! task_comments: {e}")
            fixtures["task_comments"] = []

    # ------------------------------------------------------------------
    # Save all fixtures
    # ------------------------------------------------------------------
    if dry_run:
        print(f"\nDry run: {len(fixtures)} fixtures would be saved.")
        for name in sorted(fixtures):
            raw = json.dumps(fixtures[name], default=str)
            print(f" {name}.json ({len(raw)} bytes)")
        return

    saved = []
    print(f"\nSaving {len(fixtures)} fixtures to {out_dir}:\n")
    for name, data in sorted(fixtures.items()):
        path = save_fixture(out_dir, name, data)
        saved.append(path)

    print(f"\nDone — {len(saved)} fixture files written.")
    # Print paths for CI / test scripts to reference
    for p in saved:
        print(f"FIXTURE={p}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main():
    parser = argparse.ArgumentParser(
        description="Regenerate all fixture JSON files from the live Vikunja server.",
)
    parser.add_argument(
        "output_dir",
        nargs="?",
        default=None,
        help="Output directory for fixtures (default: tests/fixtures/)",
)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be saved without writing files.",
)
    args = parser.parse_args()

    run(update_dir=args.output_dir, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
