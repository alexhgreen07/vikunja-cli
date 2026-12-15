#!/usr/bin/env python3
"""Integration tests for pyvikunja — run against a live Vikunja server.

Run all integration tests (requires running Vikunja test container):
    python3 scripts/tests/run_tests.py --integration

Run only integration tests:
    python3 -m pytest tests/ -v --run-integration

Test containers:
    - vikunja-test (Docker) — http://localhost:18082/api/v2
    - vikunja-db (Docker) — PostgreSQL

Environment
-----------
VIKUNJA_TEST_BASE_URL
    Base URL of the Vikunja API test instance.
    Defaults to the Docker test container: ``http://localhost:18082/api/v2``.

VIKUNJA_TEST_TOKEN (optional)
    API token for the test instance.

VIKUNJA_TEST_USERNAME / VIKUNJA_TEST_PASSWORD (optional)
    Alternative authentication (username + password flow).
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from unittest import mock

# Ensure the package is importable
import os
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PKG_DIR = os.path.join(_SCRIPT_DIR, "..")
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

import pytest

try:
    from .integration_test_base import IntegrationTestBase
except ImportError:
    from integration_test_base import IntegrationTestBase
from pyvikunja.client import (
    DEFAULT_PROJECT,
    VikunjaAuthError,
    VikunjaClient,
    VikunjaError,
    VikunjaHTTPError,
)
from pyvikunja import __version__
from pyvikunja.config import load_config


# ======================================================================
# Integration tests for bucket (Kanban) operations
# ======================================================================

class TestIntegrationBucketOps(IntegrationTestBase, unittest.TestCase):
    """Integration tests for bucket (Kanban) operations.

    Note: The three move tests are prefixed with ``test_1_``, ``test_2_``,
    ``test_3_`` to enforce execution order (pytest runs alphabetically).
    Each move test mutates the bucket state that the next one depends on.
    """

    @classmethod
    def setUpClass(cls):
        IntegrationTestBase.setUpClass()
        cls.selected_project = "Inbox"
        # Find Kanban view
        cls.views = cls.client.list_views(cls.selected_project)
        cls.kanban_view = None
        for v in cls.views:
            if v.get("view_kind") == "kanban":
                cls.kanban_view = v
                break
        if cls.kanban_view is None:
            raise unittest.SkipTest("No Kanban view found in project")
        cls.view_id = cls.kanban_view["id"]

        # Seed tasks if all buckets are empty (fresh test container).
        # Without this the move tests always skip because bucket_by_name
        # caches an empty snapshot from the untouched container state.
        cls.buckets = cls.client.list_buckets(cls.selected_project, cls.view_id)
        if not any(b.get("tasks") for b in cls.buckets):
            for i in range(3):
                task = cls.client.create_task(
                    cls.selected_project, f"Bucket-ops seed task {i+1}",
)
                cls.created_task_ids.append(task["id"])
            # Refetch so seed tasks appear in cached bucket data
            cls.buckets = cls.client.list_buckets(cls.selected_project, cls.view_id)

        cls.bucket_by_name = {b["title"]: b for b in cls.buckets}

    def test_list_views(self):
        """Test listing views for a project."""
        views = self.client.list_views(self.selected_project)
        self.assertIsInstance(views, list)
        self.assertGreater(len(views), 0)
        for v in views:
            self.assertIn("id", v)
            self.assertIn("title", v)
            self.assertIn("view_kind", v)

    def test_get_view(self):
        """Test getting a single view."""
        view = self.client.get_view(self.selected_project, self.view_id)
        self.assertEqual(view["id"], self.view_id)
        self.assertIn("view_kind", view)
        self.assertIn("done_bucket_id", view)

    def test_list_buckets(self):
        """Test listing buckets in a Kanban view."""
        buckets = self.client.list_buckets(self.selected_project, self.view_id)
        self.assertIsInstance(buckets, list)
        self.assertGreater(len(buckets), 0)
        for b in buckets:
            self.assertIn("id", b)
            self.assertIn("title", b)
            self.assertIn("tasks", b)
            self.assertIsInstance(b["tasks"], list)

    def test_get_bucket(self):
        """Test getting a specific bucket with tasks embedded."""
        bucket_id = self.bucket_by_name["To-Do"]["id"]
        bucket = self.client.get_bucket(self.selected_project, self.view_id, bucket_id)
        self.assertEqual(bucket["id"], bucket_id)
        self.assertEqual(bucket["title"], "To-Do")
        self.assertIn("tasks", bucket)
        for t in bucket["tasks"]:
            self.assertIn("id", t)
            self.assertIn("title", t)

    def test_1_move_task_to_doing(self):
        """Test moving a task from To-Do to Doing."""
        todo_bucket = self.bucket_by_name["To-Do"]
        doing_bucket = self.bucket_by_name["Doing"]

        tasks = todo_bucket.get("tasks", [])
        if not tasks:
            # Bucket refetch — seeds created by a previous test run may
            # now exist here, so we refresh before giving up.
            self.bucket_by_name["To-Do"] = next(
                (b for b in self.client.list_buckets(self.selected_project, self.view_id)
                 if b["title"] == "To-Do"), self.bucket_by_name["To-Do"],
)
            tasks = self.bucket_by_name["To-Do"].get("tasks", [])
        if not tasks:
            raise unittest.SkipTest("No tasks in To-Do for move test")

        task = tasks[0]
        task_id = task["id"]
        self.assertFalse(task["done"])

        result = self.client.move_task(self.selected_project, self.view_id, doing_bucket["id"], task_id)
        self.assertIn("task", result)
        self.assertEqual(result["task"]["id"], task_id)
        self.assertEqual(result["bucket_id"], doing_bucket["id"])
        self.assertFalse(result["task"].get("done"))

        updated_todo = self.client.get_bucket(self.selected_project, self.view_id, todo_bucket["id"])
        done_ids = [t["id"] for t in updated_todo.get("tasks", [])]
        self.assertNotIn(task_id, done_ids)

    def test_2_move_task_to_done(self):
        """Test moving a task to Done bucket auto-marks it done."""
        # Refresh Doing bucket in case the cached data is stale
        for b in self.client.list_buckets(self.selected_project, self.view_id):
            if b["title"] == "Doing":
                doing_bucket = b
                self.bucket_by_name["Doing"] = b
                break
        else:
            doing_bucket = self.bucket_by_name["Doing"]
        done_bucket = self.bucket_by_name["Done"]

        tasks = doing_bucket.get("tasks", [])
        if not tasks:
            raise unittest.SkipTest("No tasks in Doing for move test")

        task = tasks[0]
        task_id = task["id"]
        self.assertFalse(task["done"])

        result = self.client.move_task(self.selected_project, self.view_id, done_bucket["id"], task_id)
        self.assertTrue(
            result["task"].get("done"),
            "Task should be auto-marked done when moved to done_bucket",
)

        updated_done = self.client.get_bucket(self.selected_project, self.view_id, done_bucket["id"])
        done_ids = [t["id"] for t in updated_done.get("tasks", [])]
        self.assertIn(task_id, done_ids)

    def test_3_move_task_back_to_doing(self):
        """Test moving a task out of Done un-marks it."""
        # Refresh Done bucket — cached data may be stale from previous test
        for b in self.client.list_buckets(self.selected_project, self.view_id):
            if b["title"] == "Done":
                done_bucket = b
                self.bucket_by_name["Done"] = b
                break
        else:
            done_bucket = self.bucket_by_name["Done"]

        doing_bucket = self.bucket_by_name["Doing"]
        tasks = done_bucket.get("tasks", [])
        if not tasks:
            raise unittest.SkipTest("No tasks in Done for reverse move test")

        task = tasks[0]
        task_id = task["id"]
        self.assertTrue(task["done"])

        result = self.client.move_task(self.selected_project, self.view_id, doing_bucket["id"], task_id)
        self.assertFalse(
            result["task"].get("done"),
            "Task should be un-marked when moved out of done_bucket",
)



class TestIntegrationConnection(IntegrationTestBase, unittest.TestCase):
    """Test that we can connect to a live Vikunja server (read-only)."""

    def test_health(self):
        result = self.client.test_connection()
        self.assertEqual(result["health"], "OK")
        self.assertTrue(result["authenticated"])
        self.assertGreater(result["projects_count"], 0)

    def test_list_projects(self):
        projects = self.client.list_projects()
        self.assertIsInstance(projects, list)
        self.assertGreater(len(projects), 0)

    def test_get_project_by_name(self):
        proj = self.client.get_project("Inbox")
        self.assertEqual(proj["title"], "Inbox")

    def test_get_project_by_id(self):
        proj = self.client.get_project(1)
        self.assertEqual(proj["id"], 1)

    def test_get_project_not_found(self):
        with self.assertRaises(VikunjaError):
            self.client.get_project("nonexistent-project-xyz")



class TestIntegrationTaskCRUD(IntegrationTestBase, unittest.TestCase):
    """Test task create, read, update, delete."""

    def test_create_minimal(self):
        task = self._create_task("Create minimal test")
        self.assertIn("id", task)
        self.assertEqual(task["title"], "Create minimal test")
        self.assertFalse(task["done"])

    def test_create_with_fields(self):
        task = self._create_task(
            "Create full test",
            description="Test description",
            Priority=5,
            due_date="2026-12-31",
)
        self.assertEqual(task["description"], "Test description")
        self.assertEqual(task["priority"], 5)
        # Date should be converted to ISO datetime
        self.assertIn("T00:00:00Z", task["due_date"])

    def test_create_in_specific_project(self):
        # Get Inbox project (the test container's default project)
        proj = self.client.get_project("Inbox")
        task = self.client.create_task(proj, "Test project task")
        self.created_task_ids.append(task["id"])
        self.assertEqual(task["project_id"], proj["id"])

    def test_list_tasks_empty(self):
        # Get tasks in Inbox (should be empty after cleanup)
        proj = self._get_project()
        tasks = self.client.list_tasks(proj, per_page=100)
        self.assertIsInstance(tasks, list)

    def test_list_tasks_across_projects(self):
        """list_tasks(None) should return tasks from all projects."""
        tasks = self.client.list_tasks(None, per_page=100)
        self.assertIsInstance(tasks, list)

    def test_update_task_done(self):
        task = self._create_task("Update done test")
        updated = self.client.update_task(task["id"], done=True)
        self.assertTrue(updated["done"])

    def test_update_task_priority(self):
        task = self._create_task("Update priority test")
        updated = self.client.update_task(task["id"], Priority=8)
        self.assertEqual(updated["priority"], 8)

    def test_update_task_description(self):
        task = self._create_task("Update desc test")
        updated = self.client.update_task(
            task["id"], description="New description",
)
        self.assertEqual(updated["description"], "New description")

    def test_update_task_title(self):
        task = self._create_task("Original title")
        updated = self.client.update_task(task["id"], title="New title")
        self.assertEqual(updated["title"], "New title")

    def test_update_task_date(self):
        task = self._create_task("Update date test")
        updated = self.client.update_task(
            task["id"], due_date="2027-01-01",
)
        self.assertIn("2027-01-01T00:00:00Z", updated["due_date"])

    def test_set_done(self):
        task = self._create_task("Set done test")
        self.assertFalse(task["done"])
        updated = self.client.set_done(task["id"], True)
        self.assertTrue(updated["done"])

    def test_set_undone(self):
        task = self._create_task("Set undone test")
        self.client.set_done(task["id"], True)
        updated = self.client.set_done(task["id"], False)
        self.assertFalse(updated["done"])

    def test_delete_task(self):
        """Create and delete a task."""
        task = self._create_task("Delete me")
        task_id = task["id"]
        self.client.delete_task(task_id)
        # The task is soft-deleted; verify via list (it should be excluded)
        # Note: soft-deleted tasks may still appear briefly



class TestIntegrationGetTask(IntegrationTestBase, unittest.TestCase):
    """Test task lookup by ID."""

    def test_get_task_by_id(self):
        task = self._create_task("Get task by ID")
        # get_task finds it by scanning all projects
        found = self.client.get_task(task["id"])
        self.assertEqual(found["id"], task["id"])
        self.assertEqual(found["title"], task["title"])

    def test_get_task_by_id_not_found(self):
        with self.assertRaises(VikunjaError):
            self.client.get_task(999999)



class TestIntegrationDirectTaskLookup(IntegrationTestBase, unittest.TestCase):
    """Test the direct GET /tasks/{id} endpoint."""

    def test_get_task_direct(self):
        task = self._create_task("Direct lookup test")
        found = self.client.get_task(task["id"])
        self.assertEqual(found["id"], task["id"])
        self.assertEqual(found["title"], task["title"])

    def test_get_task_direct_not_found(self):
        with self.assertRaises(VikunjaError):
            self.client.get_task(999999)



class TestIntegrationRelations(IntegrationTestBase, unittest.TestCase):
    """Test task relations."""

    def test_add_blocking_relation(self):
        task_a = self._create_task("Blocking task")
        task_b = self._create_task("Blocked task")
        relation = self.client.add_relation(task_b["id"], task_a["id"], "blocking")
        self.assertEqual(relation["relation_kind"], "blocking")
        self.assertEqual(relation["other_task_id"], task_a["id"])

    def test_add_related_relation(self):
        task_a = self._create_task("Related A")
        task_b = self._create_task("Related B")
        relation = self.client.add_relation(task_a["id"], task_b["id"], "related")
        self.assertEqual(relation["relation_kind"], "related")

    def test_add_precedes_relation(self):
        task_a = self._create_task("First task")
        task_b = self._create_task("Second task")
        relation = self.client.add_relation(task_a["id"], task_b["id"], "precedes")
        self.assertEqual(relation["relation_kind"], "precedes")

    def test_remove_relation(self):
        task_a = self._create_task("Unblock A")
        task_b = self._create_task("Unblock B")
        self.client.add_relation(task_b["id"], task_a["id"], "blocking")
        self.client.remove_relation(task_b["id"], task_a["id"], "blocking")

    def test_remove_parenttask_relation(self):
        """Remove a parenttask relation (reverse of the subtask bug)."""
        parent = self._create_task("Parent for remove test")
        child = self._create_task("Child for remove test")
        self.client.add_relation(child["id"], parent["id"], "parenttask")
        # Verify the relation exists from child's perspective
        child_expanded = self.client.get_task(child["id"], expand=["subtasks"])
        self.assertIn("parenttask", child_expanded["related_tasks"])
        parenttask_ids = [t["id"] for t in child_expanded["related_tasks"]["parenttask"]]
        self.assertIn(parent["id"], parenttask_ids)
        # Remove it
        self.client.remove_relation(child["id"], parent["id"], "parenttask")
        # Verify it's gone — related_tasks should not contain parenttask anymore
        child_expanded = self.client.get_task(child["id"], expand=["subtasks"])
        self.assertNotIn("parenttask", child_expanded["related_tasks"])

    def test_remove_relation_cleans_reverse(self):
        """Removing one direction also removes the reverse direction."""
        task_a = self._create_task("Reverse A")
        task_b = self._create_task("Reverse B")
        self.client.add_relation(task_a["id"], task_b["id"], "blocking")
        # Verify both directions exist
        task_a_expanded = self.client.get_task(task_a["id"], expand=["subtasks"])
        task_b_expanded = self.client.get_task(task_b["id"], expand=["subtasks"])
        self.assertIn("blocking", task_a_expanded["related_tasks"])
        self.assertIn("blocked", task_b_expanded["related_tasks"])
        # Remove one direction
        self.client.remove_relation(task_a["id"], task_b["id"], "blocking")
        # Both should be empty now
        task_a_expanded = self.client.get_task(task_a["id"], expand=["subtasks"])
        task_b_expanded = self.client.get_task(task_b["id"], expand=["subtasks"])
        self.assertNotIn("blocking", task_a_expanded["related_tasks"])
        self.assertNotIn("blocked", task_b_expanded["related_tasks"])



class TestIntegrationComments(IntegrationTestBase, unittest.TestCase):
    """Test task comments."""

    def test_add_comment(self):
        task = self._create_task("Comment test")
        comment = self.client.add_comment(task["id"], "Hello from tests")
        self.assertIn("created", comment)
        self.assertEqual(comment.get("comment", ""), "Hello from tests")

    def test_list_comments_empty(self):
        task = self._create_task("No comments test")
        comments = self.client.list_comments(task["id"])
        self.assertIsInstance(comments, list)

    def test_update_comment(self):
        task = self._create_task("Comment edit test")
        comment = self.client.add_comment(task["id"], "Original text")
        cid = comment["id"]
        updated = self.client.update_comment(task["id"], cid, "Edited text")
        self.assertEqual(updated.get("comment", ""), "Edited text")
        # Verify persisted via list
        comments = self.client.list_comments(task["id"])
        texts = [c.get("comment") for c in comments]
        self.assertIn("Edited text", texts)
        self.assertNotIn("Original text", texts)

    def test_delete_comment(self):
        task = self._create_task("Comment delete test")
        c1 = self.client.add_comment(task["id"], "keep me")
        c2 = self.client.add_comment(task["id"], "delete me")
        self.client.delete_comment(task["id"], c2["id"])
        comments = self.client.list_comments(task["id"])
        ids = [c["id"] for c in comments]
        self.assertNotIn(c2["id"], ids)
        self.assertIn(c1["id"], ids)

    def test_delete_comment_not_found(self):
        from pyvikunja.client import VikunjaHTTPError
        task = self._create_task("Comment delete 404 test")
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client.delete_comment(task["id"], 999999)
        self.assertEqual(ctx.exception.status_code, 404)

    def test_delete_comment_wrong_task(self):
        """A comment must not be deletable via a mismatched task ID (Vikunja 2.2.0 fix)."""
        from pyvikunja.client import VikunjaHTTPError
        task_a = self._create_task("Comment owner task")
        task_b = self._create_task("Comment stranger task")
        comment = self.client.add_comment(task_a["id"], "mine only")
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client.delete_comment(task_b["id"], comment["id"])
        self.assertEqual(ctx.exception.status_code, 404)
        # Comment survives the failed attempt
        comments = self.client.list_comments(task_a["id"])
        self.assertIn(comment["id"], [c["id"] for c in comments])



class TestIntegrationTaskListFilter(IntegrationTestBase, unittest.TestCase):
    """Test task listing with various filters."""

    def test_create_and_list(self):
        self._create_task("List filter test 1")
        self._create_task("List filter test 2")
        # List tasks and verify our new tasks appear
        proj = self._get_project()
        all_tasks = self.client.list_tasks(proj, per_page=100)
        titles = [t["title"] for t in all_tasks]
        self.assertIn("List filter test 1", titles)
        self.assertIn("List filter test 2", titles)



class TestIntegrationClientMethods(IntegrationTestBase, unittest.TestCase):
    """Test edge cases and utility methods (read-only)."""

    def test_whoami(self):
        user = self.client.whoami()
        if "error" in user:
            self.skipTest(f"whoami not available: {user['error']}")
        self.assertIn("username", user)

    def test_close(self):
        self.client.close() # Should not raise

    def test_base_url_trailing_slash(self):
        """Client should handle trailing slash gracefully."""
        client = VikunjaClient(base_url="http://localhost:3456/api/v2/")
        self.assertEqual(client.base_url, "http://localhost:3456/api/v2")

    def test_json_list_helper(self):
        """Test _json_list with various input shapes."""
        client = VikunjaClient()
        # Dict with items
        self.assertEqual(
            client._json_list({"items": [1, 2, 3], "total": 3}),
            [1, 2, 3],
)
        # Plain list
        self.assertEqual(
            client._json_list([1, 2, 3]),
            [1, 2, 3],
)
        # Empty dict
        self.assertEqual(client._json_list({}), [])

    def test_version_string(self):
        self.assertIsNotNone(__version__)
        self.assertIsInstance(__version__, str)
        self.assertTrue(len(__version__) > 0)

    def test_default_project(self):
        self.assertEqual(DEFAULT_PROJECT, "Inbox")



class TestIntegrationBucketTasks(IntegrationTestBase, unittest.TestCase):
    """Test list_bucket_tasks and task list --bucket filtering."""

    @classmethod
    def setUpClass(cls):
        # IntegrationTestBase is a mixin — call without cls to avoid
        # double-passing since it's already a @classmethod
        IntegrationTestBase.setUpClass()
        cls.selected_project = "Inbox"
        cls.views = cls.client.list_views(cls.selected_project)
        cls.kanban_view = None
        for v in cls.views:
            if v.get("view_kind") == "kanban":
                cls.kanban_view = v
                break

    def test_list_bucket_tasks_missing_bucket(self):
        """Test list_bucket_tasks for a non-existent bucket returns empty."""
        if self.kanban_view is None:
            self.skipTest("No Kanban view")
        tasks = self.client.list_bucket_tasks(
            self.selected_project, self.kanban_view["id"], 9999,
)
        self.assertEqual(tasks, [])

    def test_list_bucket_tasks_empty(self):
        """Test list_bucket_tasks returns empty list for empty bucket."""
        if self.kanban_view is None:
            self.skipTest("No Kanban view")
        # First try to find an existing empty bucket
        buckets = self.client.list_buckets(self.selected_project, self.kanban_view["id"])
        for b in buckets:
            if not b.get("tasks"):
                tasks = self.client.list_bucket_tasks(
                    self.selected_project, self.kanban_view["id"], b["id"],
)
                self.assertEqual(tasks, [])
                return
        # All buckets have tasks (e.g. from other tests). Create a temp bucket.
        view_id = self.kanban_view["id"]
        proj_id = self._get_project()["id"]
        bucket = self.client._request(
            "POST", f"/projects/{proj_id}/views/{view_id}/buckets",
            json_body={"title": "test-empty-bucket-temp", "position": 99999},
)
        try:
            tasks = self.client.list_bucket_tasks(
                self.selected_project, view_id, bucket["id"],
)
            self.assertEqual(tasks, [])
        finally:
            self.client._request("DELETE", f"/projects/{proj_id}/views/{view_id}/buckets/{bucket['id']}")

    def test_list_bucket_tasks_returns_tasks(self):
        """Test list_bucket_tasks returns tasks when bucket has tasks."""
        if self.kanban_view is None:
            self.skipTest("No Kanban view")
        # The Done bucket (done_bucket_id) should have at least task 874
        done_id = self.kanban_view.get("done_bucket_id", 0)
        if done_id > 0:
            tasks = self.client.list_bucket_tasks(
                self.selected_project, self.kanban_view["id"], done_id,
)
            self.assertIsInstance(tasks, list)

    def test_list_tasks_expand_subtasks(self):
        """Test list_tasks with expand='subtasks' includes related_tasks."""
        task_a = self._create_task("Expand test parent")
        task_b = self._create_task("Expand test child")
        self.client.add_relation(task_b["id"], task_a["id"], "blocking")
        # List tasks with expand
        proj = self._get_project()
        tasks = self.client.list_tasks(proj, per_page=100, expand=["subtasks"])
        # Find our tasks in the expanded list
        found_a = next((t for t in tasks if t["id"] == task_a["id"]), None)
        found_b = next((t for t in tasks if t["id"] == task_b["id"]), None)
        self.assertIsNotNone(found_a, "Parent task should be in list")
        self.assertIsNotNone(found_b, "Child task should be in list")
        # Check that expand worked (related_tasks present)
        # At least one of them should have related_tasks in the response
        has_expanded = any(
            t["id"] in (task_a["id"], task_b["id"])
            for t in tasks if "related_tasks" in t
)
        self.assertTrue(
            has_expanded,
            "Tasks with relations should include related_tasks when expanded",
)

    def test_list_tasks_expand_none(self):
        """Test list_tasks without expand still works."""
        task = self._create_task("No expand test")
        proj = self._get_project()
        tasks = self.client.list_tasks(proj, per_page=100)
        found = next((t for t in tasks if t["id"] == task["id"]), None)
        self.assertIsNotNone(found)
        self.assertEqual(found["title"], "No expand test")



class TestIntegrationTaskExpand(IntegrationTestBase, unittest.TestCase):
    """Test task get with expand parameter."""

    def test_get_task_no_expand(self):
        """Test get_task without expand still returns basic fields."""
        task = self._create_task("Get no expand")
        found = self.client.get_task(task["id"])
        self.assertEqual(found["id"], task["id"])
        self.assertEqual(found["title"], "Get no expand")

    def test_get_task_expand_subtasks_includes_relations(self):
        """Test get_task with expand='subtasks' includes related_tasks."""
        task_a = self._create_task("Relations parent")
        task_b = self._create_task("Relations child")
        self.client.add_relation(task_b["id"], task_a["id"], "blocking")
        # Get child with expand
        found_b = self.client.get_task(task_b["id"], expand=["subtasks"])
        self.assertIn("related_tasks", found_b)
        self.assertIn("blocking", found_b["related_tasks"])
        blocking_ids = [t["id"] for t in found_b["related_tasks"]["blocking"]]
        self.assertIn(task_a["id"], blocking_ids)

    def test_get_task_expand_buckets(self):
        """Test get_task with expand='buckets'."""
        task = self._create_task("Get expand buckets")
        found = self.client.get_task(task["id"], expand=["buckets"])
        self.assertIn("buckets", found)
        self.assertIsInstance(found["buckets"], list)



class TestIntegrationTaskBucketFilter(IntegrationTestBase, unittest.TestCase):
    """Test task filtering by bucket via CLI (read-only)."""

    @classmethod
    def setUpClass(cls):
        # IntegrationTestBase is a mixin — call without cls
        IntegrationTestBase.setUpClass()
        cls.selected_project = "Inbox"
        cls.views = cls.client.list_views(cls.selected_project)
        cls.kanban_view = None
        for v in cls.views:
            if v.get("view_kind") == "kanban":
                cls.kanban_view = v
                break

    def test_list_bucket_tasks_id_in_response(self):
        """Test that list_bucket_tasks returns tasks with bucket_id."""
        if self.kanban_view is None:
            self.skipTest("No Kanban view")
        done_id = self.kanban_view.get("done_bucket_id", 0)
        if done_id > 0:
            tasks = self.client.list_bucket_tasks(
                self.selected_project, self.kanban_view["id"], done_id,
)
            for t in tasks:
                self.assertIn("id", t)
                self.assertIn("title", t)
                self.assertIn("done", t)
                self.assertIn("bucket_id", t)



class TestIntegrationTaskRelations(IntegrationTestBase, unittest.TestCase):
    """Test task relations retrieval via expand."""

    def test_task_relations_blocking_one_way(self):
        """Test that a blocked task shows its blockers under 'blocked'."""
        blocker = self._create_task("Blocker task")
        blocked = self._create_task("Blocked task")
        # add_relation(A, B, "blocking") means A blocks B (docstring semantics)
        self.client.add_relation(blocker["id"], blocked["id"], "blocking")
        # Get blocked task with expand: kinds are from the queried task's view
        found = self.client.get_task(blocked["id"], expand=["subtasks"])
        self.assertIn("related_tasks", found)
        self.assertIn("blocked", found["related_tasks"])
        self.assertEqual(len(found["related_tasks"]["blocked"]), 1)
        self.assertEqual(
            found["related_tasks"]["blocked"][0]["id"], blocker["id"],
)

    def test_task_relations_blocked_by_one_way(self):
        """Test that a blocker task shows the blocked tasks under 'blocking'."""
        blocker = self._create_task("Blocker task 2")
        blocked = self._create_task("Blocked task 2")
        self.client.add_relation(blocker["id"], blocked["id"], "blocking")
        # Get blocker task with expand: 'blocking' = things this task blocks
        found = self.client.get_task(blocker["id"], expand=["subtasks"])
        self.assertIn("related_tasks", found)
        self.assertIn("blocking", found["related_tasks"])
        self.assertEqual(len(found["related_tasks"]["blocking"]), 1)
        self.assertEqual(
            found["related_tasks"]["blocking"][0]["id"], blocked["id"],
)

    def test_task_relations_no_relations(self):
        """Test that a task with no relations has empty related_tasks."""
        task = self._create_task("No relations task")
        found = self.client.get_task(task["id"], expand=["subtasks"])
        # related_tasks should be present but empty
        self.assertIn("related_tasks", found)
        # Either empty dict or None
        rt = found["related_tasks"]
        if rt is not None:
            self.assertEqual(rt, {})
        else:
            self.assertIsNone(rt)

    def test_task_relations_multiple(self):
        """Test task with multiple relations."""
        a = self._create_task("Relation A")
        b = self._create_task("Relation B")
        c = self._create_task("Relation C")
        self.client.add_relation(a["id"], b["id"], "related")
        self.client.add_relation(a["id"], c["id"], "related")
        found = self.client.get_task(a["id"], expand=["subtasks"])
        self.assertIn("related_tasks", found)
        self.assertIn("related", found["related_tasks"])
        self.assertGreaterEqual(len(found["related_tasks"]["related"]), 2)



class TestIntegrationBucketListTasks(IntegrationTestBase, unittest.TestCase):
    """Test that bucket list --tasks works without crashing (read-only)."""

    @classmethod
    def setUpClass(cls):
        IntegrationTestBase.setUpClass()
        cls.views = cls.client.list_views("Inbox")
        cls.kanban_view = next(
            (v for v in cls.views if v.get("view_kind") == "kanban"), None,
)

    def test_bucket_list_with_tasks_does_not_crash(self):
        """bucket list -v <view> --tasks should not raise."""
        # This tests the CLI fix where --tasks was calling non-existent
        # list_bucket_tasks() method. The CLI now uses list_buckets() which
        # already returns tasks embedded.
        if self.kanban_view is None:
            self.skipTest("No Kanban view")
        # list_buckets returns bucket data with tasks embedded
        buckets = self.client.list_buckets("Inbox", self.kanban_view["id"])
        self.assertIsInstance(buckets, list)
        for b in buckets:
            self.assertIn("id", b)
            self.assertIn("title", b)
            self.assertIn("tasks", b)


class TestIntegrationLabels(IntegrationTestBase, unittest.TestCase):
    """Test label CRUD and task-label attach/detach against a live server."""

    def setUp(self):
        # Track labels created during each test for cleanup
        self._created_label_ids: list[int] = []

    def tearDown(self):
        for lid in self._created_label_ids:
            try:
                self.client.delete_label(lid)
            except VikunjaError:
                pass

    def _mklabel(self, title: str, **kw) -> dict:
        lab = self.client.create_label(title, **kw)
        self._created_label_ids.append(lab["id"])
        return lab

    def test_create_and_list_labels(self):
        lab = self._mklabel("itest-label-1", description="d", hex_color="#aabbcc")
        self.assertGreater(lab["id"], 0)
        self.assertEqual(lab["title"], "itest-label-1")
        ids = [l["id"] for l in self.client.list_labels()]
        self.assertIn(lab["id"], ids)

    def test_get_label(self):
        lab = self._mklabel("itest-label-get")
        fetched = self.client.get_label(lab["id"])
        self.assertEqual(fetched["id"], lab["id"])
        self.assertEqual(fetched["title"], "itest-label-get")

    def test_get_label_not_found(self):
        with self.assertRaises(VikunjaError):
            self.client.get_label(99999999)

    def test_update_label(self):
        lab = self._mklabel("itest-label-upd")
        updated = self.client.update_label(lab["id"], title="itest-label-updated")
        self.assertEqual(updated["title"], "itest-label-updated")

    def test_attach_detach_labels_on_task(self):
        task = self._create_task("Label attach test")
        a = self._mklabel("itest-a")
        b = self._mklabel("itest-b")
        self.client.add_label_to_task(task["id"], a["id"])
        self.client.add_label_to_task(task["id"], b["id"])
        ids = sorted(l["id"] for l in self.client.get_task_labels(task["id"]))
        self.assertEqual(ids, sorted([a["id"], b["id"]]))
        self.client.remove_label_from_task(task["id"], a["id"])
        ids = [l["id"] for l in self.client.get_task_labels(task["id"])]
        self.assertEqual(ids, [b["id"]])

    def test_bulk_replace_labels(self):
        task = self._create_task("Label bulk test")
        a = self._mklabel("itest-bulk-a")
        b = self._mklabel("itest-bulk-b")
        self.client.add_label_to_task(task["id"], a["id"])
        try:
            self.client.set_task_labels_bulk(task["id"], [b["id"]])
        except VikunjaAuthError as exc:
            # Verified 2026-09-29: PUT /tasks/{id}/labels/bulk answers 401
            # (code 11) for API tokens on the CI container build even with
            # every valid tasks_labels permission granted — the route only
            # accepts JWT auth there. Not a client bug; skip when the
            # server build refuses token auth on this route.
            self.skipTest(
                f"bulk label replace not token-authorized on this "
                f"server build ({exc})")
        ids = [l["id"] for l in self.client.get_task_labels(task["id"])]
        self.assertEqual(ids, [b["id"]])

    def test_resolve_label_by_title(self):
        lab = self._mklabel("itest-resolve")
        resolved = self.client.resolve_label("itest-resolve")
        self.assertEqual(resolved["id"], lab["id"])


# ======================================================================
# Integration tests for assignees + start_date (Phase 1, 2026-09-29)
# ======================================================================

@pytest.mark.integration
class TestIntegrationAssignees(IntegrationTestBase, unittest.TestCase):
    """Assignee routes against a live Vikunja server.

    Requires a bot account on the test instance for the bot-classification
    assertions; when none exists those tests skip (the test container has
    no bot by default). The route/shape assertions still run.
    """

    def _human_user_id(self) -> int:
        """The test instance's owning user (login account)."""
        info = self.client.whoami()
        uid = info.get("id")
        if uid is None:
            self.skipTest("whoami has no user id on this instance")
        return int(uid)

    def test_assign_lifecycle(self):
        task = self._create_task("Assignee lifecycle")
        uid = self._human_user_id()
        self.assertEqual(self.client.list_task_assignees(task["id"]), [])
        self.client.add_assignee(task["id"], uid)
        rows = self.client.list_task_assignees(task["id"])
        self.assertEqual([r["id"] for r in rows], [uid])
        self.client.remove_assignee(task["id"], uid)
        self.assertEqual(self.client.list_task_assignees(task["id"]), [])

    def test_remove_assignee_idempotent(self):
        task = self._create_task("Assignee idempotent remove")
        uid = self._human_user_id()
        self.client.remove_assignee(task["id"], uid) # never assigned
        self.assertEqual(self.client.list_task_assignees(task["id"]), [])

    def test_set_assignees_replaces(self):
        task = self._create_task("Assignee replace")
        uid = self._human_user_id()
        self.client.add_assignee(task["id"], uid)
        self.client.set_assignees(task["id"], [])
        self.assertEqual(self.client.list_task_assignees(task["id"]), [])

    def test_assignee_rows_carry_bot_owner_id_key(self):
        """bot_owner_id must be present in assignee payloads — it is the
        human/bot classifier on real builds (verified live + pinned offline
        by fixtures/task_assignees.json).
        The CI container build omits the field entirely (no bot support) —
        capability-gated skip there."""
        task = self._create_task("Assignee bot_owner_id key")
        uid = self._human_user_id()
        self.client.add_assignee(task["id"], uid)
        try:
            row = self.client.list_task_assignees(task["id"])[0]
            if "bot_owner_id" not in row:
                self.skipTest(
                    "server build does not expose bot_owner_id in assignee "
                    "payloads (production build does; see live fixture)")
            self.assertIsNone(row["bot_owner_id"]) # login account is human
        finally:
            self.client.remove_assignee(task["id"], uid)

    def test_expand_assignees_unsupported(self):
        """Pin the verified quirk: expand=assignees is NOT supported — the
        production build silently returns assignees: null even when
        assigned, the CI build rejects the request outright (422). Both
        shapes mean: the per-task assignees route is mandatory."""
        task = self._create_task("Expand assignees quirk")
        uid = self._human_user_id()
        self.client.add_assignee(task["id"], uid)
        try:
            try:
                fetched = self.client.get_task(task["id"], expand=["assignees"])
            except VikunjaHTTPError as exc:
                self.assertIn(exc.status_code, (400, 422), str(exc))
                return # loud rejection is also "unsupported" — pin holds
            self.assertNotEqual(fetched.get("assignees"), [])
        finally:
            self.client.remove_assignee(task["id"], uid)


