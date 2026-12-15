"""Configuration loader for Vikunja CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path


# Default config location. Override with the VIKUNJA_CONFIG_DIR env var or
# an explicit config_path argument. (respects $HOME on Unix, %USERPROFILE%
# on Windows)
DEFAULT_CONFIG_DIR = Path(
    os.environ.get("VIKUNJA_CONFIG_DIR")
    or (Path.home() / ".config" / "vikunja-cli")
)
DEFAULT_CONFIG_FILE = DEFAULT_CONFIG_DIR / "config.json"

# Default values
DEFAULTS = {
    "base_url": "http://localhost:3456/api/v2",
    # Origin used to build human-clickable browser links (task/board URLs).
    # Purely presentational — API traffic NEVER uses it. When unset/None,
    # links are derived from base_url (strip the /api/vN suffix), which is
    # fine for local-only setups. Set it to whatever origin *the human
    # reading the links* uses (e.g. a Tailscale Serve / reverse-proxy URL).
    "web_url": None,
    "token": None,
    "username": None,
    "password": None,
    "default_project": "Inbox",
    # Optional: username of the bot/agent account on the board (used by
    # pyvikunja.board for attribution). Also settable via VIKUNJA_BOT_USER.
    "bot_user": None,
    # Optional: identifier of the scheduler job that drives this board
    # (pyvikunja.board.resolve_executor_job_id). Also VIKUNJA_EXECUTOR_JOB_ID.
    "executor_job_id": None,
    # TLS certificate verification. True by default;
    # set false ONLY for local/self-signed deployments.
    "tls_verify": True,
    # HTTP timeout as [connect, read] seconds.
    # A scalar number is also accepted. Set to null ONLY to deliberately
    # disable the timeout.
    "timeout": [3.05, 30.0],
}

_TRUTHY = ("true", "1", "yes", "on")
_FALSY = ("false", "0", "no", "off")


def _parse_bool(value, *, what: str) -> bool:
    """Coerce a config/env value to bool; raise ValueError when ambiguous."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _TRUTHY:
            return True
        if v in _FALSY:
            return False
        raise ValueError(f"{what}: expected a boolean, got {value!r}")
    raise ValueError(f"{what}: expected a boolean, got {value!r}")


def _parse_timeout_str(value, *, what: str):
    """Parse a VIKUNJA_TIMEOUT env string: scalar seconds or ``connect,read``.

    Returns a float or a [connect, read] float list; raises ValueError on
    garbage so a typo fails loudly instead of silently disabling timeouts.
    """
    s = str(value).strip()
    try:
        if "," in s:
            parts = [p.strip() for p in s.split(",")]
            if len(parts) != 2:
                raise ValueError
            out = [float(parts[0]), float(parts[1])]
        else:
            out = float(s)
    except ValueError:
        raise ValueError(
            f"{what}: expected seconds or 'connect,read', got {value!r}"
) from None
    nums = out if isinstance(out, list) else [out]
    if any(n <= 0 for n in nums):
        raise ValueError(f"{what}: timeout values must be > 0, got {value!r}")
    return out


def load_config(config_path: str | Path | None = None) -> dict:
    """Load config from file, falling back to defaults.

    Priority (highest to lowest):
      1. Config file at config_path (or $VIKUNJA_CONFIG_DIR/config.json,
         default ~/.config/vikunja-cli/config.json)
      2. Environment variables:
         - VIKUNJA_BASE_URL
         - VIKUNJA_WEB_URL
         - VIKUNJA_TOKEN
         - VIKUNJA_USERNAME
         - VIKUNJA_PASSWORD
         - VIKUNJA_DEFAULT_PROJECT
      3. Built-in defaults

    ``tls_verify`` is boolean: accept true/false booleans in JSON or
    ``true/false/1/0/yes/no/on/off`` strings from the environment.

    Raises:
        ValueError: if the config file contains invalid JSON, or JSON that
            is not an object (e.g. a list or bare string) — AINT-4: previously a non-dict raised AttributeError from
            ``config.update`` instead of the documented ValueError.
    """
    config = dict(DEFAULTS)

    # 1. Config file
    path = Path(config_path) if config_path else DEFAULT_CONFIG_FILE
    if path.exists():
        with open(path, "r") as f:
            try:
                file_config = json.load(f)
            except json.JSONDecodeError:
                raise ValueError(f"Invalid JSON in config file: {path}")
            if not isinstance(file_config, dict):
                raise ValueError(
                    f"Invalid config file: {path} — expected a JSON object, "
                    f"got {type(file_config).__name__}"
)
            config.update({k: v for k, v in file_config.items() if v is not None})

    # 2. Environment variables (override file config)
    env_vars = {
        "base_url": "VIKUNJA_BASE_URL",
        "web_url": "VIKUNJA_WEB_URL",
        "token": "VIKUNJA_TOKEN",
        "username": "VIKUNJA_USERNAME",
        "password": "VIKUNJA_PASSWORD",
        "default_project": "VIKUNJA_DEFAULT_PROJECT",
    }
    for key, env_name in env_vars.items():
        val = os.environ.get(env_name)
        if val:
            config[key] = val

    # Env timeout override: scalar seconds or "connect,read".
    timeout_env = os.environ.get("VIKUNJA_TIMEOUT")
    if timeout_env:
        config["timeout"] = _parse_timeout_str(
            timeout_env, what="VIKUNJA_TIMEOUT",
)

    # Boolean env override: must not be skipped when val == "false"
    # (plain truthiness would drop the opt-out — the point of the flag).
    tls_env = os.environ.get("VIKUNJA_TLS_VERIFY")
    if tls_env:
        config["tls_verify"] = _parse_bool(
            tls_env, what="VIKUNJA_TLS_VERIFY",
)

    config["tls_verify"] = _parse_bool(
        config.get("tls_verify", True), what="tls_verify",
)

    return config
