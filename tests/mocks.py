"""Mock client for pyvikunja — mimics VikunjaClient with canned responses.

This module provides a MockClient class that replicates the VikunjaClient
interface using pre-defined canned responses instead of making network calls.
It is designed for unit tests that exercise the CLI and library logic without
needing a live Vikunja server.

Error simulation: pass simulate_error=("<endpoint>", status_code) to
raise VikunjaHTTPError / VikunjaAuthError for a specific method call.
"""

from __future__ import annotations

import copy
import json
import os
import time

from pyvikunja.client import (
    VikunjaAuthError,
    VikunjaClient,
    VikunjaError,
    VikunjaHTTPError,
)


# ======================================================================
# Augmentation helpers
# ======================================================================
# These functions add missing fields (max_permission) to canned fixture data
# so that all task/view responses have the same shape as real API responses.

_TASK_INDICATORS = {"done", "description", "priority", "reminders"}
_VIEW_INDICATOR = "view_kind"

def _augment_task_or_view(data):
    """In-place: add max_permission: 1 to all task/view dicts in loaded data.

    Detects tasks by the presence of task-specific fields and views by
    presence of view_kind, to avoid accidentally augmenting objects
    like projects or comments.
    """
    if isinstance(data, list):
        for item in data:
            if isinstance(item, dict):
                keys = set(item.keys())
                if _TASK_INDICATORS & keys or _VIEW_INDICATOR in keys:
                    item.setdefault("max_permission", 1)
    elif isinstance(data, dict):
        keys = set(data.keys())
        if _TASK_INDICATORS & keys or _VIEW_INDICATOR in keys:
            data.setdefault("max_permission", 1)
    return data


# ======================================================================
# Fixture-based canned response data
# ======================================================================
# All canned responses are loaded from real API responses recorded via
# record_fixtures.py. This ensures the mock mirrors the actual Vikunja
# API response shapes exactly.


def _load_fixture(name: str) -> dict | list:
    """Load a fixture JSON file from the fixtures directory."""
    fixture_path = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "fixtures", f"{name}.json"
)
    with open(fixture_path, "r", encoding="utf-8") as f:
        return json.load(f)


# Core endpoints
_CANNED_HEALTH = _load_fixture("health")
_CANNED_WHOAMI = _load_fixture("whoami")
_CANNED_PROJECTS = _load_fixture("projects")
_CANNED_VIEW = _load_fixture("view")
_CANNED_VIEWS = _load_fixture("views")
_CANNED_BUCKETS = _load_fixture("buckets")
_CANNED_TASK_LIST = _load_fixture("tasks")
_CANNED_TASK_GET = _load_fixture("task_by_id")
_CANNED_TASK_DIRECT = _load_fixture("task_direct")
_CANNED_CREATED_TASK = _load_fixture("create_task")
_CANNED_UPDATED_TASK = _load_fixture("task_update")
_CANNED_BUCKETS = _load_fixture("buckets")
_CANNED_TASK_LIST = _load_fixture("tasks")
_CANNED_TASK_GET = _load_fixture("task_by_id")
_CANNED_TASK_DIRECT = _load_fixture("task_direct")
_CANNED_CREATED_TASK = _load_fixture("create_task")
_CANNED_UPDATED_TASK = _load_fixture("task_update")
_CANNED_RELATIONS = _load_fixture("task_relations")
_CANNED_TASK_ASSIGNEES = _load_fixture("task_assignees")
_CANNED_BUCKET_WITH_TASKS = _load_fixture("bucket_with_tasks")
_CANNED_TASK_COMMENTS = _load_fixture("task_comments")

# Fallback canned comments (for tests that reference non-existent tasks)
_CANNED_COMMENTS = [
    {
        "id": 5001,
        "comment": "First comment",
        "created": "2026-08-28T10:00:00Z",
        "updated": "2026-08-28T10:00:00Z",
        "created_by": {"id": 1, "username": "admin"},
    },
    {
        "id": 5002,
        "comment": "Second comment",
        "created": "2026-08-29T09:00:00Z",
        "updated": "2026-08-29T09:00:00Z",
        "created_by": {"id": 1, "username": "admin"},
    },
]

# Construct a proper relations dict from the task_relations fixture
# (fixture has related_tasks at top level, but mock expects relation-kind keys)
_fixture_relations_raw = _load_fixture("task_relations")
_fixture_rt = _fixture_relations_raw.get("related_tasks", {})
_CANNED_RELATIONS = {
    kind: [] for kind in (
        "blocking", "blocked", "related", "duplicateof", "duplicates",
        "precedes", "follows", "copiedfrom", "copiedto",
)
}
# Populate any relation kinds that have data in the fixture
for kind, items in _fixture_rt.items():
    if isinstance(items, list):
        _CANNED_RELATIONS[kind] = items

