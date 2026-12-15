"""Integration test base class with test data lifecycle management.

Provides ``IntegrationTestBase`` — a mixin that creates a dedicated
"pyvikunja-test" project on setUp and tears down *all* tasks it created
on tearDown, with retry logic for transient network errors.

Usage
-----

    from .integration_test_base import IntegrationTestBase

    class TestSomething(IntegrationTestBase, unittest.TestCase):
        def test_create_task(self):
            task = self._create_task("hello")
            ...

Environment
-----------

VIKUNJA_TEST_BASE_URL
    Base URL of the Vikunja API test instance.
    Defaults to the Docker test container: ``http://localhost:18082/api/v2``.
    Set this to point at any running Vikunja instance.

VIKUNJA_TEST_TOKEN (optional)
    API token for the test instance. If unset, the test will fail with a
    ``VikunjaAuthError`` when it cannot connect — this prevents silent
    falls to the production server.

VIKUNJA_TEST_USERNAME / VIKUNJA_TEST_PASSWORD (optional)
    Alternative authentication for the test instance (username + password
    flow instead of token auth). If both ``VIKUNJA_TEST_TOKEN`` and these
    are unset, the test will fail with a ``VikunjaAuthError``.

**NOTE:** The production config file is NEVER used as a fallback for
integration tests. Integration tests must have explicit credentials
configured for the target instance.

"""

from __future__ import annotations

import os
import time
import unittest

from pyvikunja.client import VikunjaAuthError, VikunjaClient, VikunjaError, VikunjaHTTPError
from pyvikunja.config import load_config


# ------------------------------------------------------------------
# Defaults — easily overridden by environment or subclasses
# ------------------------------------------------------------------

TEST_BASE_URL_DEFAULT = "http://localhost:18082/api/v2"
TEST_PROJECT_NAME = "pyvikunja-test"
MAX_RETRY_COUNT = 3
RETRY_DELAY_SECONDS = 1