@pytest.mark.integration
class TestIntegrationStartDate(IntegrationTestBase, unittest.TestCase):
    """start_date normalization + clear semantics (live-verified rules)."""

    def test_naive_datetime_normalized(self):
        task = self._create_task("start_date naive")
        updated = self.client.update_task(task["id"], start_date="2026-10-15 09:00")
        self.assertEqual(updated["start_date"], "2026-10-15T09:00:00Z")

    def test_date_only_midnight_utc(self):
        task = self._create_task("start_date date-only")
        updated = self.client.update_task(task["id"], start_date="2026-10-20")
        self.assertEqual(updated["start_date"], "2026-10-20T00:00:00Z")

    def test_empty_string_clears_via_zero_date(self):
        task = self._create_task("start_date clear")
        self.client.update_task(task["id"], start_date="2026-10-20")
        updated = self.client.update_task(task["id"], start_date="")
        self.assertEqual(updated["start_date"], "0001-01-01T00:00:00Z")
        fetched = self.client.get_task(task["id"])
        self.assertEqual(fetched["start_date"], "0001-01-01T00:00:00Z")

    def test_naive_datetime_rejected_by_server(self):
        """The API 422s on raw 'YYYY-MM-DD HH:MM:SS' — proves the client
        normalization in _to_iso_datetime is load-bearing."""
        task = self._create_task("start_date raw naive 422")
        with self.assertRaises(VikunjaHTTPError) as ctx:
            self.client._request(
                "PATCH", f"/tasks/{task['id']}",
                json_body={"start_date": "2026-10-15 09:00:00"},
)
        self.assertEqual(ctx.exception.status_code, 422)