# Augment all task/fixtures with max_permission (real Vikunja field)
for _name, _varname in [
    ("_CANNED_VIEW", "_CANNED_VIEW"),
    ("_CANNED_VIEWS", "_CANNED_VIEWS"),
    ("_CANNED_TASK_LIST", "_CANNED_TASK_LIST"),
    ("_CANNED_TASK_GET", "_CANNED_TASK_GET"),
    ("_CANNED_TASK_DIRECT", "_CANNED_TASK_DIRECT"),
    ("_CANNED_CREATED_TASK", "_CANNED_CREATED_TASK"),
    ("_CANNED_UPDATED_TASK", "_CANNED_UPDATED_TASK"),
    ("_CANNED_RELATIONS", "_CANNED_RELATIONS"),
]:
    globals()[_varname] = _augment_task_or_view(globals()[_name])

# Mapping from task id to canned task data for lookups
_CANNED_TASKS_BY_ID = {t["id"]: t for t in _CANNED_TASK_LIST}


# ======================================================================
# Back-compat ID mapping: old test IDs → real fixture IDs
#
# The tests were written for hardcoded IDs. These maps translate
# them to the corresponding real fixture data so tests keep passing.
# ======================================================================

# Old view IDs → real fixture view IDs
_VIEW_ID_MAP = {100: 4} # old "100" was the Kanban view
# Old bucket IDs → real fixture bucket IDs
_BUCKET_ID_MAP = {100: 1, 101: 2, 102: 3} # To-Do, Doing, Done
# Old task IDs → real fixture task IDs (first task for missing IDs)
_TASK_ID_MAP = {1001: 1625, 1002: 1626, 1003: 1627, 1004: 1628}


def _map_task_id(task_id: int) -> int:
    """Map old test task IDs to real fixture IDs if needed."""
    return _TASK_ID_MAP.get(task_id, task_id)


def _map_view_id(view_id: int) -> int:
    """Map old test view IDs to real fixture IDs if needed."""
    return _VIEW_ID_MAP.get(view_id, view_id)


def _map_bucket_id(bucket_id: int) -> int:
    """Map old test bucket IDs to real fixture IDs if needed."""
    return _BUCKET_ID_MAP.get(bucket_id, bucket_id)


# ======================================================================
# MockClient
# ======================================================================

