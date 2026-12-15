#!/usr/bin/env python3
"""Unified test runner for pyvikunja.

Supports three modes:
    python3 tests/run_tests.py # unit + contract only (default)
    python3 tests/run_tests.py --integration # all tests (unit + contract + integration)
    python3 tests/run_tests.py --list # list available tests

The --integration flag also sets PYVIKUNJA_RUN_INTEGRATION=1 so that
individual test modules can respect the environment variable.

The CLI ``test`` subcommand is a thin wrapper around this script.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run pyvikunja tests.",
        epilog=(
            "If --integration is not given, tests marked with "
            "@pytest.mark.integration (or requiring a live server) "
            "are skipped by default."
),
)
    parser.add_argument(
        "--integration",
        "-i",
        action="store_true",
        default=False,
        help="Run integration tests that require a live Vikunja server.",
)
    parser.add_argument(
        "--list",
        "-l",
        action="store_true",
        help="List available tests without running them.",
)
    parser.add_argument(
        "tests",
        nargs="*",
        default=[],
        help="Specific test files or modules to run (defaults to all in tests/).",
)
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Verbose output.",
)

    args = parser.parse_args()

    # Determine the scripts directory
    script_dir = os.path.dirname(os.path.abspath(__file__))
    parent_dir = os.path.dirname(script_dir)
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)

    # Set environment variable for test modules that check it
    if args.integration:
        os.environ["PYVIKUNJA_RUN_INTEGRATION"] = "1"

    # Build test arguments
    extra_args = []
    if args.verbose:
        extra_args.append("-v")

    # Determine what to test
    if args.tests:
        test_paths = args.tests
    else:
        test_paths = [script_dir]

    # Try pytest first (provides better integration test skipping)
    has_pytest = _try_pytest(script_dir, test_paths, extra_args, args.integration, parent_dir)

    if not has_pytest:
        # Fall back to unittest discover
        print("pytest not available — falling back to unittest discover")
        print("Note: --integration flag has no effect with unittest mode.")
        extra_unittest = ["-s", script_dir, "-v"]
        if args.tests:
            extra_unittest = ["-s", script_dir, "-v"] + args.tests
        result = subprocess.run(
            [sys.executable, "-m", "unittest"] + extra_unittest,
            cwd=parent_dir,
)
        return result.returncode

    return 0


def _try_pytest(
    script_dir: str,
    test_paths: list[str],
    extra_args: list[str],
    run_integration: bool,
    parent_dir: str,
) -> bool:
    """Run tests with pytest. Returns True if pytest is available."""
    try:
        import pytest # noqa: F401
    except ImportError:
        return False

    args = list(extra_args)
    if not run_integration:
        args.append("-m")
        args.append("not integration")
    else:
        # Tell conftest.py to include integration tests
        args.append("--run-integration")
    # Use the tests path so pytest finds conftest.py
    if not test_paths:
        args.append("tests/")
    else:
        # Convert test paths to be relative to parent_dir
        for tp in test_paths:
            if not os.path.isabs(tp):
                tp = os.path.join(parent_dir, tp)
            args.append(os.path.relpath(tp, parent_dir))

    env = os.environ.copy()
    env["PYTHONPATH"] = script_dir
    result = subprocess.run(
        [sys.executable, "-m", "pytest"] + args,
        cwd=parent_dir, # pyvikunja-cli/ dir
        env=env,
)
    return True


if __name__ == "__main__":
    sys.exit(main())
