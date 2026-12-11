"""Dispatcher regressions using real Tcl timers, without a display server.

These tests exercise task completion through the scheduled event loop, not by
manually pumping App.poll. Tk widgets remain small controller substitutes. A
Tcl-only grab path models the native chooser/message-box ownership that cannot
be resolved through Tkinter's Python widget registry. Native rendering is not
covered by this suite.
"""
import gc
import subprocess
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from textwrap import dedent
from unittest.mock import patch

import test_workspace_controller as controller
from git_backend import Change
from workspace import path_id


class EventLoopResponsivenessTests(unittest.TestCase):
    def setUp(self):
        self.app = None
        self.interp = None
        self.release_workers = []
        self.error_dialog = None
        self.fixture = controller.WorkspaceControllerTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.enable_task_harness()
        self.app = self.fixture.app
        # addCleanup also runs when a later part of setUp fails.
        self.addCleanup(self.release_interpreter)
        self.interp = tk.Tcl()
        self.app.window = self.interp
        self.grab = ''
        self.interp.createcommand('grab', lambda *args: self.grab)
        # Tk's lifecycle query is not present in a Tcl-only interpreter.
        self.interp.createcommand('winfo', lambda *args: '1' if args[0] == 'exists' else '')
        self.callback_errors = []
        self.interp.report_callback_exception = self.record_callback_error
        self.wait_number = 0
        self.error_box = patch('github_commit_gui.messagebox.showerror')
        self.error_dialog = self.error_box.start()
        self.addCleanup(self.error_box.stop)

    def release_interpreter(self):
        # Tcl interpreters must be released by their creating thread. In
        # particular, report_callback_exception holds a bound TestCase method
        # and used to leave a cycle for a later Git worker's GC to collect.
        app, interp = self.app, self.interp
        for release in self.release_workers:
            release.set()
        if app is not None:
            app._closing = True
            for name in ('_cancel_event', '_auto_cancel'):
                cancel = getattr(app, name, None)
                if cancel is not None:
                    cancel.set()
            for cancel in getattr(app, '_background_cancels', ()):
                cancel.set()
            deadline = time.monotonic() + 15
            while app.active_workers():
                self.assertLess(time.monotonic(), deadline,
                                'A fixture worker did not exit before Tcl cleanup')
                for worker in app.active_workers():
                    worker.join(.02)
        try:
            if interp is not None:
                for ident in interp.tk.splitlist(interp.tk.call('after', 'info')):
                    interp.after_cancel(ident)
                for command in ('grab', 'winfo'):
                    if interp.tk.call('info', 'commands', command):
                        interp.tk.deletecommand(command)
                interp.__dict__.pop('report_callback_exception', None)
        finally:
            if app is not None:
                # Large-list tests temporarily alias the same tkapp directly.
                app.table.__dict__.pop('tk', None)
                app.window = controller.Window()
            if self.error_dialog is not None:
                self.error_dialog.reset_mock()
            self.error_dialog = None
            self.fixture.app = None
            self.app = None
            self.interp = None
            app = interp = None
            gc.collect()

    def record_callback_error(self, kind, value, trace):
        self.callback_errors.append((kind.__name__, str(value)))

    def start_poll(self):
        self.app._poll_id = self.interp.after(0, self.app.poll)

    def run_until(self, predicate, timeout_ms=2500):
        """Let Tcl, rather than a Python poll loop, deliver application timers."""
        self.wait_number += 1
        variable = 'event_loop_finished_' + str(self.wait_number)
        deadline = time.monotonic() + timeout_ms / 1000
        succeeded = [False]

        def check():
            succeeded[0] = bool(predicate())
            if succeeded[0] or time.monotonic() >= deadline:
                self.interp.setvar(variable, 'yes')
            else:
                self.interp.after(5, check)

        self.interp.after(0, check)
        self.interp.eval('vwait ' + variable)
        self.assertTrue(succeeded[0],
                        f'The scheduled dispatcher did not complete: {self.callback_errors!r}')

    def hold_worker(self):
        release = threading.Event()
        self.release_workers.append(release)

        def work():
            if not release.wait(3):
                raise RuntimeError('Test worker was not released')
            return 'complete'

        return release, work

    def test_native_directory_chooser_does_not_lose_next_task_result(self):
        a = self.app
        finished = []
        observed_modal = []
        self.grab = '.__tk_choosedir'
        self.start_poll()
        self.interp.after(20, lambda: observed_modal.append(a._workspace_modal))

        def after_chooser():
            self.grab = ''
            a.task('Cloning repository…', lambda: 'worker returned', finished.append)

        self.interp.after(30, after_chooser)
        self.run_until(lambda: bool(finished))
        self.assertEqual(finished, ['worker returned'])
        self.assertEqual(observed_modal, [True])
        self.assertFalse(a.busy)
        self.assertTrue(a.events.empty())
        self.assertEqual(self.callback_errors, [])

    def test_all_native_dialog_names_pause_auto_refresh_and_option_changes(self):
        a = self.app
        self.fixture.enable_check_options()
        for native_name in ('.__tk_choosedir', '.__tk_filedialog', '.__tk__messagebox'):
            with self.subTest(native_name=native_name):
                self.grab = native_name
                a.exact_review.set(False)
                a.safety_checks.set(False)
                with patch.object(a, 'persist') as persist:
                    a.checks_changed()
                self.assertEqual(a.check_options(), (True, True))
                persist.assert_not_called()
                with patch.object(a.repo, 'snapshot') as snapshot:
                    a.auto_tick()
                snapshot.assert_not_called()
                self.assertFalse(a.auto_running)
                a.auto_running = True
                with patch.object(a, 'apply_snapshot') as apply:
                    a.finish_auto(a.repo, a.epoch, a.review, None, None)
                apply.assert_not_called()
                self.assertFalse(a.auto_running)
                a.render_workspace_status()
                self.assertIn('paused', a.workspace_refresh.cget('text'))

    def test_done_callback_exception_does_not_stop_later_tasks(self):
        a = self.app
        reached_callback = []
        completed = []

        def fail_callback(result):
            reached_callback.append(result)
            raise RuntimeError('Deliberate completion callback failure')

        self.start_poll()
        a.task('First operation', lambda: 'first', fail_callback)
        self.run_until(lambda: bool(reached_callback))
        a.task('Next operation', lambda: 'second', completed.append)
        self.run_until(lambda: bool(completed))
        self.assertEqual(completed, ['second'])
        self.assertFalse(a.busy)
        self.assertEqual(self.callback_errors, [])

    def test_completed_worker_restores_controls_if_status_render_fails(self):
        a = self.app
        repository_action = controller.Widget()
        a.buttons.append(repository_action)
        self.start_poll()
        with patch.object(a, 'workspace_task_finished',
                          side_effect=RuntimeError('Deliberate status render failure')):
            a.task('Completed operation', lambda: 'done')
            self.run_until(lambda: not a.busy and a.events.empty())
        self.assertFalse(repository_action.instate(['disabled']))
        self.assertEqual(a.message.cget('state'), 'normal')
        self.assertEqual(self.callback_errors, [])

    def test_background_read_callback_exception_keeps_active_operation_locked(self):
        a = self.app
        release, work = self.hold_worker()
        completed = []
        busy_during_failure = []

        def fail_callback(value, error):
            raise RuntimeError('Deliberate background-read callback failure')

        a.task('Active Git operation', work, completed.append)
        a.events.put(('ui', fail_callback, None, None))
        self.start_poll()
        self.interp.after(30, lambda: busy_during_failure.append(a.busy))
        self.interp.after(60, release.set)
        self.run_until(lambda: bool(completed))
        self.assertEqual(busy_during_failure, [True])
        self.assertEqual(completed, ['complete'])
        self.assertFalse(a.busy)
        self.assertEqual(self.callback_errors, [])

    def test_failed_parent_callback_does_not_unlock_its_followup_worker(self):
        a = self.app
        release, work = self.hold_worker()
        second_started = []
        completed = []
        busy_during_followup = []

        def finish_first(result):
            a.task('Follow-up Git operation', work, completed.append)
            second_started.append(True)
            raise RuntimeError('Deliberate failure after starting a follow-up')

        self.start_poll()
        a.task('Initial operation', lambda: 'first', finish_first)
        self.run_until(lambda: bool(second_started))
        self.interp.after(20, lambda: busy_during_followup.append(a.busy))
        self.interp.after(40, release.set)
        self.run_until(lambda: bool(completed))
        self.assertEqual(busy_during_followup, [True])
        self.assertEqual(completed, ['complete'])
        self.assertFalse(a.busy)
        self.assertEqual(self.callback_errors, [])

    def test_queue_burst_yields_to_other_tcl_callbacks(self):
        a = self.app
        processed = []
        observed_at_heartbeat = []

        def small_ui_update(value, error):
            # Model a small widget update. The whole burst must not monopolize
            # the event loop even though each individual update is inexpensive.
            time.sleep(.001)
            processed.append(value)

        for number in range(150):
            a.events.put(('ui', small_ui_update, number, None))
        self.start_poll()
        self.interp.after(5, lambda: observed_at_heartbeat.append(len(processed)))
        self.run_until(lambda: len(processed) == 150 and observed_at_heartbeat)
        self.assertTrue(observed_at_heartbeat)
        self.assertLess(observed_at_heartbeat[0], 150,
                        'One queue burst blocked every pending UI timer')
        self.assertEqual(processed, list(range(150)))
        self.assertEqual(self.callback_errors, [])

    def test_log_flood_is_batched_and_bounded_per_poll(self):
        a = self.app
        lines = 20000
        for number in range(lines):
            a.events.put(('line', f'progress {number}'))
        with patch.object(a.log, 'insert', wraps=a.log.insert) as insert:
            # One dispatcher invocation must leave time for pending Tk input.
            # This is deliberately separate from run_until's real Tcl timers.
            a.poll()
            drained = lines - a.events.qsize()
            self.assertGreater(drained, 0)
            self.assertLess(drained, lines, 'One poll drained the entire log burst')
            self.assertLess(insert.call_count, drained,
                            'Log lines were inserted one widget operation at a time')
        self.run_until(a.events.empty)
        self.assertIn(f'progress {lines - 1}', a.log.value)
        self.assertEqual(self.callback_errors, [])

    def test_cancel_request_keeps_controls_locked_until_worker_exits(self):
        from git_backend import GitCancelled

        a = self.app
        a.cancel_btn = controller.Widget()
        a.operation_label = controller.Widget()
        entered = threading.Event()
        release = threading.Event()
        self.release_workers.append(release)
        cancelled = []
        completed = []
        state_while_stopping = []

        def action():
            cancel = a._cancel_event
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Test worker was not released')
            if cancel.is_set():
                raise GitCancelled('Test operation stopped')
            return 'complete'

        self.start_poll()
        a.task('Waiting for cancellation', action, completed.append,
               lambda: cancelled.append(True))
        self.run_until(entered.is_set)
        a.cancel_operation()
        self.interp.after(20, lambda: state_while_stopping.append(
            (a.busy, a.message.cget('state'), a.cancel_btn.instate(['disabled']))))
        self.interp.after(60, release.set)
        self.run_until(lambda: bool(cancelled))
        self.assertEqual(state_while_stopping, [(True, 'disabled', True)])
        self.assertEqual(completed, [])
        self.assertFalse(a.busy)
        self.assertIsNone(a._cancel_event)
        self.assertFalse(a.cancel_btn.managed)
        self.error_dialog.assert_not_called()
        self.assertEqual(self.callback_errors, [])

    def test_slow_startup_account_check_allows_work_and_keeps_newer_account(self):
        from account import Account

        a = self.app
        a.auth = controller.Variable()
        a.auth_detail = controller.Variable()
        a.account = Account('unknown')
        release = threading.Event()
        self.release_workers.append(release)
        entered = threading.Event()
        applied_startup_results = []
        local_results = []
        original_read = a.background_read

        def detect_slow_account():
            entered.set()
            if not release.wait(3):
                raise RuntimeError('Test account check was not released')
            return Account('cli', 'old-startup-account', 'Earlier account snapshot')

        def tracked_background_read(action, callback):
            def finish(value, error):
                callback(value, error)
                applied_startup_results.append(True)
            original_read(action, finish)

        self.start_poll()
        with patch('github_commit_gui.detect_account', side_effect=detect_slow_account), \
                patch.object(a, 'background_read', side_effect=tracked_background_read):
            a.startup_auth()
            self.run_until(entered.is_set)
            self.assertFalse(a.busy, 'Advisory account discovery blocked local Git work')
            a.task('Local Git work', lambda: 'local result', local_results.append)
            self.run_until(lambda: bool(local_results))
            newer = Account('none', detail='User signed out after the startup check began')
            a.apply_account(newer)
            release.set()
            self.run_until(lambda: bool(applied_startup_results))
        self.assertEqual(a.account, newer)
        self.assertEqual(local_results, ['local result'])
        self.assertEqual(self.callback_errors, [])

    def test_waiting_worker_keeps_tcl_heartbeat_running(self):
        a = self.app
        release, work = self.hold_worker()
        beats = []
        completed = []

        def heartbeat():
            beats.append(a.busy)
            if not completed:
                self.interp.after(5, heartbeat)

        self.start_poll()
        a.task('Waiting for Git', work, completed.append)
        self.interp.after(5, heartbeat)
        self.interp.after(80, release.set)
        self.run_until(lambda: bool(completed))
        self.assertGreaterEqual(sum(beats), 5)
        self.assertEqual(completed, ['complete'])
        self.assertFalse(a.busy)
        self.assertEqual(self.callback_errors, [])

    def test_large_workspace_render_yields_and_preserves_every_row_and_selection(self):
        a = self.app
        paths = [f'folder-{number % 4}/file-{number:04d}.txt' for number in range(1200)]
        a.changes = [Change('??', path) for path in paths]
        included = {paths[7], paths[-1]}
        a.selected = set(included)
        a.render_rows()  # Build a prior complete view using the plain substitute.
        highlighted = {path_id(paths[7]), path_id(paths[900])}
        focused = path_id(paths[900])
        a.table.selection_set(tuple(highlighted))
        a.table.focus(focused)
        a.table.yview_moveto(.35)
        a.table.tk = self.interp.tk  # Opt this substitute into native chunking.
        observed_rows = []

        a.render_rows()
        self.assertTrue(a._tree_rendering)
        self.assertFalse(a.can_select())
        a.select_all()
        self.assertEqual(a.selected, included, 'An unfinished view allowed selection mutation')
        self.interp.after(0, lambda: observed_rows.append(len(a.table.rows)))
        self.run_until(lambda: not a._tree_rendering and observed_rows)

        self.assertLess(observed_rows[0], len(a.row_scopes))
        self.assertEqual(set(a.table.rows), set(a.row_scopes))
        self.assertEqual(set(a.row_paths.values()), set(paths))
        self.assertTrue(all(path_id(path) in a.table.rows for path in paths))
        self.assertEqual(a.selected, included)
        self.assertEqual(set(a.table.selection()), highlighted)
        self.assertEqual(a.table.focus(), focused)
        self.assertEqual(a.table.yview()[0], .35)
        self.assertTrue(a.can_select())
        self.assertEqual(self.callback_errors, [])

    def test_filter_supersedes_pending_workspace_chunks_without_missing_rows(self):
        a = self.app
        paths = [f'{"keep" if number % 2 == 0 else "omit"}/file-{number:04d}.txt'
                 for number in range(1200)]
        a.changes = [Change('??', path) for path in paths]
        a.folder_view.set(False)
        included = {paths[12], paths[99]}
        a.selected = set(included)
        a.render_rows()
        focused = path_id(paths[12])
        a.table.selection_set(focused)
        a.table.focus(focused)
        a.table.yview_moveto(.4)
        a.table.tk = self.interp.tk

        with patch.object(self.interp, 'after', wraps=self.interp.after) as after:
            a.render_rows()
            self.assertTrue(a._tree_rendering)
            stale_chunk = after.call_args.args[1]
        # A click on an already inserted row must survive a filter change that
        # supersedes the rest of the pending insertion.
        focused = path_id(paths[2])
        a.table.selection_set(focused)
        a.table.focus(focused)
        a.search.set('keep/')
        a.render_rows()
        self.assertTrue(a._tree_rendering)
        stale_chunk()  # A superseded callback must also reject its old generation.
        observed_rows = []
        self.interp.after(0, lambda: observed_rows.append(len(a.table.rows)))
        self.run_until(lambda: not a._tree_rendering and observed_rows)
        stale_chunk()
        self.assertEqual(a.table.selection(), (focused,))
        self.assertEqual(a.table.focus(), focused)

        # Also keep a newer live click made during the final render itself.
        a.render_rows()
        self.assertTrue(a._tree_rendering)
        focused = path_id(paths[4])
        a.table.selection_set(focused)
        a.table.focus(focused)
        self.run_until(lambda: not a._tree_rendering)

        expected_paths = {path for path in paths if path.startswith('keep/')}
        self.assertLess(observed_rows[0], len(a.row_scopes))
        self.assertEqual(set(a.row_paths.values()), expected_paths)
        self.assertEqual(set(a.table.rows), set(a.row_scopes))
        self.assertTrue(all(path_id(path) in a.table.rows for path in expected_paths))
        self.assertEqual(a.selected, included)
        self.assertEqual(a.table.selection(), (focused,))
        self.assertEqual(a.table.focus(), focused)
        self.assertEqual(a.table.yview()[0], .4)
        self.assertIn('1 included outside', a.coverage.get())
        self.assertEqual(self.callback_errors, [])


