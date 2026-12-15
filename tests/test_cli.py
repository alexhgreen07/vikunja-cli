#!/usr/bin/env python3
"""Unit tests for CLI argument parsing and dispatch — zero network, zero server.

Run all CLI tests:
    python3 scripts/tests/test_cli.py

Run a single test:
    python3 scripts/tests/test_cli.py TestCliParser.test_version_subcommand
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

_SCRIPT_DIR = __import__("os").path.dirname(__import__("os").path.abspath(__file__))
_PKG_DIR = __import__("os").path.join(_SCRIPT_DIR)
if _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

from cli import (
    COMMANDS,
    _dispatch,
    build_client,
    build_parser,
)


# ======================================================================
# CLI Argument Parsing — TestParser
# ======================================================================

class TestCliParser(unittest.TestCase):
    """Test CLI argument parsing for all subcommands."""

    @classmethod
    def setUpClass(cls):
        cls.parser = build_parser()

    def _parse(self, *args):
        return self.parser.parse_args(args)

    # -- version --
    def test_version_subcommand(self):
        ns = self._parse("version")
        self.assertEqual(ns.command, "version")

    def test_version_flag(self):
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["--version"])

    # -- task list --
    def test_task_list(self):
        ns = self._parse("task", "list")
        self.assertEqual(ns.task_command, "list")
        self.assertIsNone(ns.project)

    def test_task_list_with_project(self):
        ns = self._parse("task", "list", "-p", "General")
        self.assertEqual(ns.project, "General")

    def test_task_list_done_filter(self):
        ns = self._parse("task", "list", "--done", "false")
        self.assertEqual(ns.done, "false")

    def test_task_list_bucket(self):
        ns = self._parse("task", "list", "--bucket", "3")
        self.assertEqual(ns.bucket, 3)

    def test_task_list_bucket_short(self):
        ns = self._parse("task", "list", "-b", "2")
        self.assertEqual(ns.bucket, 2)

    # -- task get --
    def test_task_get(self):
        ns = self._parse("task", "get", "42")
        self.assertEqual(ns.id, 42)

    def test_task_get_with_expand(self):
        ns = self._parse("task", "get", "42", "--expand", "subtasks")
        self.assertEqual(ns.expand, "subtasks")

    def test_task_get_with_expand_comma(self):
        ns = self._parse("task", "get", "42", "--expand", "subtasks,buckets")
        self.assertEqual(ns.expand, "subtasks,buckets")

    # -- task create --
    def test_task_create_basic(self):
        ns = self._parse("task", "create", "-t", "Hello")
        self.assertEqual(ns.title, "Hello")

    def test_task_create_full(self):
        ns = self._parse(
            "task", "create", "-t", "Task",
            "-p", "Inbox", "-d", "Desc", "-P", "8",
            "--due-date", "2026-09-01", "--start-date", "2026-09-01",
)
        self.assertEqual(ns.title, "Task")
        self.assertEqual(ns.project, "Inbox")
        self.assertEqual(ns.description, "Desc")
        self.assertEqual(ns.priority, 8)
        self.assertEqual(ns.due_date, "2026-09-01")

    def test_task_create_with_parent(self):
        ns = self._parse("task", "create", "-t", "Subtask", "--parent", "42")
        self.assertEqual(ns.parent, 42)

    # -- task update --
    def test_task_update(self):
        ns = self._parse("task", "update", "42", "--title", "New title")
        self.assertEqual(ns.id, 42)
        self.assertEqual(ns.title, "New title")

    def test_task_update_done_no_value(self):
        ns = self._parse("task", "update", "42", "--done")
        self.assertEqual(ns.id, 42)
        self.assertTrue(ns.done)

    def test_task_update_done_with_value(self):
        ns = self._parse("task", "update", "42", "--done", "false")
        self.assertEqual(ns.id, 42)
        self.assertFalse(ns.done)

    # -- task done / undone / delete --
    def test_task_done(self):
        ns = self._parse("task", "done", "99")
        self.assertEqual(ns.id, 99)

    def test_task_undone(self):
        ns = self._parse("task", "undone", "99")
        self.assertEqual(ns.id, 99)

    def test_task_delete(self):
        ns = self._parse("task", "delete", "99")
        self.assertEqual(ns.id, 99)

    # -- task comment / comments --
    def test_task_comment(self):
        ns = self._parse("task", "comment", "10", "-T", "Hello world")
        self.assertEqual(ns.id, 10)
        self.assertEqual(ns.text, "Hello world")

    def test_task_comments(self):
        ns = self._parse("task", "comments", "10")
        self.assertEqual(ns.id, 10)
        # Pagination flags — defaults keep the legacy behavior.
        self.assertIsNone(ns.last)
        self.assertEqual(ns.order, "asc")
        self.assertIsNone(ns.since)
        self.assertIsNone(ns.grep)

    def test_task_comments_flags(self):
        ns = self._parse("task", "comments", "10", "--last", "3",
                         "--order", "desc", "--since", "2026-11-01",
                         "--grep", "cycle")
        self.assertEqual(ns.last, 3)
        self.assertEqual(ns.order, "desc")
        self.assertEqual(ns.since, "2026-11-01")
        self.assertEqual(ns.grep, "cycle")

    # -- task comment-edit / comment-delete --
    def test_task_comment_edit(self):
        ns = self._parse("task", "comment-edit", "10", "555", "-T", "Fixed text")
        self.assertEqual(ns.id, 10)
        self.assertEqual(ns.comment_id, 555)
        self.assertEqual(ns.text, "Fixed text")

    def test_task_comment_delete(self):
        ns = self._parse("task", "comment-delete", "10", "555")
        self.assertEqual(ns.id, 10)
        self.assertEqual(ns.comment_id, 555)

    # -- task block / unblock --
    def test_task_block(self):
        ns = self._parse("task", "block", "5", "-w", "3")
        self.assertEqual(ns.task_id, 5)
        self.assertEqual(ns.with_id, 3)

    def test_task_unblock(self):
        ns = self._parse("task", "unblock", "5", "-w", "3")
        self.assertEqual(ns.task_id, 5)
        self.assertEqual(ns.with_id, 3)

    # -- task relation-remove --
    def test_task_relation_remove(self):
        ns = self._parse("task", "relation-remove", "5", "-t", "10", "-k", "blocking")
        self.assertEqual(ns.task_id, 5)
        self.assertEqual(ns.with_id, 10)
        self.assertEqual(ns.kind, "blocking")

    def test_task_relation_remove_kind_subtask(self):
        ns = self._parse("task", "relation-remove", "2285", "-t", "2284", "-k", "parenttask")
        self.assertEqual(ns.task_id, 2285)
        self.assertEqual(ns.with_id, 2284)
        self.assertEqual(ns.kind, "parenttask")

    def test_task_relation_remove_all_kinds_accepted(self):
        """Verify all relation kinds are accepted as valid values."""
        for kind in ("subtask", "parenttask", "blocking", "blocked",
                      "related", "duplicateof", "duplicates",
                      "precedes", "follows", "copiedfrom", "copiedto"):
            ns = self._parse("task", "relation-remove", "1", "-t", "2", "-k", kind)
            self.assertEqual(ns.kind, kind, f"Failed for kind={kind}")

    # -- task relates --
    def test_task_relates(self):
        ns = self._parse("task", "relates", "5", "-t", "10", "--kind", "related")
        self.assertEqual(ns.task_id, 5)
        self.assertEqual(ns.with_id, 10)
        self.assertEqual(ns.kind, "related")

    def test_task_relates_default_kind(self):
        ns = self._parse("task", "relates", "5", "-t", "10")
        self.assertEqual(ns.kind, "related")

    # -- task search --
    def test_task_search(self):
        ns = self._parse("task", "search", "keyword")
        self.assertEqual(ns.query, "keyword")

    def test_task_search_with_project(self):
        ns = self._parse("task", "search", "keyword", "-p", "Inbox")
        self.assertEqual(ns.project, "Inbox")

    # -- task children --
    def test_task_children(self):
        ns = self._parse("task", "children")
        self.assertTrue(hasattr(ns, "command"))

    def test_task_children_with_project(self):
        ns = self._parse("task", "children", "-p", "General")
        self.assertEqual(ns.project, "General")

    # -- task bucket --
    def test_task_bucket(self):
        ns = self._parse("task", "bucket", "5")
        self.assertEqual(ns.task_id, 5)

    # -- task relations --
    def test_task_relations(self):
        ns = self._parse("task", "relations", "42")
        self.assertEqual(ns.id, 42)

    # -- task bucket-list --
    def test_task_bucket_list(self):
        ns = self._parse("task", "bucket-list")
        self.assertEqual(ns.command, "task")

    def test_task_bucket_list_with_project(self):
        ns = self._parse("task", "bucket-list", "-p", "General")
        self.assertEqual(ns.project, "General")

    def test_task_bucket_list_with_view(self):
        ns = self._parse("task", "bucket-list", "-v", "100")
        self.assertEqual(ns.view, 100)

    # -- project --
    def test_project_list(self):
        ns = self._parse("project", "list")
        self.assertEqual(ns.project_command, "list")

    def test_project_view(self):
        ns = self._parse("project", "view")
        self.assertEqual(ns.project_command, "view")

    def test_project_view_with_project(self):
        ns = self._parse("project", "view", "-p", "General")
        self.assertEqual(ns.project, "General")

    def test_project_create(self):
        ns = self._parse("project", "create", "--title", "New Project")
        self.assertEqual(ns.title, "New Project")

    def test_project_create_full(self):
        ns = self._parse(
            "project", "create", "--title", "Proj",
            "--description", "Desc", "--color", "ff0000",
)
        self.assertEqual(ns.title, "Proj")
        self.assertEqual(ns.description, "Desc")
        self.assertEqual(ns.color, "ff0000")

    # -- auth --
    def test_auth_test(self):
        ns = self._parse("auth", "test")
        self.assertEqual(ns.auth_command, "test")

    # -- bucket --
    def test_bucket_list(self):
        ns = self._parse("bucket", "list")
        self.assertEqual(ns.bucket_command, "list")

    def test_bucket_list_with_project(self):
        ns = self._parse("bucket", "list", "-p", "General")
        self.assertEqual(ns.project, "General")

    def test_bucket_list_with_view(self):
        ns = self._parse("bucket", "list", "-v", "100")
        self.assertEqual(ns.view, 100)

    def test_bucket_list_with_tasks(self):
        ns = self._parse("bucket", "list", "--tasks")
        self.assertTrue(ns.tasks)

    # -- config --
    def test_config_show(self):
        ns = self._parse("config", "show")
        self.assertEqual(ns.subcommand, "show")

    # -- format flags --
    def test_format_global_on_task(self):
        ns = self._parse("task", "list", "--format", "human")
        self.assertEqual(ns.format, "human")

    def test_format_global_on_project(self):
        ns = self._parse("project", "list", "--format", "human")
        self.assertEqual(ns.format, "human")

    def test_format_global_on_auth(self):
        ns = self._parse("auth", "test", "--format", "human")
        self.assertEqual(ns.format, "human")

    def test_no_command_prints_help(self):
        # No command should cause help to be printed, not error
        ns = self.parser.parse_args([])
        # When no command, command is None
        self.assertIsNone(ns.command)

    def test_unknown_subcommand_fails(self):
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["unknown"])


# ======================================================================
# CLI Dispatch — TestDispatch
# ======================================================================

class TestDispatch(unittest.TestCase):
    """Test _dispatch routing to handler functions."""

    def setUp(self):
        self.parser = build_parser()

    def _make_args(self, *args):
        return self.parser.parse_args(args)

    def _make_client(self):
        """Create a mock client that returns canned responses."""
        return MagicMock()

    # -- version --
    def test_dispatch_version(self):
        client = self._make_client()
        args = self._make_args("version")
        # Should not raise — version handler is special-cased
        _dispatch(args, client, self.parser)

    # -- auth test --
    def test_dispatch_auth_test(self):
        client = self._make_client()
        client.test_connection.return_value = {"health": "OK", "projects_count": 0, "projects": [], "authenticated": True}
        client.whoami.return_value = {"username": "admin"}
        args = self._make_args("auth", "test")
        # Should not raise — routes to _cmd_auth_test
        _dispatch(args, client, self.parser)

    # -- project list --
    def test_dispatch_project_list(self):
        client = self._make_client()
        client.list_projects.return_value = [{"id": 1, "title": "Inbox"}]
        args = self._make_args("project", "list")
        _dispatch(args, client, self.parser)
        client.list_projects.assert_called_once()

    # -- task list --
    def test_dispatch_task_list_no_project(self):
        client = self._make_client()
        client.list_tasks.return_value = []
        args = self._make_args("task", "list")
        _dispatch(args, client, self.parser)
        client.list_tasks.assert_called()

    def test_dispatch_task_list_with_project(self):
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_tasks.return_value = []
        args = self._make_args("task", "list", "-p", "Inbox")
        _dispatch(args, client, self.parser)
        client.get_project.assert_called_once_with("Inbox")

    # -- task get --
    def test_dispatch_task_get(self):
        client = self._make_client()
        client.get_task.return_value = {"id": 42, "title": "Test"}
        args = self._make_args("task", "get", "42")
        _dispatch(args, client, self.parser)
        client.get_task.assert_called_once_with(42, expand=None)

    def test_dispatch_task_get_with_expand(self):
        client = self._make_client()
        client.get_task.return_value = {"id": 42, "title": "Test"}
        args = self._make_args("task", "get", "42", "--expand", "subtasks")
        _dispatch(args, client, self.parser)
        client.get_task.assert_called_once_with(42, expand=["subtasks"])

    # -- task create --
    def test_dispatch_task_create(self):
        client = self._make_client()
        client.create_task.return_value = {"id": 3000, "title": "New"}
        client.default_project = "Inbox"
        args = self._make_args("task", "create", "-t", "New task")
        _dispatch(args, client, self.parser)
        client.create_task.assert_called_once()
        call_args = client.create_task.call_args
        self.assertEqual(call_args[0][1], "New task")

    def test_dispatch_task_create_with_parent(self):
        client = self._make_client()
        client.create_task.return_value = {"id": 3000, "title": "Sub"}
        client.add_relation.return_value = {"created": "2026-01-01"}
        client.default_project = "Inbox"
        args = self._make_args("task", "create", "-t", "Sub", "--parent", "42")
        _dispatch(args, client, self.parser)
        client.add_relation.assert_called()

    # -- task update --
    def test_dispatch_task_update(self):
        client = self._make_client()
        client.update_task.return_value = {"id": 42, "title": "Updated"}
        client.get_task.return_value = {"id": 42, "title": "Updated", "done": False}
        args = self._make_args("task", "update", "42", "--title", "Updated")
        _dispatch(args, client, self.parser)
        client.update_task.assert_called_once()

    # -- task done --
    def test_dispatch_task_done(self):
        client = self._make_client()
        client.set_done.return_value = {"id": 42, "title": "Done"}
        args = self._make_args("task", "done", "42")
        _dispatch(args, client, self.parser)
        client.set_done.assert_called_once_with(42, True)

    # -- task undone --
    def test_dispatch_task_undone(self):
        client = self._make_client()
        client.set_done.return_value = {"id": 42, "title": "Open"}
        args = self._make_args("task", "undone", "42")
        _dispatch(args, client, self.parser)
        client.set_done.assert_called_once_with(42, False)

    # -- task delete --
    def test_dispatch_task_delete(self):
        client = self._make_client()
        args = self._make_args("task", "delete", "42")
        _dispatch(args, client, self.parser)
        client.delete_task.assert_called_once_with(42)

    # -- task comment --
    def test_dispatch_task_comment(self):
        client = self._make_client()
        client.add_comment.return_value = {"comment": "Hello", "created": "2026-01-01"}
        args = self._make_args("task", "comment", "42", "-T", "Hello")
        _dispatch(args, client, self.parser)
        client.add_comment.assert_called_once_with(42, "Hello")

    # -- task comments --
    def test_dispatch_task_comments(self):
        client = self._make_client()
        client.list_comments.return_value = []
        args = self._make_args("task", "comments", "42")
        _dispatch(args, client, self.parser)
        client.list_comments.assert_called_once_with(42, order="asc",
                                                     search=None)

    def test_dispatch_task_comments_last(self):
        # --last N takes the single-desc-request path (latest_comments),
        # never the paging list_comments walk.
        client = self._make_client()
        client.latest_comments.return_value = []
        args = self._make_args("task", "comments", "42", "--last", "3")
        _dispatch(args, client, self.parser)
        client.latest_comments.assert_called_once_with(42, 3)
        client.list_comments.assert_not_called()

    def test_dispatch_task_comments_order_and_grep(self):
        client = self._make_client()
        client.list_comments.return_value = []
        args = self._make_args("task", "comments", "42", "--order", "desc",
                               "--grep", "cycle completed")
        _dispatch(args, client, self.parser)
        client.list_comments.assert_called_once_with(
            42, order="desc", search="cycle completed")
        client.latest_comments.assert_not_called()

    # -- task comment-edit --
    def test_dispatch_task_comment_edit(self):
        client = self._make_client()
        client.update_comment.return_value = {"comment": "New", "updated": "2026-01-02"}
        args = self._make_args("task", "comment-edit", "42", "7", "-T", "New")
        _dispatch(args, client, self.parser)
        client.update_comment.assert_called_once_with(42, 7, "New")

    # -- task comment-delete --
    def test_dispatch_task_comment_delete(self):
        client = self._make_client()
        args = self._make_args("task", "comment-delete", "42", "7")
        _dispatch(args, client, self.parser)
        client.delete_comment.assert_called_once_with(42, 7)

    # -- task block --
    def test_dispatch_task_block(self):
        client = self._make_client()
        client.add_relation.return_value = {"created": "2026-01-01"}
        args = self._make_args("task", "block", "5", "-w", "3")
        _dispatch(args, client, self.parser)
        client.add_relation.assert_called_once_with(5, 3, "blocking")

    # -- task unblock --
    def test_dispatch_task_unblock(self):
        client = self._make_client()
        args = self._make_args("task", "unblock", "5", "-w", "3")
        _dispatch(args, client, self.parser)
        client.remove_relation.assert_called_once_with(5, 3, "blocking")

    # -- task relation-remove --
    def test_dispatch_task_relation_remove(self):
        client = self._make_client()
        args = self._make_args("task", "relation-remove", "2285", "-t", "2284", "-k", "parenttask")
        _dispatch(args, client, self.parser)
        client.remove_relation.assert_called_once_with(2285, 2284, "parenttask")

    def test_dispatch_task_relation_remove_blocking(self):
        client = self._make_client()
        args = self._make_args("task", "relation-remove", "5", "-t", "10", "-k", "blocking")
        _dispatch(args, client, self.parser)
        client.remove_relation.assert_called_once_with(5, 10, "blocking")

    # -- task relates --
    def test_dispatch_task_relates(self):
        client = self._make_client()
        client.add_relation.return_value = {"created": "2026-01-01"}
        args = self._make_args("task", "relates", "5", "-t", "10", "--kind", "related")
        _dispatch(args, client, self.parser)
        client.add_relation.assert_called_once_with(5, 10, "related")

    # -- task search --
    def test_dispatch_task_search(self):
        client = self._make_client()
        client.list_tasks.return_value = []
        args = self._make_args("task", "search", "keyword")
        _dispatch(args, client, self.parser)
        client.list_tasks.assert_called()

    # -- task children --
    def test_dispatch_task_children(self):
        client = self._make_client()
        client.list_tasks.return_value = []
        args = self._make_args("task", "children")
        _dispatch(args, client, self.parser)
        client.list_tasks.assert_called()

    # -- task relations --
    def test_dispatch_task_relations(self):
        client = self._make_client()
        client.get_task.return_value = {"id": 42, "related_tasks": {}}
        args = self._make_args("task", "relations", "42")
        _dispatch(args, client, self.parser)
        client.get_task.assert_called_once_with(42, expand=["subtasks"])

    # -- task bucket --
    def test_dispatch_task_bucket_list_buckets(self):
        """Bucket command without task_id lists buckets."""
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = [{"id": 100, "view_kind": "kanban"}]
        client.list_buckets.return_value = [{"id": 100, "title": "To-Do"}]
        args = self._make_args("task", "bucket", "-p", "Inbox")
        _dispatch(args, client, self.parser)
        client.list_buckets.assert_called()

    def test_dispatch_task_bucket_move(self):
        """Bucket command with task_id moves task."""
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = [{"id": 100, "view_kind": "kanban"}]
        client.move_task.return_value = {"task": {"id": 5}}
        args = self._make_args("task", "bucket", "5", "-v", "100", "-b", "101")
        _dispatch(args, client, self.parser)
        client.move_task.assert_called_once()

    # -- task bucket-list --
    def test_dispatch_task_bucket_list(self):
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = [{"id": 100, "view_kind": "kanban"}]
        client.list_buckets.return_value = [{"id": 100, "title": "To-Do", "tasks": []}]
        args = self._make_args("task", "bucket-list", "-p", "Inbox")
        _dispatch(args, client, self.parser)
        client.list_buckets.assert_called()

    # -- project view --
    def test_dispatch_project_view(self):
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = [{"id": 100, "view_kind": "kanban"}]
        args = self._make_args("project", "view", "-p", "Inbox")
        _dispatch(args, client, self.parser)
        client.list_views.assert_called()

    # -- bucket list --
    def test_dispatch_bucket_list(self):
        client = self._make_client()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = [{"id": 100, "view_kind": "kanban"}]
        client.list_buckets.return_value = []
        args = self._make_args("bucket", "list")
        _dispatch(args, client, self.parser)
        client.list_buckets.assert_called()

    # -- config show --
    def test_dispatch_config_show(self):
        client = self._make_client()
        args = self._make_args("config", "show")
        _dispatch(args, client, self.parser)

    # -- config show: --config override honored --
    def test_config_show_honors_config_override(self):
        """`--config <path> config show` must load and print the override file,
        not the default config path."""
        client = self._make_client()
        args = self._make_args("--config", "/tmp/other-vik.json", "config", "show")
        buf = io.StringIO()
        with patch("cli.load_config", return_value={"base_url": "http://override/api/v2"}) as mock_load, \
                redirect_stdout(buf):
            _dispatch(args, client, self.parser)
        mock_load.assert_called_once_with("/tmp/other-vik.json")
        out = buf.getvalue()
        self.assertIn("Config file: /tmp/other-vik.json", out)
        self.assertIn("Base URL: http://override/api/v2", out)

    def test_config_show_default_path_without_override(self):
        """Without --config, load_config is called with None and the default
        config path is printed."""
        from cli import DEFAULT_CONFIG_FILE

        client = self._make_client()
        args = self._make_args("config", "show")
        buf = io.StringIO()
        with patch("cli.load_config", return_value={}) as mock_load, \
                redirect_stdout(buf):
            _dispatch(args, client, self.parser)
        mock_load.assert_called_once_with(None)
        self.assertIn(f"Config file: {DEFAULT_CONFIG_FILE}", buf.getvalue())

    # -- config show: password masking --
    def test_config_show_password_masked_as_set(self):
        """Password must render as fixed '<set>' — never '*' * len(password)."""
        client = self._make_client()
        args = self._make_args("config", "show")
        cfg = {"username": "bot", "password": "super-secret-password-123"}
        buf = io.StringIO()
        with patch("cli.load_config", return_value=cfg), redirect_stdout(buf):
            _dispatch(args, client, self.parser)
        out = buf.getvalue()
        self.assertIn("Password: <set>", out)
        self.assertNotIn("*", out)
        # Length must not be derivable from the output
        self.assertNotIn("*" * len(cfg["password"]), out)

    def test_config_show_password_not_set(self):
        client = self._make_client()
        args = self._make_args("config", "show")
        buf = io.StringIO()
        with patch("cli.load_config", return_value={"username": "bot"}), \
                redirect_stdout(buf):
            _dispatch(args, client, self.parser)
        self.assertIn("Password: <not set>", buf.getvalue())


# ======================================================================
# build_client
# ======================================================================

class TestBuildClient(unittest.TestCase):
    """Test build_client from parsed args.

    We intentionally mock build_client to avoid creating a real
    VikunjaClient — that would read production credentials from the
    config file and could silently hit the production server.
    """

    def test_build_client_returns_client(self):
        """build_client returns a client instance.

        We patch the VikunjaClient constructor to verify the correct
        config values are passed without actually connecting.
        """
        import unittest.mock
        mock_client_cls = unittest.mock.MagicMock()
        # Patch at the cli module's import site
        with unittest.mock.patch(
            "cli.VikunjaClient", mock_client_cls,
):
            from cli import build_client as bc
            args = self._parse("task", "list")
            client = bc(args)
            self.assertIsNotNone(client)
            # Verify VikunjaClient was instantiated with config values
            mock_client_cls.assert_called_once()
            call_kwargs = mock_client_cls.call_args
            self.assertIn("base_url", call_kwargs[1])
            self.assertIn("token", call_kwargs[1])

    def _parse(self, *args):
        parser = build_parser()
        return parser.parse_args(args)


# ======================================================================
# COMMANDS dispatch table
# ======================================================================

class TestCommandsTable(unittest.TestCase):
    """Test that COMMANDS dict matches expected structure."""

    def test_command_keys(self):
        self.assertIn("task", COMMANDS)
        self.assertIn("project", COMMANDS)
        self.assertIn("auth", COMMANDS)
        self.assertIn("bucket", COMMANDS)

    def test_task_commands(self):
        expected = {
            "list", "get", "create", "update", "delete",
            "done", "undone", "comment", "comments",
            "comment-edit", "comment-delete",
            "block", "unblock", "relation-remove", "relates",
            "search", "children",
            "bucket", "relations", "bucket-list",
            "labels", "label-add", "label-remove",
            "assignees", "assign", "unassign",
        }
        actual = set(COMMANDS["task"].keys())
        self.assertEqual(actual, expected)

    def test_user_commands(self):
        self.assertIn("show", COMMANDS["user"])

    def test_project_commands(self):
        self.assertIn("list", COMMANDS["project"])
        self.assertIn("create", COMMANDS["project"])
        self.assertIn("view", COMMANDS["project"])

    def test_auth_commands(self):
        self.assertIn("test", COMMANDS["auth"])

    def test_bucket_commands(self):
        self.assertIn("list", COMMANDS["bucket"])

    def test_label_commands(self):
        expected = {"list", "create", "get", "update", "delete"}
        self.assertEqual(set(COMMANDS["label"].keys()), expected)


# ======================================================================
# Labels — parsing + dispatch
# ======================================================================

class TestLabelCli(unittest.TestCase):
    """Test label command parsing and dispatch (mock client, no network)."""

    def setUp(self):
        self.parser = build_parser()

    # -- parsing --
    def test_label_list(self):
        ns = self.parser.parse_args(["label", "list"])
        self.assertEqual(ns.command, "label")
        self.assertEqual(ns.label_command, "list")

    def test_label_create(self):
        ns = self.parser.parse_args([
            "label", "create", "--title", "urgent", "--color", "#ff0000",
            "--description", "hot items",
        ])
        self.assertEqual(ns.label_command, "create")
        self.assertEqual(ns.title, "urgent")
        self.assertEqual(ns.color, "#ff0000")
        self.assertEqual(ns.description, "hot items")

    def test_label_create_requires_title(self):
        with self.assertRaises(SystemExit):
            self.parser.parse_args(["label", "create"])

    def test_label_get(self):
        ns = self.parser.parse_args(["label", "get", "7"])
        self.assertEqual(ns.label_command, "get")
        self.assertEqual(ns.id, 7)

    def test_label_update(self):
        ns = self.parser.parse_args(["label", "update", "7", "--title", "new"])
        self.assertEqual(ns.label_command, "update")
        self.assertEqual(ns.id, 7)
        self.assertEqual(ns.title, "new")

    def test_label_delete(self):
        ns = self.parser.parse_args(["label", "delete", "7"])
        self.assertEqual(ns.label_command, "delete")
        self.assertEqual(ns.id, 7)

    def test_task_labels(self):
        ns = self.parser.parse_args(["task", "labels", "42"])
        self.assertEqual(ns.task_command, "labels")
        self.assertEqual(ns.id, 42)

    def test_task_label_add(self):
        ns = self.parser.parse_args(["task", "label-add", "42", "-l", "important"])
        self.assertEqual(ns.task_command, "label-add")
        self.assertEqual(ns.id, 42)
        self.assertEqual(ns.label, "important")

    def test_task_label_remove(self):
        ns = self.parser.parse_args(["task", "label-remove", "42", "--label", "3"])
        self.assertEqual(ns.task_command, "label-remove")
        self.assertEqual(ns.label, "3")

    # -- dispatch --
    def _dispatch(self, client, *argv):
        args = self.parser.parse_args(list(argv))
        _dispatch(args, client, self.parser)

    def test_dispatch_label_list(self):
        client = MagicMock()
        client.list_labels.return_value = [{"id": 1, "title": "a", "description": "", "hex_color": ""}]
        self._dispatch(client, "label", "list")
        client.list_labels.assert_called_once()

    def test_dispatch_label_create(self):
        client = MagicMock()
        client.create_label.return_value = {"id": 5, "title": "x", "description": "d", "hex_color": "#fff"}
        self._dispatch(client, "label", "create", "-t", "x", "-d", "d", "-c", "#fff")
        client.create_label.assert_called_once_with("x", "d", "#fff")

    def test_dispatch_label_get(self):
        client = MagicMock()
        client.get_label.return_value = {"id": 5, "title": "x", "description": "", "hex_color": ""}
        self._dispatch(client, "label", "get", "5")
        client.get_label.assert_called_once_with(5)

    def test_dispatch_label_update(self):
        client = MagicMock()
        client.update_label.return_value = {"id": 5, "title": "y", "description": "", "hex_color": ""}
        self._dispatch(client, "label", "update", "5", "--title", "y")
        client.update_label.assert_called_once_with(5, title="y")

    def test_dispatch_label_delete(self):
        client = MagicMock()
        self._dispatch(client, "label", "delete", "5")
        client.delete_label.assert_called_once_with(5)

    def test_dispatch_task_labels(self):
        client = MagicMock()
        client.get_task_labels.return_value = [{"id": 1, "title": "a", "description": "", "hex_color": ""}]
        self._dispatch(client, "task", "labels", "42")
        client.get_task_labels.assert_called_once_with(42)

    def test_dispatch_task_label_add_by_title(self):
        client = MagicMock()
        client.resolve_label.return_value = {"id": 3, "title": "important", "description": "", "hex_color": ""}
        self._dispatch(client, "task", "label-add", "42", "-l", "important")
        client.resolve_label.assert_called_once_with("important")
        client.add_label_to_task.assert_called_once_with(42, 3)

    def test_dispatch_task_label_remove(self):
        client = MagicMock()
        client.resolve_label.return_value = {"id": 3, "title": "x", "description": "", "hex_color": ""}
        self._dispatch(client, "task", "label-remove", "42", "-l", "3")
        client.remove_label_from_task.assert_called_once_with(42, 3)


# ======================================================================
# CLI display helpers — end-to-end
# ======================================================================

class TestCliDisplayHelpers(unittest.TestCase):
    """Test CLI display helpers with real data."""

    def setUp(self):
        from cli import _print_table, _human_date # noqa: E402
        self._print_table = _print_table
        self._human_date = _human_date

    def test_print_table_human_task_list(self):
        """Test table output for a typical task list."""
        rows = [
            {"id": "1", "title": "Task A", "done": "open", "priority": "5", "due": "2026-09-01"},
            {"id": "2", "title": "Task B (very long title that exceeds others)", "done": "done", "priority": "8", "due": ""},
        ]
        with redirect_stdout(io.StringIO()) as f:
            self._print_table(rows, ["id", "title", "done", "priority", "due"])
        output = f.getvalue()
        self.assertIn("Task A", output)
        self.assertIn("Task B", output)
        self.assertIn("open", output)
        self.assertIn("done", output)

    def test_print_json_with_task(self):
        """Test JSON output for a task."""
        from cli import _print_json # noqa: E402
        task = {"id": 1, "title": "Test", "done": False}
        with redirect_stdout(io.StringIO()) as f:
            _print_json(task)
        output = f.getvalue()
        data = __import__("json").loads(output)
        self.assertEqual(data["title"], "Test")

    def test_human_date_various_formats(self):
        self.assertEqual(self._human_date("2026-12-25T10:30:00Z"), "2026-12-25 10:30")
        self.assertEqual(self._human_date("2026-12-25"), "2026-12-25")
        self.assertEqual(self._human_date(""), "")
        self.assertEqual(self._human_date(None), "")


# ======================================================================
# CLI handler integration tests
# ======================================================================

class TestTaskCreateHandler(unittest.TestCase):
    """Test _cmd_task_create argument passthrough (no server required)."""

    def test_create_with_parent_passes_parent_id(self):
        """Verify _cmd_task_create uses add_relation for parent (not parent_id kwarg)."""
        from cli import _cmd_task_create # noqa: E402
        import argparse
        args = argparse.Namespace(
            title="Sub",
            project="Inbox",
            description=None,
            priority=None,
            parent=42,
            due_date=None,
            start_date=None,
            end_date=None,
            bucket=None,
            format="json",
)
        mock_client = unittest.mock.Mock()
        mock_client.create_task.return_value = {"id": 99, "title": "Sub"}
        mock_client.add_relation.return_value = {"id": 800, "created": "2026-08-30T10:00:00Z"}
        mock_client.default_project = "Inbox"

        _cmd_task_create(mock_client, args)

        mock_client.create_task.assert_called_once()
        mock_client.add_relation.assert_called_once_with(99, 42, "parenttask")

    def test_create_without_parent_no_parent_id(self):
        """Verify _cmd_task_create omits parent_id when not specified."""
        from cli import _cmd_task_create # noqa: E402
        import argparse
        args = argparse.Namespace(
            title="Standalone",
            project="Inbox",
            description=None,
            priority=None,
            parent=None,
            due_date=None,
            start_date=None,
            end_date=None,
            bucket=None,
            format="json",
)
        mock_client = unittest.mock.Mock()
        mock_client.create_task.return_value = {"id": 98, "title": "Standalone"}
        mock_client.default_project = "Inbox"

        _cmd_task_create(mock_client, args)

        call_kwargs = mock_client.create_task.call_args[1]
        self.assertNotIn("parent_id", call_kwargs)

    def test_create_with_description_and_parent(self):
        """Verify description is passed and parent uses add_relation."""
        from cli import _cmd_task_create # noqa: E402
        import argparse
        args = argparse.Namespace(
            title="Sub with desc",
            project="Inbox",
            description="A subtask",
            priority=None,
            parent=5,
            due_date=None,
            start_date=None,
            end_date=None,
            bucket=None,
            format="json",
)
        mock_client = unittest.mock.Mock()
        mock_client.create_task.return_value = {"id": 97, "title": "Sub with desc"}
        mock_client.add_relation.return_value = {"id": 801, "created": "2026-08-30T10:00:00Z"}
        mock_client.default_project = "Inbox"

        _cmd_task_create(mock_client, args)

        call_kwargs = mock_client.create_task.call_args[1]
        self.assertEqual(call_kwargs["description"], "A subtask")
        mock_client.add_relation.assert_called_once_with(97, 5, "parenttask")


class TestTaskRelationsNullKinds(unittest.TestCase):
    """Regression for: task relations crashed on null relation kinds.

    Vikunja returns null (not []) for some kind values (e.g. duplicateof,
    copiedfrom). Before the fix, `all(len(v) == 0 ...)` raised TypeError.
    """

    def _args(self, fmt):
        import argparse
        return argparse.Namespace(id=42, format=fmt)

    def _client_with(self, related_tasks):
        mock_client = unittest.mock.Mock()
        mock_client.get_task.return_value = {
            "id": 42, "title": "T", "related_tasks": related_tasks,
        }
        return mock_client

    def test_all_null_kinds_human_format(self):
        """All-null related kinds print 'No relations found', no TypeError."""
        from cli import _cmd_task_relations
        client = self._client_with({
            "subtask": [], "parenttask": [],
            "duplicateof": None, "copiedfrom": None,
        })
        buf = io.StringIO()
        with redirect_stdout(buf):
            _cmd_task_relations(client, self._args("human"))
        self.assertIn("No relations found", buf.getvalue())

    def test_null_kind_with_populated_kind_human_format(self):
        """Populated kinds still print; null kinds are skipped safely."""
        from cli import _cmd_task_relations
        client = self._client_with({
            "blocking": [{"id": 7, "title": "Blocker", "done": False}],
            "duplicateof": None,
        })
        buf = io.StringIO()
        with redirect_stdout(buf):
            _cmd_task_relations(client, self._args("human"))
        out = buf.getvalue()
        self.assertIn("[blocks] task 7", out)
        self.assertNotIn("No relations found", out)

    def test_null_kind_json_format(self):
        """JSON output emits [] for null kinds without crashing."""
        import json
        from cli import _cmd_task_relations
        client = self._client_with({
            "blocking": [{"id": 7, "title": "Blocker", "done": False}],
            "copiedfrom": None,
        })
        buf = io.StringIO()
        with redirect_stdout(buf):
            _cmd_task_relations(client, self._args("json"))
        data = json.loads(buf.getvalue())
        self.assertEqual(data["blocks"][0]["id"], 7)
        self.assertEqual(data["copied from"], [])


# ======================================================================
# Kanban arg handling — (DEF-3 view-kind fallback, DEF-4 validation)
# ======================================================================

class TestKanbanArgErrors(unittest.TestCase):
    """: kanban commands prefer the kanban view and reject bad args
    with clear errors instead of 'Project not found: None' / move(None)."""

    def setUp(self):
        self.parser = build_parser()

    def _client(self, views):
        client = MagicMock()
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.default_project = "Inbox"
        client.list_views.return_value = views
        return client

    # -- DEF-4(b): task list --bucket without --project --
    def test_task_list_bucket_without_project_errors(self):
        from cli import _cmd_task_list
        client = self._client([])
        args = self.parser.parse_args(["task", "list", "--bucket", "7"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_list(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("requires --project", err.getvalue())
        client.list_views.assert_not_called()

    def test_task_list_bucket_with_project_prefers_kanban(self):
        from cli import _cmd_task_list
        client = self._client([
            {"id": 10, "view_kind": "gantt", "title": "Plan"},
            {"id": 20, "view_kind": "kanban", "title": "Board"},
        ])
        client.list_bucket_tasks.return_value = []
        args = self.parser.parse_args(["task", "list", "-p", "Inbox", "--bucket", "7"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_list(client, args)
        client.list_bucket_tasks.assert_called_once_with(
            client.get_project.return_value, 20, 7,
)

    # -- DEF-4(c): task bucket --bucket without task id --
    def test_task_bucket_move_without_task_id_errors(self):
        from cli import _cmd_task_bucket
        client = self._client([{"id": 20, "view_kind": "kanban", "title": "Board"}])
        args = self.parser.parse_args(["task", "bucket", "-b", "3"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_bucket(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("requires a task ID", err.getvalue())
        client.move_task.assert_not_called()

    # -- DEF-3: task bucket view resolution prefers kanban --
    def test_task_bucket_lists_buckets_from_kanban_view(self):
        from cli import _cmd_task_bucket
        client = self._client([
            {"id": 10, "view_kind": "list", "title": "All tasks"},
            {"id": 20, "view_kind": "kanban", "title": "Board"},
        ])
        client.list_buckets.return_value = [{"id": 3, "title": "To-Do", "tasks": []}]
        args = self.parser.parse_args(["task", "bucket", "-p", "Inbox"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_bucket(client, args)
        client.list_buckets.assert_called_once_with(
            client.get_project.return_value, 20,
)

    def test_task_bucket_move_without_kanban_view_errors(self):
        from cli import _cmd_task_bucket
        client = self._client([{"id": 10, "view_kind": "gantt", "title": "Plan"}])
        args = self.parser.parse_args(["task", "bucket", "5", "-b", "3"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_bucket(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("no Kanban view", err.getvalue())
        client.move_task.assert_not_called()

    # -- DEF-3: bucket list / task bucket-list prefer kanban, warn on fallback --
    def test_bucket_list_prefers_kanban_view(self):
        from cli import _cmd_bucket_list
        client = self._client([
            {"id": 10, "view_kind": "list", "title": "All tasks"},
            {"id": 20, "view_kind": "kanban", "title": "Board"},
        ])
        client.list_buckets.return_value = []
        args = self.parser.parse_args(["bucket", "list", "-p", "Inbox"])
        with redirect_stdout(io.StringIO()):
            _cmd_bucket_list(client, args)
        client.list_buckets.assert_called_once_with(
            client.get_project.return_value, 20,
)

    def test_bucket_list_fallback_warns(self):
        from cli import _cmd_bucket_list
        client = self._client([{"id": 10, "view_kind": "list", "title": "All tasks"}])
        client.list_buckets.return_value = []
        args = self.parser.parse_args(["bucket", "list", "-p", "Inbox"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), patch("sys.stderr", err):
            _cmd_bucket_list(client, args)
        self.assertIn("no Kanban view found", err.getvalue())
        client.list_buckets.assert_called_once_with(
            client.get_project.return_value, 10,
)

    def test_task_bucket_list_prefers_kanban_view(self):
        from cli import _cmd_task_bucket_list
        client = self._client([
            {"id": 10, "view_kind": "gantt", "title": "Plan"},
            {"id": 20, "view_kind": "kanban", "title": "Board"},
        ])
        client.list_buckets.return_value = []
        args = self.parser.parse_args(["task", "bucket-list", "-p", "Inbox"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_bucket_list(client, args)
        client.list_buckets.assert_called_once_with(
            client.get_project.return_value, 20,
)


# ======================================================================
# --priority range validation — (DEF-1)
# ======================================================================

class TestPriorityValidation(unittest.TestCase):
    """: --priority must be validated to 0-5 client-side; the server
    silently accepts out-of-range ints but values >5 render wrong in the UI."""

    def setUp(self):
        self.parser = build_parser()

    def _client(self):
        client = MagicMock()
        client.default_project = "Inbox"
        client.create_task.return_value = {"id": 99, "title": "T"}
        client.update_task.return_value = {"id": 42, "title": "T"}
        return client

    def test_create_priority_out_of_range_rejected(self):
        from cli import _cmd_task_create
        client = self._client()
        args = self.parser.parse_args(["task", "create", "-t", "T", "-P", "8"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_create(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--priority must be between 0 and 5", err.getvalue())
        client.create_task.assert_not_called()

    def test_create_priority_negative_rejected(self):
        from cli import _cmd_task_create
        client = self._client()
        args = self.parser.parse_args(["task", "create", "-t", "T", "-P", "-1"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_create(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--priority", err.getvalue())
        client.create_task.assert_not_called()

    def test_create_priority_valid_passes_through(self):
        from cli import _cmd_task_create
        client = self._client()
        args = self.parser.parse_args(["task", "create", "-t", "T", "-P", "5"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_create(client, args)
        call_kwargs = client.create_task.call_args[1]
        self.assertEqual(call_kwargs["Priority"], 5)

    def test_update_priority_out_of_range_rejected(self):
        from cli import _cmd_task_update
        client = self._client()
        args = self.parser.parse_args(["task", "update", "42", "-P", "9"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_update(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--priority must be between 0 and 5", err.getvalue())
        client.update_task.assert_not_called()

    def test_update_priority_valid_passes_through(self):
        from cli import _cmd_task_update
        client = self._client()
        args = self.parser.parse_args(["task", "update", "42", "-P", "0"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_update(client, args)
        call_kwargs = client.update_task.call_args[1]
        self.assertEqual(call_kwargs["Priority"], 0)


# ======================================================================
# DEF (D3/D4): bucket-move failure surfacing + loud bucket fallback
# ======================================================================

class TestBucketFailureSurfacing(unittest.TestCase):
    """: create/update must surface bucket-move failures the way
     surfaced parent failures (bucket_set/bucket_error + stderr),
    never swallow them with 'except VikunjaError: pass'."""

    def setUp(self):
        self.parser = build_parser()

    def _client(self, views):
        client = MagicMock()
        client.default_project = "Inbox"
        client.get_project.return_value = {"id": 1, "title": "Inbox"}
        client.list_views.return_value = views
        client.create_task.return_value = {"id": 99, "title": "T"}
        client.update_task.return_value = {"id": 42, "title": "T"}
        client.get_task.return_value = {"id": 42, "title": "T", "done": False}
        return client

    _KANBAN = [{"id": 20, "view_kind": "kanban", "title": "Board"}]

    # -- create: forced move_task VikunjaError --
    def test_create_bucket_move_error_surfaces_in_json_and_stderr(self):
        from cli import _cmd_task_create
        from pyvikunja import VikunjaHTTPError
        client = self._client(self._KANBAN)
        client.move_task.side_effect = VikunjaHTTPError(500, "boom")
        args = self.parser.parse_args(["task", "create", "-t", "T", "-b", "7"])
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out), patch("sys.stderr", err):
            _cmd_task_create(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertFalse(emitted["bucket_set"])
        self.assertEqual(emitted["bucket_id_requested"], 7)
        self.assertIn("boom", emitted["bucket_error"])
        self.assertIn("bucket", err.getvalue().lower())
        self.assertIn("7", err.getvalue())
        client.move_task.assert_called_once()

    def test_create_bucket_move_success_sets_bucket_set_true(self):
        from cli import _cmd_task_create
        client = self._client(self._KANBAN)
        client.move_task.return_value = {}
        args = self.parser.parse_args(["task", "create", "-t", "T", "-b", "7"])
        out = io.StringIO()
        with redirect_stdout(out):
            _cmd_task_create(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertTrue(emitted["bucket_set"])
        self.assertNotIn("bucket_error", emitted)

    def test_create_bucket_no_kanban_view_surfaces_error_not_silent_patch(self):
        """D3-adjacent: no kanban view must NOT fall back to the
        untrustworthy bucket_id PATCH; it surfaces bucket_set=False."""
        from cli import _cmd_task_create
        client = self._client([{"id": 10, "view_kind": "list", "title": "All"}])
        args = self.parser.parse_args(["task", "create", "-t", "T", "-b", "7"])
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out), patch("sys.stderr", err):
            _cmd_task_create(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertFalse(emitted["bucket_set"])
        self.assertIn("no Kanban view", emitted["bucket_error"])
        self.assertIn("no Kanban view", err.getvalue())
        # the PATCH fallback must never fire
        client.update_task.assert_not_called()

    # -- update: forced move_task VikunjaError --
    def test_update_bucket_move_error_surfaces_in_json_and_stderr(self):
        from cli import _cmd_task_update
        from pyvikunja import VikunjaHTTPError
        client = self._client(self._KANBAN)
        client.move_task.side_effect = VikunjaHTTPError(500, "kaboom")
        args = self.parser.parse_args(["task", "update", "42", "-b", "7"])
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out), patch("sys.stderr", err):
            _cmd_task_update(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertFalse(emitted["bucket_set"])
        self.assertEqual(emitted["bucket_id_requested"], 7)
        self.assertIn("kaboom", emitted["bucket_error"])
        self.assertIn("bucket", err.getvalue().lower())
        client.move_task.assert_called_once()

    def test_update_bucket_move_success_sets_bucket_set_true(self):
        from cli import _cmd_task_update
        client = self._client(self._KANBAN)
        client.move_task.return_value = {}
        args = self.parser.parse_args(["task", "update", "42", "-b", "7"])
        out = io.StringIO()
        with redirect_stdout(out):
            _cmd_task_update(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertTrue(emitted["bucket_set"])
        self.assertNotIn("bucket_error", emitted)

    def test_update_bucket_no_bucket_emits_no_bucket_fields(self):
        """No --bucket => result carries no bucket_set noise."""
        from cli import _cmd_task_update
        client = self._client(self._KANBAN)
        args = self.parser.parse_args(["task", "update", "42", "--title", "X"])
        out = io.StringIO()
        with redirect_stdout(out):
            _cmd_task_update(client, args)
        import json
        emitted = json.loads(out.getvalue())
        self.assertNotIn("bucket_set", emitted)
        self.assertNotIn("bucket_error", emitted)

    # -- D3: task list --bucket loud failure without kanban view --
    def test_task_list_bucket_no_kanban_view_fails_loudly(self):
        from cli import _cmd_task_list
        client = self._client([{"id": 10, "view_kind": "list", "title": "All"}])
        args = self.parser.parse_args(["task", "list", "-p", "Inbox", "-b", "7"])
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm, \
                patch("sys.stderr", err):
            _cmd_task_list(client, args)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("no Kanban view", err.getvalue())
        self.assertIn("bucket 7", err.getvalue())
        # must NOT silently list-and-filter
        client.list_tasks.assert_not_called()

    def test_task_list_bucket_kanban_still_works(self):
        """Guard: the loud failure did not break the working kanban path."""
        from cli import _cmd_task_list
        client = self._client(self._KANBAN)
        client.list_bucket_tasks.return_value = []
        args = self.parser.parse_args(["task", "list", "-p", "Inbox", "-b", "7"])
        with redirect_stdout(io.StringIO()):
            _cmd_task_list(client, args)
        client.list_bucket_tasks.assert_called_once_with(
            client.get_project.return_value, 20, 7,
)



_DONE_AT_FIXTURE = "2026-12-09T06:55:24Z"


class TestDoneAtProjection(unittest.TestCase):
    """ regression: the server writes done_at on every done task, but
    cli.py's output projections used to drop the field, which read as
    "done_at=null" for window-based completion reporting. These tests pin
    done_at into the task get / task list / task done outputs.
    """

    DONE_AT = _DONE_AT_FIXTURE

    def setUp(self):
        self.parser = build_parser()

    def _raw_task(self, task_id=42, done=True, done_at=_DONE_AT_FIXTURE):
        """A raw API task row (library layer passes these through as-is)."""
        return {
            "id": task_id,
            "title": "done_at regression card",
            "description": "",
            "done": done,
            "done_at": done_at,
            "priority": 0,
            "due_date": "0001-01-01T00:00:00Z",
            "project_id": 1,
            "created": "2026-12-01T00:00:00Z",
            "updated": _DONE_AT_FIXTURE if done else "2026-12-01T00:00:00Z",
            "start_date": "0001-01-01T00:00:00Z",
            "repeat_after": 0,
            "repeat_mode": 0,
            "bucket_id": 0,
        }

    def _run(self, argv, client):
        args = self.parser.parse_args(argv)
        buf = io.StringIO()
        with redirect_stdout(buf):
            _dispatch(args, client, self.parser)
        return json.loads(buf.getvalue())

    def test_task_get_done_card_includes_done_at(self):
        client = MagicMock()
        client.get_task.return_value = self._raw_task()
        out = self._run(["task", "get", "42"], client)
        self.assertTrue(out["done"])
        self.assertEqual(out["done_at"], self.DONE_AT)

    def test_task_get_open_card_has_done_at_key_null(self):
        client = MagicMock()
        client.get_task.return_value = self._raw_task(done=False, done_at=None)
        out = self._run(["task", "get", "42"], client)
        self.assertFalse(out["done"])
        self.assertIn("done_at", out)
        self.assertIsNone(out["done_at"])

    def test_task_list_rows_include_done_at(self):
        client = MagicMock()
        client.list_tasks.return_value = [
            self._raw_task(task_id=1, done=True),
            self._raw_task(task_id=2, done=False, done_at=None),
        ]
        out = self._run(["task", "list"], client)
        self.assertEqual(len(out), 2)
        for row in out:
            self.assertIn("done_at", row, "slim row missing done_at")
        self.assertEqual(out[0]["done_at"], self.DONE_AT)
        self.assertIsNone(out[1]["done_at"])

    def test_task_done_output_includes_done_at(self):
        client = MagicMock()
        client.set_done.return_value = self._raw_task()
        out = self._run(["task", "done", "42"], client)
        self.assertTrue(out["done"])
        self.assertEqual(out["done_at"], self.DONE_AT)


if __name__ == "__main__":
    unittest.main()
