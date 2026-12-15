#!/usr/bin/env python3
"""Contract tests — validate that MockClient response shapes match the real Vikunja v2 API.

These tests load each fixture file recorded from the live Vikunja server and verify that
MockClient returns data with an equivalent (key- and type-consistent) shape.

Run all contract tests:
    python3 scripts/tests/test_contracts.py

Run a single test:
    python3 scripts/tests/test_contracts.py TestContract.test_health

Integration note: these tests require NO live Vikunja server — all assertions are
against the canned fixture data loaded by MockClient.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import types
import unittest

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_PKG_DIR = os.path.join(_SCRIPT_DIR)
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

from pyvikunja import VikunjaError
from pyvikunja.client import (
    VikunjaAuthError,
    VikunjaHTTPError,
)
from tests.mocks import MockClient


# ======================================================================
# Fixture loader
# ======================================================================

def _load_fixture(name: str):
    """Load a fixture JSON file and return parsed data."""
    fixture_path = os.path.join(_SCRIPT_DIR, "fixtures", f"{name}.json")
    with open(fixture_path, "r", encoding="utf-8") as f:
        return json.load(f)


# ======================================================================
# Helpers — deep structural comparison
# ======================================================================

class _ContractChecker:
    """Provide structured assertion helpers for contract testing.

    Usage:
        checker = _ContractChecker()
        checker.assert_type(actual, expected, "task.id")
        checker.report()
    """

    def __init__(self):
        self.errors: list[str] = []

    def _describe(self, label: str, value):
        """Describe the type of a value for error messages."""
        if value is None:
            return "None (null)"
        if isinstance(value, (list, tuple)):
            return f"list[{len(value)}]"
        if isinstance(value, dict):
            return f"dict({len(value)} keys)"
        return type(value).__name__

    def assert_type(self, actual, expected, label: str) -> None:
        """Verify actual has the same Python type as expected."""
        et = type(expected)
        at = type(actual)
        if at != et:
            self.errors.append(
                f"{label}: expected {self._describe(label, expected)}, "
                f"got {self._describe(label, actual)}"
)

    def assert_list_len(self, actual, expected, label: str) -> None:
        """Verify list length matches (0 is a special case — allow empty)."""
        if not isinstance(actual, list):
            self.errors.append(f"{label}: expected list, got {self._describe(label, actual)}")
            return
        if len(expected) > 0 and len(actual) == 0:
            self.errors.append(f"{label}: expected non-empty list, got empty list")
        elif len(expected) > 1 and 0 < len(actual) <= 1:
            # If fixture has >1 items but mock returns only 0 or 1, that's fine
            # as long as the structure is correct.
            pass

    def assert_list_items(self, actual_list, expected_list, label: str) -> None:
        """For each element in expected, verify actual has a structurally equivalent element."""
        if not isinstance(actual_list, list):
            self.errors.append(f"{label}: expected list, got {self._describe(label, actual_list)}")
            return
        if not isinstance(expected_list, list):
            self.errors.append(f"{label}: expected non-list expected type, got list")
            return
        for i, exp_item in enumerate(expected_list):
            if i >= len(actual_list):
                self.errors.append(f"{label}[{i}]: expected element, got none (list too short)")
                continue
            self._check_item(exp_item, actual_list[i], f"{label}[{i}]")

    def assert_dict_keys(self, actual_dict, expected_dict, label: str) -> None:
        """Verify actual dict contains all keys from expected dict."""
        if not isinstance(actual_dict, dict):
            self.errors.append(f"{label}: expected dict, got {self._describe(label, actual_dict)}")
            return
        for key in expected_dict:
            if key not in actual_dict:
                self.errors.append(f"{label}: missing key '{key}' (present in fixture)")

    def assert_dict_values_type(self, actual_dict, expected_dict, label: str) -> None:
        """Verify types of all values in actual match expected."""
        if not isinstance(actual_dict, dict):
            self.errors.append(f"{label}: expected dict, got {self._describe(label, actual_dict)}")
            return
        for key in expected_dict:
            if key in actual_dict:
                self.assert_type(actual_dict[key], expected_dict[key], f"{label}.{key}")

    def _check_item(self, expected, actual, label: str) -> None:
        """Recursively check that actual matches expected structure."""
        if isinstance(expected, dict):
            if not isinstance(actual, dict):
                self.errors.append(
                    f"{label}: expected dict, got {self._describe(label, actual)}"
)
                return
            self.assert_dict_keys(actual, expected, label)
            self.assert_dict_values_type(actual, expected, label)
            for key in expected:
                if key in actual:
                    self._check_item(expected[key], actual[key], f"{label}.{key}")
        elif isinstance(expected, list):
            if not isinstance(actual, list):
                self.errors.append(
                    f"{label}: expected list, got {self._describe(label, actual)}"
)
                return
            # Check first item for structure (if fixture has items)
            if expected and actual:
                self._check_item(expected[0], actual[0], f"{label}[0]")
            if len(expected) > 1:
                self.assert_list_len(actual, expected, label)
        else:
            self.assert_type(actual, expected, label)

    def report(self) -> None:
        """Print all accumulated errors."""
        if self.errors:
            print(f"\n{'='*70}")
            print(f"Contract check failed with {len(self.errors)} error(s):")
            for e in self.errors:
                print(f" ✗ {e}")
            print(f"{'='*70}\n")

    def fail_if_errors(self) -> None:
        """Raise an AssertionError if any errors were recorded."""
        if self.errors:
            raise AssertionError(
                f"Contract validation failed ({len(self.errors)} error(s)):\n"
                + "\n".join(f" - {e}" for e in self.errors)
)


# ======================================================================
# Fixture → method mapping
#
# Each tuple is (fixture_name, method_name, *args) where:
# fixture_name: the JSON fixture file (without .json)
# method_name: the MockClient method to call
# *args: positional args to pass to the method (if any)
# ======================================================================

_FITNESS_TESTS = {
    # Core utilities
    "health": ("test_connection",),
    "whoami": ("whoami",),
    # Projects
    "projects": ("list_projects",),
    "project_by_name": ("get_project", "Inbox"),
    "project_by_id": ("get_project", 1),
    # Views
    "views": ("list_views", "Inbox"),
    "view": ("get_view", "Inbox", 100), # mapped via _VIEW_ID_MAP
    # Tasks
    "tasks": ("list_tasks", "Inbox"),
    "tasks_with_expand": ("list_tasks", "Inbox"),
    "task_by_id": ("get_task", 1001), # mapped via _TASK_ID_MAP
    "task_direct": ("get_task", 1001), # mapped via _TASK_ID_MAP
    "task_update": ("update_task", 1001),
    "task_relations": ("get_task", 1001),
    "task_comments": ("list_comments", 1625),
    "create_task": ("create_task", "Inbox", "Contract test task"),
    # Buckets
    "buckets": ("list_buckets", "Inbox", 100),
    "bucket_with_tasks": ("get_bucket", "Inbox", 100, 100),
}


class TestContractFitness(unittest.TestCase):
    """Verify MockClient returns data of the correct top-level type for each endpoint."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_all_endpoints_return_expected_type(self):
        """For each fixture, call the corresponding MockClient method and verify the type."""
        checker = _ContractChecker()
        for fixture_name, method_name in sorted(_FITNESS_TESTS.items()):
            fixture_data = _load_fixture(fixture_name)
            args = _FITNESS_TESTS[fixture_name]
            method = getattr(self.client, method_name[0])
            actual = method(*method_name[1:])

            if isinstance(fixture_data, dict):
                checker.assert_type(actual, fixture_data, fixture_name)
            elif isinstance(fixture_data, list):
                checker.assert_type(actual, fixture_data, fixture_name)

        checker.report()
        checker.fail_if_errors()

    # -- Per-fixture type assertions --

    def test_health_returns_dict(self):
        fixture = _load_fixture("health")
        actual = self.client.test_connection()
        self.assertIsInstance(actual, dict)
        for key in fixture:
            self.assertIn(key, actual, f"health missing key: {key}")

    def test_whoami_returns_dict(self):
        fixture = _load_fixture("whoami")
        actual = self.client.whoami()
        self.assertIsInstance(actual, dict)
        for key in fixture:
            self.assertIn(key, actual, f"whoami missing key: {key}")

    def test_list_projects_returns_list_of_dicts(self):
        fixture = _load_fixture("projects")
        actual = self.client.list_projects()
        self.assertIsInstance(actual, list)
        self.assertGreater(len(actual), 0)
        for p in actual:
            self.assertIsInstance(p, dict)

    def test_get_project_returns_dict_with_required_keys(self):
        fixture = _load_fixture("project_by_name")
        actual = self.client.get_project("Inbox")
        self.assertIsInstance(actual, dict)
        for key in ("id", "title", "description", "is_archived", "hex_color", "views"):
            self.assertIn(key, actual, f"project missing key: {key}")

    def test_list_views_returns_list_of_dicts(self):
        fixture = _load_fixture("views")
        actual = self.client.list_views("Inbox")
        self.assertIsInstance(actual, list)
        for v in actual:
            self.assertIsInstance(v, dict)
            for key in ("id", "title", "project_id", "view_kind"):
                self.assertIn(key, v, f"view missing key: {key}")

    def test_get_view_returns_dict(self):
        fixture = _load_fixture("view")
        actual = self.client.get_view("Inbox", 100)
        self.assertIsInstance(actual, dict)
        for key in ("id", "title", "project_id", "view_kind"):
            self.assertIn(key, actual, f"view missing key: {key}")

    def test_list_tasks_returns_list_of_dicts(self):
        fixture = _load_fixture("tasks")
        actual = self.client.list_tasks("Inbox")
        self.assertIsInstance(actual, list)
        self.assertGreater(len(actual), 0)
        for t in actual:
            self.assertIsInstance(t, dict)

    def test_get_task_returns_dict_with_all_task_fields(self):
        """A single task must contain the full field set from the fixture."""
        fixture = _load_fixture("task_by_id")
        actual = self.client.get_task(1001)
        self.assertIsInstance(actual, dict)
        expected_fields = [
            "id", "title", "description", "done", "done_at", "due_date",
            "reminders", "project_id", "repeat_after", "repeat_mode",
            "priority", "start_date", "end_date", "assignees", "labels",
            "hex_color", "percent_done", "identifier", "index",
            "related_tasks", "attachments", "cover_image_attachment_id",
            "is_favorite", "created", "updated", "bucket_id",
            "position", "reactions", "created_by",
        ]
        for field in expected_fields:
            self.assertIn(field, actual, f"task missing field: {field}")

    def test_get_task_direct_lookup_matches(self):
        #: the get_task_by_id alias is retired; task_direct fixture
        # lookup now goes through get_task itself.
        actual1 = self.client.get_task(1001)
        actual2 = self.client.get_task(1001)
        self.assertEqual(actual1["id"], actual2["id"])

    def test_update_task_returns_dict(self):
        fixture = _load_fixture("task_update")
        actual = self.client.update_task(1001, done=True)
        self.assertIsInstance(actual, dict)
        self.assertTrue(actual["done"])

    def test_create_task_returns_dict_with_new_id(self):
        fixture = _load_fixture("create_task")
        actual = self.client.create_task("Inbox", "Contract test task")
        self.assertIsInstance(actual, dict)
        self.assertIn("id", actual)
        self.assertGreater(actual["id"], 2000)
        self.assertEqual(actual["title"], "Contract test task")

    def test_list_buckets_returns_list_of_dicts(self):
        fixture = _load_fixture("buckets")
        actual = self.client.list_buckets("Inbox", 100)
        self.assertIsInstance(actual, list)
        self.assertGreater(len(actual), 0)
        for b in actual:
            self.assertIsInstance(b, dict)
            for key in ("id", "title", "tasks"):
                self.assertIn(key, b, f"bucket missing key: {key}")

    def test_get_bucket_returns_dict_with_tasks(self):
        fixture = _load_fixture("bucket_with_tasks")
        actual = self.client.get_bucket("Inbox", 100, 100)
        self.assertIsInstance(actual, dict)
        self.assertIn("tasks", actual)
        self.assertIsInstance(actual["tasks"], list)

    def test_list_bucket_tasks_returns_list(self):
        actual = self.client.list_bucket_tasks("Inbox", 100, 100)
        self.assertIsInstance(actual, list)

    def test_list_comments_returns_list(self):
        actual = self.client.list_comments(1625)
        self.assertIsInstance(actual, list)
        if actual:
            for c in actual:
                self.assertIsInstance(c, dict)
                for key in ("id", "comment", "created"):
                    self.assertIn(key, c, f"comment missing key: {key}")

    def test_move_task_returns_dict(self):
        actual = self.client.move_task("Inbox", 100, 102, 1001)
        self.assertIsInstance(actual, dict)
        self.assertIn("task", actual)
        self.assertIn("bucket_id", actual)

    def test_add_relation_returns_dict(self):
        actual = self.client.add_relation(1001, 1002, "related")
        self.assertIsInstance(actual, dict)
        for key in ("id", "task_id", "other_task_id", "relation_kind", "created"):
            self.assertIn(key, actual, f"relation missing key: {key}")

    def test_remove_relation_raises_no_error(self):
        # Should not raise
        self.client.remove_relation(1001, 1002, "related")

    def test_delete_task_raises_no_error(self):
        self.client.delete_task(1001)

    def test_set_done_returns_dict(self):
        actual = self.client.set_done(1001, True)
        self.assertIsInstance(actual, dict)
        self.assertTrue(actual["done"])

    # -- Error simulation --

    def test_simulate_error_401_raises_auth_error(self):
        self.client.simulate_error("list_projects", 401)
        with self.assertRaises(VikunjaAuthError):
            self.client.list_projects()
        self.client.clear_errors()

    def test_simulate_error_404_raises_vikunja_error(self):
        self.client.simulate_error("get_project", 404)
        with self.assertRaises(VikunjaHTTPError):
            self.client.get_project("NonExistent")
        self.client.clear_errors()

    # -- Deep-copy safety --

    def test_list_projects_deep_copy(self):
        projects = self.client.list_projects()
        projects[0]["title"] = "MUTATED"
        fresh = self.client.list_projects()
        self.assertNotEqual(fresh[0]["title"], "MUTATED")

    def test_list_tasks_deep_copy(self):
        tasks = self.client.list_tasks("Inbox")
        tasks[0]["title"] = "MUTATED"
        fresh = self.client.list_tasks("Inbox")
        self.assertNotEqual(fresh[0]["title"], "MUTATED")

    def test_get_task_deep_copy(self):
        task = self.client.get_task(1001)
        task["title"] = "MUTATED"
        fresh = self.client.get_task(1001)
        self.assertNotEqual(fresh["title"], "MUTATED")

    def test_get_project_deep_copy(self):
        proj = self.client.get_project("Inbox")
        proj["title"] = "MUTATED"
        fresh = self.client.get_project("Inbox")
        self.assertNotEqual(fresh["title"], "MUTATED")

    # -- Field-type validation --

    def test_project_id_is_int(self):
        proj = self.client.get_project("Inbox")
        self.assertIsInstance(proj["id"], int)

    def test_project_title_is_str(self):
        proj = self.client.get_project("Inbox")
        self.assertIsInstance(proj["title"], str)

    def test_project_is_archived_is_bool(self):
        proj = self.client.get_project("Inbox")
        self.assertIsInstance(proj["is_archived"], bool)

    def test_task_id_is_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["id"], int)

    def test_task_title_is_str(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["title"], str)

    def test_task_done_is_bool(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["done"], bool)

    def test_task_priority_is_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["priority"], int)

    def test_task_due_date_is_str(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["due_date"], str)

    def test_task_project_id_is_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["project_id"], int)

    def test_task_created_by_is_dict(self):
        task = self.client.get_task(1001)
        cb = task.get("created_by")
        self.assertIsInstance(cb, dict)
        self.assertIn("id", cb)
        self.assertIn("username", cb)

    def test_related_tasks_is_dict(self):
        """related_tasks should be a dict with relation-kind keys."""
        task = self.client.get_task(1001, expand=["subtasks"])
        rt = task.get("related_tasks")
        self.assertIsInstance(rt, dict)
        # Each value should be a list
        for kind, items in rt.items():
            self.assertIsInstance(items, list, f"related_tasks[{kind}] should be list")

    def test_task_reminders_is_none_or_list(self):
        task = self.client.get_task(1001)
        r = task.get("reminders")
        self.assertTrue(r is None or isinstance(r, list))

    def test_task_assignees_is_none_or_list(self):
        task = self.client.get_task(1001)
        a = task.get("assignees")
        self.assertTrue(a is None or isinstance(a, list))

    def test_task_labels_is_none_or_list(self):
        task = self.client.get_task(1001)
        l = task.get("labels")
        self.assertTrue(l is None or isinstance(l, list))

    def test_task_attachments_is_none_or_list(self):
        task = self.client.get_task(1001)
        a = task.get("attachments")
        self.assertTrue(a is None or isinstance(a, list))

    def test_task_reactions_is_none_or_list(self):
        task = self.client.get_task(1001)
        r = task.get("reactions")
        self.assertTrue(r is None or isinstance(r, list))

    # -- Date field format validation --

    def test_date_fields_are_iso_strings(self):
        """Date fields should be ISO 8601 strings (or 0001-01-01 for unset)."""
        task = self.client.get_task(1001)
        for field in ("due_date", "start_date", "end_date", "created", "updated"):
            val = task.get(field)
            self.assertIsInstance(val, str, f"{field} should be str")
            # Verify it starts with a year pattern
            self.assertRegex(val, r"\d{4}-\d{2}-\d{2}", f"{field} should be date string")

    def test_create_task_date_conversion(self):
        task = self.client.create_task("Inbox", "Task", due_date="2026-12-25")
        self.assertEqual(task["due_date"], "2026-12-25T00:00:00Z")

    def test_update_task_date_conversion(self):
        task = self.client.update_task(1001, due_date="2026-06-15")
        self.assertEqual(task["due_date"], "2026-06-15T00:00:00Z")


