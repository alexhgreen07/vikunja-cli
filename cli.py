#!/usr/bin/env python3
"""Vikunja CLI — a command-line interface to the Vikunja v2 API.

Usage examples:
    pyvikunja project list
    pyvikunja task list
    pyvikunja task list --project General
    pyvikunja task create --title "Research quantum computing"
    pyvikunja task create --title "Fix bug" --priority 2 --project Inbox
    pyvikunja task create --title "Subtask" --parent 42 --project Inbox
    pyvikunja task update 42 --done
    pyvikunja task update 42 --description "Updated description"
    pyvikunja task done 42
    pyvikunja task undone 42
    pyvikunja task delete 42
    pyvikunja task comment 42 --text "Done this morning"
    pyvikunja task comment 42 --text "See attached report"
    pyvikunja task comment-edit 42 1234 --text "Corrected text"
    pyvikunja task comment-delete 42 1234
    pyvikunja task block 42 --with 15
    pyvikunja task unblock 42 --with 15
    pyvikunja task relation-remove 42 --to 15 --kind parenttask
    pyvikunja task update 42 --parent 15 # set parent relationship
    pyvikunja auth test
    pyvikunja config show
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime

from pyvikunja import (
    BoolAction,
    VikunjaAuthError,
    VikunjaClient,
    VikunjaError,
    VikunjaHTTPError,
    __version__,
    _print_json,
)
from pyvikunja.config import DEFAULT_CONFIG_FILE, load_config


# ------------------------------------------------------------------
# Constants
# ------------------------------------------------------------------

TASK_FIELDS = ("description", "done", "priority", "title")
DATE_FIELDS = ("due_date", "start_date", "end_date")


def _relation_is_already_exists(exc: VikunjaError) -> bool:
    """True if a relation-add failure means the relation already exists.

    Vikunja v2 answers a duplicate relation POST with HTTP 409
    "The task relation already exists." (verified live 2026-10-16,).
    409 alone is NOT sufficient: the same status is used for parent/child
    cycle rejection (see pyvikunja-cli SKILL.md Relations section), and
    404/403/etc. are genuine failures (bad parent id, permission), so we
    key on 409 *and* the already-exists message.
    """
    return (
        isinstance(exc, VikunjaHTTPError)
        and exc.status_code == 409
        and "already exists" in (exc.message or "").lower()
)


# ------------------------------------------------------------------
# Display helpers
# ------------------------------------------------------------------

def _print_table(rows, columns: list[str], titles: dict | None = None) -> None:
    """Print data as a simple text table (no external dependencies)."""
    if not rows:
        print("(empty)")
        return

    titles = titles or {}

    # Determine column widths
    widths = {col: len(str(col)) for col in columns}
    for row in rows:
        for col in columns:
            val = str(row.get(col, ""))
            widths[col] = max(widths[col], len(val))

    # Print header
    header = " ".join(str(titles.get(c, c)).ljust(widths[c]) for c in columns)
    print(header)
    print(" ".join("-" * widths[c] for c in columns))

    # Print rows
    for row in rows:
        print(
            " ".join(str(row.get(c, "")).ljust(widths[c]) for c in columns)
)


def _arg_error(msg: str) -> None:
    """Fail with a clear argument error (exit code 2, argparse convention).

     DEF-4: bad argument combinations must produce an actionable message
    here instead of a downstream 'Project not found: None' or a move of
    task_id=None.
    """
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(2)


PRIORITY_MIN = 0
PRIORITY_MAX = 5


def _validate_priority(value: int) -> None:
    """Validate --priority is within the documented 0-5 scale.

    The server silently accepts out-of-range ints but values >5 render wrong
    in the Vikunja UI, so reject them client-side with an actionable message.
    """
    if not (PRIORITY_MIN <= value <= PRIORITY_MAX):
        _arg_error(
            f"--priority must be between {PRIORITY_MIN} and {PRIORITY_MAX} "
            f"(0=unset, 1=low, 2=medium, 3=high, 4=urgent, 5=do-now); got {value}"
)


def _find_kanban_view(client, proj):
    """Return (kanban_view_or_None, all_views) for a project.

     DEF-3: single source of the kanban-preference rule so every
    bucket command resolves the view the same way task list/create/update
    already do (prefer view_kind == 'kanban').
    """
    views = client.list_views(proj)
    kanban = next((v for v in views if v.get("view_kind") == "kanban"), None)
    return kanban, views


def _human_date(value: str | None) -> str:
    """Convert an ISO date string to a human-readable format."""
    if not value:
        return ""
    try:
        if "T" in value:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt.strftime("%Y-%m-%d %H:%M")
        return value[:10]
    except (ValueError, TypeError):
        return str(value)


# ------------------------------------------------------------------
# Subcommand handlers
# ------------------------------------------------------------------

def _cmd_project_list(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List all projects."""
    projects = client.list_projects()
    rows = [
        {"id": p["id"], "title": p["title"], "archived": p.get("is_archived", False)}
        for p in projects
    ]
    if args.format == "human":
        _print_table(rows, ["id", "title", "archived"])
    else:
        _print_json(rows)


