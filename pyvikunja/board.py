"""Shared kanban board mechanics for Vikunja-based task pipelines.

This module is the neutral home for board mechanics that agent-driven
workflows (planners, executors, gates) depend on:
- board mechanics (unblock_scan, verified bucket moves, ts parsing, bucket
  diagnostics, project resolution) have ONE implementation here;
- the bot identity is configurable (BOT_USER: env VIKUNJA_BOT_USER >
  config.json ``bot_user`` > "bot" default);
- the claim-comment writer and parser share the pattern + builders here.
"""

from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone

from pyvikunja.config import load_config

# ---------------------------------------------------------------------------
# Identity constants
# ---------------------------------------------------------------------------


def _default_bot_user() -> str:
    """Bot username: env VIKUNJA_BOT_USER > config.json ``bot_user`` > "bot"."""
    env = os.environ.get("VIKUNJA_BOT_USER")
    if env:
        return env
    try:
        cfg_user = load_config().get("bot_user")
        if cfg_user:
            return str(cfg_user)
    except Exception:
        pass
    return "bot"


# The bot user on the Vikunja board: attribution key for last-handler
# classification, claim self-assign, and reclaim routing. Configure via
# VIKUNJA_BOT_USER or the ``bot_user`` config.json key.
BOT_USER = _default_bot_user()


def resolve_executor_job_id():
    """Optional identifier for the scheduler job that drives this board.

    Resolution: env VIKUNJA_EXECUTOR_JOB_ID > config.json ``executor_job_id``
    > None. Callers that integrate with their own scheduler (cron systems,
    CI, etc.) can resolve the job id themselves and pass it in; this library
    takes no dependency on any particular scheduler.
    """
    override = os.environ.get("VIKUNJA_EXECUTOR_JOB_ID")
    if override:
        return override
    try:
        return load_config().get("executor_job_id")
    except Exception:
        return None

# ---------------------------------------------------------------------------
# Claim-comment contract (writer: the claiming agent; parser: last-handler /
# stall attribution). Both sides consume THESE symbols — never a local copy
# of the wording — so writer and parser cannot drift apart.
# ---------------------------------------------------------------------------

CLAIM_PREFIX = "Claimed by executor-poller"
# `Claimed by executor-poller at <iso> (token poll-<id>-<iso>)` comment shape
CLAIM_RE = re.compile(
    r"Claimed by executor-poller at (\S+) \(token (poll-\d+-[^)]+)\)")


def make_claim_token(task_id, ts):
    """Claim token for task `task_id` claimed at ISO-seconds string `ts`."""
    return f"poll-{task_id}-{ts}"


def make_claim_comment(task_id, ts, cycle_suffix=None):
    """The full claim-comment text posted when claiming a task.

    ``cycle_suffix`` appends a machine-readable
    repeat-config capture (``cycle start_date=… repeat_after=… "
    repeat_mode=…``) so a later ``finish`` can re-verify the card was
    worked under the same repeat configuration it was claimed with.
    With ``cycle_suffix=None`` (every non-repeating claim, and the
    cross-skill fixture contract) the output is byte-identical to the
    pre-recurring format — CLAIM_RE searches, so a suffix never breaks
    the planner's parser.
    """
    token = make_claim_token(task_id, ts)
    text = (f"Claimed by executor-poller at {ts} (token {token}) — spawning "
            "executor session")
    if cycle_suffix:
        text = f"{text} — {cycle_suffix}"
    return text

ZERO_EPOCH = 1_000_000_000 # Vikunja zero dates (0001-01-01) parse below this


def _project(args):
    """Resolve the default project: CLI arg > env > config.json > "Inbox".

    Env still wins over the file (load_config's documented precedence); the
    literal "Inbox" (Vikunja's default project name on a fresh install)
    remains only as the final fallback if config loading fails.
    """
    p = getattr(args, "project", None)
    if p:
        return p
    if os.environ.get("VIKUNJA_DEFAULT_PROJECT"):
        return os.environ["VIKUNJA_DEFAULT_PROJECT"]
    try:
        return load_config()["default_project"]
    except Exception:
        return "Inbox"




def _repeating(task):
    """True by SERVER semantics: ``repeat_after > 0 || repeat_mode == 1``
    (upstream ``isRepeating()``, pkg/models/tasks.go).

    repeat_mode is an int enum: 0 = anchored interval, 1 = monthly, 2 =
    from-current-date interval. A monthly-only card (repeat_after=0,
    repeat_mode=1) recycles exactly like an interval card — a
    repeat_after-only check misses it. Unparseable values fail CLOSED to
    False (a normal task).
    """
    try:
        if int(task.get("repeat_after") or 0) > 0:
            return True
    except (TypeError, ValueError):
        pass
    try:
        return int(task.get("repeat_mode") or 0) == 1
    except (TypeError, ValueError):
        return False