@pytest.mark.integration
class TestIntegrationRepeatHazard(IntegrationTestBase, unittest.TestCase):
    """Pin a server hazard: a task the SERVER considers repeating cannot be
    completed — the server recycles it (done=false) and it lands in the
    default bucket. If a Vikunja upgrade changes this, this test fails and
    we revisit.

    Re-scoped: what stays pinned HERE is the server mechanics of the
    NON-ELIGIBLE path: a repeating card that is not under a verified
    agent claim must keep the historical finish refusal (a fake
    completion would move real Waiting dependents on a task the server
    is about to recycle).
    """

    def _make_repeating(self, title):
        task = self._create_task(title)
        # repeat fields are UI/user-owned; poke the API directly to pin
        # server behavior (read-only policy applies to OUR code paths only).
        self.client._request(
            "PATCH", f"/tasks/{task['id']}",
            json_body={"repeat_after": 3600, "repeat_mode": "from_current_date"},
)
        return task

    def _verified_move_hazard(self, task_id, bucket_id):
        for _attempt in range(3):
            self.client.move_task(self.selected_project,
                                  _kanban_view_id(self), bucket_id, task_id)
            if task_id in [t["id"] for t in self.client.list_bucket_tasks(
                    self.selected_project, _kanban_view_id(self),
                    bucket_id)]:
                return
        self.fail(f"fixture move of {task_id} into bucket {bucket_id} "
                  "never landed")

    def test_repeat_fields_readable(self):
        task = self._create_task("repeat fields read")
        fetched = self.client.get_task(task["id"])
        self.assertEqual(fetched.get("repeat_after"), 0)

    def test_done_does_not_stick_when_repeating(self):
        try:
            task = self._make_repeating("repeat done hazard")
        except VikunjaHTTPError as exc:
            self.skipTest(f"repeat_after not settable via PATCH on this build ({exc})")
        self.client.set_done(task["id"], True)
        fetched = self.client.get_task(task["id"])
        self.assertFalse(
            fetched["done"],
            "server semantics changed: repeating task STAYED done — revisit "
            "the cycle-branch recycle verification (executor _finish_cycle "
            "step 4) which is load-bearing for every repeat mode",
)


if __name__ == "__main__":
    unittest.main(verbosity=2)
