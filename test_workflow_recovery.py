"""Headless recovery tests with real temporary local Git repositories.

These tests exercise the actual App task/poll methods without creating Tk.
Only the post-operation snapshot is failed. Clone transport is redirected by
the test to a local repository, so no GitHub request or credentials are used.
"""
from contextlib import ExitStack
from pathlib import Path
import os
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from git_backend import GitCancelled, GitError, Repository, run, stream
import test_workspace_controller as controller_fixtures


class WorkflowRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.context = ExitStack()
        self.addCleanup(self.context.close)
        self.fixture = controller_fixtures.WorkspaceControllerTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.enable_task_harness()
        self.app = self.fixture.app
        self.app.history_table = controller_fixtures.Tree()
        self.app.history_text = controller_fixtures.Text()
        self.app.history_detail_oid = None
        self.app.recent = []
        self.app.persist = Mock()
        self.destination = tempfile.TemporaryDirectory(prefix='workflow-recovery-')
        self.addCleanup(self.destination.cleanup)
        self.parent = Path(self.destination.name)
        self.errors = self.context.enter_context(patch('github_commit_gui.messagebox.showerror'))
        self.warnings = self.context.enter_context(patch('github_commit_gui.messagebox.showwarning'))
        self.context.enter_context(patch('github_commit_gui.messagebox.askyesno', return_value=True))

    @staticmethod
    def git(path, *args):
        return subprocess.check_output(['git', '-C', str(path), *args],
                                       stderr=subprocess.STDOUT).decode().strip()

    def assert_recovery_state(self, path, activity):
        # Git may expand a Windows 8.3 alias (for example RUNNER~1) to its
        # long name. The recovered repository must be the same directory,
        # regardless of the path spelling returned by the file chooser.
        self.assertTrue(Path(self.app.repo.root).samefile(path),
                        f'Recovery opened {self.app.repo.root!r} instead of {str(path)!r}')
        self.assertEqual(self.app.current_page, 'workspace')
        self.assertFalse(self.app.status_available)
        self.assertFalse(self.app._workspace_action_failed)
        self.assertIn(activity, self.app._workspace_activity[0].lower())
        self.assertNotEqual(self.app._workspace_activity[1], 'error')
        self.assertIn('Refresh', self.app.workspace_headline.cget('text'))
        self.assertFalse(self.app.busy)
        self.errors.assert_not_called()
        self.warnings.assert_called_once()

    def test_completed_clone_remains_open_when_first_snapshot_fails(self):
        url = 'https://github.com/audit/fixture.git'
        target = self.parent / 'fixture'
        clone_calls = []

        def clone_locally(args, *positional, **kwargs):
            self.assertIn('clone', args)
            self.assertIn(url, args)
            clone_calls.append(tuple(args))
            local = [str(self.fixture.path) if value == url else value for value in args]
            return stream(local, *positional, **kwargs)

        with patch('github_commit_gui.filedialog.askdirectory', return_value=str(self.parent)), \
                patch('github_commit_gui.stream', side_effect=clone_locally), \
                patch.object(Repository, 'snapshot', side_effect=GitError('Fixture post-clone status failure')):
            self.app.clone_url(url)
            self.fixture.drain_tasks()

        self.assertEqual(len(clone_calls), 1)
        self.assertEqual(self.git(target, 'log', '-1', '--format=%s'), 'Initial')
        self.assertEqual((target / 'README.md').read_text(), 'initial\n')
        self.assert_recovery_state(target, 'cloned')

    def test_completed_initialization_remains_open_when_first_snapshot_fails(self):
        target = self.parent / 'new-project'
        target.mkdir()
        # Exercise a different spelling of the same directory on every OS;
        # Windows runners can also supply short aliases for temporary paths.
        selected = target / '..' / target.name
        (target / 'keep.txt').write_text('Working file stays intact\n')
        with patch('github_commit_gui.filedialog.askdirectory', return_value=str(selected)), \
                patch.object(Repository, 'snapshot', side_effect=GitError('Fixture post-init status failure')):
            self.app.init_repo()
            self.fixture.drain_tasks()

        self.assertTrue((target / '.git').is_dir())
        self.assertEqual(self.git(target, 'symbolic-ref', '--short', 'HEAD'), 'main')
        self.assertEqual((target / 'keep.txt').read_text(), 'Working file stays intact\n')
        self.assert_recovery_state(selected, 'initialized')

    def test_interrupted_clone_preserves_destination_and_draft_without_retry(self):
        url = 'https://github.com/audit/interrupted.git'
        target = self.parent / 'interrupted'
        original_repo = self.app.repo
        self.app.message.value = 'Keep this draft until the clone outcome is known'
        clone_calls = []

        def clone_then_stop(args, *positional, **kwargs):
            self.assertIn('clone', args)
            self.assertIn(url, args)
            clone_calls.append(tuple(args))
            local = [str(self.fixture.path) if value == url else value for value in args]
            stream(local, *positional, **kwargs)
            # Simulate the transport reporting interruption after it created
            # files, without making any Tk call from this worker thread.
            self.app._cancel_event.set()
            raise GitCancelled('Fixture clone interruption with a remaining destination')

        with patch('github_commit_gui.filedialog.askdirectory', return_value=str(self.parent)), \
                patch('github_commit_gui.stream', side_effect=clone_then_stop):
            self.app.clone_url(url)
            self.fixture.drain_tasks()

        self.assertEqual(len(clone_calls), 1)
        self.assertIs(self.app.repo, original_repo)
        self.assertEqual(self.app.message.value, 'Keep this draft until the clone outcome is known')
        self.assertTrue((target / '.git').is_dir())
        self.assertEqual((target / 'README.md').read_text(), 'initial\n')
        self.assertEqual(self.git(target, 'log', '-1', '--format=%s'), 'Initial')
        self.assertIn(str(target), self.app.log.value)
        self.assertIn('Open root folder', self.app.log.value)
        self.assertIn('stopped', self.app._workspace_activity[0].lower())
        self.assertEqual(self.app._workspace_activity[1], 'warning')
        self.assertFalse(self.app.busy)
        self.errors.assert_not_called()

    def test_completed_branch_switch_is_distinct_from_failed_snapshot(self):
        # Commit all fixture changes solely in the disposable repository to
        # satisfy the real clean-worktree guard before a branch operation.
        path = self.fixture.path
        self.git(path, 'add', '-A')
        self.git(path, 'commit', '-m', 'Clean recovery fixture')
        before = self.git(path, 'rev-parse', 'HEAD')
        # Fail the actual status source rather than snapshot itself. This also
        # catches an accidental backend status refresh before GUI recovery.
        with patch.object(self.app.repo, 'info', side_effect=GitError('Fixture post-branch status failure')):
            self.app.change_branch('recovery-branch', True)
            self.fixture.drain_tasks()

        self.assertEqual(self.git(path, 'symbolic-ref', '--short', 'HEAD'), 'recovery-branch')
        self.assertEqual(self.git(path, 'rev-parse', 'HEAD'), before)
        self.assert_recovery_state(path, 'branch')