def _move_to_bucket_verified(client, project, view_id, bucket_id, task_id,
                             raise_on_fail=True):
    """Move + membership re-read + one retry.

    raise_on_fail=True (default): raises on two failed attempts.
    raise_on_fail=False: a double drop is reported by returning False
    instead of raising — for callers whose established contract is to
    *report* a non-landed move (executor cmd_finish,).
    Returns True once membership is confirmed."""
    client.move_task(project, view_id, bucket_id, task_id)
    if not any(t.get("id") == task_id for t in
               client.list_bucket_tasks(project, view_id, bucket_id)):
        client.move_task(project, view_id, bucket_id, task_id)
        if not any(t.get("id") == task_id for t in
                   client.list_bucket_tasks(project, view_id, bucket_id)):
            if raise_on_fail:
                raise RuntimeError(
                    f"move to bucket {bucket_id} did not land after retry "
                    f"for task {task_id}")
            return False
    return True


def _discover_layout(client, project):
    """Return (project_id, view_id, buckets) for the project's Kanban view."""
    proj = client.get_project(project)
    project_id = proj.get("id") or project

    views = client.list_views(project_id)
    kanban_view = None
    for v in views:
        if v.get("view_kind") == "kanban":
            kanban_view = v
            break
    if not kanban_view:
        raise RuntimeError("No Kanban (board) view found")

    view_id = kanban_view["id"]
    buckets = client.list_buckets(project_id, view_id)
    return project_id, view_id, buckets


# Bucket titles are the exact state-machine join key in every pipeline
# path (NO rename tolerance by design — a rename-tolerance redesign is a
# deferred user decision,). When a lookup fails, name the missing
# title and list what the view actually has, so a renamed/deleted bucket
# is diagnosable from the error text alone instead of being misread as
# "server unreachable". One shared implementation for
# both helpers (executor imports these).
_BUCKET_DISPLAY = {"doing": "Doing", "to-do": "To-Do",
                   "waiting": "Waiting", "done": "Done", "draft": "Draft"}


def _missing_bucket(title, bucket_titles):
    """Diagnostic message for a failed bucket-title lookup."""
    present = ", ".join(sorted(bucket_titles)) or "<none>"
    display = _BUCKET_DISPLAY.get(title, title)
    return (f"No {display} bucket found — bucket titles are the exact "
            f"join key for the kanban state machine (a UI rename breaks "
            f"every pipeline path); kanban view buckets present: [{present}]")


def _alert_hint(err):
    """Classify a gate failure into concrete DEGRADED-alert wording.

    Both gate alerts previously guessed "an unreachable Vikunja server is
    the most common cause", which misdirected diagnosis for the two most
    common non-network causes: an expired/revoked API token surfacing as
    VikunjaAuthError / HTTP 401/403 (F14) and a renamed bucket raising the
    _missing_bucket text (F11). Returns a diagnostic sentence to place
    after the quoted last error. Classify the ORIGINAL exception object,
    before any str() truncation.
    """
    from pyvikunja import VikunjaAuthError
    if isinstance(err, VikunjaAuthError):
        return ("last error was an auth failure (HTTP "
                f"{getattr(err, 'status_code', '?')}) — the Vikunja API "
                "token is likely expired or revoked; refresh it in "
                "your vikunja-cli config (see `cli.py config show`) before "
                "investigating the server itself")
    if getattr(err, "status_code", None) in (401, 403):
        return (f"last error was HTTP {err.status_code} — the Vikunja API "
                "token is likely expired or revoked; refresh it in "
                "your vikunja-cli config (see `cli.py config show`) before "
                "investigating the server itself")
    if "join key for the kanban state machine" in str(err):
        return ("last error names a missing kanban bucket — a bucket was "
                "renamed or deleted in the UI; restore the expected title "
                "(Draft / To-Do / Doing / Waiting / Done) rather than "
                "debugging the server")
    return ("an unreachable Vikunja server is the most common cause, but "
            "a configuration or gate error raises here too")



def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None



def _ts_or_none(value):
    """parse_ts, but Vikunja zero dates (0001-01-01) count as absent."""
    ts = parse_ts(value)
    if ts is None or ts.timestamp() < ZERO_EPOCH:
        return None
    return ts