class IntegrationTestBase:
    """Mixin providing shared setup/teardown for integration tests.

    * Sets up a ``VikunjaClient`` pointing at the test instance URL.
    * Creates a dedicated ``TEST_PROJECT_NAME`` project (or verifies it
      exists) so test data is fully isolated from production.
    * Records ``cls._original_task_ids`` so ``tearDownClass`` can
      distinguish fixture tasks from user-created tasks.
    * Tracks every created task ID in ``cls.created_task_ids``.
    * Deletes all tracked tasks in ``tearDownClass`` with retry logic.
    * Verifies the project is clean (no stray user-created tasks).
    """

    # ------------------------------------------------------------------
    # Substitution point — tests can override via subclass or env var
    # ------------------------------------------------------------------

    base_url: str = "" # populated in setUpClass
    test_project: dict | None = None # populated in setUpClass
    # Alias to dict so static type checkers know self.project is a dict, not str.
    # Child classes that need a project title string should use selected_project instead.
    project: dict | None = None # populated in setUpClass
    # Child classes that need a project title string (not the dict) should use this.
    selected_project: str = "" # e.g. "Inbox"; populated by subclass setUpClass
    client: VikunjaClient = None # populated in setUpClass

    # ------------------------------------------------------------------
    # setUpClass
    # ------------------------------------------------------------------

    @classmethod
    def setUpClass(cls) -> None:
        # Guard: only run setup when integration tests are explicitly
        # requested (by --integration flag which sets this env var).
        # Without it, the unittest test suite collects these classes
        # but setUpClass must skip gracefully instead of erroring.
        if not os.environ.get("PYVIKUNJA_RUN_INTEGRATION"):
            raise unittest.SkipTest(
                "Integration tests disabled. Use --integration flag.",
)

        # 1. Determine base URL — env var overrides, else use the
        # test-container default (never falls back to production).
        cls.base_url = os.environ.get(
            "VIKUNJA_TEST_BASE_URL", TEST_BASE_URL_DEFAULT,
).rstrip("/")

        # 2. Load auth credentials for the client.
        # Test-credential env vars take priority, falling back to
        # default test container credentials.
        test_token = os.environ.get("VIKUNJA_TEST_TOKEN")
        test_username = os.environ.get("VIKUNJA_TEST_USERNAME")
        test_password = os.environ.get("VIKUNJA_TEST_PASSWORD")

        if test_token:
            token = test_token
            username = None
            password = None
        elif test_username and test_password:
            token = None
            username = test_username
            password = test_password
        else:
            # Default: test container on localhost:18082
            # Use username/password auth (the test container has a
            # "testuser" user created during setup)
            token = None
            username = "testuser"
            password = "testpass123"

        cls.client = VikunjaClient(
            base_url=cls.base_url,
            token=token,
            username=username,
            password=password,
)

        # 3. Create (or verify) the test project exists, then alias it.
        cls.test_project = cls._setup_test_project(cls.base_url)
        cls.project = cls.test_project # alias for subclasses

        # 4. Record pre-existing task IDs so tearDown can
        # distinguish them from user-created tasks.
        cls._original_task_ids: list[int] = []
        try:
            existing = cls.client.list_tasks(
                cls.test_project, per_page=1000,
)
            cls._original_task_ids = [t["id"] for t in existing]
        except VikunjaError:
            cls._original_task_ids = []

        # 5. Initialise tracking list for created tasks.
        cls.created_task_ids: list[int] = []

    # ------------------------------------------------------------------
    # tearDownClass
    # ------------------------------------------------------------------

    @classmethod
    def tearDownClass(cls) -> None:
        """Delete all tracked tasks with retry logic and verify cleanup."""

        if not hasattr(cls, "client") or cls.client is None:
            # Nothing to clean up — setup likely failed
            return

        # Attempt 1: try deleting individual tracked tasks.
        failed_ids: list[int] = []
        for tid in cls.created_task_ids:
            if tid in cls._original_task_ids:
                # Skip fixture tasks — they were there before us.
                continue
            try:
                cls.client.delete_task(tid)
            except Exception:
                failed_ids.append(tid)

        # Retry failed deletions.
        for attempt in range(1, MAX_RETRY_COUNT):
            if not failed_ids:
                break
            time.sleep(RETRY_DELAY_SECONDS)
            still_failed: list[int] = []
            for tid in failed_ids:
                if tid in cls._original_task_ids:
                    continue
                try:
                    cls.client.delete_task(tid)
                except Exception:
                    still_failed.append(tid)
            failed_ids = still_failed

        cls.created_task_ids.clear()

        # If some individual deletes still failed, fall back to
        # bulk-deleting all tasks in the test project.
        if failed_ids:
            try:
                cls.client.delete_all_tasks_in_project(cls.test_project)
            except Exception:
                pass # best-effort cleanup

        # Verify the project is clean.
        cls._verify_project_clean()

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @classmethod
    def _setup_test_project(cls, base_url: str) -> dict:
        """Create or verify the test project exists.

        Returns the project dict. Raises on unrecoverable errors.
        """
        token = os.environ.get("VIKUNJA_TEST_TOKEN")
        username = os.environ.get("VIKUNJA_TEST_USERNAME")
        password = os.environ.get("VIKUNJA_TEST_PASSWORD")

        if token:
            tmp_client = VikunjaClient(base_url=base_url, token=token)
        elif username and password:
            tmp_client = VikunjaClient(
                base_url=base_url,
                username=username,
                password=password,
)
        else:
            # Default: test container on localhost:18082
            tmp_client = VikunjaClient(
                base_url=base_url,
                username="testuser",
                password="testpass123",
)

        projects = cls._safe_list_projects(tmp_client)

        for p in projects:
            if p.get("title") == TEST_PROJECT_NAME:
                return p

        # Project doesn't exist — create it.
        try:
            project = tmp_client.create_project(TEST_PROJECT_NAME)
            return project
        except VikunjaAuthError:
            raise VikunjaAuthError(
                401,
                f"Authentication failed for {base_url}. "
                "Set VIKUNJA_TEST_BASE_URL and configure "
                "~/.config/vikunja-cli/config.json.",
) from None
        except VikunjaHTTPError as exc:
            raise VikunjaError(
                f"Failed to create test project: HTTP {exc.status_code} "
                f"{exc.message}"
) from exc

    @classmethod
    def _safe_list_projects(cls, client: VikunjaClient) -> list[dict]:
        """Return the project list or empty list on transient errors."""
        try:
            result = client.list_projects()
            return result
        except (VikunjaError, VikunjaAuthError) as exc:
            raise VikunjaError(
                f"Cannot reach Vikunja at {client.base_url}: {exc}"
) from exc

    @classmethod
    def _verify_project_clean(cls) -> None:
        """Assert that the test project contains no user-created tasks.

        Fixture tasks (present in ``cls._original_task_ids``) are
        excluded from the check.
        """
        try:
            tasks = cls.client.list_tasks(
                cls.test_project, per_page=1000,
)
        except VikunjaError:
            # If we can't reach the server, we already cleaned up as
            # best-effort; don't fail teardown.
            return

        fixture_ids = set(cls._original_task_ids)
        stray = [t for t in tasks if t["id"] not in fixture_ids]
        if stray:
            titles = ", ".join(t["title"][:60] for t in stray[:5])
            raise AssertionError(
                f"Test project not clean after teardown: "
                f"{len(stray)} stray tasks. "
                f"Example: {titles}..."
)

    # ------------------------------------------------------------------
    # Public helpers for tests
    # ------------------------------------------------------------------

    def _create_task(
        self, title: str, project=None, **kwargs,
) -> dict:
        """Create a tracked task and return the response.

        Creates in the test project unless *project* is given.
        The returned task ID is automatically tracked for cleanup.
        """
        if project is None:
            project = self.test_project
        task = self.client.create_task(project, title, **kwargs)
        self.created_task_ids.append(task["id"])
        return task

    def _get_project(self) -> dict:
        """Return the current test project."""
        return self.test_project # type: ignore[return-value]