def _cmd_task_list(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List tasks in a project."""
    project_name = getattr(args, "project", None)
    project = client.get_project(project_name) if project_name else None

    # If bucket filter is specified, use bucket/tasks endpoint
    bucket_id = getattr(args, "bucket", None)
    if bucket_id is not None:
        # DEF-4(b): buckets are a per-project kanban relation; without
        # --project this used to die as "Project not found: None".
        if project is None:
            _arg_error(
                "'task list --bucket' requires --project/-p: buckets belong to a "
                "project's Kanban view (no project was specified)."
)
        # Find the Kanban view for the project
        kanban, _views = _find_kanban_view(client, project)
        if kanban:
            tasks = client.list_bucket_tasks(project, kanban["id"], bucket_id)
        else:
            # DEF (D3): the old fallback filtered list results on
            # t.get("bucket_id") == bucket_id — but on this v2 build the
            # list/task endpoints return bucket_id as 0/null (bucket
            # membership is a per-view Kanban relation), so the filter
            # silently returned "0 tasks" for every project without a
            # kanban view. A wrong empty list is worse than a loud
            # failure, especially for eligibility scans. Fail instead.
            _arg_error(
                f"cannot list bucket {bucket_id}: project {project_name!r} "
                "has no Kanban view (bucket membership is a per-view "
                "relation and cannot be read from task fields on this "
                "Vikunja build). Create a Kanban view or drop --bucket."
)
    else:
        all_tasks = client.list_tasks(project, per_page=1000)
        tasks = all_tasks

    # Filter by done status if requested
    done_filter = getattr(args, "done", None)
    if done_filter is not None:
        done_bool = done_filter.lower() in ("true", "1", "yes")
        tasks = [t for t in tasks if t.get("done") == done_bool]

    # Optional assignees enrichment. expand=assignees is NOT supported on
    # this build (list-level expand → 422, task GET → null), so each task's
    # assignees come from the per-task route (N+1 — opt-in, acceptable at
    # board scale; eligibility code may use it opt-in).
    assignees_by_id: dict[int, list] = {}
    if getattr(args, "with_assignees", False):
        from pyvikunja.users import classify_user, observe_assignees

        for t in tasks:
            assignee_rows = client.list_task_assignees(t["id"])
            observe_assignees(assignee_rows)
            assignees_by_id[t["id"]] = [
                {
                    "id": u.get("id"),
                    "username": u.get("username", ""),
                    "kind": classify_user(u),
                    "bot_owner_id": u.get("bot_owner_id"),
                }
                for u in assignee_rows
            ]

    if args.format == "human":
        rows = [
            {
                "id": t["id"],
                "title": (t["title"][:30] + "...") if len(t.get("title", "")) > 30 else t["title"],
                "done": "done" if t.get("done") else "open",
                "priority": str(t.get("priority", 0)) or "—",
                "due": _human_date(t.get("due_date")),
            }
            for t in tasks
        ]
        if tasks and project:
            bucket_hint = f" (bucket={bucket_id})" if bucket_id else ""
            print(f"Tasks in {project['title']}: {len(tasks)} total{bucket_hint}\n")
        _print_table(rows, ["id", "title", "done", "priority", "due"])
    else:
        out_rows = []
        for t in tasks:
            row = {
                "id": t["id"],
                "url": client.task_url(t["id"]),
                "title": t["title"],
                "done": t.get("done"),
                #: done_at was missing from slim rows; window-based
                # completion reporting needs it.
                "done_at": t.get("done_at"),
                "priority": t.get("priority"),
                "due_date": t.get("due_date"),
                "start_date": t.get("start_date"),
                # read-only policy: surfaced, never set by this client
                "repeat_after": t.get("repeat_after", 0),
                "description": (t.get("description", "") or "")[:100],
            }
            if assignees_by_id:
                row["assignees"] = assignees_by_id.get(t["id"], [])
            out_rows.append(row)
        _print_json(out_rows)


def _cmd_task_create(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Create a new task."""
    kwargs: dict[str, str | int] = {}
    if args.description:
        kwargs["description"] = args.description
    if args.priority is not None:
        _validate_priority(args.priority)
        kwargs["Priority"] = args.priority
    if args.due_date:
        kwargs["due_date"] = args.due_date
    if args.start_date:
        kwargs["start_date"] = args.start_date
    if args.end_date:
        kwargs["end_date"] = args.end_date

    project = args.project or client.default_project
    task = client.create_task(project, args.title, **kwargs)
    task["url"] = client.task_url(task["id"])

    # Set parent via subtask relation if requested
    # (Vikunja v2 doesn't support parent_id as a task field; use the relations API)
    if args.parent is not None:
        try:
            relation = client.add_relation(task["id"], args.parent, "parenttask")
            task["parent_set"] = True
            task["parent"] = args.parent
            task["relation"] = {
                "kind": "subtask",
                "created": relation.get("created"),
            }
        except VikunjaError as exc:
            if _relation_is_already_exists(exc):
                # Relation already exists — not a failure; the parent is set
                task["parent_set"] = True
                task["parent"] = args.parent
            else:
                # Genuine relation failure (404 bad parent, 403, cycle, ...).
                # Surface it instead of falsely claiming parent_set=True.
                task["parent_set"] = False
                task["parent"] = args.parent
                task["parent_error"] = str(exc)
                print(
                    f"Warning: task created, but setting parent "
                    f"{args.parent} failed: {exc}",
                    file=sys.stderr,
)

    # Move to a bucket if specified (Kanban bucket movement)
    # DEF (D4): surface failures the same way surfaced parent-set
    # failures. Previously `except VikunjaError: pass` let `task create
    # --bucket N` half-succeed (task created, NOT in the bucket) with exit 0
    # and no marker in the emitted JSON. A silently-half-succeeded claim is
    # exactly what the executor poller must not see.
    if args.bucket is not None:
        try:
            proj = client.get_project(project)
            kanban, _views = _find_kanban_view(client, proj)
            if kanban:
                client.move_task(proj, kanban["id"], args.bucket, task["id"])
                task["bucket_set"] = True
                task["bucket_id_requested"] = args.bucket
            else:
                # No Kanban view: the bucket_id PATCH fallback is not
                # trustworthy on this v2 build (bucket membership is a
                # per-view relation; bucket_id reads as 0 — see D3), so do
                # NOT attempt it silently. Fail loudly instead.
                raise VikunjaError(
                    f"project '{project}' has no Kanban view — cannot place "
                    f"task in bucket {args.bucket} (bucket membership is a "
                    f"per-view Kanban relation on this Vikunja build)"
)
        except VikunjaError as exc:
            task["bucket_set"] = False
            task["bucket_id_requested"] = args.bucket
            task["bucket_error"] = str(exc)
            print(
                f"Warning: task created, but moving it to bucket "
                f"{args.bucket} failed: {exc}",
                file=sys.stderr,
)

    _print_json(task)


def _cmd_task_get(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Get a single task by ID."""
    # Parse expand parameter
    expand = None
    raw_expand = getattr(args, "expand", None)
    if raw_expand:
        expand = [s.strip() for s in raw_expand.split(",") if s.strip()]

    task = client.get_task(args.id, expand=expand)

    # Build output dict, always including these base fields
    output = {
        "id": task["id"],
        "url": client.task_url(task["id"]),
        "title": task["title"],
        "done": task.get("done"),
        # done_at: server-written completion timestamp.
        "done_at": task.get("done_at"),
        "priority": task.get("priority"),
        "due_date": task.get("due_date"),
        "description": task.get("description"),
        "project_id": task.get("project_id"),
        "created": task.get("created"),
        "updated": task.get("updated"),
    }

    # Include expanded fields when available
    if expand:
        if "subtasks" in expand:
            output["related_tasks"] = task.get("related_tasks", {})
        if "buckets" in expand:
            output["buckets"] = task.get("buckets", [])
    output["bucket_id"] = task.get("bucket_id", 0)
    output["bucket"] = task.get("bucket", None)
    output["start_date"] = task.get("start_date")
    # Repeat fields (read-only policy: surfaced, never set by this client)
    output["repeat_after"] = task.get("repeat_after", 0)
    output["repeat_mode"] = task.get("repeat_mode")

    # Assignees: expand=assignees is NOT supported on this build (task GET
    # returns assignees: null), so fetch via the per-task route on request.
    if getattr(args, "with_assignees", False):
        from pyvikunja.users import classify_user, observe_assignees

        assignees = client.list_task_assignees(args.id)
        observe_assignees(assignees)
        output["assignees"] = [
            {
                "id": u.get("id"),
                "username": u.get("username", ""),
                "kind": classify_user(u),
                "bot_owner_id": u.get("bot_owner_id"),
            }
            for u in assignees
        ]

    _print_json(output)


def _cmd_task_update(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Update an existing task."""
    kwargs: dict = {}
    for field in TASK_FIELDS:
        val = getattr(args, field, None)
        if val is not None:
            if field == "priority":
                _validate_priority(val)
                kwargs["Priority"] = val
            else:
                kwargs[field] = val
    for field in DATE_FIELDS:
        val = getattr(args, field, None)
        if val is not None:
            kwargs[field] = val

    # Set parent via subtask relation if requested
    # (Vikunja v2 doesn't support parent_id as a task field; use the relations API)
    parent_set = False
    parent_error: str | None = None
    parent_info = {}
    if args.parent is not None:
        try:
            relation = client.add_relation(args.id, args.parent, "parenttask")
            parent_set = True
            parent_info = {
                "parent_id": args.parent,
                "relation": {
                    "kind": "subtask",
                    "created": relation.get("created"),
                },
            }
        except VikunjaError as exc:
            if _relation_is_already_exists(exc):
                # Relation already exists — not a failure; the parent is set
                parent_set = True
                parent_info = {"parent_id": args.parent}
            else:
                # Genuine relation failure — surface it, never claim
                # parent_set=True.
                parent_error = str(exc)
                print(
                    f"Warning: setting parent {args.parent} failed: {exc}",
                    file=sys.stderr,
)
        if parent_error is not None:
            parent_info = {"parent_id": args.parent, "parent_error": parent_error}
    else:
        parent_info = {}

    # Change project if --project is specified (and no --bucket, which handles its own project lookup)
    bucket_id = getattr(args, "bucket", None)
    proj_name = getattr(args, "project", None)
    if proj_name is not None and bucket_id is None:
        try:
            proj = client.get_project(proj_name)
            kwargs["project_id"] = proj["id"]
        except VikunjaError as e:
            print(f"Error: project '{proj_name}' not found", file=sys.stderr)
            sys.exit(1)

    task = client.update_task(args.id, **kwargs)

    # Move to a bucket if specified (for Kanban-style bucket movement)
    # DEF (D4): surface failures like did for parent moves;
    # no silent PATCH-bucket_id fallback (D3 — that field is always-0 on
    # this build, so a "successful" PATCH proves nothing).
    bucket_set: bool | None = None
    bucket_error: str | None = None
    if bucket_id is not None:
        try:
            proj_name = getattr(args, "project", None) or client.default_project
            proj = client.get_project(proj_name)
            kanban, _views = _find_kanban_view(client, proj)
            if kanban:
                client.move_task(proj, kanban["id"], bucket_id, args.id)
                bucket_set = True
            else:
                raise VikunjaError(
                    f"project '{proj_name}' has no Kanban view — cannot move "
                    f"task to bucket {bucket_id} (bucket membership is a "
                    f"per-view Kanban relation on this Vikunja build)"
)
        except VikunjaError as exc:
            bucket_set = False
            bucket_error = str(exc)
            print(
                f"Warning: task updated, but moving it to bucket "
                f"{bucket_id} failed: {exc}",
                file=sys.stderr,
)

    # Fetch fresh task data to ensure we have current state
    if task is None or bucket_id is not None:
        task = client.get_task(args.id)

    result = {"id": task["id"], "title": task["title"], "done": task.get("done"), "updated": True}
    if parent_set:
        result["parent_set"] = True
        result.update(parent_info)
    elif parent_error is not None:
        result["parent_set"] = False
        result.update(parent_info)
    if bucket_id is not None:
        result["bucket_id_requested"] = bucket_id
        result["bucket_set"] = bucket_set
        if bucket_error is not None:
            result["bucket_error"] = bucket_error
    _print_json(result)


def _cmd_task_delete(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Delete a task (soft delete)."""
    client.delete_task(args.id)
    print(f"Task {args.id} deleted")


def _cmd_task_done(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Mark a task as done."""
    _set_done(client, args.id, True)


def _cmd_task_undone(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Mark a task as undone (reopen)."""
    _set_done(client, args.id, False)


def _set_done(client: VikunjaClient, task_id: int, done: bool) -> None:
    """Set done status and print result."""
    task = client.set_done(task_id, done)
    _print_json({
        "id": task["id"],
        "done": done,
        "title": task["title"],
        #: surface the server-written completion timestamp on the
        # completion act itself (null when the server did not set one).
        "done_at": task.get("done_at"),
    })


def _cmd_task_comment(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Add a comment to a task."""
    comment = client.add_comment(args.id, args.text)
    _print_json({"task_id": args.id, "comment": comment.get("comment", args.text), "added_at": comment.get("created")})


def _cmd_task_comments(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List comments on a task.

    Pagination/order flags (defaults keep the original full-list
    ascending output unchanged):
      --last N newest N comments, ONE desc request (latest_comments);
                   combine with --order asc for chronological tail.
      --order asc|desc on created (server order_by).
      --since ISO client-side created >= ISO filter (comments without a
                   created field are kept — fail-open).
      --grep TEXT server-side text filter (s param).
    """
    order = getattr(args, "order", "asc") or "asc"
    last = getattr(args, "last", None)
    if last:
        comments = client.latest_comments(args.id, last)
        if order == "asc":
            comments = list(reversed(comments))
    else:
        comments = client.list_comments(
            args.id, order=order,
            search=getattr(args, "grep", None) or None,
)
    since = getattr(args, "since", None)
    if since:
        from pyvikunja.client import _to_iso_datetime
        since_iso = _to_iso_datetime(since)
        comments = [c for c in comments
                    if not c.get("created") or c["created"] >= since_iso]
    if args.format == "human":
        if not comments:
            print("No comments")
            return
        for c in comments:
            dt = _human_date(c.get("created"))
            print(f"[{dt}] {c.get('comment', '')}")
        return
    _print_json([
        {"id": c.get("id"), "created": c.get("created"), "comment": c.get("comment", "")}
        for c in comments
    ])


def _cmd_task_comment_edit(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Edit an existing comment on a task."""
    comment = client.update_comment(args.id, args.comment_id, args.text)
    _print_json({
        "task_id": args.id,
        "comment_id": args.comment_id,
        "comment": comment.get("comment", args.text),
        "updated_at": comment.get("updated"),
    })


def _cmd_task_comment_delete(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Delete a comment from a task."""
    client.delete_comment(args.id, args.comment_id)
    print(f"Comment {args.comment_id} deleted from task {args.id}")


def _cmd_task_block(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Add a blocking relation: task A blocks task B."""
    # args.task_id blocks args.with_id
    relation = client.add_relation(args.task_id, args.with_id, "blocking")
    _print_json(
        {
            "task": args.task_id,
            "blocks": args.with_id,
            "relation_kind": "blocking",
            "created": relation.get("created"),
        }
)


def _cmd_task_unblock(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Remove a blocking relation."""
    client.remove_relation(args.task_id, args.with_id, "blocking")
    print(f"Removed blocking relation: task {args.task_id} <-> task {args.with_id}")


def _cmd_task_relation_remove(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Remove a task relation by type."""
    client.remove_relation(args.task_id, args.with_id, args.kind)
    _print_json(
        {
            "removed": True,
            "task_id": args.task_id,
            "other_task_id": args.with_id,
            "relation_kind": args.kind,
        }
)


def _cmd_task_relates(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Add a relates-to relation between tasks."""
    kind = args.kind if args.kind else "related"
    relation = client.add_relation(args.task_id, args.with_id, kind)
    _print_json(
        {
            "task": args.task_id,
            "related_to": args.with_id,
            "relation_kind": kind,
            "created": relation.get("created"),
        }
)


def _cmd_task_relations(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List task relations (related tasks) for a task."""
    # Map API relation kinds to display labels from the queried task's perspective.
    # Vikunja stores relations bidirectionally; the same relationship appears as two
    # rows with different kinds (e.g. subtask + parenttask). The labels are mapped to
    # reflect the queried task's viewpoint — "subtask" means the queried task is a
    # subtask, "parent task" means the queried task is the parent.
    RELATION_LABELS: dict[str, str] = {
        "subtask": "subtask",
        "parenttask": "parent task",
        "blocking": "blocks",
        "blocked": "blocked by",
        "related": "related",
        "duplicateof": "duplicate of",
        "duplicates": "duplicates",
        "precedes": "precedes",
        "follows": "follows",
        "copiedfrom": "copied from",
        "copiedto": "copied to",
    }
    # Use expand=subtasks to get related_tasks data from the API
    task = client.get_task(args.id, expand=["subtasks"])
    related = task.get("related_tasks", {})
    if not related or all(not v for v in related.values()):
        print("No relations found")
        return
    if args.format == "human":
        for kind, tasks_list in related.items():
            label = RELATION_LABELS.get(kind, kind)
            for t in tasks_list or []:
                done_str = " [DONE]" if t.get("done") else " [open]"
                print(f" [{label}] task {t['id']} ({t['title'][:40]}){done_str}")
    else:
        # Return structured JSON: { label: [{ id, title, done }, ...], ... }
        output = {}
        for kind, tasks_list in related.items():
            label = RELATION_LABELS.get(kind, kind)
            output[label] = [
                {
                    "id": t["id"],
                    "title": t.get("title", ""),
                    "done": t.get("done"),
                }
                for t in tasks_list or []
            ]
        _print_json(output)


def _cmd_task_bucket_list(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List buckets in a project view with tasks (for Kanban bucket management)."""
    project_name = getattr(args, "project", None)
    view_id = getattr(args, "view", None)

    project = client.get_project(project_name) if project_name else None
    if not project:
        print("Error: project not found", file=sys.stderr)
        sys.exit(1)

    # If view not specified, try to find the Kanban view
    if view_id is None:
        kanban_view, views = _find_kanban_view(client, project)
        if kanban_view:
            view_id = kanban_view["id"]
        elif views:
            # DEF-3: fallback kept, but announced — a list/gantt view's
            # "buckets" are not kanban buckets and moves against it misbehave.
            view_id = views[0]["id"]
            print(
                f"Warning: no Kanban view found; using first view "
                f"{view_id} ('{views[0].get('title', '')}') — it may not be a "
                "Kanban view.",
                file=sys.stderr,
)
        else:
            print("Error: no views found for project", file=sys.stderr)
            sys.exit(1)

    buckets = client.list_buckets(project, view_id)

    if args.format == "human":
        print(f"Buckets in view {view_id} ({len(buckets)} total):")
        for b in sorted(buckets, key=lambda x: x.get("position", 0)):
            task_count = len(b.get("tasks", []))
            limit = b.get("limit", "")
            limit_str = f" limit={limit}" if limit else ""
            print(f" id={b['id']} title='{b.get('title', '')}' tasks={task_count}{limit_str}")
            if b.get("tasks"):
                for t in b["tasks"]:
                    done_str = " [DONE]" if t.get("done") else ""
                    created_by = t.get("created_by", {})
                    username = created_by.get("username", "unknown")
                    print(f" - [{t['id']}] {t['title'][:50]} by={username}{done_str}")
    else:
        # Return structured JSON with bucket metadata and full task objects
        output = []
        for b in buckets:
            bucket_entry = {
                "id": b["id"],
                "title": b.get("title", ""),
                "position": b.get("position", 0),
                "tasks": [
                    {
                        "id": t["id"],
                        "title": t.get("title", ""),
                        "description": t.get("description", ""),
                        "done": t.get("done", False),
                        "priority": t.get("priority", 0),
                        "due_date": t.get("due_date"),
                        "created": t.get("created"),
                        "updated": t.get("updated"),
                        "created_by": t.get("created_by", {}),
                        "bucket_id": t.get("bucket_id"),
                    }
                    for t in b.get("tasks", [])
                ],
            }
            output.append(bucket_entry)
        _print_json(output)


def _cmd_task_search(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Search tasks by query string within a project."""
    project = args.project if args.project else None
    all_tasks = client.list_tasks(project, per_page=1000)
    query = args.query.lower()

    results = [
        t for t in all_tasks
        if query in t.get("title", "").lower() or query in t.get("description", "").lower()
    ]

    if args.format == "human":
        _print_table([
            {"id": t["id"], "title": t["title"][:40], "done": "done" if t.get("done") else "open"}
            for t in results
        ], ["id", "title", "done"])
    else:
        _print_json([
            {"id": t["id"], "title": t["title"], "done": t.get("done"), "description": t.get("description")}
            for t in results
        ])


def _cmd_task_children(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List open (uncompleted) tasks; scoped to --project if given, else all projects.

    Note: despite the subcommand name, this lists open tasks — it does not
    enumerate parent/child subtasks (use `task get <id> --expand subtasks`
    or `task relations <id>` for hierarchy).
    """
    project = args.project if args.project else None
    all_tasks = client.list_tasks(project, per_page=1000)

    rows = [
        {"id": t["id"], "title": t["title"][:40], "project_id": t.get("project_id")}
        for t in all_tasks
        if not t.get("done")
    ]
    if not rows:
        print("No open tasks found")
        return
    _print_table(rows, ["id", "title", "project_id"])


def _cmd_task_bucket(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Move a task into a bucket (for Kanban-style task tracking)."""
    project = args.project if args.project else client.default_project
    proj = client.get_project(project)
    view_id = args.view
    bucket_id = args.bucket
    task_id = args.task_id

    # DEF-4(c): --bucket without a task id used to proceed and move
    # task_id=None; that's an argument error, not a server round-trip.
    if bucket_id is not None and task_id is None:
        _arg_error(
            "'task bucket --bucket' requires a task ID to move "
            "(usage: task bucket <task_id> --bucket <id>; "
            "omit --bucket to list buckets)."
)

    # If view not specified, prefer the project's Kanban view.
    if view_id is None:
        kanban_view, views = _find_kanban_view(client, proj)
        if not views:
            print("Error: No views found for project. Please create a Kanban view first.", file=sys.stderr)
            sys.exit(1)
        if kanban_view:
            view_id = kanban_view["id"]
        elif bucket_id is not None:
            # Moving via a non-kanban view fails confusingly server-side;
            # refuse with a clear message instead.
            _arg_error(
                f"project '{project}' has no Kanban view, required to move a "
                "task between buckets (pass --view <id> or create a Kanban "
                "view first)."
)
        else:
            # Listing mode: fall back to the first view but say so
            #.
            view_id = views[0]["id"]
            print(
                f"Warning: no Kanban view found; using first view "
                f"{view_id} ('{views[0].get('title', '')}') \u2014 it may not be a "
                "Kanban view.",
                file=sys.stderr,
)

    # If bucket not specified, list available buckets
    if bucket_id is None:
        buckets = client.list_buckets(proj, view_id)
        if args.format == "human":
            print(f"Available buckets in view {view_id}:")
            for b in sorted(buckets, key=lambda x: x.get("position", 0)):
                tasks_in = len(b.get("tasks", []))
                print(f" id={b['id']} title='{b.get('title', '')}' tasks={tasks_in}")
        else:
            _print_json([{"id": b["id"], "title": b.get("title", "")} for b in buckets])
        return

    # Move the task into the bucket
    result = client.move_task(proj, view_id, bucket_id, task_id)
    _print_json(result)


def _cmd_task_assign(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Assign a user to a task (incremental attach)."""
    user = client.resolve_user_ref(args.to)
    client.add_assignee(args.id, user["id"])
    _print_json({
        "task_id": args.id,
        "assigned": {"id": user["id"], "username": user.get("username", "")},
        "assignees": [
            {"id": u.get("id"), "username": u.get("username"), "bot_owner_id": u.get("bot_owner_id")}
            for u in client.list_task_assignees(args.id)
        ],
    })


def _cmd_task_unassign(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Remove a user from a task's assignees (idempotent)."""
    user = client.resolve_user_ref(args.to)
    client.remove_assignee(args.id, user["id"])
    _print_json({
        "task_id": args.id,
        "unassigned": {"id": user["id"], "username": user.get("username", "")},
        "assignees": [
            {"id": u.get("id"), "username": u.get("username"), "bot_owner_id": u.get("bot_owner_id")}
            for u in client.list_task_assignees(args.id)
        ],
    })


def _cmd_task_assignees(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List assignees on a task (with bot/hot classification fields)."""
    from pyvikunja.users import classify_user, observe_assignees

    assignees = client.list_task_assignees(args.id)
    observe_assignees(assignees) # refresh the users.json classification cache
    rows = [
        {
            "id": u.get("id"),
            "username": u.get("username", ""),
            "name": u.get("name", ""),
            "kind": classify_user(u),
            "bot_owner_id": u.get("bot_owner_id"),
        }
        for u in assignees
    ]
    if args.format == "human":
        if not rows:
            print("No assignees")
            return
        _print_table(rows, ["id", "username", "kind", "bot_owner_id"])
    else:
        _print_json(rows)


def _cmd_user_show(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Show a cached user (username or id) from users.json."""
    from pyvikunja.users import get_user

    entry = get_user(args.ref)
    if entry is None:
        print(f"User not in cache: {args.ref}", file=sys.stderr)
        sys.exit(1)
    _print_json(entry)


def _cmd_auth_test(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Test connectivity and authentication."""
    try:
        info = client.test_connection()
        info["user"] = client.whoami()
    except VikunjaAuthError as exc:
        _print_json({"error": "authentication_failed", "message": exc.message})
        sys.exit(1)
    except VikunjaError as exc:
        _print_json({"error": str(exc)})
        sys.exit(1)

    if args.format == "human":
        print(f"Vikunja status: {info['health']}")
        print("Authenticated: Yes")
        print(f"User: {info['user'].get('username', 'unknown')}")
        print(f"Projects: {info['projects_count']}")
        for p in info["projects"]:
            print(f" {p['title']} (id={p['id']})")
    else:
        _print_json(info)


def _cmd_config_show(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Show current configuration (without secrets)."""
    # B2: honor the global --config override, same as build_client().
    config_path = getattr(args, "config", None) or None
    config = load_config(config_path)
    shown_path = config_path if config_path else DEFAULT_CONFIG_FILE
    print(f"Config file: {shown_path}")
    print(f"Base URL: {config.get('base_url', 'N/A')}")
    print(f"Web URL (links for the human): {config.get('web_url') or '(derived from base_url)'}")
    auth_mode = "password/JWT" if config.get("username") else ("token" if config.get("token") else "none")
    print(f"Auth mode: {auth_mode}")
    print(f"Default project: {config.get('default_project', 'N/A')}")
    tls = config.get("tls_verify", True)
    print(f"TLS verify: {tls}" + (" ⚠ INSECURE — self-signed opt-in" if not tls else ""))
    if config.get("token"):
        tok = config["token"]
        print(f"Token: {tok[:8]}...{tok[-4:]} (masked)")
    if config.get("username"):
        print(f"Username: {config['username']}")
        pwd = config.get("password", "")
        # M5: fixed placeholder — never disclose password length.
        print(f"Password: {'<set>' if pwd else '<not set>'}")


def _cmd_project_create(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Create a new project."""
    body = {"title": args.title}
    if args.description:
        body["description"] = args.description
    color = getattr(args, "color", None)
    if color:
        body["hex_color"] = color if color.startswith("#") else f"#{color}"

    project = client._request("POST", "/projects", json_body=body)
    _print_json({"id": project.get("id"), "title": project.get("title")})


def _cmd_project_view(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List views (boards) for a project."""
    project = args.project if args.project else client.default_project
    proj = client.get_project(project)
    views = client.list_views(proj)
    if args.format == "human":
        if not views:
            print("No views found")
            return
        for v in views:
            print(f"id={v['id']} title='{v.get('title', '')}' kind={v.get('view_kind', '')} "
                  f"done_bucket={v.get('done_bucket_id')} "
                  f"default_bucket={v.get('default_bucket_id')}")
            if args.tasks:
                # Fetch buckets and their task counts
                try:
                    buckets = client.list_buckets(proj, v["id"])
                    for b in sorted(buckets, key=lambda x: x.get("position", 0)):
                        print(f" bucket={b['id']} '{b.get('title', '')}' tasks={len(b.get('tasks', []))}")
                except Exception:
                    pass # skip views that don't support buckets (list/gantt/table)
    else:
        _print_json(views)


# ------------------------------------------------------------------
# Labels
# ------------------------------------------------------------------

def _label_row(lab: dict) -> dict:
    return {
        "id": lab.get("id"),
        "title": lab.get("title", ""),
        "description": lab.get("description", ""),
        "hex_color": lab.get("hex_color", ""),
    }


def _cmd_label_list(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List all labels."""
    labels = client.list_labels()
    if args.format == "human":
        _print_table([_label_row(l) for l in labels], ["id", "title", "description", "hex_color"])
    else:
        _print_json([_label_row(l) for l in labels])


def _cmd_label_create(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Create a new label."""
    lab = client.create_label(args.title, args.description or "", args.color or "")
    _print_json(_label_row(lab))


def _cmd_label_get(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Get a single label by ID."""
    lab = client.get_label(args.id)
    _print_json(_label_row(lab))


def _cmd_label_update(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Update a label."""
    fields = {}
    if args.title is not None:
        fields["title"] = args.title
    if args.description is not None:
        fields["description"] = args.description
    if args.color is not None:
        fields["hex_color"] = args.color
    if not fields:
        print("Nothing to update (pass --title, --description, and/or --color)", file=sys.stderr)
        sys.exit(1)
    lab = client.update_label(args.id, **fields)
    _print_json(_label_row(lab))


def _cmd_label_delete(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Delete a label."""
    client.delete_label(args.id)
    print(f"Label {args.id} deleted")


def _cmd_task_labels(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List labels on a task."""
    labels = client.get_task_labels(args.id)
    if args.format == "human":
        if not labels:
            print("No labels")
            return
        _print_table([_label_row(l) for l in labels], ["id", "title", "description", "hex_color"])
    else:
        _print_json([_label_row(l) for l in labels])


def _cmd_task_label_add(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Attach a label to a task (by label id or title)."""
    lab = client.resolve_label(args.label)
    client.add_label_to_task(args.id, lab["id"])
    _print_json({"task_id": args.id, "label": _label_row(lab), "attached": True})


def _cmd_task_label_remove(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Detach a label from a task (by label id or title)."""
    lab = client.resolve_label(args.label)
    client.remove_label_from_task(args.id, lab["id"])
    _print_json({"task_id": args.id, "label": _label_row(lab), "removed": True})


def _cmd_bucket_list(client: VikunjaClient, args: argparse.Namespace) -> None:
    """List buckets in a project view, optionally with tasks."""
    project = args.project if args.project else client.default_project
    proj = client.get_project(project)
    view_id = args.view
    if view_id is None:
        # DEF-3: prefer the Kanban view like the task-side commands;
        # previously this took views[0] blindly and reported on whatever view
        # happened to be first.
        kanban_view, views = _find_kanban_view(client, proj)
        if not views:
            print("No views found for project", file=sys.stderr)
            sys.exit(1)
        if kanban_view:
            view_id = kanban_view["id"]
        else:
            view_id = views[0]["id"]
            print(
                f"Warning: no Kanban view found; using first view "
                f"{view_id} ('{views[0].get('title', '')}') — it may not be a "
                "Kanban view.",
                file=sys.stderr,
)

    buckets = client.list_buckets(proj, view_id)
    # list_buckets already returns tasks embedded (via buckets/tasks endpoint)
    # The --tasks flag is now a no-op (tasks are always included)
    # Kept for backward compatibility but removes the old broken list_bucket_tasks call
    if args.format == "human":
        print(f"Buckets in view {view_id} ({len(buckets)} total):")
        for b in sorted(buckets, key=lambda x: x.get("position", 0)):
            task_count = len(b.get("tasks", []))
            limit = b.get("limit", "")
            limit_str = f" limit={limit}" if limit else ""
            print(f" {b['id']}: '{b.get('title', '')}' tasks={task_count}{limit_str}")
            if args.tasks and b.get("tasks"):
                for t in b["tasks"]:
                    done_str = " [DONE]" if t["done"] else ""
                    print(f" - [{t['id']}] {t['title'][:40]}{done_str}")
    else:
        _print_json(buckets)


def _cmd_version(client: VikunjaClient, args: argparse.Namespace) -> None:
    """Print version information."""
    print(f"pyvikunja v{__version__}")


# ------------------------------------------------------------------
# Argument parser
# ------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with all subcommands."""
    parser = argparse.ArgumentParser(
        prog="pyvikunja",
        description="Vikunja task management CLI",
)
    parser.add_argument("--format", choices=["json", "human"], default="json", help="Output format (default: json)")
    parser.add_argument("--config", default=None, help="Config file path")
    parser.add_argument("--version", action="version", version=f"pyvikunja v{__version__}")

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # ---- version (subcommand) ----
    subparsers.add_parser("version", help="Print version")

    # ---- auth ----
    auth_parser = subparsers.add_parser("auth", help="Authentication commands")
    auth_parser.add_argument("--format", choices=["json", "human"], default="json")
    auth_sub = auth_parser.add_subparsers(dest="auth_command")
    test_cmd = auth_sub.add_parser("test", help="Test connectivity and auth")
    test_cmd.add_argument("--format", choices=["json", "human"], default="json")

    # ---- config ----
    config_parser = subparsers.add_parser("config", help="Show current configuration (masked)")
    config_parser.add_argument("subcommand", nargs="?", default=None, choices=["show"], help="Subcommand (default: show)")

    # ---- bucket (top-level) ----
    bucket_parser = subparsers.add_parser("bucket", help="Bucket / Kanban commands")
    bucket_parser.add_argument("--format", choices=["json", "human"], default="json")
    bucket_sub = bucket_parser.add_subparsers(dest="bucket_command")

    b_fmt = {"choices": ["json", "human"], "default": "json"}

    bl = bucket_sub.add_parser("list", help="List buckets in a project view")
    bl.add_argument("--format", **b_fmt)
    bl.add_argument("--project", "-p", default=None)
    bl.add_argument("--view", "-v", type=int, default=None,
                     help="View ID (uses the project's Kanban view if omitted)")
    bl.add_argument("--tasks", action="store_true", help="Show tasks in each bucket")

    # ---- label (top-level) ----
    label_parser = subparsers.add_parser("label", help="Label commands")
    label_parser.add_argument("--format", choices=["json", "human"], default="json")
    label_sub = label_parser.add_subparsers(dest="label_command")

    l_fmt = {"choices": ["json", "human"], "default": "json"}

    lab_list = label_sub.add_parser("list", help="List all labels")
    lab_list.add_argument("--format", **l_fmt)

    lab_create = label_sub.add_parser("create", help="Create a new label")
    lab_create.add_argument("--format", **l_fmt)
    lab_create.add_argument("--title", "-t", required=True)
    lab_create.add_argument("--description", "-d", default=None)
    lab_create.add_argument("--color", "-c", default=None,
                            help="Hex color, e.g. #ff5500 ('#' optional)")

    lab_get = label_sub.add_parser("get", help="Get a single label")
    lab_get.add_argument("--format", **l_fmt)
    lab_get.add_argument("id", type=int)

    lab_update = label_sub.add_parser("update", help="Update a label")
    lab_update.add_argument("--format", **l_fmt)
    lab_update.add_argument("id", type=int)
    lab_update.add_argument("--title", "-t", default=None)
    lab_update.add_argument("--description", "-d", default=None)
    lab_update.add_argument("--color", "-c", default=None)

    lab_delete = label_sub.add_parser("delete", help="Delete a label")
    lab_delete.add_argument("--format", **l_fmt)
    lab_delete.add_argument("id", type=int)

    # ---- project ----
    project_parser = subparsers.add_parser("project", help="Project commands")
    project_parser.add_argument("--format", choices=["json", "human"], default="json")
    proj_sub = project_parser.add_subparsers(dest="project_command")

    p_fmt = {"choices": ["json", "human"], "default": "json"}

    proj_list = proj_sub.add_parser("list", help="List all projects")
    proj_list.add_argument("--format", **p_fmt)

    proj_create = proj_sub.add_parser("create", help="Create a new project")
    proj_create.add_argument("--format", **p_fmt)
    proj_create.add_argument("--title", required=True)
    proj_create.add_argument("--description", default=None)
    proj_create.add_argument("--color", default=None)

    proj_view = proj_sub.add_parser("view", help="List views (boards) for a project")
    proj_view.add_argument("--project", "-p", default=None)
    proj_view.add_argument("--format", choices=["json", "human"], default="json")
    proj_view.add_argument("--tasks", action="store_true", help="Include tasks in each bucket")

    # ---- task ----
    task_parser = subparsers.add_parser("task", help="Task commands")
    task_parser.add_argument("--format", choices=["json", "human"], default="json")
    task_sub = task_parser.add_subparsers(dest="task_command")

    # Shared --format for all task sub-commands
    fmt = {"choices": ["json", "human"], "default": "json"}

    def add_cmd(name, help_text, args_fn=None):
        p = task_sub.add_parser(name, help=help_text)
        p.add_argument("--format", **fmt)
        if args_fn:
            args_fn(p)
        return p

    # task list
    add_cmd("list", "List tasks", lambda p: (
        p.add_argument("--project", "-p", default=None),
        p.add_argument("--done", default=None, choices=["true", "false"]),
        p.add_argument("--bucket", "-b", type=int, default=None,
                        help="Filter by bucket ID"),
        p.add_argument("--with-assignees", action="store_true",
                        help="Include assignees per task (N+1 per-task route; "
                             "expand=assignees is unsupported on this build)"),
))

    # task get
    add_cmd("get", "Get a single task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--expand", "-e", default=None,
                        help="Comma-separated expand fields (e.g. subtasks for relations)"),
        p.add_argument("--with-assignees", action="store_true",
                        help="Include assignees via the per-task assignees route "
                             "(expand=assignees is unsupported on this build)"),
))

    # task create
    add_cmd("create", "Create a new task", lambda p: (
        p.add_argument("--title", "-t", required=True),
        p.add_argument("--project", "-p", default=None),
        p.add_argument("--description", "-d", default=None),
        p.add_argument("--priority", "-P", type=int, default=None,
                       help="Priority 0-5 (0=unset, 1=low, 2=medium, 3=high, 4=urgent, 5=do-now)"),
        p.add_argument("--parent", type=int, default=None,
                     help="Set parent task ID (creates a subtask)"),
        p.add_argument("--bucket", "-b", type=int, default=None,
                        help="Assign task to a bucket (Kanban bucket ID)"),
        p.add_argument("--due-date", default=None),
        p.add_argument("--start-date", default=None),
        p.add_argument("--end-date", default=None),
))

    # task update
    add_cmd("update", "Update a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--project", "-p", default=None),
        p.add_argument("--description", "-d", default=None),
        p.add_argument("--done", action=BoolAction, nargs="?", const=True, default=None),
        p.add_argument("--priority", "-P", type=int, default=None,
                       help="Priority 0-5 (0=unset, 1=low, 2=medium, 3=high, 4=urgent, 5=do-now)"),
        p.add_argument("--title", default=None),
        p.add_argument("--due-date", default=None),
        p.add_argument("--start-date", default=None),
        p.add_argument("--end-date", default=None),
        p.add_argument("--parent", type=int, default=None,
                       help="Set parent task ID (adds a subtask relation)"),
        p.add_argument("--bucket", "-b", type=int, default=None,
                        help="Move task to a bucket (Kanban bucket ID)"),
))

    # task done / undone / delete
    for sub, desc in (("done", "Mark task as done"), ("undone", "Mark task as undone"), ("delete", "Delete a task")):
        add_cmd(sub, desc, lambda p: p.add_argument("id", type=int))

    # task comment
    add_cmd("comment", "Add a comment to a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--text", "-T", required=True),
))

    # task comments
    add_cmd("comments", "List comments on a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--last", type=int, default=None, metavar="N",
                       help="Return only the N newest comments (single desc request)"),
        p.add_argument("--order", choices=["asc", "desc"], default="asc",
                       help="Order by created (default asc; with --last, the "
                            "N newest in chronological order)"),
        p.add_argument("--since", default=None, metavar="ISO",
                       help="Keep only comments created at/after this ISO timestamp"),
        p.add_argument("--grep", default=None, metavar="TEXT",
                       help="Server-side text filter"),
))

    # task comment-edit
    add_cmd("comment-edit", "Edit an existing comment on a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("comment_id", type=int, help="Comment ID to edit"),
        p.add_argument("--text", "-T", required=True),
))

    # task comment-delete
    add_cmd("comment-delete", "Delete a comment from a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("comment_id", type=int, help="Comment ID to delete"),
))

    # task block / unblock
    for sub, desc in (("block", "Block a task"), ("unblock", "Remove a blocking relation")):
        add_cmd(sub, desc, lambda p: (
            p.add_argument("task_id", type=int),
            p.add_argument("--with", "-w", dest="with_id", type=int, required=True),
))

    # task relation-remove
    add_cmd("relation-remove", "Remove a task relation by type", lambda p: (
        p.add_argument("task_id", type=int),
        p.add_argument("--to", "-t", dest="with_id", type=int, required=True),
        p.add_argument("--kind", "-k", required=True,
                       choices=[
                           "subtask", "parenttask", "blocking", "blocked",
                           "related", "duplicateof", "duplicates",
                           "precedes", "follows", "copiedfrom", "copiedto",
                       ],
                       help="Relation kind to remove"),
))

    # task relates
    add_cmd("relates", "Add a relates-to relation", lambda p: (
        p.add_argument("task_id", type=int),
        p.add_argument("--to", "-t", dest="with_id", type=int, required=True),
        p.add_argument("--kind", default="related"),
))

    # task search
    add_cmd("search", "Search tasks by text", lambda p: (
        p.add_argument("query"),
        p.add_argument("--project", "-p", default=None),
))

    # task children
    add_cmd("children", "List open (uncompleted) tasks — all projects unless --project is given (not parent/child subtasks)", lambda p: p.add_argument("--project", "-p", default=None))

    # task bucket
    add_cmd("bucket", "Move a task between buckets (Kanban status tracking)", lambda p: (
        p.add_argument("task_id", type=int, nargs="?", default=None,
                        help="Task to move (required with --bucket; omit --bucket to list buckets)"),
        p.add_argument("--project", "-p", default=None),
        p.add_argument("--view", "-v", type=int, default=None,
                        help="View ID (uses the project's Kanban view if omitted)"),
        p.add_argument("--bucket", "-b", type=int, default=None,
                        help="Bucket ID (lists buckets if omitted)"),
))

    # task relations
    add_cmd("relations", "List relations (related tasks) for a task", lambda p: p.add_argument("id", type=int))

    # task labels / label-add / label-remove
    add_cmd("labels", "List labels on a task", lambda p: p.add_argument("id", type=int))
    add_cmd("label-add", "Attach a label to a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--label", "-l", required=True,
                       help="Label ID or title"),
))
    add_cmd("label-remove", "Detach a label from a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--label", "-l", required=True,
                       help="Label ID or title"),
))

    # task bucket-list
    add_cmd("bucket-list", "List buckets in a project view with tasks (for Kanban bucket management)", lambda p: (
        p.add_argument("--project", "-p", default=None),
        p.add_argument("--view", "-v", type=int, default=None,
                        help="Kanban view ID (auto-detected if omitted)"),
))


    # task assignees / assign / unassign / user
    add_cmd("assignees", "List assignees on a task", lambda p: p.add_argument("id", type=int))
    add_cmd("assign", "Assign a user to a task", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--to", "-t", required=True,
                       help="Username or user id (must be in the users cache)"),
))
    add_cmd("unassign", "Remove a user from a task's assignees", lambda p: (
        p.add_argument("id", type=int),
        p.add_argument("--to", "-t", required=True,
                       help="Username or user id (must be in the users cache)"),
))

    # ---- user ----
    user_parser = subparsers.add_parser("user", help="Cached user lookup (users.json)")
    user_parser.add_argument("--format", choices=["json", "human"], default="json")
    user_sub = user_parser.add_subparsers(dest="user_command")
    u_show = user_sub.add_parser("show", help="Show a cached user by username or id")
    u_show.add_argument("ref")
    u_show.add_argument("--format", choices=["json", "human"], default="json")

    return parser


def build_client(args: argparse.Namespace) -> VikunjaClient:
    """Build a VikunjaClient from the parsed arguments."""
    config_path = None
    if hasattr(args, "config") and args.config:
        config_path = args.config
    config = load_config(config_path)
    return VikunjaClient(
        base_url=config.get("base_url"),
        token=config.get("token"),
        username=config.get("username"),
        password=config.get("password"),
        default_project=config.get("default_project"),
        tls_verify=config.get("tls_verify", True),
        timeout=config.get("timeout"),
        web_url=config.get("web_url"),
)


# ------------------------------------------------------------------
# Command dispatch table
# ------------------------------------------------------------------

COMMANDS = {
    "auth": {
        "test": _cmd_auth_test,
    },
    "project": {
        "list": _cmd_project_list,
        "create": _cmd_project_create,
        "view": _cmd_project_view,
    },
    "bucket": {
        "list": _cmd_bucket_list,
    },
    "label": {
        "list": _cmd_label_list,
        "create": _cmd_label_create,
        "get": _cmd_label_get,
        "update": _cmd_label_update,
        "delete": _cmd_label_delete,
    },
    "task": {
        "list": _cmd_task_list,
        "get": _cmd_task_get,
        "relations": _cmd_task_relations,
        "bucket-list": _cmd_task_bucket_list,
        "create": _cmd_task_create,
        "update": _cmd_task_update,
        "delete": _cmd_task_delete,
        "done": _cmd_task_done,
        "undone": _cmd_task_undone,
        "comment": _cmd_task_comment,
        "comments": _cmd_task_comments,
        "comment-edit": _cmd_task_comment_edit,
        "comment-delete": _cmd_task_comment_delete,
        "block": _cmd_task_block,
        "unblock": _cmd_task_unblock,
        "relation-remove": _cmd_task_relation_remove,
        "relates": _cmd_task_relates,
        "search": _cmd_task_search,
        "children": _cmd_task_children,
        "bucket": _cmd_task_bucket,
        "labels": _cmd_task_labels,
        "label-add": _cmd_task_label_add,
        "label-remove": _cmd_task_label_remove,
        "assignees": _cmd_task_assignees,
        "assign": _cmd_task_assign,
        "unassign": _cmd_task_unassign,
    },
    "user": {
        "show": _cmd_user_show,
    },
}


def _dispatch(args: argparse.Namespace, client: VikunjaClient, parser) -> None:
    """Dispatch to the right subcommand handler."""
    handler_map = COMMANDS.get(args.command, {})

    if args.command == "version":
        _cmd_version(client, args)
        return
    if args.command == "config":
        _cmd_config_show(client, args)
        return

    sub_cmd = getattr(args, f"{args.command}_command", None)
    handler = handler_map.get(sub_cmd)
    if handler:
        handler(client, args)
    else:
        parser.parse_args([args.command, "--help"])


def main() -> None:
    """Main entry point."""
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        sys.exit(0)

    # 'test' and 'version' don't need a Vikunja client
    if args.command == "version":
        client = None # type: ignore
        try:
            _dispatch(args, client, parser)
        finally:
            pass
        return

    client = build_client(args)
    try:
        _dispatch(args, client, parser)
    except VikunjaAuthError as exc:
        print(f"Error: {exc.message}", file=sys.stderr)
        if exc.status_code == 401:
            print(
                " Make sure the token or username/password is correct in the config file.",
                file=sys.stderr,
)
        sys.exit(1)
    except VikunjaError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        client.close()


if __name__ == "__main__":
    main()
