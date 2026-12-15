"""Core Vikunja v2 API client."""

from __future__ import annotations

import argparse
import base64
import json
import time
import urllib.parse

import requests
import urllib3


def _to_iso_datetime(date_str: str) -> str:
    """Normalize a date/datetime input to the ISO-8601 ``Z`` form Vikunja wants.

    Accepted inputs (live-verified rules, 2026-09-29):
      * ``YYYY-MM-DD`` → ``YYYY-MM-DDT00:00:00Z``
      * ``YYYY-MM-DD HH:MM[:SS]`` → ``YYYY-MM-DDTHH:MM:SSZ`` (naive is
        rejected by the API with 422 — must be normalized to ISO ``Z``)
      * ``...T...Z`` / ``...T±hh:mm`` → passed through unchanged
      * anything else → passed through (server validates)
    """
    if not date_str:
        return date_str
    s = date_str.strip()
    # Already ISO with time component → normalize offset to Z when UTC-ish
    if "T" in s:
        return date_str
    # Space-separated naive datetime → ISO with seconds, UTC
    if " " in s:
        parts = s.split(" ", 1)
        date_part, time_part = parts[0], parts[1].strip()
        if len(time_part) == 5: # HH:MM → HH:MM:SS
            time_part += ":00"
        if (len(date_part) == 10 and date_part[4] == "-" and date_part[7] == "-"
                and len(time_part) == 8 and time_part[2] == ":" and time_part[5] == ":"):
            return f"{date_part}T{time_part}Z"
        return date_str
    # Pure date → append midnight UTC
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return f"{s}T00:00:00Z"
    return date_str


class BoolAction(argparse.Action):
    """Custom action for --done flag that supports both --done and --done=true/false."""

    def __call__(self, parser, namespace, value, option_string=None):
        if value is None:
            setattr(namespace, self.dest, True)
        elif isinstance(value, str):
            setattr(namespace, self.dest, value.lower() in ("true", "1", "yes"))
        else:
            setattr(namespace, self.dest, bool(value))


def _print_json(data) -> None:
    """Print data as formatted JSON to stdout."""
    print(json.dumps(data, indent=2, default=str))


def _disable_tls_warnings() -> None:
    """Suppress urllib3 InsecureRequestWarning (used only when TLS
    verification has been explicitly disabled by configuration)."""
    try:
        urllib3.disable_warnings(
            category=urllib3.exceptions.InsecureRequestWarning,
)
    except AttributeError:
        # Older urllib3 without disable_warnings
        pass


# Default project name lookup
DEFAULT_PROJECT = "Inbox"

# Vikunja's sentinel for "no date" — writing it clears a date field.
# Empty string is rejected with 422 (verified live 2026-09-29).
VIKUNJA_ZERO_DATE = "0001-01-01T00:00:00Z"

# Default HTTP timeout as (connect, read) seconds.
# Without a timeout a wedged TCP connection blocks the 120 s executor
# poller forever instead of raising VikunjaError. Connect 3.05 s (DNS +
# TCP on loopback/LAN is sub-second; margin for slow hosts), read 30 s
# (well under the cron trigger's 30 s wall clock so the caller still
# gets a clean error, and under the planner/executor operation budgets).
# Overridable via Config ``timeout`` (scalar or [connect, read]) or the
# constructor; ``None`` explicitly disables the timeout (pass-through to
# requests' default) — only the *default* changes, no behavior change
# for calls that already worked.
DEFAULT_TIMEOUT: tuple[float, float] = (3.05, 30.0)

class VikunjaError(Exception):
    """Base exception for Vikunja API errors."""


def _normalize_timeout(value) -> float | tuple | None:
    """Coerce a configured timeout into a requests-compatible value.

    Accepts: None (no timeout), a scalar number (single timeout for
    connect+read), or a 2-element list/tuple (connect, read). Raises
    VikunjaError for anything else so a typo in config fails loudly at
    client construction instead of silently disabling timeouts.
    """
    if value is None or isinstance(value, bool):
        if value is None:
            return None
        raise VikunjaError(f"Invalid timeout: {value!r}")
    if isinstance(value, (int, float)):
        if value <= 0:
            raise VikunjaError(f"Invalid timeout: {value!r} (must be > 0)")
        return float(value)
    if isinstance(value, (list, tuple)):
        if len(value) != 2:
            raise VikunjaError(
                f"Invalid timeout: {value!r} — expected [connect, read]"
)
        try:
            pair = (float(value[0]), float(value[1]))
        except (TypeError, ValueError):
            raise VikunjaError(f"Invalid timeout: {value!r}") from None
        if pair[0] <= 0 or pair[1] <= 0:
            raise VikunjaError(f"Invalid timeout: {value!r} (must be > 0)")
        return pair
    raise VikunjaError(f"Invalid timeout: {value!r}")


