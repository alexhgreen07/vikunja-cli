#!/usr/bin/env python3
"""Negative-route integration pins.

Separate module rather than another class inside test_integration.py
to keep that file's size bounded. Same harness:
run via ``python3 scripts/tests/run_tests.py --integration`` or point
VIKUNJA_TEST_BASE_URL / VIKUNJA_TEST_TOKEN at any live instance.

Pins the documented negative API routes from README so a
vikunja:latest (mutable image) upgrade cannot silently rot the docs.
"""

from __future__ import annotations

import os
import sys
import unittest

# Ensure the package is importable
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PKG_DIR = os.path.join(_SCRIPT_DIR, "..")
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

import pytest

try:
    from .integration_test_base import IntegrationTestBase
except ImportError:
    from integration_test_base import IntegrationTestBase
from pyvikunja.client import VikunjaHTTPError


# ======================================================================
# Negative-route contract pins
# ======================================================================

@pytest.mark.integration
class TestNegativeRoutes(IntegrationTestBase, unittest.TestCase):
    """Pin the documented negative API routes.

    README encode live-verified API gotchas in prose (405/422/404
    tables). The test image is vikunja:latest (mutable), so an upgrade can
    quietly change any of these answers and the docs would silently rot.
    This class asserts the documented negatives end-to-end: if a server
    upgrade flips one, the suite fails loudly and the docs get revisited.

    """

    def test_get_task_expand_assignees_rejected(self):
        """README: ``expand=assignees`` is NOT supported — this build
        rejects it outright (422 validation error; the older production
        build silently returned assignees: null instead). Either shape
        means the per-task assignees route is mandatory; pin the loud
        rejection, accepting 400 as the same validation family."""
        task = self._create_task("neg: expand=assignees rejected")
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client.get_task(task["id"], expand=["assignees"])
        self.assertIn(
            ctx.exception.status_code, (400, 422),
            "expand=assignees no longer rejected — check whether the "
            "server now actually expands assignees before trusting it "
            "(README assignees section depends on this being unusable)",
)

    def test_project_tasks_expand_assignees_rejected(self):
        """README: project-task-list ``expand=assignees`` → 422 (the
        expand allow-list on /projects/{id}/tasks excludes assignees/labels
        — error message enumerates the allowed values). Pins the list-level
        half of the assignees-expand gotcha."""
        proj_id = self.test_project["id"]
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client._request(
                "GET", f"/projects/{proj_id}/tasks",
                params={"per_page": 5, "expand": "assignees"},
)
        self.assertEqual(
            ctx.exception.status_code, 422,
            "project-task-list expand=assignees no longer 422 — verify "
            "expansion semantics before changing README's route table",
)

    def test_put_task_labels_method_not_allowed(self):
        """README: ``PUT /tasks/{id}/labels`` (without ``/bulk``) → 405.
        Single attach is POST, whole-set replace is PUT .../labels/bulk;
        this route must stay dead or the documented attach flow is wrong."""
        task = self._create_task("neg: PUT labels 405")
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client._request(
                "PUT", f"/tasks/{task['id']}/labels",
                json_body={"labels": []},
)
        self.assertEqual(
            ctx.exception.status_code, 405,
            "PUT /tasks/{id}/labels no longer 405 — if it now works, the "
            "README label-attach gotcha and client method routing need "
            "re-evaluation (and vice versa: don't trust the route)",
)

    def test_expand_taskfields_header_documented_shapes(self):
        """README: ``X-Expand-Taskfields`` on the project-task list → 404
        (verified live 2026-09-02), so there is no header-driven list-level
        label expansion.

        ROT DETECTED THE DAY THIS PIN WAS WRITTEN (2026-10-17, CI build
        vikunja:latest == 2.5.0): the header is now silently accepted —
        the list answers 200 — and list items carry a populated ``labels``
        array by default (with AND without the header). Both the 404 claim
        and the "task list omits labels" gotcha are stale for the mutable
        :latest tag; they still describe the older production build. This
        test therefore pins the two observed eras and fails loudly on any
        third shape (new 4xx/5xx), so the next behavior change surfaces:

        * 404 — documented pre-2.5 rejection (README as written)
        * 200 + items — header a no-op; labels presence in items is the
                         drift, asserted no further (see README follow-up)

        Follow-up board task tracks the README doc refresh; do NOT
        'fix' this test back to a strict 404 pin without re-verifying
        live against both the CI image and production."""
        task = self._create_task("neg: X-Expand-Taskfields shapes")
        proj_id = self.test_project["id"]
        resp = self.client._session.request(
            "GET", f"{self.base_url}/projects/{proj_id}/tasks",
            params={"per_page": 100},
            headers={
                **self.client._get_auth_header(),
                "X-Expand-Taskfields": "labels",
            },
            timeout=self.client.timeout,
)
        if resp.status_code == 404:
            return # documented pre-2.5 behavior — pin holds as written
        self.assertEqual(
            resp.status_code, 200,
            f"unexpected status {resp.status_code} on project task list "
            "with X-Expand-Taskfields — neither the documented 404 nor "
            "the observed 2.5+ no-op 200; revisit README and this pin",
)
        items = resp.json().get("items", [])
        self.assertTrue(
            any(t["id"] == task["id"] for t in items),
            "created task missing from project list under "
            "X-Expand-Taskfields — list semantics changed again",
)
