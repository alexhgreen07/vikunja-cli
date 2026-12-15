"""Pytest configuration for pyvikunja test suite.

Markers
-------
integration
    Tests that require a live Vikunja server. Skipped by default.
    To run them, pass ``--run-integration`` (or short ``-i``) on the
    command line.

Configuration
-------------
The ``--run-integration`` flag is also available to the unittest
runner scripts and the CLI ``test`` subcommand — it sets the
environment variable ``PYVIKUNJA_RUN_INTEGRATION`` which both
test layers respect.
"""

from __future__ import annotations

import os

import pytest


# ------------------------------------------------------------------
# Custom markers
# ------------------------------------------------------------------

def pytest_addoption(parser: pytest.Parser) -> None:
    """Add --run-integration flag to pytest."""
    parser.addoption(
        "--run-integration",
        action="store_true",
        default=False,
        help="Run integration tests that require a live Vikunja server.",
)


def pytest_configure(config: pytest.Config) -> None:
    """Register the ``integration`` marker and propagate the flag."""
    config.addinivalue_line(
        "markers",
        "integration: mark test as requiring a live Vikunja server",
)
    # Also set an env var so unittest-based tests can check it
    if config.getoption("--run-integration"):
        os.environ["PYVIKUNJA_RUN_INTEGRATION"] = "1"


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item],
) -> None:
    """Skip ``integration``-marked tests unless --run-integration is given."""
    if config.getoption("--run-integration"):
        return # User wants integration tests — don't skip anything

    skip_integration = pytest.mark.skip(
        "Integration test (use --run-integration / -i to run)",
)
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip_integration)
