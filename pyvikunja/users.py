"""User classification cache for Vikunja bot-vs-human assignee decisions.

Why this exists (live-verified 2026-09-29 on this Vikunja build):

* ``bot_owner_id != null`` marks a bot account; null/absent means human.
* The ONLY route that exposes ``bot_owner_id`` is
  ``GET /tasks/{id}/assignees`` — ``GET /users/{id}`` returns 404 and
  ``GET /users`` returns empty with the API token (user discovery is
  permission-restricted).
* Therefore users are discovered through assignment events and cached in
  ``~/.config/vikunja-cli/users.json``. A task assigned to an
  unknown user is treated as **human** (fail-safe: the executor skips it)
  and the caller reports the new user for classification.

Cache schema::

    {
      "users": {
        "<username>": {"id": 1, "kind": "human"},
        "testbot": {"id": 2, "kind": "bot", "bot_owner_id": 1}
      },
      "default_owner": "testuser"
    }

``default_owner`` is the reclaim-stalled fallback target (board owner) and
is maintained manually because discovery cannot enumerate users.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from pyvikunja.config import DEFAULT_CONFIG_DIR

DEFAULT_USERS_FILE = DEFAULT_CONFIG_DIR / "users.json"


def _path(path: str | Path | None = None) -> Path:
    return Path(path) if path else DEFAULT_USERS_FILE


def load_users(path: str | Path | None = None) -> dict:
    """Load the users cache; missing/corrupt file → empty cache (never raise)."""
    p = _path(path)
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("users", {})
    data.setdefault("default_owner", None)
    return data


def save_users(cache: dict, path: str | Path | None = None) -> None:
    """Atomically write the users cache (0600 — credentials dir).

    Uses a unique temp file per write (mkstemp in the target directory) so
    concurrent writers never collide on a shared ``*.tmp`` path — a fixed
    name let one writer's ``os.replace`` delete the tmp file another writer
    was about to replace, raising ENOENT (task). mkstemp creates the
    file 0600, matching the credential-file requirement; the explicit
    chmod after replace is kept for filesystems with permissive umask/acl
    behavior on rename.
    """
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(p.parent), prefix=p.name + ".", suffix=".tmp",
)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2)
        os.replace(tmp_name, p)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def classify_user(user_obj: dict) -> str:
    """Classify one user object from an assignees payload.

    ``bot_owner_id`` non-null → "bot"; null/absent → "human".
    """
    return "bot" if user_obj.get("bot_owner_id") is not None else "human"


def observe_assignees(
    assignees: list[dict], path: str | Path | None = None,
) -> tuple[dict, list[str]]:
    """Merge observed assignee user objects into the cache.

    Returns ``(updated_cache, newly_observed_usernames)`` — newly observed
    are usernames not previously in the cache (callers report these for
    human classification review).
    """
    cache = load_users(path)
    newly: list[str] = []
    for u in assignees or []:
        username = u.get("username")
        if not username:
            continue
        kind = classify_user(u)
        entry: dict = {"id": u.get("id"), "kind": kind}
        if kind == "bot":
            entry["bot_owner_id"] = u.get("bot_owner_id")
        existing = cache["users"].get(username)
        if existing is None:
            newly.append(username)
        cache["users"][username] = entry
    save_users(cache, path)
    return cache, newly


def observe_task_assignees(
    client, task_id: int, path: str | Path | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch assignees for one task, cache them; return (assignees, newly_observed)."""
    assignees = client.list_task_assignees(task_id)
    _, newly = observe_assignees(assignees, path)
    return assignees, newly


def has_human_assignee(
    assignees: list[dict], cache: dict | None = None,
) -> bool:
    """True if ANY assignee is human.

    Classification reads ``bot_owner_id`` directly from the assignees
    payload — the ground-truth field. The fail-safe direction is built in:
    a user object missing/ null-ing ``bot_owner_id`` classifies as human,
    so the executor skips anything it cannot prove bot-owned. The cache is
    not consulted for this decision (kept in the signature for callers
    that already loaded it).
    """
    return any(classify_user(u) == "human" for u in (assignees or []))


def get_user(
    username_or_id, cache: dict | None = None, path: str | Path | None = None,
) -> dict | None:
    """Look up a cached user by username or id. Returns {username, id, kind} or None."""
    if cache is None:
        cache = load_users(path)
    users = cache.get("users", {})
    key = str(username_or_id)
    if key in users:
        return {"username": key, **users[key]}
    for username, entry in users.items():
        if str(entry.get("id")) == key:
            return {"username": username, **entry}
    return None


def default_owner(cache: dict | None = None, path: str | Path | None = None) -> dict | None:
    """Return the cached default_owner entry ({username, id, kind}) or None."""
    if cache is None:
        cache = load_users(path)
    owner = cache.get("default_owner")
    if not owner:
        return None
    return get_user(owner, cache)