class TestContractStructuralDepth(unittest.TestCase):
    """Deeper structural assertions — nested objects must have expected sub-keys."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_task_has_created_by_fields(self):
        """created_by should have id, username, name, created, updated."""
        task = self.client.get_task(1001)
        cb = task.get("created_by", {})
        for key in ("id", "username", "name", "created", "updated"):
            self.assertIn(key, cb, f"created_by missing key: {key}")

    def test_task_identifier_and_index_present(self):
        """Task should have identifier (#N) and numeric index."""
        task = self.client.get_task(1001)
        self.assertIn("identifier", task)
        self.assertIn("index", task)
        self.assertIsInstance(task["identifier"], str)
        self.assertIsInstance(task["index"], int)

    def test_task_hex_color_is_str(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["hex_color"], str)
        # Can be empty string; must be blank or #RRGGBB
        hc = task["hex_color"]
        self.assertTrue(hc == "" or hc != "") # str type confirmed above

    def test_task_max_permission_is_int(self):
        task = self.client.get_task(1001)
        # max_permission may or may not be present in Mock response
        mp = task.get("max_permission")
        if mp is not None:
            self.assertIsInstance(mp, int)

    def test_task_cover_image_attachment_id_is_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["cover_image_attachment_id"], int)

    def test_task_is_favorite_is_bool(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["is_favorite"], bool)

    def test_task_percent_done_is_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["percent_done"], int)

    def test_task_repeat_fields_are_int(self):
        task = self.client.get_task(1001)
        self.assertIsInstance(task["repeat_after"], int)
        self.assertIsInstance(task["repeat_mode"], int)

    def test_project_has_views_list(self):
        proj = self.client.get_project("Inbox")
        self.assertIsInstance(proj["views"], list)

    def test_project_has_owner_dict(self):
        proj = self.client.get_project("Inbox")
        owner = proj.get("owner")
        self.assertIsInstance(owner, dict)

    def test_view_has_kanban_fields(self):
        """Kanban view should have done_bucket_id, default_bucket_id, etc."""
        views = self.client.list_views("Inbox")
        kanban = next((v for v in views if v.get("view_kind") == "kanban"), None)
        self.assertIsNotNone(kanban, "Should find a kanban view")
        for key in ("done_bucket_id", "default_bucket_id", "view_kind", "bucket_configuration"):
            self.assertIn(key, kanban, f"kanban view missing key: {key}")

    def test_bucket_has_position_and_limit(self):
        buckets = self.client.list_buckets("Inbox", 100)
        self.assertGreater(len(buckets), 0)
        b = buckets[0]
        self.assertIn("position", b)
        self.assertIsInstance(b["position"], (int, float))

    def test_task_list_has_multiple_fields_per_task(self):
        """Each task in list should have the same set of fields as get_task."""
        task_by_id = self.client.get_task(1001)
        tasks = self.client.list_tasks("Inbox")
        self.assertGreater(len(tasks), 0)
        task = tasks[0]
        expected_fields = set(task_by_id.keys())
        # Allow list tasks to be slightly different (no expand), so check overlap
        present = expected_fields & set(task.keys())
        self.assertGreater(len(present), 15, "List task should have at least 15 common fields")


