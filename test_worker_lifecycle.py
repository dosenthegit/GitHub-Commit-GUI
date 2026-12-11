"""Shutdown regressions using real workers and temporary Git repositories.

A result queue barrier separates completion delivery from actual thread exit.
The window substitute records destruction without creating a Tcl interpreter.
Native Tcl fixture cleanup has its own subprocess regression.
"""
import queue
import threading
import time
import unittest
import weakref
from unittest.mock import Mock, patch

import test_workspace_controller as controller


class Window(controller.Window):
    def __init__(self):
        super().__init__()
        self.destroy_threads = []

    def destroy(self):
        self.destroy_threads.append(threading.get_ident())
        self.callbacks.clear()


class ResultBarrier(queue.Queue):
    """Publish a result, then keep its producer alive until explicitly released."""
    def __init__(self, kind):
        super().__init__()
        self.kind = kind
        self.enqueued = threading.Event()
        self.release = threading.Event()
        self.timed_out = False
        self.owner = threading.get_ident()

    def put(self, item, *args, **kwargs):
        super().put(item, *args, **kwargs)
        if item[0] == self.kind and threading.get_ident() != self.owner:
            self.enqueued.set()
            if not self.release.wait(15):
                self.timed_out = True


class CallbackProbe:
    """Model a callback retaining GUI objects; record its final release thread."""
    def __init__(self, calls, disposed):
        self.calls = calls
        self.disposed = disposed

    def __call__(self, *args):
        self.calls.append(args)

    def __del__(self):
        self.disposed.append(threading.get_ident())


class WorkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.fixture = controller.WorkspaceControllerTests(methodName='runTest')
        self.fixture.setUp()
        self.fixture.enable_task_harness()
        self.app = self.fixture.app
        self.app.window = Window()
        self.owner = threading.get_ident()
        self.barriers = []

    def tearDown(self):
        for barrier in self.barriers:
            barrier.release.set()
        for worker in self.app.active_workers():
            worker.join(timeout=5)
            self.assertFalse(worker.is_alive(), 'Test left an application worker running')
        # These fixtures have no Tk resources. Drop pending references on their
        # owner anyway, including when a preceding assertion failed.
        self.app.window.callbacks.clear()
        while True:
            try:
                self.app.events.get_nowait()
            except queue.Empty:
                break
        self.fixture.tearDown()

    def block_result(self, kind):
        barrier = ResultBarrier(kind)
        self.barriers.append(barrier)
        self.app.events = barrier
        return barrier

    def wait_for_result(self, barrier):
        self.assertTrue(barrier.enqueued.wait(10), 'Worker did not publish its result')
        workers = self.app.active_workers()
        self.assertEqual(len(workers), 1)
        self.assertTrue(workers[0].is_alive())
        return workers[0]

    def finish_worker(self, barrier, worker):
        barrier.release.set()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), 'Released worker did not exit')
        self.assertFalse(barrier.timed_out, 'The fixture barrier timed out')

    def deliver_scheduled_close(self):
        deadline = time.monotonic() + 5
        while not getattr(self.app, '_closed', False) and time.monotonic() < deadline:
            callbacks = list(self.app.window.callbacks.items())
            self.assertTrue(callbacks, 'Shutdown stopped scheduling its completion check')
            for ident, callback in callbacks:
                if self.app.window.callbacks.pop(ident, None) is not None:
                    callback()
            if not getattr(self.app, '_closed', False):
                threading.Event().wait(.001)
        self.assertTrue(getattr(self.app, '_closed', False))
        self.assertEqual(self.app.window.destroy_threads, [self.owner])

    def test_advisory_close_waits_for_exit_and_releases_callback_on_owner(self):
        a = self.app
        barrier = self.block_result('ui')
        calls, disposed = [], []
        callback = CallbackProbe(calls, disposed)
        reference = weakref.ref(callback)
        cancel = a.background_read(lambda: 'advisory result', callback)
        del callback
        worker = self.wait_for_result(barrier)

        a.close()
        self.assertTrue(cancel.is_set())
        self.assertTrue(worker.is_alive(), 'Close blocked until the worker exited')
        self.assertEqual(a.window.destroy_threads, [])
        self.assertFalse(getattr(a, '_closed', False))
        self.assertIsNotNone(reference())
        a.poll()
        self.assertEqual(calls, [], 'Shutdown applied a stale advisory callback')
        self.assertEqual(disposed, [])

        self.finish_worker(barrier, worker)
        self.deliver_scheduled_close()
        self.assertTrue(a.events.empty())
        self.assertIsNone(reference())
        self.assertEqual(disposed, [self.owner])
        self.assertEqual(calls, [])
        a.close()
        self.assertEqual(a.window.destroy_threads, [self.owner])

    def test_auto_refresh_close_waits_for_its_worker_and_cancels_the_read(self):
        a = self.app
        snapshot = a.repo.snapshot()
        barrier = self.block_result('auto')
        with patch.object(a.repo, 'snapshot', return_value=snapshot):
            a.auto_tick()
            worker = self.wait_for_result(barrier)
            cancel = a._auto_cancel
            a.close()
            self.assertTrue(cancel.is_set())
            self.assertTrue(worker.is_alive())
            self.assertEqual(a.window.destroy_threads, [])
            self.finish_worker(barrier, worker)
        self.deliver_scheduled_close()
        self.assertFalse(a.auto_running)
        self.assertTrue(a.events.empty())

    def test_close_after_completed_commit_waits_for_exit_without_repeating_mutation(self):
        a = self.app
        barrier = self.block_result('done')
        mutations = []
        callback = Mock()
        before_count = int(self.fixture.git('rev-list', '--count', 'HEAD'))

        def commit():
            self.fixture.git('add', '--', '.hidden')
            self.fixture.git('commit', '-m', 'Commit completed before closing')
            oid = self.fixture.git('rev-parse', 'HEAD')
            mutations.append(oid)
            return oid

        a.task('Creating a commit', commit, callback)
        worker = self.wait_for_result(barrier)
        cancel = a._cancel_event
        with patch('github_commit_gui.messagebox.askyesno', return_value=True) as confirm:
            a.close()
            a.close()
        confirm.assert_called_once()
        self.assertTrue(cancel.is_set())
        self.assertTrue(a.busy)
        self.assertEqual(a.window.destroy_threads, [])

        # Result delivery clears busy, but the queue barrier still owns a live
        # worker. The completed Git mutation must survive this close request.
        a.poll()
        self.assertFalse(a.busy)
        self.assertTrue(worker.is_alive())
        self.assertEqual(a.window.destroy_threads, [])
        callback.assert_not_called()  # No new confirmation or follow-up work while closing.
        self.finish_worker(barrier, worker)
        self.deliver_scheduled_close()

        self.assertEqual(len(mutations), 1)
        self.assertEqual(self.fixture.git('rev-parse', 'HEAD'), mutations[0])
        self.assertEqual(self.fixture.git('log', '-1', '--format=%s'), 'Commit completed before closing')
        self.assertEqual(int(self.fixture.git('rev-list', '--count', 'HEAD')), before_count + 1)
        self.assertEqual(self.fixture.git('show', 'HEAD:.hidden'), 'ordinary hidden file')

    def test_declining_close_keeps_task_and_normal_completion_callback(self):
        a = self.app
        barrier = self.block_result('done')
        completed = []
        a.task('Read a result', lambda: 'normal result', completed.append)
        worker = self.wait_for_result(barrier)
        cancel = a._cancel_event
        with patch('github_commit_gui.messagebox.askyesno', return_value=False) as confirm:
            a.close()
        confirm.assert_called_once()
        self.assertFalse(cancel.is_set())
        self.assertFalse(getattr(a, '_closing', False))
        self.assertFalse(getattr(a, '_close_when_idle', False))
        self.assertEqual(a.window.destroy_threads, [])
        self.finish_worker(barrier, worker)
        a.poll()
        self.assertEqual(completed, ['normal result'])
        self.assertFalse(a.busy)
        self.assertEqual(a.window.destroy_threads, [])

    def test_pending_close_defers_queued_ui_and_browser_events_until_owner_cleanup(self):
        a = self.app
        barrier = self.block_result('done')
        calls, disposed = [], []
        completion = CallbackProbe(calls, disposed)
        completion_reference = weakref.ref(completion)
        a.task('Completing before close', lambda: 'complete', completion)
        del completion
        worker = self.wait_for_result(barrier)
        callback = CallbackProbe(calls, disposed)
        reference = weakref.ref(callback)
        # An advisory or device-login request may already be queued when the
        # user requests shutdown, even if its producer has now finished.
        a.events.put(('ui', callback, 'advisory result', None))
        a.events.put(('browser',))
        del callback
        with patch('github_commit_gui.messagebox.askyesno', return_value=True):
            a.close()
        with patch('github_commit_gui.threading.Thread') as browser_worker:
            a.poll()
        browser_worker.assert_not_called()
        self.assertEqual(calls, [])
        self.assertEqual(disposed, [])
        self.assertIsNotNone(reference())
        self.assertIsNotNone(completion_reference())
        self.assertFalse(a.busy)
        self.assertTrue(worker.is_alive())
        self.assertEqual(a.window.destroy_threads, [])

        self.finish_worker(barrier, worker)
        self.assertEqual(disposed, [], 'A closing callback was released by its worker')
        self.deliver_scheduled_close()
        self.assertIsNone(reference())
        self.assertIsNone(completion_reference())
        self.assertEqual(disposed, [self.owner, self.owner])
        self.assertEqual(calls, [])

    def test_close_request_rejects_new_foreground_advisory_and_auto_work(self):
        a = self.app
        for flag in ('_close_when_idle', '_closing'):
            with self.subTest(state=flag):
                setattr(a, flag, True)
                epoch = a.epoch
                timers = dict(a.window.callbacks)
                with patch.object(a, 'start_worker') as start:
                    a.task('Must not start', Mock(), Mock())
                    token = a.background_read(Mock(), Mock())
                    a.auto_tick()
                start.assert_not_called()
                self.assertTrue(token.is_set())
                self.assertFalse(a.busy)
                self.assertEqual(a.epoch, epoch)
                self.assertEqual(a.window.callbacks, timers)
                self.assertEqual(a.active_workers(), ())
                setattr(a, flag, False)

    def test_worker_start_failure_does_not_leave_a_shutdown_blocker(self):
        a = self.app
        action = Mock()
        with patch('github_commit_gui.threading.Thread.start', side_effect=RuntimeError('fixture start failure')):
            with self.assertRaisesRegex(RuntimeError, 'fixture start failure'):
                a.start_worker(action)
        action.assert_not_called()
        self.assertEqual(a.active_workers(), ())
        a.close()
        self.assertTrue(a._closed)
        self.assertEqual(a.window.destroy_threads, [self.owner])


if __name__ == '__main__':
    unittest.main()