class InterpreterLifetimeTests(unittest.TestCase):
    def test_completed_tcl_fixtures_survive_later_worker_garbage_collection(self):
        # A wrong-thread Tcl finalizer aborts the whole process, so contain the
        # regression in a child. Every fixture still uses its real Tcl timers.
        code = dedent('''
            import gc
            import threading
            import unittest
            try:
                import resource
                resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            except ImportError:
                pass
            from test_responsiveness import EventLoopResponsivenessTests
            names = (
                'test_queue_burst_yields_to_other_tcl_callbacks',
                'test_large_workspace_render_yields_and_preserves_every_row_and_selection',
                'test_done_callback_exception_does_not_stop_later_tasks',
            )
            result = unittest.TestResult()
            for name in names:
                case = EventLoopResponsivenessTests(name)
                case.run(result)
                assert result.wasSuccessful(), repr(result.errors + result.failures)
                del case
                worker = threading.Thread(target=gc.collect)
                worker.start()
                worker.join(5)
                assert not worker.is_alive(), 'Worker GC did not finish'
            assert result.testsRun == len(names) and not result.skipped
            print('Tcl fixture cleanup survived worker collection')
        ''')
        result = subprocess.run([sys.executable, '-X', 'faulthandler', '-c', code],
                                cwd=Path(__file__).resolve().parent,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, timeout=45)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, output)
        self.assertNotIn('Tcl_AsyncDelete', output)
        self.assertIn('Tcl fixture cleanup survived worker collection', output)


if __name__ == '__main__':
    unittest.main()