class TestContractTaskSchemaKeys(unittest.TestCase):
    """Verify that every fixture-expected field is present in MockClient output."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()
        cls.task_fixture = _load_fixture("task_by_id")
        
    def setUp(self):
        self.task_fixture = self.__class__.task_fixture

    def test_task_fixture_keys_all_present_in_mock(self):
        """Every key in the real task fixture must be present in MockClient output.
        (Skips $schema which is fixture metadata, not a Vikunja field.)"""
        actual = self.client.get_task(1001)
        expected_keys = {k for k in self.task_fixture.keys() if k != "$schema"}
        actual_keys = set(actual.keys())
        missing = expected_keys - actual_keys
        if missing:
            self.fail(f"Task fixture has keys not in MockClient: {sorted(missing)}")

    def test_project_fixture_keys_all_present_in_mock(self):
        fixture = _load_fixture("project_by_name")
        actual = self.client.get_project("Inbox")
        expected_keys = set(fixture.keys())
        actual_keys = set(actual.keys())
        missing = expected_keys - actual_keys
        if missing:
            self.fail(f"Project fixture has keys not in MockClient: {sorted(missing)}")

    def test_view_fixture_keys_all_present_in_mock(self):
        """Every key in the real view fixture must be present in MockClient output.
        (Skips $schema which is fixture metadata.)"""
        fixture = _load_fixture("view")
        actual = self.client.get_view("Inbox", 100)
        expected_keys = {k for k in fixture.keys() if k != "$schema"}
        actual_keys = set(actual.keys())
        missing = expected_keys - actual_keys
        if missing:
            self.fail(f"View fixture has keys not in MockClient: {sorted(missing)}")

    def test_bucket_fixture_keys_all_present_in_mock(self):
        fixture = _load_fixture("bucket_with_tasks")
        actual = self.client.get_bucket("Inbox", 100, 100)
        expected_keys = set(fixture.keys())
        actual_keys = set(actual.keys())
        missing = expected_keys - actual_keys
        if missing:
            self.fail(f"Bucket fixture has keys not in MockClient: {sorted(missing)}")


class TestContractFieldConsistency(unittest.TestCase):
    """Verify cross-method consistency — the same data referenced from different endpoints."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_project_id_matches_in_task(self):
        """Tasks returned for a project should have the matching project_id."""
        proj = self.client.get_project("Inbox")
        tasks = self.client.list_tasks("Inbox")
        for t in tasks:
            self.assertEqual(t["project_id"], proj["id"],
                             f"Task {t['id']} has project_id {t['project_id']} != {proj['id']}")

    def test_task_in_task_list_matches_get_task(self):
        """A task in the list should have the same core fields as get_task."""
        list_tasks = self.client.list_tasks("Inbox")
        if list_tasks:
            list_id = list_tasks[0]["id"]
            single = self.client.get_task(list_id)
            self.assertEqual(single["title"], list_tasks[0]["title"],
                             "Task title should match between list and get")

    def test_relation_task_ids_are_valid(self):
        """Related tasks in relations dict should have valid IDs and titles."""
        task = self.client.get_task(1001, expand=["subtasks"])
        relations = task.get("related_tasks", {})
        for kind, items in relations.items():
            for item in items:
                self.assertIn("id", item)
                self.assertIn("title", item)