class TransportPromptTests(unittest.TestCase):
    def test_transport_environment_blocks_prompts_and_preserves_explicit_transport(self):
        from git_backend import transport_env
        env = transport_env({
            'PATH': os.environ.get('PATH', ''),
            'GIT_ASKPASS': '/fixture/askpass',
            'SSH_ASKPASS': '/fixture/ssh-askpass',
            'GIT_DIR': '/fixture/injected-repository',
            'GIT_INDEX_FILE': '/fixture/injected-index',
            'GIT_CONFIG_COUNT': '1',
            'GIT_CONFIG_KEY_0': 'credential.helper',
            'GIT_CONFIG_VALUE_0': '/fixture/injected-helper',
            'GIT_SSH_COMMAND': 'ssh -F /fixture/ssh-config',
            'GIT_SSL_CAINFO': '/fixture/ca.pem',
        })
        for key in ('GIT_ASKPASS', 'SSH_ASKPASS', 'GIT_DIR', 'GIT_INDEX_FILE',
                    'GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0'):
            self.assertNotIn(key, env)
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(env['GCM_INTERACTIVE'].lower(), 'never')
        self.assertEqual(env['SSH_ASKPASS_REQUIRE'], 'never')
        self.assertEqual(env['GIT_SSH_COMMAND'], 'ssh -F /fixture/ssh-config')
        self.assertEqual(env['GIT_SSL_CAINFO'], '/fixture/ca.pem')

    @unittest.skipUnless(os.name == 'posix', 'Local executable shell helper fixture')
    def test_repository_does_not_invoke_inherited_or_configured_askpass(self):
        with tempfile.TemporaryDirectory(prefix='prompt-recovery-') as name:
            root = Path(name)
            subprocess.check_call(['git', 'init', '-b', 'main', str(root)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            marker = root / 'helper-was-called'
            helper = root / 'fake-askpass'
            helper.write_text('#!/bin/sh\n: > ' + shlex.quote(str(marker)) + '\nexit 1\n')
            helper.chmod(0o700)
            subprocess.check_call(['git', '-C', str(root), 'config', 'core.askPass', str(helper)])
            payload = b'protocol=https\nhost=example.invalid\n\n'

            # Prove this fixture would actually run: terminal-prompt suppression
            # alone still invokes core.askPass. No connection is attempted.
            raw_env = dict(os.environ, GIT_TERMINAL_PROMPT='0')
            raw_env.pop('GIT_ASKPASS', None)
            raw_env.pop('SSH_ASKPASS', None)
            run(['git', '-c', 'credential.helper=', 'credential', 'fill'], str(root),
                raw_env, data=payload, allowed=(0, 128), timeout=3)
            self.assertTrue(marker.exists(), 'Fixture helper did not execute')
            marker.unlink()

            with patch.dict(os.environ, {'GIT_ASKPASS': str(helper), 'SSH_ASKPASS': str(helper)}):
                repo = Repository(str(root))
            self.assertFalse('GIT_ASKPASS' in repo.env, 'Repository retained GIT_ASKPASS')
            self.assertFalse('SSH_ASKPASS' in repo.env, 'Repository retained SSH_ASKPASS')
            result = repo.git('-c', 'credential.helper=', 'credential', 'fill',
                              data=payload, allowed=(0, 128), timeout=3)
            self.assertEqual(result.returncode, 128)
            self.assertFalse(marker.exists(), 'Repository transport opened an askpass helper')
            self.assertEqual(result.stdout, b'')


if __name__ == '__main__':
    unittest.main()