class VikunjaHTTPError(VikunjaError):
    """Raised when the API returns an error response."""

    def __init__(self, status_code: int, message: str, details: dict | None = None):
        self.status_code = status_code
        self.message = message
        self.details = details or {}
        super().__init__(f"Vikunja API {status_code}: {message}")


class VikunjaAuthError(VikunjaHTTPError):
    """Raised when authentication fails."""


def _jwt_exp(token: str) -> float | None:
    """Decode the ``exp`` claim (unix seconds) from a JWT payload.

    : the cached-JWT expiry was previously a hardcoded 8 h
    guess; if the server's real TTL is shorter the client kept sending a
    cached-but-expired JWT and 401'd forever without re-login. This parses
    the actual claim (payload only — no signature verification, we trust
    the token the server just handed us).

    Returns the expiry as unix seconds, or ``None`` when the token is not
    a decodable JWT or has no usable ``exp`` claim (callers must fall back
    to the previous hardcoded-window behavior).
    """
    if not token:
        return None
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        payload = parts[1]
        payload += "=" * (-len(payload) % 4) # re-pad base64url
        data = json.loads(base64.urlsafe_b64decode(payload))
        exp = data.get("exp") if isinstance(data, dict) else None
        if isinstance(exp, (int, float)) and not isinstance(exp, bool) and exp > 0:
            return float(exp)
    except Exception:
        return None
    return None


# Safety margin (seconds): treat a cached JWT as expired this far before
# its real ``exp`` so a request in flight near expiry doesn't 401.
JWT_EXPIRY_MARGIN_S = 60.0