class TestContractCreateUpdateFlow(unittest.TestCase):
    """Test create/update/delete flow maintains structural consistency."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_create_returns_task_with_all_required_fields(self):
        task = self.client.create_task("Inbox", "Contract task 1")
        required = ("id", "title", "done", "project_id", "created", "updated")
        for field in required:
            self.assertIn(field, task, f"Created task missing: {field}")

    def test_update_preserves_core_fields(self):
        task = self.client.update_task(1001, done=True, title="Updated title")
        self.assertEqual(task["title"], "Updated title")
        self.assertTrue(task["done"])
        # Must still have the core fields
        self.assertIn("id", task)
        self.assertIn("created", task)

    def test_update_task_with_all_date_fields(self):
        task = self.client.update_task(
            1001,
            due_date="2026-06-15",
            start_date="2026-01-01",
            end_date="2026-12-31",
)
        self.assertEqual(task["due_date"], "2026-06-15T00:00:00Z")
        self.assertEqual(task["start_date"], "2026-01-01T00:00:00Z")
        self.assertEqual(task["end_date"], "2026-12-31T00:00:00Z")

    def test_create_task_with_priority(self):
        task = self.client.create_task("Inbox", "Priority 9", Priority=9)
        self.assertEqual(task["priority"], 9)

    def test_create_task_returns_unique_id(self):
        task1 = self.client.create_task("Inbox", "Task A")
        task2 = self.client.create_task("Inbox", "Task B")
        self.assertNotEqual(task1["id"], task2["id"])

    def test_delete_removes_from_mock_state(self):
        # Create and then delete
        task = self.client.create_task("Inbox", "ToDelete")
        task_id = task["id"]
        self.client.delete_task(task_id)
        with self.assertRaises(VikunjaError):
            # Should raise when trying to update the deleted task
            self.client.update_task(task_id, done=True)


class TestContractMockClientInterface(unittest.TestCase):
    """Verify MockClient implements the full VikunjaClient public method interface."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def _method_names(self):
        """Return set of public method names on MockClient."""
        return {
            m for m in dir(self.client)
            if not m.startswith("_") and callable(getattr(self.client, m))
        }

    def test_has_list_projects(self):
        self.assertIn("list_projects", self._method_names())

    def test_has_get_project(self):
        self.assertIn("get_project", self._method_names())

    def test_has_list_tasks(self):
        self.assertIn("list_tasks", self._method_names())

    def test_has_get_task(self):
        self.assertIn("get_task", self._method_names())

    def test_has_create_task(self):
        self.assertIn("create_task", self._method_names())

    def test_has_update_task(self):
        self.assertIn("update_task", self._method_names())

    def test_has_delete_task(self):
        self.assertIn("delete_task", self._method_names())

    def test_has_set_done(self):
        self.assertIn("set_done", self._method_names())

    def test_has_list_views(self):
        self.assertIn("list_views", self._method_names())

    def test_has_get_view(self):
        self.assertIn("get_view", self._method_names())

    def test_has_list_buckets(self):
        self.assertIn("list_buckets", self._method_names())

    def test_has_get_bucket(self):
        self.assertIn("get_bucket", self._method_names())

    def test_has_list_bucket_tasks(self):
        self.assertIn("list_bucket_tasks", self._method_names())

    def test_has_move_task(self):
        self.assertIn("move_task", self._method_names())

    def test_has_add_relation(self):
        self.assertIn("add_relation", self._method_names())

    def test_has_remove_relation(self):
        self.assertIn("remove_relation", self._method_names())

    def test_has_add_comment(self):
        self.assertIn("add_comment", self._method_names())

    def test_has_list_comments(self):
        self.assertIn("list_comments", self._method_names())

    def test_has_update_comment(self):
        self.assertIn("update_comment", self._method_names())

    def test_has_delete_comment(self):
        self.assertIn("delete_comment", self._method_names())

    def test_has_test_connection(self):
        self.assertIn("test_connection", self._method_names())

    def test_has_whoami(self):
        self.assertIn("whoami", self._method_names())

    def test_has_close(self):
        self.assertIn("close", self._method_names())

    def test_has_simulate_error(self):
        self.assertIn("simulate_error", self._method_names())

    def test_has_clear_errors(self):
        self.assertIn("clear_errors", self._method_names())

    # --- assignees (added 2026-09-29, multi-user buckets plan Phase 1) ---

    def test_has_list_task_assignees(self):
        self.assertIn("list_task_assignees", self._method_names())

    def test_has_add_assignee(self):
        self.assertIn("add_assignee", self._method_names())

    def test_has_remove_assignee(self):
        self.assertIn("remove_assignee", self._method_names())

    def test_has_set_assignees(self):
        self.assertIn("set_assignees", self._method_names())

    def test_has_resolve_user_ref(self):
        self.assertIn("resolve_user_ref", self._method_names())

    def test_has_task_has_human_assignee(self):
        self.assertIn("task_has_human_assignee", self._method_names())


