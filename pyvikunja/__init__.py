"""Vikunja v2 API Python client and CLI."""

__version__ = "0.1.0"

__all__ = ["BoolAction", "VikunjaClient", "VikunjaError", "VikunjaHTTPError",
           "VikunjaAuthError", "_to_iso_datetime", "_print_json",
           "load_config", "__version__",
           "classify_user", "default_owner", "get_user", "has_human_assignee",
           "load_users", "observe_assignees", "observe_task_assignees",
           "save_users", "board"]

# -- Re-export key items for convenience --
from pyvikunja.client import (
    BoolAction,
    VikunjaClient,
    VikunjaError,
    VikunjaHTTPError,
    VikunjaAuthError,
    _to_iso_datetime,
    _print_json,
)
from pyvikunja.config import load_config
# Shared kanban board mechanics for the executor/planner skills.
# Import as `from pyvikunja.board import ...` (module import, not re-export).
from pyvikunja.users import (
    classify_user,
    default_owner,
    get_user,
    has_human_assignee,
    load_users,
    observe_assignees,
    observe_task_assignees,
    save_users,
)
