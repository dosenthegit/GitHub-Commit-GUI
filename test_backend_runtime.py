"""Real-process regressions for responsiveness and truthful mutation outcomes."""
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import git_backend
from git_backend import (GitCancelled, GitError, Repository, check_operation,
                         operation, run, stream)


class OperationRuntimeTests(unittest.TestCase):
    def test_pre_cancelled_operation_does_not_start_a_command(self):
        token = threading.Event()
        token.set()
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'started'
            code = 'from pathlib import Path; Path(' + repr(str(marker)) + ').touch()'
            with operation(token):
                with self.assertRaises(GitCancelled):
                    run([sys.executable, '-c', code])
            self.assertFalse(marker.exists())

    def test_nested_reconciliation_overrides_token_and_restores_context(self):
        token = threading.Event()
        token.set()
        with operation(token, timeout=1):
            with operation(None, timeout=2):
                self.assertEqual(run([sys.executable, '-c', 'print("verified")']).stdout.strip(), b'verified')
            with self.assertRaises(GitCancelled):
                check_operation()
        check_operation()

    def test_context_is_worker_local_and_does_not_check_on_successful_exit(self):
        token = threading.Event()
        errors = []
        def other_worker():
            try:
                check_operation()
            except Exception as exc:
                errors.append(exc)
        with operation(token):
            token.set()
            other = threading.Thread(target=other_worker)
            other.start()
            other.join(timeout=2)
            self.assertFalse(other.is_alive())
        self.assertEqual(errors, [])

    def test_total_budget_spans_multiple_commands(self):
        start = time.monotonic()
        with operation(None, timeout=.3):
            run([sys.executable, '-c', 'import time; time.sleep(.1)'])
            with self.assertRaisesRegex(GitError, 'Operation timed out'):
                run([sys.executable, '-c', 'import time; time.sleep(5)'])
        self.assertLess(time.monotonic() - start, 1.5)

    def test_carriage_return_progress_arrives_before_exit_and_crlf_is_one_line(self):
        with tempfile.TemporaryDirectory() as temp:
            finished = Path(temp) / 'finished'
            # Use binary stdout: Windows text output translates an explicit
            # CRLF to CRCRLF, which would add a real empty progress record.
            code = ('import sys,time,pathlib; '
                    'sys.stdout.buffer.write(b"Receiving objects: 10%\\r"); sys.stdout.buffer.flush(); time.sleep(.15); '
                    'sys.stdout.buffer.write(b"Receiving objects: 90%\\r\\n"); sys.stdout.buffer.flush(); time.sleep(.15); '
                    'pathlib.Path(' + repr(str(finished)) + ').touch(); '
                    'sys.stdout.buffer.write(b"Done\\n"); sys.stdout.buffer.flush()')
            seen = []
            stream([sys.executable, '-c', code], lambda line: seen.append((line, finished.exists())))
            self.assertEqual([line for line, _ in seen], ['Receiving objects: 10%', 'Receiving objects: 90%', 'Done'])
            self.assertFalse(seen[0][1])
            self.assertFalse(seen[1][1])
            self.assertTrue(seen[2][1])

    def test_stream_handles_split_crlf_without_discarding_blank_lines(self):
        payload = b'First\rProgress\r\n\nSecond\r\n\r\nFinal'
        code = 'import sys; sys.stdout.buffer.write(' + repr(payload) + '); sys.stdout.buffer.flush()'
        read_chunks = git_backend._pipe_chunks

        def one_byte_chunks(pipe, stopped):
            # Keep the real process/pipe transport, but split every CRLF pair
            # across reader chunks independently of operating-system buffering.
            for chunk in read_chunks(pipe, stopped):
                for value in chunk:
                    yield bytes((value,))

        seen = []
        with patch('git_backend._pipe_chunks', side_effect=one_byte_chunks):
            stream([sys.executable, '-c', code], seen.append)
        self.assertEqual(seen, ['First', 'Progress', '', 'Second', '', 'Final'])

    def test_cancellation_stops_running_process_and_its_child(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'child-survived'
            child = ('import time,pathlib; time.sleep(.6); pathlib.Path(' +
                     repr(str(marker)) + ').touch()')
            parent = ('import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",' +
                      repr(child) + ']); print("ready",flush=True); time.sleep(20)')
            token = threading.Event()
            start = time.monotonic()
            with operation(token):
                with self.assertRaises(GitCancelled):
                    stream([sys.executable, '-c', parent], lambda line: token.set() if line == 'ready' else None)
            self.assertLess(time.monotonic() - start, 1.5)
            time.sleep(.7)
            self.assertFalse(marker.exists(), 'Cancellation left a child process running.')

    def test_command_timeout_stops_running_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'child-survived'
            child = 'import time,pathlib; time.sleep(.6); pathlib.Path(' + repr(str(marker)) + ').touch()'
            parent = ('import subprocess,sys,time; subprocess.Popen([sys.executable,"-c",' +
                      repr(child) + ']); time.sleep(20)')
            with self.assertRaisesRegex(GitError, 'Command timed out'):
                run([sys.executable, '-c', parent], timeout=.15)
            time.sleep(.7)
            self.assertFalse(marker.exists())

    def test_inherited_stdin_does_not_leave_a_writer_blocked_after_parent_exit(self):
        child = 'import time; time.sleep(.8)'
        parent = ('import subprocess,sys; subprocess.Popen([sys.executable,"-c",' + repr(child) +
                  ']); print("parent finished",flush=True)')
        start = time.monotonic()
        result = run([sys.executable, '-c', parent], data=b'x' * (2 * 1024 * 1024), timeout=.2)
        self.assertEqual(result.returncode, 0)
        self.assertLess(time.monotonic() - start, .75)
        self.assertTrue(result.inherited_pipes_closed)


class RepositoryRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'repository'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Runtime Test')
        self.git('config', 'user.email', 'runtime@example.invalid')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'commit.gpgSign', 'false')
        self.hooks = Path(self.temp.name) / 'hooks'
        self.hooks.mkdir()
        self.git('config', 'core.hooksPath', str(self.hooks))
        self.file('a.txt', 'before\n')
        self.git('add', '--', 'a.txt')
        self.git('commit', '-m', 'Initial')
        self.repo = Repository(self.root)

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def hook(self, name, body):
        path = self.hooks / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o700)

    def cancel_when(self, marker, token):
        stopped = threading.Event()
        def watch():
            while not stopped.wait(.005):
                if marker.exists():
                    token.set()
                    return
        worker = threading.Thread(target=watch, daemon=True)
        worker.start()
        self.addCleanup(lambda: worker.join(timeout=.5))
        self.addCleanup(stopped.set)

    @unittest.skipIf(os.name == 'nt', 'POSIX Git hook fixture; Windows process-tree cancellation is tested separately.')
    def test_cancelled_pre_commit_hook_keeps_files_and_staged_changes(self):
        self.file('a.txt', 'approved\n')
        review = self.repo.preview(['a.txt'])
        marker = Path(self.temp.name) / 'hook-started'
        self.hook('pre-commit', 'touch ' + shlex.quote(str(marker)) + '\nsleep 20')
        token = threading.Event()
        self.cancel_when(marker, token)
        with operation(token, timeout=3):
            with self.assertRaisesRegex(GitCancelled, 'No new commit'):
                self.repo.commit(review, 'Approved change')
        self.assertEqual(self.repo.head(), review.head)
        self.assertTrue(self.repo.staged())
        self.assertEqual((self.root / 'a.txt').read_text(), 'approved\n')

    @unittest.skipIf(os.name == 'nt', 'POSIX Git hook fixture.')
    def test_cancelled_post_commit_hook_reports_the_verified_existing_commit(self):
        self.file('a.txt', 'approved\n')
        review = self.repo.preview(['a.txt'])
        marker = Path(self.temp.name) / 'hook-started'
        self.hook('post-commit', 'touch ' + shlex.quote(str(marker)) + '\nsleep 20')
        token = threading.Event()
        self.cancel_when(marker, token)
        with operation(token, timeout=3):
            output = self.repo.commit(review, 'Approved change\n\nDetails.\n')
        self.assertIn('new local commit is present', output)
        self.assertIn('author and message match', output)
        self.assertNotEqual(self.repo.head(), review.head)
        self.assertEqual(self.git('rev-parse', 'HEAD^{tree}'), review.tree)
        self.assertFalse(self.repo.staged())

    @unittest.skipIf(os.name == 'nt', 'POSIX Git hook fixture.')
    def test_interrupted_commit_does_not_claim_a_concurrent_commit_with_other_message(self):
        self.file('a.txt', 'approved\n')
        review = self.repo.preview(['a.txt'])
        marker = Path(self.temp.name) / 'hook-started'
        self.hook('pre-commit', 'tree=$(git write-tree)\n'
                  'other=$(printf "Concurrent change\\n" | git commit-tree "$tree" -p HEAD)\n'
                  'git update-ref HEAD "$other"\n'
                  'touch ' + shlex.quote(str(marker)) + '\nsleep 20')
        token = threading.Event()
        self.cancel_when(marker, token)
        with operation(token, timeout=3):
            with self.assertRaisesRegex(GitCancelled, 'could not be confirmed as the approved commit'):
                self.repo.commit(review, 'My approved change')
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Concurrent change')
        self.assertEqual(self.repo.commit_mismatch_head, self.repo.head())

    def test_review_can_omit_unused_combined_patch_and_keep_lazy_exact_diff(self):
        self.file('a.txt', 'approved\n')
        complete = self.repo.preview(['a.txt'])
        with patch.object(self.repo, 'diff_text', side_effect=AssertionError('Unused combined diff was rendered.')):
            compact = self.repo.preview(['a.txt'], include_patch=False)
        self.assertEqual(compact.tree, complete.tree)
        self.assertEqual(compact.paths, complete.paths)
        self.assertEqual(compact.files, complete.files)
        self.assertEqual(compact.findings, complete.findings)
        self.assertEqual(compact.patch, '')
        self.assertFalse(compact.patch_truncated)
        self.assertIn('+approved', self.repo.review_file_patch(compact, 'a.txt'))
        self.git('add', '--', 'a.txt')
        staged = self.repo.preview_staged(include_patch=False)
        self.assertEqual(staged.tree, compact.tree)
        self.assertEqual(staged.patch, '')
        self.assertIn('+approved', self.repo.review_file_patch(staged, 'a.txt'))

    def test_cancellation_during_safety_scan_leaves_real_index_untouched(self):
        self.file('a.txt', 'approved\n')
        self.file('b.txt', 'another\n')
        token = threading.Event()
        real_scan = git_backend.scan_blob
        def scan_and_cancel(*args, **kwargs):
            findings = real_scan(*args, **kwargs)
            token.set()
            return findings
        with operation(token):
            with patch('git_backend.scan_blob', side_effect=scan_and_cancel):
                with self.assertRaises(GitCancelled):
                    self.repo.preview(['a.txt', 'b.txt'])
        self.assertFalse(self.repo.staged())
        self.assertEqual({change.path for change in self.repo.changes()}, {'a.txt', 'b.txt'})

    def test_readiness_markers_are_private_to_each_linked_worktree(self):
        linked_path = Path(self.temp.name) / 'linked workspace'
        self.git('worktree', 'add', '-b', 'linked', str(linked_path))
        linked = Repository(linked_path)
        root_git = Path(self.git('rev-parse', '--absolute-git-dir'))
        linked_git = Path(subprocess.check_output(['git', 'rev-parse', '--absolute-git-dir'], cwd=linked_path).decode().strip())
        for marker in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG'):
            with self.subTest(marker=marker):
                for repository, git_dir, other in ((self.repo, root_git, linked), (linked, linked_git, self.repo)):
                    path = git_dir / marker
                    path.touch()
                    try:
                        with self.assertRaisesRegex(GitError, 'operation is in progress'):
                            repository.ensure_ready()
                        other.ensure_ready()
                    finally:
                        path.unlink()

    def test_optional_combined_patch_requires_explicit_boolean(self):
        self.file('a.txt', 'approved\n')
        for value in (None, '', 'false', 0, 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(GitError, 'must be True or False'):
                    self.repo.preview(['a.txt'], include_patch=value)


if __name__ == '__main__':
    unittest.main(verbosity=2)