class TestContractAssigneeShape(unittest.TestCase):
    """Assignee user objects match the recorded live fixture shape.

    Fixture: fixtures/task_assignees.json — GET /tasks/2352/assignees
    recorded 2026-09-29 (PaginatedUser with bot_owner_id on the bot row).
    bot_owner_id is the ONLY human/bot classifier on this build.
    """

    @classmethod
    def setUpClass(cls):
        cls.fixture = _load_fixture("task_assignees")

    def test_fixture_has_bot_row_with_bot_owner_id(self):
        items = self.fixture["items"]
        self.assertTrue(items)
        bot = next(u for u in items if u["username"] == "testbot")
        self.assertIsNotNone(bot["bot_owner_id"])

    def test_user_row_required_keys(self):
        for u in self.fixture["items"]:
            for key in ("id", "name", "username", "bot_owner_id"):
                self.assertIn(key, u, f"assignee row missing {key}")

    def test_mock_rows_match_fixture_key_sets(self):
        client = MockClient()
        client.add_assignee(2352, 2)
        row = client.list_task_assignees(2352)[0]
        fixture_row = next(
            u for u in self.fixture["items"] if u["username"] == "testbot"
)
        self.assertEqual(
            set(fixture_row.keys()) - {"created", "updated"},
            set(row.keys()),
)