class MockClient:
    """A mock VikunjaClient that returns canned data without network calls.

    Use `simulate_error` to inject failures:
        client = MockClient()
        client.simulate_error("list_projects", 401)
        client.list_projects() # raises VikunjaAuthError

    This class intentionally does NOT inherit from VikunjaClient — it
    implements the same public methods so that tests can swap a real
    client for a mock without changing the call site.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:3456/api/v2",
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        default_project: str = "Inbox",
        web_url: str | None = None,
):
        self.base_url = base_url.rstrip("/")
        import re as _re

        self.web_url = (
            web_url.rstrip("/")
            if web_url
            else _re.sub(r"/api/v\d+$", "", self.base_url)
)
        self.token = token
        self.username = username
        self.password = password
        self.default_project = default_project
        self._jwt: str | None = "mock-jwt-token"
        self._jwt_expires: float = time.time() + 8 * 3600
        self._jwt_username: str = "admin"
        self._simulate: dict[str, int] = {}
        # Track auto-increment task IDs
        self._next_id: int = 3000
        # Track auto-increment comment IDs
        self._next_comment_id: int = 9000
        # Store created/updated task state
        self._tasks: dict[int, dict] = {}
        self._comments: dict[int, list[dict]] = {}
        # Track relations: task_id -> list of {other_task_id, relation_kind}
        self._relations: dict[int, list[dict]] = {}
        # Label state: label_id -> label dict; task_id -> ordered label ids
        self._labels: dict[int, dict] = {}
        self._task_labels: dict[int, list[int]] = {}
        self._next_label_id: int = 100
        # Assignee state: task_id -> list of user dicts (live shape: id, name,
        # username, bot_owner_id). All tasks start unassigned; contract tests
        # compare against the recorded _CANNED_TASK_ASSIGNEES fixture shape.
        self._assignees: dict[int, list[dict]] = {}

    # ------------------------------------------------------------------
    # Link helpers (mirror pyvikunja.client.VikunjaClient)
    # ------------------------------------------------------------------

    def task_url(self, task_id):
        return f"{self.web_url}/tasks/{task_id}"

    def project_url(self, project_id, view=None):
        url = f"{self.web_url}/projects/{project_id}"
        if view:
            url = f"{url}/{view.lstrip('/')}"
        return url

    # ------------------------------------------------------------------
    # Error simulation
    # ------------------------------------------------------------------

    def simulate_error(self, method_name: str, status_code: int) -> None:
        """Inject an HTTP error for a specific method call.

        Args:
            method_name: Name of the method to simulate on (e.g. "list_projects").
            status_code: HTTP status code to return (e.g. 401, 404, 422).
        """
        self._simulate[method_name] = status_code

    def clear_errors(self) -> None:
        """Clear all injected error simulations."""
        self._simulate.clear()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _check_simulate(self, method_name: str) -> None:
        """Raise the appropriate exception if an error was injected."""
        code = self._simulate.get(method_name)
        if code is not None:
            self._error_handler(code, {"detail": f"Mock error {code}"})

    def _error_handler(self, status_code: int, body: dict | None = None) -> None:
        """Raise the correct exception type for a given status code."""
        data = body or {}
        msg = data.get("detail", data.get("title", f"HTTP {status_code}"))
        if status_code in (401, 403):
            raise VikunjaAuthError(status_code, msg, data)
        raise VikunjaHTTPError(status_code, msg, data)

    def _get_auth_header(self) -> dict[str, str]:
        """Return a canned Authorization header.

        Mirrors VikunjaClient._get_auth_header precedence:
        explicit token > cached JWT > username/password > error.
        """
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}
        if self._jwt and time.time() < self._jwt_expires:
            return {"Authorization": f"Bearer {self._jwt}"}
        # If username/password configured, simulate a login-like flow
        if self.username and self.password:
            return {"Authorization": "Bearer mock-jwt-token-from-password"}
        raise VikunjaAuthError(401, "No authentication configured")

    def _get_relations_for_task(self, task_id: int) -> dict:
        """Build a relations dict from tracked relations for this task."""
        relations: dict[str, list] = {
            kind: [] for kind in (
                "subtask", "parenttask",
                "blocking", "blocked", "related", "duplicateof",
                "duplicates", "precedes", "follows", "copiedfrom",
                "copiedto",
)
        }
        for rel in self._relations.get(task_id, []):
            kind = rel["relation_kind"]
            if kind in relations:
                relations[kind].append(
                    {"id": rel["other_task_id"],
                     "title": f"Task {rel['other_task_id']}",
                     "done": False},
)
        # Also add inverse relations (if A blocks B, B appears in A's "blocked")
        for owner_id, owner_rels in self._relations.items():
            if owner_id == task_id:
                continue
            for rel in owner_rels:
                if rel["other_task_id"] == task_id:
                    kind = rel["relation_kind"]
                    if kind == "blocking":
                        inv = "blocked"
                    elif kind == "blocked":
                        inv = "blocking"
                    elif kind == "precedes":
                        inv = "follows"
                    elif kind == "follows":
                        inv = "precedes"
                    elif kind == "subtask":
                        inv = "parenttask"
                    elif kind == "parenttask":
                        inv = "subtask"
                    else:
                        inv = kind # related/duplicateof/etc are symmetric
                    if inv in relations:
                        relations[inv].append(
                            {"id": owner_id,
                             "title": f"Task {owner_id}",
                             "done": False},
)
        return relations

    def _json_list(self, result: dict) -> list:
        """Extract the items list from a paginated response."""
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            return result.get("items", [])
        return []

    def _clone(self, data: dict) -> dict:
        """Return a deep copy to prevent test mutation."""
        return copy.deepcopy(data)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def list_projects(self) -> list[dict]:
        """Return canned project list."""
        self._check_simulate("list_projects")
        return [self._clone(p) for p in _CANNED_PROJECTS]

    def get_project(self, name_or_id: str) -> dict:
        """Return a canned project by name or integer id."""
        self._check_simulate("get_project")
        for p in _CANNED_PROJECTS:
            title = p.get("title") or ""
            if title.lower() == str(name_or_id).lower():
                return self._clone(p)
            try:
                if str(p.get("id", "")) == str(name_or_id):
                    return self._clone(p)
            except (ValueError, TypeError):
                continue
        raise VikunjaError(f"Project not found: {name_or_id}")

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def _fetch_project_tasks(
        self,
        pid: int,
        per_page: int = 100,
        expand: list[str] | None = None,
) -> list[dict]:
        """Return a canned list of tasks for the given project id."""
        self._check_simulate("_fetch_project_tasks")
        tasks = [self._clone(t) for t in _CANNED_TASK_LIST if t.get("project_id") == pid]
        # Populate related_tasks if expand includes "subtasks"
        if expand and "subtasks" in expand:
            for t in tasks:
                t["related_tasks"] = self._get_relations_for_task(t["id"])
        return tasks

    def _resolve_project_id(self, project) -> tuple[int, bool]:
        """Resolve project to (id, is_dict)."""
        if isinstance(project, dict):
            return project["id"], True
        proj = self.get_project(project)
        return proj["id"], False

    def list_tasks(
        self,
        project=None,
        per_page: int = 100,
        expand: list[str] | None = None,
) -> list[dict]:
        """Return canned task list, augmented with user-created tasks."""
        self._check_simulate("list_tasks")
        if project is None:
            all_tasks: list[dict] = []
            for proj in _CANNED_PROJECTS:
                if proj.get("is_archived"):
                    continue
                all_tasks.extend(
                    self._fetch_project_tasks(proj["id"], per_page, expand),
)
            # Include user-created tasks
            for task in self._tasks.values():
                pid = task.get("project_id")
                if pid is not None:
                    all_tasks.append(self._clone(task))
            return all_tasks

        pid, _ = self._resolve_project_id(project)
        tasks = self._fetch_project_tasks(pid, per_page, expand)
        # Include user-created tasks for this project
        for task in self._tasks.values():
            if task.get("project_id") == pid:
                tasks.append(self._clone(task))
        return tasks

    def get_task(self, caller_id: int, expand: list[str] | None = None) -> dict:
        """Get a canned task by ID."""
        self._check_simulate("get_task")
        # Map old test IDs to real fixture IDs
        task_id = _map_task_id(caller_id)
        # Check user-created tasks first
        if task_id in self._tasks:
            task = self._clone(self._tasks[task_id])
        else:
            for t in _CANNED_TASK_LIST:
                if t["id"] == task_id:
                    task = self._clone(t)
                    break
            else:
                raise VikunjaError(f"Task {task_id} not found")
        # Preserve caller's original ID in response for backward compat
        if "id" not in _TASK_ID_MAP.values() or caller_id in _TASK_ID_MAP:
            task["id"] = caller_id

        if expand:
            if "subtasks" in expand:
                task["related_tasks"] = self._get_relations_for_task(task_id)
            if "buckets" in expand:
                task["buckets"] = []
        return task

    def create_task(
        self,
        project,
        title: str,
        **kwargs,
) -> dict:
        """Return a canned created task response."""
        self._check_simulate("create_task")
        task = self._clone(_CANNED_CREATED_TASK)
        task["id"] = self._next_id
        self._next_id += 1
        task["title"] = title
        task["description"] = kwargs.get("description", "")
        if "Priority" in kwargs:
            task["priority"] = kwargs["Priority"]
        if "due_date" in kwargs:
            task["due_date"] = kwargs["due_date"]
            # Convert plain date to ISO if needed
            val = task["due_date"]
            if isinstance(val, str) and "T" not in val:
                task["due_date"] = f"{val}T00:00:00Z"
        if "start_date" in kwargs:
            task["start_date"] = kwargs["start_date"]
        if "end_date" in kwargs:
            task["end_date"] = kwargs["end_date"]
        if isinstance(project, dict):
            task["project_id"] = project["id"]
        elif isinstance(project, (int, float)):
            task["project_id"] = int(project)
        else:
            proj = self.get_project(project)
            task["project_id"] = proj["id"]
        self._tasks[task["id"]] = self._clone(task)
        return task

    def update_task(self, task_id: int, **fields) -> dict:
        """Return an updated task response."""
        self._check_simulate("update_task")
        task_id = _map_task_id(task_id)
        # Check if task exists (user-created or canned)
        if task_id in self._tasks:
            task = self._tasks[task_id]
        else:
            for t in _CANNED_TASK_LIST:
                if t["id"] == task_id:
                    task = self._clone(t)
                    self._tasks[task_id] = task
                    break
            else:
                raise VikunjaError(f"Task {task_id} not found")

        for date_field in ("due_date", "start_date", "end_date"):
            val = fields.pop(date_field, None)
            if val is None:
                continue
            if val == "":
                # Real client translates clear → zero date (verified live).
                val = "0001-01-01T00:00:00Z"
            if isinstance(val, str) and "T" not in val:
                val = f"{val}T00:00:00Z"
            fields[date_field] = val

        # Normalize field name keys to match canned task field names
        normalized_fields = {}
        for k, v in fields.items():
            # "Priority" -> "priority" (Vikunja API uses these capitalizations)
            field_map = {
                "Priority": "priority",
                "description": "description",
                "title": "title",
                "done": "done",
            }
            normalized_key = field_map.get(k, k)
            normalized_fields[normalized_key] = v

        task.update(normalized_fields)
        task["updated"] = "2026-08-29T17:00:00Z"
        self._tasks[task_id] = self._clone(task)
        return task

    def delete_task(self, task_id: int) -> None:
        """Confirm task deletion (no-op mock)."""
        self._check_simulate("delete_task")
        # Remove from user-created tasks if present
        self._tasks.pop(task_id, None)

    def set_done(self, task_id: int, done: bool) -> dict:
        """Set done status and return canned response."""
        self._check_simulate("set_done")
        task = self.update_task(task_id, done=done)
        return task

    # ------------------------------------------------------------------
    # Views & Buckets
    # ------------------------------------------------------------------

    def list_views(self, project) -> list[dict]:
        """Return canned views."""
        self._check_simulate("list_views")
        pid, is_dict = self._resolve_project_id(project)
        # Only return views for the requested project
        result = [self._clone(v) for v in _CANNED_VIEWS if v.get("project_id") == pid]
        return result

    def _find_kanban_view(self, pid, view_id):
        """Find a kanban view by ID, checking both real and mapped IDs."""
        # Try the view_id as-is first, then check mapped IDs
        seen = set()
        candidates = [view_id]
        for old, real in _VIEW_ID_MAP.items():
            if view_id == real and old not in seen:
                candidates.append(old)
                seen.add(old)
            elif view_id == old and real not in seen:
                candidates.append(real)
                seen.add(real)
        for v in _CANNED_VIEWS:
            if v.get("project_id") != pid:
                continue
            if v.get("id") in seen or v.get("id") == view_id:
                if v.get("view_kind") == "kanban":
                    return v
            elif v.get("id") in _VIEW_ID_MAP.values() or v.get("id") == view_id:
                if v.get("view_kind") == "kanban":
                    # Check if the candidate IDs map to this view
                    for old in candidates:
                        if old in _VIEW_ID_MAP and _VIEW_ID_MAP[old] == v["id"]:
                            return v
        return None

    def _find_bucket(self, buckets, bucket_id):
        """Find a bucket by ID, checking both real and mapped IDs."""
        candidates = {bucket_id}
        for old, real in _BUCKET_ID_MAP.items():
            if bucket_id == real:
                candidates.add(old)
            elif bucket_id == old:
                candidates.add(real)
        for b in buckets:
            if b["id"] in candidates:
                return b
        return None

    def get_view(self, project, view_id: int) -> dict:
        """Return a canned view."""
        self._check_simulate("get_view")
        pid, _ = self._resolve_project_id(project)
        for v in _CANNED_VIEWS:
            if v.get("project_id") != pid:
                continue
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            real_view_id = _map_view_id(view_id)
            if v_id == real_view_id or v["id"] == view_id:
                result = self._clone(v)
                # Preserve the caller's view_id in the response
                if "id" not in _VIEW_ID_MAP.values() or view_id in _VIEW_ID_MAP:
                    result["id"] = view_id
                return result
        raise VikunjaError(f"View {view_id} not found in project {pid}")

    def list_buckets(self, project, view_id: int) -> list[dict]:
        """Return canned buckets with embedded tasks."""
        self._check_simulate("list_buckets")
        pid, _ = self._resolve_project_id(project)
        # Map old view IDs to real ones
        real_view_id = _map_view_id(view_id)
        # Check if this is a kanban view
        is_kanban = False
        for v in _CANNED_VIEWS:
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            if v.get("project_id") == pid and (v_id == real_view_id or v["id"] == view_id):
                is_kanban = v.get("view_kind") == "kanban"
                break
        if not is_kanban:
            raise VikunjaError(f"View {view_id} is not a kanban view")

        result = []
        for b in _CANNED_BUCKETS:
            bucket = self._clone(b)
            if "tasks" not in bucket:
                bucket["tasks"] = []
            result.append(bucket)
        return result

    def get_bucket(
        self, project, view_id: int, bucket_id: int,
) -> dict:
        """Return a canned bucket by id."""
        self._check_simulate("get_bucket")
        pid, _ = self._resolve_project_id(project)
        real_view_id = _map_view_id(view_id)
        real_bucket_id = _map_bucket_id(bucket_id)
        is_kanban = False
        for v in _CANNED_VIEWS:
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            if v.get("project_id") == pid and (v_id == real_view_id or v["id"] == view_id):
                is_kanban = v.get("view_kind") == "kanban"
                break
        if not is_kanban:
            raise VikunjaError(f"View {view_id} is not a kanban view")

        for b in _CANNED_BUCKETS:
            b_id = _BUCKET_ID_MAP.get(b["id"], b["id"])
            if b_id == real_bucket_id or b["id"] == bucket_id:
                bucket = self._clone(b)
                if "tasks" not in bucket:
                    bucket["tasks"] = []
                # Preserve the caller's bucket_id in the response
                if bucket["id"] != bucket_id:
                    bucket["id"] = bucket_id
                return bucket
        raise VikunjaError(f"Bucket {bucket_id} not found in view {view_id}")

    def list_bucket_tasks(
        self, project, view_id: int, bucket_id: int,
) -> list[dict]:
        """Return canned tasks in a specific bucket."""
        self._check_simulate("list_bucket_tasks")
        pid, _ = self._resolve_project_id(project)
        real_view_id = _map_view_id(view_id)
        real_bucket_id = _map_bucket_id(bucket_id)
        is_kanban = False
        for v in _CANNED_VIEWS:
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            if v.get("project_id") == pid and (v_id == real_view_id or v["id"] == view_id):
                is_kanban = v.get("view_kind") == "kanban"
                break
        if not is_kanban:
            return []

        for b in _CANNED_BUCKETS:
            b_id = _BUCKET_ID_MAP.get(b["id"], b["id"])
            if b_id == real_bucket_id or b["id"] == bucket_id:
                return [self._clone(t) for t in b.get("tasks", [])]
        return []

    def move_task(self, project, view_id: int, bucket_id: int, task_id: int) -> dict:
        """Return canned task move result."""
        self._check_simulate("move_task")
        pid, _ = self._resolve_project_id(project)
        real_view_id = _map_view_id(view_id)
        real_bucket_id = _map_bucket_id(bucket_id)
        real_task_id = _map_task_id(task_id)
        is_kanban = False
        for v in _CANNED_VIEWS:
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            if v.get("project_id") == pid and (v_id == real_view_id or v["id"] == view_id):
                is_kanban = v.get("view_kind") == "kanban"
                break
        if not is_kanban:
            raise VikunjaError(f"View {view_id} is not a kanban view")

        # Find the task
        task = None
        for t in _CANNED_TASK_LIST:
            if t["id"] == real_task_id:
                task = self._clone(t)
                break
        if not task:
            for t in self._tasks.values():
                if t["id"] == real_task_id:
                    task = self._clone(t)
                    break
        if not task:
            raise VikunjaError(f"Task {task_id} not found")

        # Check if moving to done bucket
        done_bucket_id = 0
        for v in _CANNED_VIEWS:
            v_id = _VIEW_ID_MAP.get(v["id"], v["id"])
            if v.get("project_id") == pid and (v_id == real_view_id or v["id"] == view_id):
                done_bucket_id = v.get("done_bucket_id", 0)
                break

        result = {
            "task": task,
            "bucket_id": bucket_id,
            "project_id": pid,
        }
        real_done_id = _BUCKET_ID_MAP.get(done_bucket_id, done_bucket_id)
        if real_done_id and real_bucket_id == real_done_id:
            result["task"]["done"] = True
        else:
            result["task"]["done"] = False

        result["task"]["bucket_id"] = bucket_id
        return result

    # ------------------------------------------------------------------
    # Relations
    # ------------------------------------------------------------------

    def add_relation(
        self,
        task_id: int,
        other_task_id: int,
        relation_kind: str,
) -> dict:
        """Add a relation between tasks (tracked for get_task expand)."""
        self._check_simulate("add_relation")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        relation = {
            "id": 3000,
            "task_id": task_id,
            "other_task_id": other_task_id,
            "relation_kind": relation_kind,
            "created": now,
        }
        self._relations.setdefault(task_id, []).append(relation)
        return relation

    def remove_relation(
        self,
        task_id: int,
        other_task_id: int,
        relation_kind: str,
) -> None:
        """Confirm relation removal (no-op mock)."""
        self._check_simulate("remove_relation")

    def list_relations(self, task_id: int) -> dict:
        """Return tracked relations for a task."""
        self._check_simulate("list_relations")
        return self._get_relations_for_task(task_id)

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Labels
    # ------------------------------------------------------------------

    def list_labels(self) -> list[dict]:
        """Return canned + user-created labels."""
        self._check_simulate("list_labels")
        return [self._clone(l) for l in self._labels.values()]

    def create_label(
        self,
        title: str,
        description: str = "",
        hex_color: str = "",
) -> dict:
        """Create a label in mock state."""
        self._check_simulate("create_label")
        if hex_color and not hex_color.startswith("#"):
            hex_color = f"#{hex_color}"
        label = {
            "id": self._next_label_id,
            "title": title,
            "description": description,
            "hex_color": hex_color,
            "created": "2026-08-30T10:00:00Z",
            "updated": "2026-08-30T10:00:00Z",
        }
        self._next_label_id += 1
        self._labels[label["id"]] = self._clone(label)
        return label

    def get_label(self, label_id: int) -> dict:
        """Return a label by ID."""
        self._check_simulate("get_label")
        if label_id in self._labels:
            return self._clone(self._labels[label_id])
        raise VikunjaError(f"Label {label_id} not found")

    def update_label(self, label_id: int, **fields) -> dict:
        """Update a label in mock state."""
        self._check_simulate("update_label")
        if label_id not in self._labels:
            raise VikunjaError(f"Label {label_id} not found")
        if fields.get("hex_color") and not fields["hex_color"].startswith("#"):
            fields["hex_color"] = f"#{fields['hex_color']}"
        self._labels[label_id].update(fields)
        return self._clone(self._labels[label_id])

    def delete_label(self, label_id: int) -> None:
        """Delete a label and detach it from all tasks."""
        self._check_simulate("delete_label")
        self._labels.pop(label_id, None)
        for tids in self._task_labels.values():
            if label_id in tids:
                tids.remove(label_id)

    def get_task_labels(self, task_id: int) -> list[dict]:
        """Return labels attached to a task."""
        self._check_simulate("get_task_labels")
        return [
            self._clone(self._labels[lid])
            for lid in self._task_labels.get(task_id, [])
            if lid in self._labels
        ]

    def add_label_to_task(self, task_id: int, label_id: int) -> dict:
        """Attach a label to a task (idempotent)."""
        self._check_simulate("add_label_to_task")
        if label_id not in self._labels:
            raise VikunjaError(f"Label {label_id} not found")
        tids = self._task_labels.setdefault(task_id, [])
        if label_id not in tids:
            tids.append(label_id)
        return {"task_id": task_id, "label_id": label_id}

    def remove_label_from_task(self, task_id: int, label_id: int) -> None:
        """Detach a label from a task."""
        self._check_simulate("remove_label_from_task")
        tids = self._task_labels.get(task_id, [])
        if label_id in tids:
            tids.remove(label_id)

    def set_task_labels_bulk(self, task_id: int, label_ids: list[int]) -> list[dict]:
        """Replace the full label set on a task."""
        self._check_simulate("set_task_labels_bulk")
        known = set(self._labels)
        missing = [lid for lid in label_ids if lid not in known]
        if missing:
            raise VikunjaError(f"Label(s) not found: {missing}")
        self._task_labels[task_id] = list(label_ids)
        return self.get_task_labels(task_id)

    def get_label_by_title(self, title: str) -> dict | None:
        """Return a label by exact (case-insensitive) title, or None."""
        self._check_simulate("get_label_by_title")
        for lab in self._labels.values():
            if (lab.get("title") or "").lower() == str(title).lower():
                return self._clone(lab)
        return None

    def resolve_label(self, id_or_title) -> dict:
        """Resolve a label by integer id or title."""
        self._check_simulate("resolve_label")
        try:
            return self.get_label(int(id_or_title))
        except (ValueError, TypeError):
            pass
        lab = self.get_label_by_title(id_or_title)
        if lab is None:
            raise VikunjaError(f"Label not found: {id_or_title}")
        return lab

    def add_comment(self, task_id: int, comment: str) -> dict:
        """Return canned comment creation result."""
        self._check_simulate("add_comment")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cid = self._next_comment_id
        self._next_comment_id += 1
        result = {
            "id": cid,
            "comment": comment,
            "created": now,
            "updated": now,
            "created_by": {"id": 1, "username": "admin"},
        }
        self._comments.setdefault(task_id, []).append(result)
        return result

    def list_comments(self, task_id: int, per_page: int = 100,
                      page: int | None = None,
                      order: str = "asc", search: str | None = None) -> list[dict]:
        """Return canned comments, emulating the server's order_by / s /
        page params (mock parity with the real server).

        Ordering key is (created, id) — same as the server's created
        ordering with id tie-break; canned comments all carry created.
        """
        self._check_simulate("list_comments")
        if order not in ("asc", "desc"):
            raise VikunjaError(f"Invalid comment order {order!r}: use 'asc' or 'desc'")
        items = [self._clone(c) for c in self._comments.get(task_id, _CANNED_COMMENTS)]
        if search:
            items = [c for c in items if search in (c.get("comment") or "")]
        items.sort(key=lambda c: (c.get("created") or "", c.get("id") or 0),
                   reverse=(order == "desc"))
        if page is not None:
            size = min(per_page, 1000)
            start = (max(page, 1) - 1) * size
            return items[start:start + size]
        return items

    def latest_comments(self, task_id: int, n: int) -> list[dict]:
        """N newest comments, newest first (real-client parity: ONE desc
        request server-side; the mock slices the sorted canned list)."""
        self._check_simulate("list_comments")
        if n <= 0:
            return []
        items = [self._clone(c) for c in self._comments.get(task_id, _CANNED_COMMENTS)]
        items.sort(key=lambda c: (c.get("created") or "", c.get("id") or 0),
                   reverse=True)
        return items[:n]

    def update_comment(self, task_id: int, comment_id: int, comment: str) -> dict:
        """Edit a tracked comment; raises VikunjaHTTPError(404) if unknown."""
        self._check_simulate("update_comment")
        for c in self._comments.get(task_id, []):
            if c["id"] == comment_id:
                c["comment"] = comment
                c["updated"] = "2026-09-09T12:00:00Z"
                return self._clone(c)
        raise VikunjaHTTPError(404, "Comment not found", {"detail": "Comment does not exist"})

    def delete_comment(self, task_id: int, comment_id: int) -> None:
        """Delete a tracked comment; raises VikunjaHTTPError(404) if unknown."""
        self._check_simulate("delete_comment")
        comments = self._comments.get(task_id, [])
        for i, c in enumerate(comments):
            if c["id"] == comment_id:
                comments.pop(i)
                return
        raise VikunjaHTTPError(404, "Comment not found", {"detail": "Comment does not exist"})

    # ------------------------------------------------------------------
    # Assignees (routes verified live 2026-09-29; see client.py)
    # ------------------------------------------------------------------

    # Known user directory for the mock (mirrors the live instance).
    _MOCK_USERS = {
        1: {"id": 1, "name": "Test User", "username": "testuser", "bot_owner_id": None},
        2: {"id": 2, "name": "Test Bot", "username": "testbot", "bot_owner_id": 1},
    }

    def list_task_assignees(self, task_id: int) -> list[dict]:
        """Return tracked assignee user dicts for a task."""
        self._check_simulate("list_task_assignees")
        task_id = _map_task_id(task_id)
        if task_id not in self._assignees:
            self._assignees[task_id] = []
        return [self._clone(u) for u in self._assignees[task_id]]

    def add_assignee(self, task_id: int, user_id: int) -> dict:
        """Attach one assignee incrementally (POST semantics)."""
        self._check_simulate("add_assignee")
        task_id = _map_task_id(task_id)
        user = self._MOCK_USERS.get(int(user_id))
        if user is None:
            raise VikunjaHTTPError(404, "user does not exist", {"detail": "user does not exist"})
        current = self._assignees.setdefault(task_id, [])
        if not any(u["id"] == user["id"] for u in current):
            current.append(self._clone(user))
        return {"items": [self._clone(u) for u in current]}

    def remove_assignee(self, task_id: int, user_id: int) -> None:
        """Detach one assignee; idempotent no-op when not assigned."""
        self._check_simulate("remove_assignee")
        task_id = _map_task_id(task_id)
        current = self._assignees.setdefault(task_id, [])
        self._assignees[task_id] = [u for u in current if u["id"] != int(user_id)]

    def set_assignees(self, task_id: int, user_ids: list[int]) -> dict:
        """REPLACE the whole assignee set (PATCH /tasks/{id} semantics)."""
        self._check_simulate("set_assignees")
        task_id = _map_task_id(task_id)
        users = []
        for uid in user_ids:
            user = self._MOCK_USERS.get(int(uid))
            if user is None:
                raise VikunjaHTTPError(404, "user does not exist", {"detail": "user does not exist"})
            if not any(u["id"] == user["id"] for u in users):
                users.append(self._clone(user))
        self._assignees[task_id] = users
        return {"assignees": [self._clone(u) for u in users]}

    def resolve_user_ref(self, username_or_id) -> dict:
        """Resolve against the mock user directory (mirrors real cache lookup)."""
        self._check_simulate("resolve_user_ref")
        key = str(username_or_id)
        for uid, user in self._MOCK_USERS.items():
            if key == user["username"] or key == str(uid):
                kind = "bot" if user.get("bot_owner_id") is not None else "human"
                return {"username": user["username"], "id": uid, "kind": kind}
        raise VikunjaError(f"User not in cache: {username_or_id}")

    def task_has_human_assignee(self, task_id: int) -> bool:
        """Classify tracked assignees: any non-bot (or unknown) ⇒ True."""
        self._check_simulate("task_has_human_assignee")
        assignees = self.list_task_assignees(task_id)
        if not assignees:
            return False
        for u in assignees:
            if u.get("bot_owner_id") is None:
                return True
        return False

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    def test_connection(self) -> dict:
        """Test connectivity with canned health response."""
        self._check_simulate("test_connection")
        projects_list = [
            {"id": p["id"], "title": p["title"]} for p in _CANNED_PROJECTS
        ]
        return {
            "health": "OK",
            "projects_count": len(_CANNED_PROJECTS),
            "projects": projects_list,
            "authenticated": True,
        }

    def whoami(self) -> dict:
        """Return canned user info."""
        self._check_simulate("whoami")
        return self._clone(_CANNED_WHOAMI)

    def close(self):
        """No-op close."""
        pass

    # ------------------------------------------------------------------
    # Internal (kept for compatibility with VikunjaClient methods used
    # by tests — do NOT rely on these being called in normal use)
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: dict | None = None,
) -> dict | list | None:
        """Internal helper — not fully mocked. Raise for unknown paths."""
        self._check_simulate("_request")
        raise NotImplementedError(
            f"_request is not implemented for MockClient. "
            f"Use public methods like list_projects, create_task, etc."
)

    def _login(self) -> None:
        """Simulate login (no-op)."""
        pass
