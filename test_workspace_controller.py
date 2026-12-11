"""Headless controller integration tests, not GUI/rendering tests.

Exercise the real WorkspaceUI methods and App snapshot/refresh handling with
small in-memory widget substitutes and temporary real Git repositories. These
tests do not initialize Tk and cannot verify layout, native bindings or dialogs.
The separate test_gui.py suite covers those behaviors on a graphical desktop.
"""
import os
import queue
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from github_commit_gui import App, THEMES
from git_backend import Change, Repository
from workspace import path_id


class Variable:
    def __init__(self, value=''):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Widget:
    def __init__(self):
        self.options = {}
        self.states = set()
        self.managed = False

    def configure(self, **options):
        self.options.update(options)

    def cget(self, name):
        return self.options.get(name)

    def state(self, values):
        for value in values:
            if value.startswith('!'):
                self.states.discard(value[1:])
            else:
                self.states.add(value)

    def instate(self, values):
        return all((value[1:] not in self.states if value.startswith('!') else value in self.states)
                   for value in values)

    def pack(self, **options):
        self.managed = True

    def pack_forget(self):
        self.managed = False

    def entryconfigure(self, index, **options):
        self.options.setdefault(index, {}).update(options)


class Text(Widget):
    def __init__(self, value=''):
        super().__init__()
        self.value = value

    def get(self, *args):
        return self.value

    def delete(self, *args):
        self.value = ''

    def insert(self, position, value):
        self.value += value

    def focus_set(self):
        pass

    def see(self, *args):
        pass


class Progress(Widget):
    def __init__(self):
        super().__init__()
        self.starts = 0
        self.stops = 0

    def start(self, interval):
        self.starts += 1

    def stop(self):
        self.stops += 1


class Window:
    def __init__(self):
        self.callbacks = {}
        self.grab = None
        self.counter = 0

    def after(self, delay, callback):
        self.counter += 1
        key = str(self.counter)
        self.callbacks[key] = callback
        return key

    def after_cancel(self, key):
        self.callbacks.pop(key, None)

    def grab_current(self):
        return self.grab


class Tree(Widget):
    """Store widget rows only; all selection/grouping logic stays in the app."""
    def __init__(self):
        super().__init__()
        self.rows = {}
        self.headings = {}
        self.selected = ()
        self.focused = ''
        self.scroll = 0.0

    def get_children(self, parent=''):
        return tuple(iid for iid, row in self.rows.items() if row['parent'] == parent)

    def insert(self, parent, index, iid, **options):
        if parent and parent not in self.rows:
            raise KeyError(parent)
        if iid in self.rows:
            raise ValueError('Duplicate row identity')
        self.rows[iid] = dict(options, parent=parent)

    def delete(self, *iids):
        for iid in iids:
            self.delete(*self.get_children(iid))
            self.rows.pop(iid, None)
        self.selected = tuple(iid for iid in self.selected if iid in self.rows)
        if self.focused not in self.rows:
            self.focused = ''

    def item(self, iid, option=None, **options):
        row = self.rows[iid]
        row.update(options)
        return row.get(option) if option else row

    def heading(self, name, option=None, **options):
        heading = self.headings.setdefault(name, {})
        heading.update(options)
        return heading.get(option) if option else heading

    def tag_configure(self, *args, **kwargs):
        pass

    def exists(self, iid):
        return iid in self.rows

    def parent(self, iid):
        return self.rows[iid]['parent']

    def selection(self):
        return self.selected

    def selection_set(self, iids):
        if isinstance(iids, str):
            iids = (iids,)
        selected = tuple(iids)
        for iid in selected:
            if iid not in self.rows:
                raise KeyError(iid)
        self.selected = selected

    def focus(self, iid=None):
        if iid is not None:
            self.focused = iid
        return self.focused

    def yview(self):
        return self.scroll, 1.0

    def yview_moveto(self, fraction):
        self.scroll = fraction


class WorkspaceControllerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        self.git('init', '-b', 'main')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.name', 'Controller Test')
        self.git('config', 'user.email', 'controller@example.invalid')
        (self.path / 'README.md').write_text('initial\n')
        self.git('add', 'README.md'); self.git('commit', '-m', 'Initial')
        (self.path / 'README.md').write_text('updated\n')
        (self.path / '.hidden').write_text('ordinary hidden file\n')
        (self.path / '.env').write_text('test-only\n')
        (self.path / 'src').mkdir()
        (self.path / 'src/a.py').write_text('first\n')
        (self.path / 'src/b.py').write_text('second\n')

        # Deliberately skip App.__init__: a Tk root must not be constructed here.
        a = self.app = App.__new__(App)
        a.window = Window(); a.table = Tree(); a.message = Text()
        a.palette = THEMES['Dark']; a.settings = {}
        a.repo = Repository(self.path); a.last_repo = None; a.last_head = None
        a.last_staged = False; a.busy = False; a.auto_running = False
        a.changes = []; a.selected = set(); a.review = None; a.epoch = 0
        a.status_available = False; a._identity = ('', '')
        a.pending_paths = set(); a._removed_selection = 0
        a.row_scopes = {}; a.row_paths = {}; a.folder_ids = set()
        a._render_id = None; a._last_checkbox = None
        a.current_page = 'workspace'; a.history_head = None
        a._workspace_operation = ''; a._workspace_activity = None
        a._workspace_action_failed = False; a._workspace_checked_at = None
        a._workspace_progress_active = False; a._workspace_modal = False
        for name in ('sync_summary', 'selection_hint', 'review_summary', 'push_hint',
                     'change_summary', 'count', 'status', 'review_state', 'author',
                     'coverage', 'empty_hint', 'selection_notice', 'info',
                     'repo_name', 'branch_name', 'remote_name', 'index_status', 'auto_status'):
            setattr(a, name, Variable())
        a.search = Variable(''); a.filter = Variable('All changes')
        a.hidden_only = Variable(False); a.folder_view = Variable(True)
        a.auto_enabled = Variable(True)
        for name in ('select_all_btn', 'select_visible_btn', 'clear_btn', 'selection_menu_btn',
                     'selection_menu', 'inspect_btn', 'clear_filters_btn', 'review_btn',
                     'commit_btn', 'unstage_btn', 'push_btn', 'origin_btn', 'fetch_btn',
                     'update_btn', 'switch_btn', 'new_branch_btn', 'identity_btn',
                     'empty_label', 'count_label', 'notice_label', 'workspace_helpbar',
                     'workspace_status_card', 'workspace_badge', 'workspace_headline',
                     'workspace_detail', 'workspace_sync', 'workspace_activity',
                     'workspace_checked', 'workspace_refresh'):
            setattr(a, name, Widget())
        a.workspace_progress = Progress()
        a.apply_snapshot(a.repo.snapshot())

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.path), *args],
                                       stderr=subprocess.STDOUT).decode().strip()

    def row(self, path):
        return next(iid for iid, value in self.app.row_paths.items() if value == path)

    def approve_fixture(self, paths):
        """Install a real backend review; this does not simulate dialog approval."""
        a = self.app
        a.set_selected(paths)
        a.review = a.repo.preview(tuple(paths))
        a.message.value = 'Controller fixture commit'
        a.update_workflow_buttons()
        return a.review

    def enable_task_harness(self):
        """Use actual worker/poll/navigation methods without starting Tk."""
        a = self.app
        a.events = queue.Queue()
        a.progress = Progress(); a.login_link = Widget(); a.log = Text()
        a.buttons = [a.review_btn, a.commit_btn, a.push_btn]
        a.update_account_buttons = Mock()
        a.statusbar = Widget(); a.page_title = Widget(); a.refresh_btn = Widget()
        a.page_host = Widget()
        a.pages = {name: Widget() for name in ('workspace', 'repositories', 'logs')}
        a.nav = {name: Widget() for name in a.pages}
        a.workspace_layout_done = True

    def drain_tasks(self):
        """Pump actual worker results, including a callback's follow-up task."""
        a = self.app
        deadline = time.monotonic() + 15
        while (a.busy or not a.events.empty()) and time.monotonic() < deadline:
            a.poll()
            time.sleep(.005)
        self.assertFalse(a.busy, 'Background operation did not complete')
        self.assertTrue(a.events.empty())

    def enable_check_options(self):
        a = self.app
        a.exact_review = Variable(True); a.safety_checks = Variable(True)
        a._check_options = (True, True)
        a.exact_review_toggle = Widget(); a.safety_checks_toggle = Widget()
        a.checks_hint_label = Widget()

    def choose_check_options(self, exact, safety):
        a = self.app
        a.exact_review.set(exact); a.safety_checks.set(safety)
        with patch.object(a, 'persist'):
            a.checks_changed()

    def test_bulk_scope_and_visible_omissions_use_actual_controller_methods(self):
        a = self.app
        a.set_selected({'.hidden'})
        a.search.set('src/'); a.render_rows()
        a.select_visible()
        self.assertEqual(a.selected, {'.hidden', 'src/a.py', 'src/b.py'})
        self.assertIn('1 included outside', a.coverage.get())
        a.change_shown('exclude')
        self.assertEqual(a.selected, {'.hidden'})
        a.select_all()
        self.assertEqual(a.selected, {c.path for c in a.changes})
        self.assertIn('5 included', a.count.get())
        self.assertIn('0 not included', a.count.get())
        self.assertIn('3 included outside', a.coverage.get())
        a.change_shown('invert')
        self.assertEqual(a.selected, {'.hidden', '.env', 'README.md'})

    def test_overlapping_folder_and_leaf_highlights_do_not_toggle_twice(self):
        a = self.app
        a.set_selected({'.hidden', 'src/a.py'})
        folder = path_id('src', folder=True)
        self.assertEqual(a.table.item(folder, 'values')[0], '◩')
        a.table.selection_set((folder, self.row('src/a.py')))
        a.toggle_highlighted()
        self.assertEqual(a.selected, {'.hidden', 'src/a.py', 'src/b.py'})
        self.assertEqual(a.table.item(folder, 'values')[0], '☑')
        a.search.set('src/b'); a.render_rows()
        self.assertEqual(a.row_scopes[folder], frozenset({'src/b.py'}))
        a.table.selection_set(folder)
        a.change_highlighted('exclude')
        self.assertEqual(a.selected, {'.hidden', 'src/a.py'})

    def test_noop_preserves_approval_but_changed_scope_invalidates_it(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        epoch = a.epoch
        a.set_selected({'.hidden'})
        self.assertIs(a.review, approved)
        self.assertEqual(a.epoch, epoch)
        a.search.set('not present'); a.render_rows(); a.select_visible()
        self.assertIs(a.review, approved)
        a.clear_filters(); a.render_rows(); a.select_all()
        self.assertIsNone(a.review)
        self.assertTrue(a.commit_btn.instate(['disabled']))

    def test_new_path_refresh_keeps_approval_and_never_extends_selection(self):
        a = self.app
        a.select_all()
        included = set(a.selected)
        a.review = a.repo.preview(included)
        approved = a.review
        a.message.value = 'Keep draft'
        (self.path / 'src/new.py').write_text('new after selection\n')
        a.finish_auto(a.repo, a.epoch, approved, a.repo.snapshot(approved), None)
        self.assertEqual(a.selected, included)
        self.assertIs(a.review, approved)
        self.assertEqual(a.message.value, 'Keep draft')
        self.assertEqual(a.pending_paths, {'src/new.py'})
        self.assertIn('1 newly detected', a.selection_notice.get())
        self.assertIn('1 not included', a.count.get())
        self.assertEqual(a.table.item(path_id('src', True), 'values')[0], '◩')
        a.search.set('src/new.py'); a.render_rows(); a.select_visible()
        self.assertFalse(a.pending_paths)
        self.assertIsNone(a.review)

    def test_same_path_highlight_survives_reorder_and_folder_flat_switch(self):
        a = self.app
        iid = self.row('README.md')
        a.table.selection_set(iid); a.table.focus(iid); a.table.yview_moveto(.4)
        (self.path / '000-first.txt').write_text('new\n')
        a.apply_snapshot(a.repo.snapshot())
        self.assertEqual(a.table.selection(), (iid,))
        self.assertEqual(a.table.focus(), iid)
        self.assertEqual(a.table.yview()[0], .4)
        a.folder_view.set(False); a.render_rows()
        self.assertEqual(a.table.selection(), (iid,))
        self.assertEqual(a.row_paths[iid], 'README.md')
        self.assertFalse(a.selected)

    def test_display_escape_collision_does_not_change_raw_selection_identity(self):
        a = self.app
        info, head, author, valid = a.repo.snapshot()
        # Synthetic paths test the controller on all OSes without creating
        # filenames that Windows does not permit.
        changes = [Change('??', 'line\nname.txt'), Change('??', r'line\nname.txt')]
        snapshot = ((info[0], info[1], changes, False, info[4]), head, author, valid)
        a.apply_snapshot(snapshot)
        first, second = (self.row(c.path) for c in changes)
        self.assertNotEqual(first, second)
        a.table.selection_set(first); a.change_highlighted('include')
        a.apply_snapshot(snapshot)
        self.assertEqual(a.table.selection(), (first,))
        self.assertEqual(a.selected, {'line\nname.txt'})

    def test_staged_partial_mode_prevents_working_selection_mutation(self):
        a = self.app
        a.set_selected({'src/a.py'})
        self.git('add', '.hidden')
        (self.path / '.hidden').write_text('further working edits\n')
        a.apply_snapshot(a.repo.snapshot())
        self.assertEqual(a.active_selection(), {'.hidden'})
        self.assertIn('Staged + edits', a.table.item(self.row('.hidden'), 'values')[1])
        self.assertTrue(a.select_all_btn.instate(['disabled']))
        a.select_all(); a.clear_selection()
        a.table.selection_set(self.row('src/b.py')); a.toggle_highlighted()
        self.assertEqual(a.selected, {'src/a.py'})
        self.assertEqual(a.active_selection(), {'.hidden'})
        a.filter.set('Further edits'); a.render_rows()
        self.assertEqual({c.path for _, c in a.visible_changes()}, {'.hidden'})
        self.assertIn('working edits stay outside', a.coverage.get())

    def test_selected_file_edit_or_identity_change_invalidates_review(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        (self.path / '.hidden').write_text('content changed\n')
        a.apply_snapshot(a.repo.snapshot(approved))
        self.assertIsNone(a.review)
        self.assertEqual(a.selected, {'.hidden'})
        self.assertEqual(a.message.value, 'Controller fixture commit')
        approved = self.approve_fixture({'.hidden'})
        self.git('config', 'user.email', 'different@example.invalid')
        a.apply_snapshot(a.repo.snapshot(approved))
        self.assertIsNone(a.review)
        self.assertIn('different@example.invalid', a.author.get())

    def test_missing_selected_path_is_removed_and_notice_survives_refresh(self):
        a = self.app
        a.set_selected({'.hidden'})
        (self.path / '.hidden').unlink()
        a.apply_snapshot(a.repo.snapshot())
        self.assertEqual(a.selected, set())
        self.assertIn('1 included path(s) became clean or disappeared', a.selection_notice.get())
        a.apply_snapshot(a.repo.snapshot())
        self.assertIn('1 included path(s) became clean or disappeared', a.selection_notice.get())

    def test_auto_failure_stale_result_and_modal_grab_cannot_replace_live_state(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        (self.path / 'pending.txt').write_text('later\n')
        snapshot = a.repo.snapshot(approved)
        a.finish_auto(a.repo, a.epoch - 1, approved, snapshot, None)
        self.assertNotIn('pending.txt', {c.path for c in a.changes})
        a.window.grab = object()
        a.finish_auto(a.repo, a.epoch, approved, snapshot, None)
        self.assertNotIn('pending.txt', {c.path for c in a.changes})
        a.window.grab = None
        a.finish_auto(a.repo, a.epoch, approved, None, 'fixture read failure')
        self.assertFalse(a.status_available)
        self.assertIsNone(a.review)
        a.select_all()
        self.assertEqual(a.selected, {'.hidden'})
        self.assertTrue(a.commit_btn.instate(['disabled']))
        a.apply_snapshot(a.repo.snapshot())
        self.assertTrue(a.status_available)
        self.assertEqual(a.message.value, 'Controller fixture commit')

    def test_branch_change_clears_old_inclusion_and_approval(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        self.git('switch', '-c', 'new-branch')
        a.apply_snapshot(a.repo.snapshot(approved))
        self.assertEqual(a.selected, set())
        self.assertFalse(a.pending_paths)
        self.assertIsNone(a.review)
        self.assertEqual(a.branch_name.get(), 'new-branch')
        self.assertIn('Branch changed', a.review_state.get())

    def test_inspection_dispatch_is_read_only_and_ignores_folder_only_highlight(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        a.task = Mock()
        a.table.selection_set(path_id('src', True))
        a.inspect_highlighted()
        a.task.assert_not_called()
        a.table.selection_set(self.row('README.md'))
        a.inspect_highlighted()
        a.task.assert_called_once()
        action = a.task.call_args.args[1]
        index_before = a.repo.git('diff', '--cached', '--raw', '-z').stdout
        details = action()
        self.assertIn('README.md', details)
        self.assertEqual(a.repo.git('diff', '--cached', '--raw', '-z').stdout, index_before)
        self.assertEqual(a.selected, {'.hidden'})
        self.assertIs(a.review, approved)

    def test_highlight_all_does_not_include_and_blocking_review_cannot_enable_commit(self):
        a = self.app
        a.highlight_all()
        self.assertEqual(a.selected, set())
        self.assertEqual(a.highlighted_paths(), {c.path for c in a.changes})
        (self.path / 'unsafe.txt').write_text('ghp_' + 'Z' * 36 + '\n')
        a.apply_snapshot(a.repo.snapshot())
        approved = self.approve_fixture({'unsafe.txt'})
        self.assertTrue(any(f.severity == 'block' for f in approved.findings))
        self.assertTrue(a.commit_btn.instate(['disabled']))

    def test_identity_editor_saves_literal_local_values_and_clears_approval(self):
        a = self.app
        self.approve_fixture({'.hidden'})
        name, email = '-Literal Author Name', '12345+example@users.noreply.github.com'
        with tempfile.TemporaryDirectory() as isolated:
            home = Path(isolated)
            global_config = home / '.gitconfig'
            global_config.write_text('[user]\n\tname = Global Fixture\n\temail = global@example.invalid\n',
                                     encoding='utf-8')
            before = global_config.read_bytes()
            env = dict(a.repo.env, HOME=str(home), USERPROFILE=str(home),
                       XDG_CONFIG_HOME=str(home / '.config'))

            def execute(title, action, callback, error_callback=None, **kwargs):
                result = action()
                if callback: callback(result)

            with patch.dict(a.repo.env, env, clear=True), \
                    patch('github_commit_gui.simpledialog.askstring', side_effect=[name, email]), \
                    patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                    patch('github_commit_gui.messagebox.showerror') as error, \
                    patch.object(a.repo, 'git', wraps=a.repo.git) as commands, \
                    patch.object(a, 'task', side_effect=execute) as task:
                a.configure_identity()
                task.assert_called_once()
                error.assert_not_called()
                calls = [call.args for call in commands.call_args_list]
                self.assertIn(('config', '--local', '--', 'user.name', name), calls)
                self.assertIn(('config', '--local', '--', 'user.email', email), calls)
                self.assertFalse(any('--global' in args or '--system' in args for args in calls))
            self.assertEqual(global_config.read_bytes(), before)
        self.assertEqual(self.git('config', '--local', '--get', 'user.name'), name)
        self.assertEqual(self.git('config', '--local', '--get', 'user.email'), email)
        self.assertEqual(a._identity, (name, email))
        self.assertIsNone(a.review)
        self.assertEqual(a.message.value, 'Controller fixture commit')

    def test_invalid_identity_email_never_mutates_config_or_approval(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        config = self.path / '.git' / 'config'
        before = config.read_bytes()
        for email in ('bad address@example.invalid', 'name@example.invalid\nsecond',
                      'name@exa\tmple.invalid', 'name\x00@example.invalid', 'missing-at-sign'):
            with self.subTest(email=repr(email)), \
                    patch('github_commit_gui.simpledialog.askstring', side_effect=['Valid Name', email]), \
                    patch('github_commit_gui.messagebox.showerror') as error, \
                    patch('github_commit_gui.messagebox.askyesno') as confirm, \
                    patch.object(a, 'task') as task:
                a.configure_identity()
                error.assert_called_once()
                confirm.assert_not_called()
                task.assert_not_called()
            self.assertEqual(config.read_bytes(), before)
            self.assertIs(a.review, approved)

    def test_status_render_reads_cached_state_without_disturbing_approved_work(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        a.sync_summary.set('Sync: 2 ahead / 1 behind • origin/main (local refs)')
        selected, draft, epoch = set(a.selected), a.message.value, a.epoch
        index_before = a.repo.git('diff', '--cached', '--raw', '-z').stdout
        timers_before = dict(a.window.callbacks)
        with patch.object(a.repo, 'git', side_effect=AssertionError('Render must not run Git')):
            for _ in range(3):
                a.render_workspace_status()
        self.assertIs(a.review, approved)
        self.assertEqual(a.selected, selected)
        self.assertEqual(a.message.value, draft)
        self.assertEqual(a.epoch, epoch)
        self.assertEqual(a.window.callbacks, timers_before)
        self.assertEqual(a.workspace_progress.starts, 0)
        self.assertEqual(a.repo.git('diff', '--cached', '--raw', '-z').stdout, index_before)
        self.assertEqual(a.workspace_sync.cget('text'), '2 ahead · 1 behind (local refs)')
        self.assertEqual(a.workspace_headline.cget('text'), 'Ready to commit')

    def test_operation_failure_survives_successful_recovery_refresh(self):
        a = self.app
        self.enable_task_harness()
        self.approve_fixture({'.hidden'})
        token = 'ghp_' + 'Z' * 36
        def fail():
            raise RuntimeError('Fixture failure with ' + token)
        with patch('github_commit_gui.messagebox.showerror') as error:
            a.task('Creating local commit…', fail, error_callback=a.refresh)
            self.drain_tasks()
        error.assert_called_once()
        self.assertTrue(a.status_available)
        self.assertTrue(a._workspace_action_failed)
        self.assertEqual(a._workspace_activity[1], 'error')
        self.assertIn('Commit did not complete', a.workspace_activity.cget('text'))
        self.assertEqual(a.workspace_headline.cget('text'), 'Last operation failed')
        self.assertNotIn(token, a.workspace_activity.cget('text'))
        self.assertNotIn(token, a.log.value)
        self.assertEqual(a.message.value, 'Controller fixture commit')

    def test_actual_commit_success_remains_when_followup_status_read_fails(self):
        a = self.app
        self.enable_task_harness()
        self.approve_fixture({'.hidden'})
        initial_head = a.repo.head()
        original_snapshot = a.repo.snapshot
        calls = []
        def snapshot(review=None):
            calls.append(review)
            if len(calls) > 1:
                raise RuntimeError('Fixture post-commit status failure')
            return original_snapshot(review)
        with patch.object(a.repo, 'snapshot', side_effect=snapshot), \
                patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                patch('github_commit_gui.messagebox.showerror') as error:
            a.do_commit()
            self.drain_tasks()
        error.assert_called_once()
        self.assertNotEqual(a.repo.head(), initial_head)
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Controller fixture commit')
        self.assertEqual(self.git('show', 'HEAD:.hidden'), 'ordinary hidden file')
        self.assertEqual(a._workspace_activity[:2], ('Local commit created', 'success'))
        self.assertFalse(a._workspace_action_failed)
        self.assertFalse(a.status_available)
        self.assertEqual(a.workspace_headline.cget('text'), 'Refresh required')
        self.assertIn('Local commit created', a.workspace_activity.cget('text'))

    def test_failed_push_is_not_erased_when_recovery_invalidates_local_review(self):
        a = self.app
        self.enable_task_harness()
        self.approve_fixture({'.hidden'})
        def fail_after_external_edit():
            (self.path / '.hidden').write_text('Edited while a network operation was running\n')
            raise RuntimeError('Fixture push rejection')
        with patch('github_commit_gui.messagebox.showerror'):
            a.task('Pushing to GitHub…', fail_after_external_edit, error_callback=a.refresh)
            self.drain_tasks()
        self.assertTrue(a.status_available)
        self.assertIsNone(a.review)
        self.assertTrue(a._workspace_action_failed)
        self.assertEqual(a._workspace_activity[1], 'error')
        self.assertIn('Push did not complete', a.workspace_activity.cget('text'))
        self.assertEqual(a.workspace_headline.cget('text'), 'Last operation failed')

    def test_cancelled_commit_and_push_never_record_completed_operations(self):
        a = self.app
        self.enable_task_harness()
        approved = self.approve_fixture({'.hidden'})
        a.record_workspace_activity('Review approved', 'success')
        previous = a._workspace_activity
        initial_head = a.repo.head()
        with patch('github_commit_gui.messagebox.askyesno', return_value=False), \
                patch.object(a.repo, 'commit') as commit:
            a.do_commit()
            self.drain_tasks()
        commit.assert_not_called()
        self.assertEqual(a._workspace_activity, previous)
        self.assertIs(a.review, approved)
        with patch.object(a.repo, 'push_target', return_value=SimpleNamespace(count=1)), \
                patch.object(a, 'remote_dialog', return_value=False), \
                patch.object(a.repo, 'push') as push:
            a.do_push()
            self.drain_tasks()
        push.assert_not_called()
        self.assertEqual(a._workspace_activity, previous)
        self.assertEqual(a.repo.head(), initial_head)
        self.assertEqual(a.message.value, 'Controller fixture commit')

    def test_stale_auto_refresh_does_not_change_last_check_or_activity(self):
        a = self.app
        approved = self.approve_fixture({'.hidden'})
        a.record_workspace_activity('Review approved', 'success')
        previous = a._workspace_activity
        old_check = a._workspace_checked_at = datetime(2000, 1, 1)
        snapshot = a.repo.snapshot(approved)
        a.finish_auto(a.repo, a.epoch - 1, approved, snapshot, None)
        self.assertEqual(a._workspace_checked_at, old_check)
        self.assertEqual(a._workspace_activity, previous)
        a.window.grab = object()
        a.finish_auto(a.repo, a.epoch, approved, snapshot, None)
        self.assertEqual(a._workspace_checked_at, old_check)
        a.window.grab = None
        a.finish_auto(a.repo, a.epoch, approved, snapshot, None)
        self.assertNotEqual(a._workspace_checked_at, old_check)
        self.assertEqual(a._workspace_activity, previous)
        self.assertIs(a.review, approved)
        self.assertEqual(a.selected, {'.hidden'})

    def test_switching_repository_clears_previous_outcome(self):
        a = self.app
        a.record_workspace_activity('Push did not complete; check Activity log', 'error')
        previous_repo = a.repo
        other = self.path / 'other-project'; other.mkdir()
        subprocess.check_call(['git', '-C', str(other), 'init', '-b', 'main'],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        a.repo = Repository(other)
        a.apply_snapshot(a.repo.snapshot())
        self.assertIsNot(a.repo, previous_repo)
        self.assertIsNone(a._workspace_activity)
        self.assertFalse(a._workspace_action_failed)
        self.assertEqual(a.workspace_headline.cget('text'), 'Add your first files')
        self.assertNotIn('Push did not complete', a.workspace_activity.cget('text'))

    def test_task_progress_runs_once_and_stops_before_completion_callback(self):
        a = self.app
        self.enable_task_harness()
        gate = threading.Event()
        observed = []
        def work():
            if not gate.wait(5):
                raise RuntimeError('Fixture gate timed out')
            return 'read complete'
        def completed(value):
            observed.append((value, a.busy, a._workspace_progress_active))
        a.task('Reading Git status…', work, completed)
        try:
            for _ in range(3):
                a.render_workspace_status()
            self.assertEqual(a.workspace_progress.starts, 1)
            self.assertEqual(a.workspace_headline.cget('text'), 'Reading Git status…')
            self.assertIn('paused', a.workspace_refresh.cget('text'))
        finally:
            gate.set()
        self.drain_tasks()
        self.assertEqual(observed, [('read complete', False, False)])
        self.assertEqual(a.workspace_progress.stops, 1)
        self.assertEqual(a.workspace_progress.cget('value'), 0)

    def test_workspace_navigation_hides_only_its_duplicate_bottom_status(self):
        a = self.app
        self.enable_task_harness()
        a.navigate('workspace')
        self.assertFalse(a.statusbar.managed)
        a.navigate('repositories')
        self.assertTrue(a.statusbar.managed)
        a.navigate('logs')
        self.assertTrue(a.statusbar.managed)
        a.navigate('workspace')
        self.assertFalse(a.statusbar.managed)
        self.assertTrue(a.pages['workspace'].managed)
        self.assertFalse(a.pages['logs'].managed)

    def test_all_check_combinations_create_real_commits_with_correct_plan_mode(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        for exact, safety in ((True, True), (True, False), (False, True), (False, False)):
            with self.subTest(exact_review=exact, safety_checks=safety):
                self.choose_check_options(exact, safety)
                name = f'mode-{int(exact)}-{int(safety)}.txt'
                (self.path / name).write_text('ordinary test content\n')
                a.apply_snapshot(a.repo.snapshot())
                a.set_selected({name}); a.message.value = 'Test commit options'
                a.update_workflow_buttons()
                if exact:
                    self.assertTrue(a.commit_btn.instate(['disabled']))
                    a.review = a.repo.preview((name,), safety_checks=safety)
                    a.update_workflow_buttons()
                else:
                    self.assertIsNone(a.review)
                self.assertTrue(a.commit_btn.instate(['!disabled']))
                with patch.object(a.repo, 'commit', wraps=a.repo.commit) as commit, \
                        patch.object(a, 'safety_confirmation', side_effect=AssertionError('No findings expected')), \
                        patch('github_commit_gui.messagebox.askyesno', return_value=True) as confirm, \
                        patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('Unexpected commit error')):
                    a.do_commit(); self.drain_tasks()
                plan = commit.call_args.args[0]
                self.assertEqual(plan.safety_checked, safety)
                self.assertEqual(plan.details_prepared, exact)
                self.assertEqual(self.git('show', 'HEAD:' + name), 'ordinary test content')
                self.assertEqual(set(self.git('diff-tree', '--no-commit-id', '--name-only', '-r', 'HEAD').splitlines()), {name})
                prompt = confirm.call_args.args[1]
                self.assertIn('File review: approved' if exact else 'Exact review: off', prompt)
                self.assertIn('Safety checks: on' if safety else 'Safety checks: off — not scanned', prompt)
                self.assertIn('other changed file(s) stay outside', prompt)
                self.assertIsNone(a.review)

    def test_changing_checks_invalidates_approval_but_busy_or_modal_changes_revert(self):
        a = self.app
        self.enable_check_options()
        approved = self.approve_fixture({'.hidden'})
        original_epoch, draft = a.epoch, a.message.value
        with patch.object(a, 'persist') as persist:
            for busy, grab in ((True, None), (False, object())):
                a.busy, a.window.grab = busy, grab
                a.exact_review.set(False); a.safety_checks.set(False)
                a.checks_changed()
                self.assertEqual(a.check_options(), (True, True))
                self.assertIs(a.review, approved)
                self.assertEqual(a.epoch, original_epoch)
            persist.assert_not_called()
            a.busy = False; a.window.grab = None
            a.exact_review.set(False); a.checks_changed()
            self.assertIsNone(a.review)
            self.assertEqual(a.epoch, original_epoch + 1)
            persist.assert_called_once()
        self.assertEqual(a.selected, {'.hidden'})
        self.assertEqual(a.message.value, draft)
        a.review = a.repo.preview(('.hidden',))
        self.choose_check_options(False, False)
        self.assertIsNone(a.review)
        self.assertEqual(a.selected, {'.hidden'})
        self.assertEqual(a.message.value, draft)
        a.busy = True; a.update_workflow_buttons()
        self.assertTrue(a.exact_review_toggle.instate(['disabled']))
        self.assertTrue(a.safety_checks_toggle.instate(['disabled']))
        a.busy = False; a.update_workflow_buttons()
        self.assertTrue(a.exact_review_toggle.instate(['!disabled']))
        self.assertTrue(a.safety_checks_toggle.instate(['!disabled']))

    def test_direct_commit_blocks_enabled_token_scan_and_skips_all_scanners_when_disabled(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        token = 'ghp_' + 'Z' * 36
        name = 'token-fixture.txt'
        (self.path / name).write_text(token + '\n')
        a.apply_snapshot(a.repo.snapshot()); a.set_selected({name})
        a.message.value = 'Token fixture ' + token
        self.choose_check_options(False, True)
        head = a.repo.head()
        with patch.object(a, 'safety_confirmation', return_value=False) as safety, \
                patch('github_commit_gui.messagebox.askyesno', return_value=True) as confirm, \
                patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('Unexpected error')):
            a.do_commit(); self.drain_tasks()
        self.assertTrue(any(f.severity == 'block' for f in safety.call_args.args[0]))
        confirm.assert_not_called()
        self.assertEqual(a.repo.head(), head)
        self.assertEqual(a.selected, {name})
        self.assertIsNone(a.review)
        self.choose_check_options(False, False)
        with patch('github_commit_gui.scan_blob', side_effect=AssertionError('Message scan is disabled')), \
                patch('git_backend.scan_blob', side_effect=AssertionError('Backend scans are disabled')), \
                patch.object(a.repo, 'scan_records', side_effect=AssertionError('Blob scan is disabled')), \
                patch.object(a, 'safety_confirmation', side_effect=AssertionError('No scan findings expected')), \
                patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('Unexpected error')):
            a.do_commit(); self.drain_tasks()
        self.assertNotEqual(a.repo.head(), head)
        self.assertEqual(self.git('show', 'HEAD:' + name), token)
        self.assertIn(token, self.git('log', '-1', '--format=%s'))
        self.assertNotIn(token, a.log.value)

    def test_direct_staged_commit_preserves_further_working_edits(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        self.git('add', '.hidden')
        (self.path / '.hidden').write_text('further working changes\n')
        a.apply_snapshot(a.repo.snapshot())
        self.choose_check_options(False, True)
        a.message.value = 'Direct staged commit'; a.update_workflow_buttons()
        self.assertEqual(a.active_selection(), {'.hidden'})
        self.assertTrue(a.commit_btn.instate(['!disabled']))
        with patch.object(a.repo, 'commit', wraps=a.repo.commit) as commit, \
                patch('github_commit_gui.messagebox.askyesno', return_value=True) as confirm, \
                patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('Unexpected error')):
            a.do_commit(); self.drain_tasks()
        self.assertEqual(commit.call_args.args[0].mode, 'staged')
        self.assertFalse(commit.call_args.args[0].details_prepared)
        self.assertEqual(self.git('show', 'HEAD:.hidden'), 'ordinary hidden file')
        self.assertEqual((self.path / '.hidden').read_text(), 'further working changes\n')
        self.assertIn('Further working edits in 1 staged file(s)', confirm.call_args.args[1])
        self.assertFalse(a.last_staged)
        self.assertIn('.hidden', {c.path for c in a.changes})

    def test_direct_warning_confirmation_can_cancel_without_approving_or_committing(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        self.choose_check_options(False, True)
        a.set_selected({'.env'}); a.message.value = 'Keep draft if cancelled'
        head = a.repo.head()
        with patch.object(a, 'safety_confirmation', return_value=False) as safety, \
                patch.object(a, 'review_dialog') as detailed, \
                patch('github_commit_gui.messagebox.askyesno') as confirm:
            a.do_commit(); self.drain_tasks()
        findings = safety.call_args.args[0]
        self.assertTrue(findings)
        self.assertTrue(all(f.severity == 'warning' for f in findings))
        detailed.assert_not_called(); confirm.assert_not_called()
        self.assertEqual(a.repo.head(), head)
        self.assertEqual(a.selected, {'.env'})
        self.assertEqual(a.message.value, 'Keep draft if cancelled')
        self.assertIsNone(a.review)
        self.assertFalse(a.repo.staged())

    def test_mode_drift_during_final_confirmation_cannot_commit_prepared_plan(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        self.choose_check_options(False, True)
        a.set_selected({'.hidden'}); a.message.value = 'Keep after option drift'
        head = a.repo.head()
        def change_option(*args, **kwargs):
            # Native modal grabs prevent this interaction; simulate external state drift.
            a.safety_checks.set(False)
            return True
        with patch('github_commit_gui.messagebox.askyesno', side_effect=change_option), \
                patch('github_commit_gui.messagebox.showwarning') as warning, \
                patch.object(a.repo, 'commit') as commit:
            a.do_commit(); self.drain_tasks()
        commit.assert_not_called(); warning.assert_called_once()
        self.assertEqual(a.repo.head(), head)
        self.assertFalse(a.repo.staged())
        self.assertEqual(a.message.value, 'Keep after option drift')

    def test_push_still_requires_destination_confirmation_with_safety_off(self):
        a = self.app
        self.enable_task_harness(); self.enable_check_options()
        for safety in (True, False):
            with self.subTest(safety_checks=safety):
                self.choose_check_options(False, safety)
                target = SimpleNamespace(count=1, safety_checked=safety)
                with patch.object(a.repo, 'push_target', return_value=target) as prepare, \
                        patch.object(a, 'remote_dialog', return_value=False) as dialog, \
                        patch.object(a.repo, 'push') as push:
                    a.do_push(); self.drain_tasks()
                prepare.assert_called_once_with(safety_checks=safety)
                self.assertIs(dialog.call_args.args[0], target)
                self.assertEqual(dialog.call_args.args[1], 'Review push')
                push.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