# Child-pointing wait phrasings. regression 2026-10-16: the executor
# wrote "awaiting: ... subtasks completing ..." and no literal
# phrase in the old pattern matched, so the hierarchy-complete epic was
# stranded in Waiting forever. Generalized: any short mention of a
# child/subtask together with a completion word inside the awaiting: line
# counts as child-pointing. External waits (vendor reply, sign-off, kickoff)
# pair a non-child noun with the completion word and still fail this test.
_AWAITS_CHILDREN_RE = re.compile(
    r"until children|children complete|split parent|until its (?:children|subtasks)"
    r"|\b(?:children|child|subtasks?)\b[^\n]{0,80}?\b(?:complet\w*|finish\w*|done)\b"
    r"|\b(?:complet\w*|finish\w*|done)\b[^\n]{0,40}?\b(?:of the)?(?:children|child|subtasks?)\b",
    re.IGNORECASE)


def _awaits_children(comment):
    """True when an awaiting: marker's stated wait is child completion
    (planner split-pending pattern), not a genuine external dependency."""
    for line in comment.splitlines():
        if "awaiting:" in line:
            return bool(_AWAITS_CHILDREN_RE.search(line))
    return False


def unblock_scan(client, project, done_task_id=None, move=True, deadline=None):
    """Scan Waiting for tasks mechanically ready for To-Do.

    deadline (optional, time.monotonic() seconds,): wall-clock guard
    for headless callers sharing a fixed trigger budget. When the deadline
    has passed the per-task loop breaks early and the result carries
    ``partial: true`` — already-computed moves are kept, the rest is left
    for the next pass (the scan is naturally idempotent: moved tasks leave
    Waiting). Default None = no guard (planner sweeps, finish fast path).

    Single shared implementation: invoked by executor `finish` (fast path,
    done_task_id set → only tasks the finished task was a blocker OR a
    done subtask of), by planner `waiting-review`, and headlessly by the
    planner trigger gate. Wait edges: explicit `blocked` relations and
    hierarchy `subtask` relations (all-children-done parents move, unless an
    `awaiting:` comment marks a pending external dependency).

    Assignees are deliberately NOT checked here: the executor eligibility
    filter re-applies the human-assignee / start_date / repeat gates at
    claim time, and a human-assigned unblocked task in To-Do is visible and
    owned by design. Keep this move minimal.

    Returns {"waiting": N, "checked": N, "moved": [ids],
             "ready_not_moved": [ids], "held": [{id, reason}],
             "errors": [{id, error}], "dry_run": bool}.
    """
    project_id, view_id, buckets = _discover_layout(client, project)
    by_title = {b["title"].lower(): b for b in buckets}
    waiting_bucket = by_title.get("waiting")
    todo_bucket = by_title.get("to-do")
    if not waiting_bucket:
        raise RuntimeError(_missing_bucket(
            "waiting", [b["title"].lower() for b in buckets]))

    waiting_tasks = client.list_bucket_tasks(project, view_id,
                                             waiting_bucket["id"])
    checked, moved, ready_not_moved, held, errors = [], [], [], [], []
    no_blocker = []
    partial = False

    for t in waiting_tasks:
        if deadline is not None and time.monotonic() > deadline:
            # deadline guard: keep everything done so far, report
            # partial, leave the remainder for the next pass.
            partial = True
            break
        tid = t["id"]
        try:
            # expand mirrors enforce_todo_invariant: subtask rows are not
            # inline (with done flags) by default.
            full = client.get_task(tid, expand=["subtasks"])
        except Exception as e:
            errors.append({"id": tid, "error": str(e)[:200]})
            continue
        rel = full.get("related_tasks", {}) or {}
        blockers = rel.get("blocked", []) or []
        subs = rel.get("subtask", []) or []
        # Wait-edge classification: blockers win when present (an explicit
        # blocking relation is the stricter statement); otherwise a
        # non-repeating task with children waits on the hierarchy.
        wait_kind = None
        if blockers:
            wait_kind = "blockers"
        elif subs and not _repeating(full):
            wait_kind = "subtasks"
        # Mechanical rule: no wait edge at all ⇒ never moved mechanically
        # (external dependency / handoff — judgment path).
        if wait_kind is None:
            no_blocker.append(tid)
            continue
        checked.append(tid)
        deps = blockers if wait_kind == "blockers" else subs
        dep_label = "blocker" if wait_kind == "blockers" else "subtask"
        if done_task_id is not None and \
                not any((b.get("id") if isinstance(b, dict) else b) == done_task_id
                        for b in deps):
            continue # fast path: the finished task was not a dep here
        open_deps = []
        for b in deps:
            bid = b.get("id") if isinstance(b, dict) else b
            if bid is None:
                continue
            try:
                # Expanded subtask rows carry `done` inline (mirrors
                # enforce_todo_invariant); blocker rows are always re-read.
                if wait_kind == "subtasks" and isinstance(b, dict) \
                        and "done" in b:
                    dep_done = bool(b.get("done"))
                else:
                    dep_done = bool(client.get_task(bid).get("done", False))
            except Exception as e:
                # Unreadable dep: hold conservatively (fail-safe).
                errors.append({"id": tid, "error": f"{dep_label} {bid} unreadable: {str(e)[:120]}"})
                open_deps.append(bid)
                continue
            if not dep_done:
                open_deps.append(bid)
        if open_deps:
            held.append({"id": tid,
                         "reason": ("open_blockers" if wait_kind == "blockers"
                                    else "open_subtasks"),
                         ("blockers" if wait_kind == "blockers"
                          else "subtasks"): open_deps})
            continue
        # A blocker pass does NOT satisfy the hierarchy wait: a parent with
        # open subtasks stays in Waiting (matches enforce_todo_invariant and
        # executor eligibility; ping-ponged Waiting<->To-Do every pass
        # 2026-10-15 because the blockers branch ignored open children).
        if wait_kind == "blockers" and subs and not _repeating(full):
            open_subs = []
            for b in subs:
                bid = b.get("id") if isinstance(b, dict) else b
                if bid is None:
                    continue
                try:
                    if isinstance(b, dict) and "done" in b:
                        s_done = bool(b.get("done"))
                    else:
                        s_done = bool(client.get_task(bid).get("done", False))
                except Exception as e:
                    # Unreadable child: hold conservatively (fail-safe).
                    errors.append({"id": tid, "error": f"subtask {bid} unreadable: {str(e)[:120]}"})
                    open_subs.append(bid)
                    continue
                if not s_done:
                    open_subs.append(bid)
            if open_subs:
                held.append({"id": tid, "reason": "open_subtasks",
                             "subtasks": open_subs})
                continue
        if wait_kind == "subtasks":
            # Children are all done. An `awaiting:` comment is the durable
            # handoff marker (executor handoff / failed DoD verification on
            # an epic, e.g.) — those parents stay on the judgment
            # path; only a pure hierarchy wait is mechanically satisfied.
            # Exception: split-parked parents carry an awaiting: comment
            # whose stated wait IS the children themselves (planner Step
            # 1.5b "split parent … parks in Waiting until children
            # complete", incident 2026-10-14) — child-pointing
            # markers are satisfied by the same all-done check; anything
            # else (vendor reply, kickoff, sign-off) stays judgment.
            try:
                comments = [c.get("comment") or ""
                            for c in (client.list_comments(tid) or [])]
            except Exception:
                comments = []
            awaiting = [c for c in comments if "awaiting:" in c]
            if awaiting and not all(_awaits_children(c) for c in awaiting):
                no_blocker.append(tid)
                continue
        sd = _ts_or_none(full.get("start_date"))
        if sd is not None and sd > datetime.now(timezone.utc):
            held.append({"id": tid, "reason": "start_date_future",
                         "start_date": sd.isoformat()})
            continue
        # Mechanically ready.
        if not move:
            ready_not_moved.append(tid)
            continue
        if not todo_bucket:
            raise RuntimeError(_missing_bucket(
                "to-do", [b["title"].lower() for b in buckets]))
        ready_what = ("all on-board blockers done" if wait_kind == "blockers"
                      else "all subtasks done")
        comment = (f"Unblocked: {ready_what} ({datetime.now(timezone.utc).isoformat(timespec='seconds')}) "
                   f"— moved Waiting → To-Do by unblock-scan")
        try:
            client.move_task(project, view_id, todo_bucket["id"], tid)
            if not any(x.get("id") == tid for x in
                       client.list_bucket_tasks(project, view_id, todo_bucket["id"])):
                client.move_task(project, view_id, todo_bucket["id"], tid)
                if not any(x.get("id") == tid for x in
                           client.list_bucket_tasks(project, view_id, todo_bucket["id"])):
                    raise RuntimeError(
                        "move to To-Do did not land after retry")
            existing = [c.get("comment") or "" for c in
                        (client.list_comments(tid) or [])]
            if not any("moved Waiting → To-Do by unblock-scan" in c for c in existing):
                client.add_comment(tid, comment)
            moved.append(tid)
        except Exception as e:
            # Done/primary op stays; the periodic sweep is the fallback.
            errors.append({"id": tid, "error": str(e)[:200]})

    return {
        "waiting": len(waiting_tasks),
        "checked": len(checked),
        "moved": moved,
        "ready_not_moved": ready_not_moved,
        "held": held,
        "errors": errors,
        "no_blocker": no_blocker,
        "dry_run": not move,
        "partial": partial,
    }