class VikunjaClient:
    """Client for the Vikunja v2 API."""

    def __init__(
        self,
        base_url: str = "http://localhost:3456/api/v2",
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        default_project: str = DEFAULT_PROJECT,
        tls_verify: bool = True,
        timeout: float | tuple | list | None = DEFAULT_TIMEOUT,
        web_url: str | None = None,
):
        self.base_url = base_url.rstrip("/")
        # Presentational origin for human-clickable links (task/board URLs).
        # NEVER used for API traffic. Falls back to base_url with the
        # /api/vN suffix stripped. Set via "web_url" in config.json (or
        # VIKUNJA_WEB_URL) to the origin the *human* uses, e.g. a Tailscale
        # Serve or reverse-proxy URL; the API token must never be embedded
        # in generated links.
        self.web_url = web_url.rstrip("/") if web_url else self._derive_web_url()
        # Normalize the timeout: JSON config yields lists; accept
        # list/tuple (connect, read), a scalar, or None (no timeout).
        self.timeout = _normalize_timeout(timeout)
        self.token = token
        self.username = username
        self.password = password
        self.default_project = default_project
        self._jwt: str | None = None
        self._jwt_expires: float = 0
        self._jwt_username: str = ""
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/json"})
        # TLS verification is ON by default. Remote Vikunja
        # deployments must present valid certificates. Local/self-signed setups
        # opt out explicitly via config ("tls_verify": false) or
        # VIKUNJA_TLS_VERIFY=false — see pyvikunja.config.load_config().
        self._session.verify = bool(tls_verify)
        if not self._session.verify:
            _disable_tls_warnings()

    # ------------------------------------------------------------------
    # Human-clickable links (presentation only — no API traffic here)
    # ------------------------------------------------------------------

    def _derive_web_url(self) -> str:
        """Derive a web origin from base_url by stripping a trailing /api/vN."""
        import re

        return re.sub(r"/api/v\d+$", "", self.base_url)

    def task_url(self, task_id: int | str) -> str:
        """Browser URL for a task, e.g. <web_url>/tasks/42 (no auth in URL)."""
        return f"{self.web_url}/tasks/{task_id}"

    def project_url(self, project_id: int | str, view: str | None = None) -> str:
        """Browser URL for a project view (kanban/list/table/gantt) or default."""
        url = f"{self.web_url}/projects/{project_id}"
        if view:
            url = f"{url}/{view.lstrip('/')}"
        return url

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def _get_auth_header(self) -> dict[str, str]:
        """Return the appropriate Authorization header.

        Authentication precedence:

        1. An explicitly configured API ``token`` always wins. If both a
           token and username/password are configured, the token is used
           and no login request is made — this is the documented,
           intentional behavior (previously username/password silently
           shadowed the configured token).
        2. A cached, unexpired JWT (from a previous username/password
           login) is reused.
        3. username/password triggers a fresh JWT login.
        4. Otherwise raise:class:`VikunjaAuthError`.
        """
        # 1. Explicit token always wins.
        if self.token:
            return {"Authorization": f"Bearer {self.token}"}

        # 2. Reuse a valid cached JWT.
        if self._jwt and time.time() < self._jwt_expires:
            return {"Authorization": f"Bearer {self._jwt}"}

        # 3. Fresh JWT via username/password login.
        if self.username and self.password:
            self._login()
            return {"Authorization": f"Bearer {self._jwt}"}

        # 4. Nothing configured.
        raise VikunjaAuthError(401, "No authentication configured")

    def _login(self) -> None:
        """Authenticate with username/password and cache the JWT."""
        url = f"{self.base_url}/login"
        # Try v1 login endpoint first (it exists), fall back to v2
        login_endpoints = [
            f"{self.base_url}/login",
            f"{self.base_url.replace('/api/v2', '/api/v1')}/login",
        ]

        for endpoint in login_endpoints:
            resp = self._session.post(
                endpoint,
                json={"username": self.username, "password": self.password},
                timeout=self.timeout,
)
            if resp.status_code == 200:
                data = resp.json()
                self._jwt = data.get("token", data.get("access_token", data.get("jwt", "")))
                #: parse the real ``exp`` claim instead of
                # the old hardcoded 8 h guess, with a small safety margin.
                # Unparseable token → fall back to the previous behavior
                # (8 h window) so non-JWT bearer tokens keep working.
                exp = _jwt_exp(self._jwt or "")
                self._jwt_expires = (
                    exp - JWT_EXPIRY_MARGIN_S if exp is not None
                    else time.time() + 8 * 3600
)
                self._jwt_username = self.username
                return
            # If auth failed with wrong credentials, don't try other endpoints
            if resp.status_code in (401, 403):
                raise VikunjaAuthError(
                    resp.status_code,
                    "Invalid username or password",
)

        raise VikunjaAuthError(
            401,
            "Login failed — tried all known login endpoints",
)

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        json_body: dict | None = None,
) -> dict | list | None:
        """Make an HTTP request and return parsed JSON."""
        url = f"{self.base_url}{path}"
        if params:
            query = urllib.parse.urlencode(params, doseq=True)
            url = f"{url}?{query}"

        try:
            resp = self._session.request(
                method, url, json=json_body, headers=self._get_auth_header(),
                timeout=self.timeout,
)
        except requests.Timeout as exc:
            #: a hung/slow server must surface as a
            # counted VikunjaError (retryable) in bounded time, never as
            # an infinite block. ConnectTimeout subclasses both Timeout
            # and ConnectionError; this clause is first so timeouts
            # report as timeouts.
            raise VikunjaError(
                f"Vikunja request timed out after {self.timeout!r} "
                f"(method={method}, url={url}): {exc}"
) from exc
        except requests.ConnectionError as exc:
            raise VikunjaError(
                f"Cannot connect to Vikunja at {self.base_url}. "
                f"Is the server running? ({exc})"
) from exc

        # Handle empty / no-content responses
        if resp.status_code in (204, 205):
            return None
        if not resp.content or resp.content.strip() == b"":
            return None

        if resp.status_code >= 400:
            # For error responses, try to parse JSON (Vikunja uses application/problem+json for errors)
            try:
                err = resp.json()
            except json.JSONDecodeError:
                err = {}
            msg = err.get("detail", err.get("title", f"HTTP {resp.status_code}"))
            if resp.status_code in (401, 403):
                raise VikunjaAuthError(resp.status_code, msg, err)
            raise VikunjaHTTPError(resp.status_code, msg, err)

        # For successful responses, only parse JSON if content type indicates it
        ct = resp.headers.get("Content-Type", "")
        if ct and "application/json" not in ct:
            return None
        return resp.json()

    def _json_list(self, result: dict) -> list:
        """Extract the items list from a paginated response."""
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            return result.get("items", [])
        return []

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def list_projects(self) -> list[dict]:
        """Return all projects the authenticated user can access."""
        result = self._request("GET", "/projects", params={"per_page": 1000})
        return self._json_list(result)

    def get_project(self, name_or_id: str) -> dict:
        """Return a single project by name or integer id."""
        projects = self.list_projects()
        for p in projects:
            title = p.get("title") or ""
            if title.lower() == str(name_or_id).lower():
                return p
            try:
                if str(p.get("id", "")) == str(name_or_id):
                    return p
            except (ValueError, TypeError):
                continue
        raise VikunjaError(f"Project not found: {name_or_id}")

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def _fetch_project_tasks(
        self, pid: int, per_page: int = 100, expand: list[str] | None = None,
) -> list[dict]:
        """Fetch all tasks from a single project (handles pagination).

        Args:
            pid: Project ID.
            per_page: Max items per page.
            expand: Comma-separated list of extra fields to include
                    (e.g. "subtasks" for related_tasks).
        """
        all_tasks: list[dict] = []
        page = 1
        while True:
            params: dict = {"per_page": min(per_page, 1000), "page": page}
            if expand:
                params["expand"] = ",".join(expand)
            result = self._request("GET", f"/projects/{pid}/tasks", params=params)
            items = self._json_list(result)
            if not items:
                break
            all_tasks.extend(items)
            total = result.get("total", 0)
            if page >= result.get("total_pages", 1):
                break
            if len(all_tasks) >= total:
                break
            page += 1
        return all_tasks

    def _resolve_project_id(self, project: dict | str) -> tuple[int, bool]:
        """Resolve project to (id, is_dict). Returns (id, True) for dicts, (id, False) for name/str."""
        if isinstance(project, dict):
            return project["id"], True
        proj = self.get_project(project)
        return proj["id"], False

    def list_tasks(
        self,
        project: dict | str | None = None,
        per_page: int = 100,
        expand: list[str] | None = None,
) -> list[dict]:
        """Return all tasks in a project, or across all projects if none specified.

        Args:
            project: A project dict, a project name/id, or None for all projects.
            per_page: Max items per API page (max 1000).
            expand: List of extra data to embed (e.g. "subtasks", "comments").
        """
        if project is None:
            all_tasks: list[dict] = []
            for proj in self.list_projects():
                if proj.get("is_archived"):
                    continue
                all_tasks.extend(
                    self._fetch_project_tasks(proj["id"], per_page, expand),
)
            return all_tasks

        pid, _ = self._resolve_project_id(project)
        return self._fetch_project_tasks(pid, per_page, expand)

    def get_task(self, task_id: int, expand: list[str] | None = None) -> dict:
        """Get a single task by ID via GET /tasks/{id}.

        Args:
            task_id: The task ID.
            expand: Optional list of extra fields to include.
                    Use ["subtasks"] to get relation data in related_tasks.
        """
        try:
            params: dict | None = None
            if expand:
                params = {"expand": ",".join(expand)}
            return self._request("GET", f"/tasks/{task_id}", params=params)
        except VikunjaHTTPError as exc:
            if exc.status_code == 404:
                raise VikunjaError(f"Task {task_id} not found") from exc
            raise

    def create_task(
        self,
        project: dict | str,
        title: str,
        **kwargs,
) -> dict:
        """Create a task in a project.

        Args:
            project: Project dict, name, or integer id.
            title: Task title.
            **kwargs: Additional fields (description, Priority, done,
                      due_date, start_date, end_date, hex_color,
                      comment, etc.). ``bucket`` and ``bucket_id`` are
                      silently ignored — use ``update_task()`` or
                      ``move_task()`` to assign a bucket after creation.

        Note:
            Priority scale policy: Vikunja's priority is
            a 0-5 scale (0=unset … 5=do-now); off-scale values corrupt UI
            rendering. Range validation is **CLI-only policy** — the
            ``--priority`` flag in cli.py rejects out-of-scale values, but
            this library method passes ``Priority`` through to the server
            unvalidated (the server itself accepts anything). Direct
            library callers are responsible for staying on the 0-5 scale.
        """
        if isinstance(project, dict):
            pid = project["id"]
        elif isinstance(project, (int, float)):
            pid = int(project)
        else:
            proj = self.get_project(project)
            pid = proj["id"]

        body = {"title": title}
        body.update(kwargs)
        # bucket / bucket_id are not valid on task creation — strip them
        body.pop("bucket", None)
        body.pop("bucket_id", None)
        for date_field in ("due_date", "start_date", "end_date"):
            val = body.pop(date_field, None)
            if val:
                body[date_field] = _to_iso_datetime(val)

        result = self._request("POST", f"/projects/{pid}/tasks", json_body=body)
        return result

    def update_task(self, task_id: int, **fields) -> dict:
        """Update a task by ID (partial update via PATCH).

        Date fields (``due_date``/``start_date``/``end_date``): truthy values
        are normalized to ISO ``Z``; ``""`` (empty string) means CLEAR —
        translated to Vikunja's zero date ``0001-01-01T00:00:00Z`` (verified
        live 2026-09-29: empty string → 422, zero date clears). ``None``
        means leave untouched (field omitted from the PATCH body).

        Priority scale policy: keep ``priority`` within
        0-5 (CLI-only validation — see:meth:`create_task`); this method
        passes field values through to the server unvalidated.
        """
        for date_field in ("due_date", "start_date", "end_date"):
            val = fields.pop(date_field, None)
            if val is None:
                continue
            if val == "":
                fields[date_field] = VIKUNJA_ZERO_DATE
            else:
                fields[date_field] = _to_iso_datetime(val)
        return self._request("PATCH", f"/tasks/{task_id}", json_body=fields)

    def delete_task(self, task_id: int) -> None:
        """Soft-delete a task."""
        self._request("DELETE", f"/tasks/{task_id}")

    # ------------------------------------------------------------------
    # Assignees
    # ------------------------------------------------------------------
    # Routes live-verified 2026-09-29 (scratch tasks 2652–2657):
    # GET /tasks/{id}/assignees → paginated users; the ONLY
    # route exposing bot_owner_id (GET /users/{id} → 404, GET /users →
    # empty with the API token on this build).
    # POST /tasks/{id}/assignees {"user_id": N} → incremental attach.
    # (PUT / POST-by-id variants return 405 on this build.)
    # DELETE /tasks/{id}/assignees/{uid} → idempotent detach.
    # PATCH /tasks/{id} {"assignees": [{"id": N}, …]} → REPLACES the
    # whole set (verified). Single-assignee primitive; callers must
    # read-modify-write when intent is not a full replace (wipe hazard).
    # ⚠ expand=assignees is NOT supported: task GET returns
    # assignees: null even when assigned; list-level expand → 422.
    # Eligibility code must use the per-task route (N+1, acceptable).

    def list_task_assignees(self, task_id: int) -> list[dict]:
        """Return the assignee user objects for a task.

        Each user dict may carry ``bot_owner_id`` — non-null means the user
        is a bot account owned by that user id. This is the only reliable
        human/bot classifier on this Vikunja build.
        """
        result = self._request(
            "GET", f"/tasks/{task_id}/assignees", params={"per_page": 100},
)
        return self._json_list(result)

    def add_assignee(self, task_id: int, user_id: int) -> dict:
        """Attach one assignee incrementally (POST /tasks/{id}/assignees)."""
        return self._request(
            "POST", f"/tasks/{task_id}/assignees", json_body={"user_id": int(user_id)},
)

    def remove_assignee(self, task_id: int, user_id: int) -> None:
        """Detach one assignee (DELETE; no-op if not assigned)."""
        self._request("DELETE", f"/tasks/{task_id}/assignees/{int(user_id)}")

    def set_assignees(self, task_id: int, user_ids: list[int]) -> dict:
        """REPLACE the whole assignee set via PATCH /tasks/{id}.

        Verified semantics: the PATCH assigns exactly the given set —
        anything not listed is removed. Use read-modify-write at the call
        site unless a full replace is the intent.
        """
        body = {"assignees": [{"id": int(uid)} for uid in user_ids]}
        return self._request("PATCH", f"/tasks/{task_id}", json_body=body)

    def resolve_user_ref(self, username_or_id) -> dict:
        """Resolve a user by cached username or id → {username, id, kind, ...}.

        User discovery is permission-restricted on this build (GET /users
        returns empty with the API token), so resolution goes through the
        users.json observation cache. Raises VikunjaError when unknown.
        """
        from pyvikunja.users import get_user

        entry = get_user(username_or_id)
        if entry is None or entry.get("id") is None:
            raise VikunjaError(
                f"User not in cache: {username_or_id} — users are discovered "
                "from assignment events (GET /users is restricted on this build)"
)
        return entry

    def task_has_human_assignee(self, task_id: int) -> bool:
        """Fetch + classify in one call; also refreshes the users cache.

        Fail-safe: unknown users count as human (executor must skip).
        """
        from pyvikunja.users import has_human_assignee, observe_assignees

        assignees = self.list_task_assignees(task_id)
        cache, _newly = observe_assignees(assignees)
        return has_human_assignee(assignees, cache)

    def set_done(self, task_id: int, done: bool) -> dict:
        """Convenience: set the done status of a task."""
        return self.update_task(task_id, done=done)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def create_project(
        self, title: str, description: str = "",
) -> dict:
        """Create a new project and return the result."""
        body = {"title": title, "description": description}
        return self._request("POST", "/projects", json_body=body)

    def delete_project(self, project_id: int) -> None:
        """Delete a project by ID."""
        self._request("DELETE", f"/projects/{project_id}")

    def delete_all_tasks_in_project(self, project: str | dict) -> list[int]:
        """Delete every task in a project, returning deleted task IDs.

        Useful for integration test cleanup. Handles projects with many
        tasks via list_tasks, which paginates internally.
        """
        pid, _ = self._resolve_project_id(project)
        deleted_ids: list[int] = []
        # list_tasks already fetches every page, so one pass suffices.
        for t in self.list_tasks(pid, per_page=100, expand=["buckets"]):
            self._request("DELETE", f"/tasks/{t['id']}")
            deleted_ids.append(t["id"])
        return deleted_ids

    # ------------------------------------------------------------------
    # Views & Buckets
    # ------------------------------------------------------------------

    def list_views(self, project: dict | str) -> list[dict]:
        """Return all views (boards) for a project."""
        pid, _ = self._resolve_project_id(project)
        result = self._request("GET", f"/projects/{pid}/views", params={"per_page": 100})
        return self._json_list(result)

    def get_view(self, project: dict | str, view_id: int) -> dict:
        """Return a single view (board) for a project."""
        pid, _ = self._resolve_project_id(project)
        return self._request("GET", f"/projects/{pid}/views/{view_id}")

    def list_buckets(self, project: dict | str, view_id: int) -> list[dict]:
        """Return all buckets for a project view, with their tasks embedded.

        Endpoint: GET /projects/{project}/views/{view}/buckets/tasks
        Returns a list of buckets, each with a 'tasks' list (empty list if no tasks).
        """
        pid, _ = self._resolve_project_id(project)
        result = self._request(
            "GET",
            f"/projects/{pid}/views/{view_id}/buckets/tasks",
            params={"per_page": 1000},
)
        items = result.get("items", []) if isinstance(result, dict) else []
        # Ensure every bucket has a 'tasks' key (Vikunja omits it for empty buckets)
        for b in items:
            if "tasks" not in b:
                b["tasks"] = []
        return items

    def get_bucket(
        self, project: dict | str, view_id: int, bucket_id: int,
) -> dict:
        """Return a single bucket by id, with its tasks embedded.

        Endpoint: GET /projects/{project}/views/{view}/buckets/tasks
        Returns the bucket dict (with 'tasks' list) for the given bucket_id.
        Raises VikunjaError if the bucket is not found.
        """
        pid, _ = self._resolve_project_id(project)
        result = self._request(
            "GET",
            f"/projects/{pid}/views/{view_id}/buckets/tasks",
            params={"per_page": 1000},
)
        items = result.get("items", []) if isinstance(result, dict) else []
        for b in items:
            if b["id"] == bucket_id:
                # Vikunja omits the tasks key for empty buckets
                if "tasks" not in b:
                    b["tasks"] = []
                return b
        raise VikunjaError(f"Bucket {bucket_id} not found in view {view_id}")

    def list_bucket_tasks(
        self, project: dict | str, view_id: int, bucket_id: int,
) -> list[dict]:
        """Return all tasks in a specific bucket.

        Endpoint: GET /projects/{project}/views/{view}/buckets/tasks
        Returns a list of task dicts, each with a full task representation
        including id, title, done, bucket_id, and other fields.
        """
        pid, _ = self._resolve_project_id(project)
        result = self._request(
            "GET",
            f"/projects/{pid}/views/{view_id}/buckets/tasks",
            params={"per_page": 1000},
)
        items = result.get("items", []) if isinstance(result, dict) else []
        tasks = []
        for b in items:
            if b["id"] == bucket_id:
                tasks = b.get("tasks", [])
                break
        return tasks

    def move_task(self, project: dict | str, view_id: int, bucket_id: int, task_id: int) -> dict:
        """Move a task into a bucket.

        Side effects:
        - Moving a task into the view's done bucket marks it done
        - Moving a task out of the done bucket marks it undone
        """
        pid, _ = self._resolve_project_id(project)
        body = {"task_id": task_id}
        result = self._request(
            "PUT",
            f"/projects/{pid}/views/{view_id}/buckets/{bucket_id}/tasks",
            json_body=body,
)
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
        """Add a relation between two tasks.

        Vikunja stores relations bidirectionally: creating a relation always inserts
        two rows (forward + reverse). For example, ``add_relation(A, B, "subtask")``
        inserts both (A → B, kind=subtask) and (B → A, kind=parenttask).

        Args:
            task_id: The base task (will have the relation).
            other_task_id: The task to relate to.
            relation_kind: Relation kind, described from ``task_id``'s perspective:

                * **subtask** – ``task_id`` becomes a subtask of ``other_task_id``
                * **parenttask** – ``other_task_id`` becomes a subtask of ``task_id``
                * **blocking** – ``task_id`` blocks ``other_task_id``
                * **blocked** – ``task_id`` is blocked by ``other_task_id``
                * **related** – symmetric; no directional implication
                * **duplicateof** – ``task_id`` is a duplicate of ``other_task_id``
                * **duplicates** – ``task_id`` duplicates ``other_task_id``
                * **precedes** – ``task_id`` precedes ``other_task_id``
                * **follows** – ``task_id`` follows ``other_task_id``
                * **copiedfrom** – ``task_id`` was copied from ``other_task_id``
                * **copiedto** – ``task_id`` was copied to ``other_task_id``
        """
        body = {
            "other_task_id": other_task_id,
            "relation_kind": relation_kind,
        }
        result = self._request("POST", f"/tasks/{task_id}/relations", json_body=body)
        return result

    def remove_relation(
        self,
        task_id: int,
        other_task_id: int,
        relation_kind: str,
) -> None:
        """Remove a relation between two tasks."""
        self._request(
            "DELETE",
            f"/tasks/{task_id}/relations/{relation_kind}/{other_task_id}",
)

    # ------------------------------------------------------------------
    # Labels
    # ------------------------------------------------------------------
    # Vikunja v2 label routes (verified against the OpenAPI spec, op IDs
    # labels-list / labels-create / task-labels-*):
    # GET /labels — list all labels
    # POST /labels — create a label
    # GET /labels/{id} — get one label
    # PUT /labels/{id} — update a label
    # DELETE /labels/{id} — delete a label
    # GET /tasks/{task}/labels — labels on a task
    # POST /tasks/{task}/labels — attach {"label_id": N}
    # DELETE /tasks/{task}/labels/{label} — detach
    # PUT /tasks/{task}/labels/bulk — replace full label set
    # Note: PUT /tasks/{task}/labels (without /bulk) returns 405 — use POST
    # for a single attach or PUT .../labels/bulk to replace the whole set.

    def list_labels(self) -> list[dict]:
        """Return all labels the authenticated user can access."""
        result = self._request("GET", "/labels", params={"per_page": 1000})
        return self._json_list(result)

    def create_label(
        self,
        title: str,
        description: str = "",
        hex_color: str = "",
) -> dict:
        """Create a new label and return it.

        Args:
            title: Label title (required, 1-250 chars).
            description: Optional description.
            hex_color: Optional hex color, e.g. "#ff5500".
        """
        body: dict = {"title": title}
        if description:
            body["description"] = description
        if hex_color:
            body["hex_color"] = hex_color if hex_color.startswith("#") else f"#{hex_color}"
        return self._request("POST", "/labels", json_body=body)

    def get_label(self, label_id: int) -> dict:
        """Return a single label by ID."""
        try:
            return self._request("GET", f"/labels/{label_id}")
        except VikunjaHTTPError as exc:
            if exc.status_code == 404:
                raise VikunjaError(f"Label {label_id} not found") from exc
            raise

    def update_label(self, label_id: int, **fields) -> dict:
        """Update a label by ID (partial update via PATCH).

        Accepts title, description, hex_color (a leading '#' is optional).
        """
        if "hex_color" in fields and fields["hex_color"]:
            c = fields["hex_color"]
            fields["hex_color"] = c if c.startswith("#") else f"#{c}"
        try:
            return self._request("PATCH", f"/labels/{label_id}", json_body=fields)
        except VikunjaHTTPError as exc:
            if exc.status_code == 405:
                # Fallback: some deployments only support full PUT updates
                label = self.get_label(label_id)
                label.update(fields)
                return self._request("PUT", f"/labels/{label_id}", json_body=label)
            raise

    def delete_label(self, label_id: int) -> None:
        """Delete a label by ID."""
        self._request("DELETE", f"/labels/{label_id}")

    def get_task_labels(self, task_id: int) -> list[dict]:
        """Return the labels attached to a task."""
        result = self._request("GET", f"/tasks/{task_id}/labels", params={"per_page": 1000})
        return self._json_list(result)

    def add_label_to_task(self, task_id: int, label_id: int) -> dict:
        """Attach a label to a task (POST /tasks/{task}/labels)."""
        return self._request(
            "POST", f"/tasks/{task_id}/labels", json_body={"label_id": label_id},
)

    def remove_label_from_task(self, task_id: int, label_id: int) -> None:
        """Detach a label from a task (DELETE /tasks/{task}/labels/{label})."""
        self._request("DELETE", f"/tasks/{task_id}/labels/{label_id}")

    def set_task_labels_bulk(self, task_id: int, label_ids: list[int]) -> list[dict]:
        """Replace the full set of labels on a task.

        Labels currently on the task that are not in ``label_ids`` are
        removed; ones in the list that are not yet attached are added.
        The bulk endpoint expects full label objects, so each ID is
        resolved via the labels list first.
        """
        known = {lab["id"]: lab for lab in self.list_labels()}
        missing = [lid for lid in label_ids if lid not in known]
        if missing:
            raise VikunjaError(f"Label(s) not found: {missing}")
        body = {"labels": [known[lid] for lid in label_ids]}
        result = self._request(
            "PUT", f"/tasks/{task_id}/labels/bulk", json_body=body,
)
        return self._json_list(result) if result is not None else []

    def get_label_by_title(self, title: str) -> dict | None:
        """Return a label by exact (case-insensitive) title, or None."""
        for lab in self.list_labels():
            if (lab.get("title") or "").lower() == str(title).lower():
                return lab
        return None

    def resolve_label(self, id_or_title: str | int) -> dict:
        """Resolve a label by integer id or by title. Raises VikunjaError if absent."""
        try:
            return self.get_label(int(id_or_title))
        except (ValueError, TypeError):
            pass
        lab = self.get_label_by_title(id_or_title)
        if lab is None:
            raise VikunjaError(f"Label not found: {id_or_title}")
        return lab

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------

    def add_comment(self, task_id: int, comment: str) -> dict:
        """Add a comment to a task."""
        body = {"comment": comment}
        result = self._request("POST", f"/tasks/{task_id}/comments", json_body=body)
        return result

    def list_comments(
        self,
        task_id: int,
        per_page: int = 100,
        page: int | None = None,
        order: str = "asc",
        search: str | None = None,
) -> list[dict]:
        """List comments on a task (handles pagination).

         fix: ``GET /tasks/{id}/comments`` is paginated (returns
        ``{items, page, per_page, total, total_pages}``, ascending by id,
        default page size 50). The old single-request implementation
        silently truncated to page 1, dropping the OLDEST comments on
        heartbeat-heavy tasks (claim tokens, progress notes). Loop pages
        the same way ``_fetch_project_tasks`` does.

        Additions (defaults keep the pre-existing full-list behavior
        byte-identical):

        * ``page`` — fetch exactly this one page and return its items
          (no pagination loop); ``None`` = walk every page.
        * ``order`` — ``"asc"`` | ``"desc"`` on created, sent as
          ``order_by`` (upstream ``pkg/models/task_comments.go`` accepts
          asc|desc; anything else raises VikunjaError before the request).
        * ``search`` — server-side text filter, sent as the ``s`` param.
        """
        if order not in ("asc", "desc"):
            raise VikunjaError(f"Invalid comment order {order!r}: use 'asc' or 'desc'")
        params: dict = {"per_page": min(per_page, 1000), "order_by": order}
        if search:
            params["s"] = search
        if page is not None:
            params["page"] = page
            result = self._request(
                "GET", f"/tasks/{task_id}/comments", params=params,
)
            return self._json_list(result)
        all_comments: list[dict] = []
        page = 1
        while True:
            params["page"] = page
            result = self._request(
                "GET", f"/tasks/{task_id}/comments", params=params,
)
            items = self._json_list(result)
            if not items:
                break
            all_comments.extend(items)
            if not isinstance(result, dict):
                break # unpaginated (list) response — nothing more to fetch
            if page >= result.get("total_pages", 1):
                break
            if len(all_comments) >= result.get("total", 0):
                break
            page += 1
        return all_comments

    def latest_comments(self, task_id: int, n: int) -> list[dict]:
        """Return the N newest comments on a task — ONE desc request.

        Callers that only need the newest comment tail avoid the full
        ascending pagination walk, which is pure waste on
        heartbeat-heavy cards.

        Two live-verified quirks (P7 against the test container) make this
        more than ``order_by=desc`` + ``per_page=n``:

        1. ``created`` is SECOND-granular and same-second ties are NOT
           id-reversed by ``order_by=desc`` — so the newest-N can straddle
           the page boundary and a strict ``per_page=n`` page-1 fetch can
           return a stale comment as "newest". We therefore OVER-FETCH
           (4×n, floor 64, server cap 1000) and re-sort client-side by
           ``(created, id)`` descending (ids are monotonic with insertion)
           before slicing to n.
        2. Returns [] for n <= 0 without touching the network.
        """
        if n <= 0:
            return []
        fetch = min(max(n * 4, 64), 1000)
        result = self._request(
            "GET", f"/tasks/{task_id}/comments",
            params={"per_page": fetch, "page": 1, "order_by": "desc"},
)
        items = self._json_list(result)
        items.sort(key=lambda c: (c.get("created") or "", c.get("id") or 0),
                   reverse=True)
        return items[:n]

    def update_comment(self, task_id: int, comment_id: int, comment: str) -> dict:
        """Edit an existing comment on a task.

        Route: ``PUT /tasks/{task}/comments/{comment}`` (verified live 2026-09-09,
        returns 200 with the updated comment object).
        """
        body = {"comment": comment}
        result = self._request(
            "PUT", f"/tasks/{task_id}/comments/{comment_id}", json_body=body,
)
        return result or {}

    def delete_comment(self, task_id: int, comment_id: int) -> None:
        """Delete a comment from a task.

        Route: ``DELETE /tasks/{task}/comments/{comment}`` (verified live
        2026-09-09, returns 204 No Content). Raises ``VikunjaHTTPError``
        with status 404 if the comment does not exist or belongs to a
        different task.
        """
        self._request("DELETE", f"/tasks/{task_id}/comments/{comment_id}")

    # ------------------------------------------------------------------
    # Utility
    # ------------------------------------------------------------------

    def test_connection(self) -> dict:
        """Test connectivity and auth. Returns status info."""
        try:
            health = self._request("GET", "/health")
            status = health.get("status", health.get("health", "unknown"))
        except VikunjaError:
            status = "unreachable"

        authenticated = False
        projects_count = 0
        projects_list = []
        try:
            projects = self.list_projects()
            authenticated = True
            projects_count = len(projects)
            projects_list = [
                {"id": p["id"], "title": p["title"]} for p in projects
            ]
        except VikunjaAuthError:
            pass

        return {
            "health": status,
            "projects_count": projects_count,
            "projects": projects_list,
            "authenticated": authenticated,
        }

    def whoami(self) -> dict:
        """Get information about the authenticated user.

        Returns a dict with username and other user info, or an error
        dict if the user info could not be determined.

        WARNING: this is a heuristic, not a true
        identity lookup. It returns the owner of the *first* project in
        ``list_projects()`` output. On a single-owner instance that is
        the authenticated (or sole) user, but on a multi-owner board the
        first project's owner may be a different user entirely — do not
        treat the result as authoritative identity for permission or
        attribution decisions. Vikunja's API exposes no cheap
        "current user" endpoint reachable with a read-only token, so
        resolving the real owner is not possible here without paging
        through projects and matching ownership.
        """
        try:
            projects = self.list_projects()
            if projects and projects[0].get("owner"):
                return projects[0]["owner"]
        except VikunjaAuthError:
            return {"error": "Authentication failed"}
        except VikunjaError:
            return {"error": "Could not determine user info"}
        return {"error": "Could not determine user info"}

    def close(self):
        """Close the underlying HTTP session."""
        self._session.close()
