#!/usr/bin/env python3
"""Record live Vikunja API responses as JSON fixtures.

Usage:
    python3 record_fixtures.py # records all endpoints
    python3 record_fixtures.py <output_dir> # custom output directory

The script connects to the configured Vikunja server and captures
real API responses for each supported endpoint, saving them as
pretty-printed JSON files for later use by MockClient.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PKG_DIR = os.path.join(_SCRIPT_DIR, "..")
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

from pyvikunja.client import VikunjaClient
from pyvikunja.config import load_config


def save_fixture(out_dir: str, name: str, data) -> str:
    """Save a single fixture JSON file. Returns the file path."""
    path = os.path.join(out_dir, f"{name}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)
        f.write("\n")
    print(f" ✓ {os.path.basename(path)} ({_size_label(data)})")
    return path


def _size_label(data) -> str:
    raw = json.dumps(data, default=str)
    if len(raw) < 100:
        return f"{raw[:80]}{'…' if len(raw) > 80 else ''}"
    return f"{len(raw)} bytes"


def record_health(client) -> dict:
    return client.test_connection()


def record_whoami(client) -> dict:
    return client.whoami()


def record_projects(client) -> list:
    return client.list_projects()


def record_project_by_name(client) -> dict:
    return client.get_project("Inbox")


def record_project_by_id(client) -> dict:
    return client.get_project(1)


def record_project_views(client, proj_id: int) -> list:
    return client.list_views(proj_id)


def record_project_view(client, proj_id: int, view_id: int) -> dict:
    return client.get_view(proj_id, view_id)


def record_buckets(client, proj_id: int, view_id: int) -> list:
    return client.list_buckets(proj_id, view_id)


def record_bucket_with_tasks(client, proj_id: int, view_id: int, bucket_id: int) -> dict:
    return client.get_bucket(proj_id, view_id, bucket_id)


def record_tasks(client, proj_id: int) -> list:
    return client.list_tasks(proj_id, per_page=100)


def record_tasks_with_expand(client, proj_id: int) -> list:
    try:
        return client.list_tasks(proj_id, per_page=100, expand=["subtasks"])
    except Exception:
        # API may not support expand on this endpoint
        return client.list_tasks(proj_id, per_page=100)


def record_task_by_id(client, task_id: int) -> dict:
    return client.get_task(task_id)


def record_task_direct(client, task_id: int) -> dict:
    return client.get_task(task_id)


def record_task_relations(client, task_id: int) -> dict:
    try:
        return client.get_task(task_id, expand=["subtasks"])
    except Exception as e:
        return {"error": str(e)}


def record_task_comments(client, task_id: int) -> list:
    try:
        return client.list_comments(task_id)
    except Exception as e:
        return {"error": str(e)}


def record_task_create(client, proj_id: int) -> dict:
    task = client.create_task(
        proj_id,
        "Fixture creation test",
        priority=5,
)
    # Clean up immediately
    try:
        client.delete_task(task["id"])
    except Exception:
        pass
    return task


def record_task_update(client, task_id: int) -> dict:
    updated = client.update_task(task_id, done=True, Priority=9)
    # Revert done flag
    try:
        client.update_task(task_id, done=False, Priority=5)
    except Exception:
        pass
    return updated


def main():
    out_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "fixtures"
)
    os.makedirs(out_dir, exist_ok=True)

    config = load_config()
    client = VikunjaClient(
        base_url=config.get("base_url"),
        token=config.get("token"),
)

    # Resolve project ID
    proj = client.get_project("Inbox")
    proj_id = proj["id"]

    # Resolve Kanban view & buckets
    views = client.list_views(proj_id)
    kanban = next((v for v in views if v.get("view_kind") == "kanban"), None)
    if kanban:
        view_id = kanban["id"]
        buckets = client.list_buckets(proj_id, view_id)
        bucket_by_name = {b["title"]: b for b in buckets}
    else:
        view_id = None
        bucket_by_name = {}
        print(" ⚠ No Kanban view found; some fixtures may be skipped")

    # Get a task to exercise lookup/relations/comments
    all_tasks = client.list_tasks(proj_id, per_page=10)
    sample_task_id = all_tasks[0]["id"] if all_tasks else None

    fixtures = {}

    # --- Core endpoints ---
    fixtures["health"] = record_health(client)
    fixtures["whoami"] = record_whoami(client)
    fixtures["projects"] = record_projects(client)
    fixtures["project_by_name"] = record_project_by_name(client)
    fixtures["project_by_id"] = record_project_by_id(client)
    fixtures["tasks"] = record_tasks(client, proj_id)
    # Try expand subtasks; the API may not support all expand values
    try:
        fixtures["tasks_with_expand"] = record_tasks_with_expand(client, proj_id)
    except Exception:
        fixtures["tasks_with_expand"] = record_tasks(client, proj_id) # fallback
    fixtures["create_task"] = record_task_create(client, proj_id)

    if kanban and view_id:
        fixtures["views"] = record_project_views(client, proj_id)
        fixtures["view"] = record_project_view(client, proj_id, view_id)
        fixtures["buckets"] = record_buckets(client, proj_id, view_id)
        # Record bucket with tasks (To-Do or first bucket)
        todo_bucket = bucket_by_name.get("To-Do") or buckets[0]
        fixtures["bucket_with_tasks"] = record_bucket_with_tasks(
            client, proj_id, view_id, todo_bucket["id"]
)

    if sample_task_id:
        fixtures["task_by_id"] = record_task_by_id(client, sample_task_id)
        fixtures["task_direct"] = record_task_direct(client, sample_task_id)
        fixtures["task_update"] = record_task_update(client, sample_task_id)
        fixtures["task_relations"] = record_task_relations(client, sample_task_id)
        fixtures["task_comments"] = record_task_comments(client, sample_task_id)

    # --- Save all fixtures ---
    print(f"\nSaving {len(fixtures)} fixtures to {out_dir}:\n")
    saved = []
    for name, data in fixtures.items():
        path = save_fixture(out_dir, name, data)
        saved.append(path)

    print(f"\nDone — {len(saved)} fixture files written.")
    # Print paths for the test script to reference
    for p in saved:
        print(f"FIXTURE={p}")


if __name__ == "__main__":
    main()