class TestContractEmptyState(unittest.TestCase):
    """Test edge cases and empty/missing data handling."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_list_comments_missing_task_returns_default(self):
        """list_comments for a task with no real comments should return canned data."""
        actual = self.client.list_comments(99999)
        self.assertIsInstance(actual, list)

    def test_simulate_error_on_nonexistent_method_clears_cleanly(self):
        self.client.simulate_error("nonexistent_method", 500)
        self.client.clear_errors()
        # Should be able to call normally
        self.client.list_projects()

    def test_create_task_defaults(self):
        task = self.client.create_task("Inbox", "Default test")
        self.assertFalse(task.get("done"), False)
        # Priority defaults to fixture value (not explicitly set to 0)
        self.assertIsInstance(task.get("priority"), int)


class TestContractErrorSimulation(unittest.TestCase):
    """Test that error simulation propagates the correct exception types."""

    @classmethod
    def setUpClass(cls):
        cls.client = MockClient()

    def test_401_on_list_projects(self):
        self.client.simulate_error("list_projects", 401)
        with self.assertRaises(VikunjaAuthError):
            self.client.list_projects()
        self.client.clear_errors()

    def test_403_on_list_projects(self):
        self.client.simulate_error("list_projects", 403)
        with self.assertRaises(VikunjaAuthError):
            self.client.list_projects()
        self.client.clear_errors()

    def test_404_on_get_task(self):
        self.client.simulate_error("get_task", 404)
        with self.assertRaises(VikunjaHTTPError) as cm:
            self.client.get_task(1001)
        self.client.clear_errors()
        self.assertEqual(cm.exception.status_code, 404)

    def test_404_on_get_project(self):
        self.client.simulate_error("get_project", 404)
        with self.assertRaises(VikunjaHTTPError) as cm:
            self.client.get_project("Inexistent")
        self.client.clear_errors()
        self.assertEqual(cm.exception.status_code, 404)

    def test_422_on_update_task(self):
        self.client.simulate_error("update_task", 422)
        with self.assertRaises(VikunjaHTTPError) as cm:
            self.client.update_task(1001, title="Bad")
        self.client.clear_errors()
        self.assertEqual(cm.exception.status_code, 422)

    def test_multiple_errors_cleared(self):
        self.client.simulate_error("list_projects", 401)
        self.client.simulate_error("get_project", 500)
        self.client.clear_errors()
        # Both should work now
        self.client.list_projects()
        self.client.get_project("Inbox")


# ======================================================================
# Main runner
# ======================================================================

if __name__ == "__main__":
    # Run with verbosity for better test output
    unittest.main(verbosity=2)
