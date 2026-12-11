"""Real Git coverage for explicit optional scans and compact commit preparation."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from git_backend import GitError, Repository


class OptionalChecksBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'project'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.name', 'Optional Checks Test')
        self.git('config', 'user.email', 'checks@example.invalid')
        self.file('a.txt', 'initial\n')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'Initial')
        self.repo = Repository(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root,
                                       stderr=subprocess.STDOUT).decode('utf-8', 'replace').strip()

    def file(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')

    @staticmethod
    def token():
        # A constructed pattern fixture, not a usable credential.
        return 'ghp_' + 'Ab12' * 9

    def remote(self):
        remote = Path(self.tmp.name) / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '-b', 'main', str(remote)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.git('remote', 'add', 'origin', str(remote))
        self.git('push', 'origin', 'main')
        return remote

    def test_all_four_preparation_modes_keep_exact_committed_content(self):
        for safety in (True, False):
            for details in (True, False):
                with self.subTest(safety=safety, details=details):
                    text = f'prepared {safety}/{details}\n'
                    self.file('a.txt', text)
                    before = self.repo.head()
                    review = self.repo.preview(['a.txt'], safety_checks=safety, details=details)
                    self.assertEqual(review.safety_checked, safety)
                    self.assertEqual(review.details_prepared, details)
                    self.assertFalse(self.repo.staged())
                    self.assertEqual(self.repo.head(), before)
                    self.repo.commit(review, f'Commit {safety}/{details}')
                    self.assertEqual(self.git('show', 'HEAD:a.txt'), text.strip())
                    self.assertEqual(self.repo.changes(), [])

    def test_default_and_compact_checked_plans_block_a_secret_before_staging(self):
        self.file('a.txt', self.token())
        for kwargs in ({}, {'details': False}):
            with self.subTest(kwargs=kwargs):
                review = self.repo.preview(['a.txt'], **kwargs)
                self.assertTrue(review.safety_checked)
                self.assertTrue(any(f.severity == 'block' for f in review.findings))
                with self.assertRaisesRegex(GitError, 'blocked by the safety check'):
                    self.repo.commit(review, 'Blocked fixture')
                self.assertEqual(self.repo.head(), review.head)
                self.assertFalse(self.repo.staged())

    def test_explicit_scan_optout_skips_file_and_message_scanners(self):
        for details in (True, False):
            with self.subTest(details=details):
                self.file('a.txt', self.token() + f'\nversion {details}\n')
                with patch.object(self.repo, 'scan_records', side_effect=AssertionError('Scan disabled')), \
                        patch('git_backend.scan_blob', side_effect=AssertionError('Message scan disabled')):
                    review = self.repo.preview(['a.txt'], safety_checks=False, details=details)
                    self.assertFalse(review.safety_checked)
                    self.assertEqual(review.findings, ())
                    self.repo.commit(review, 'Opt-out fixture ' + self.token())
                self.assertIn(self.token(), self.git('show', 'HEAD:a.txt'))
                self.assertIn(self.token(), self.git('log', '-1', '--format=%B'))

    def test_compact_unchecked_plan_avoids_diff_and_blob_metadata_work(self):
        self.file('a.txt', 'changed\n')
        with patch.object(self.repo, 'git', wraps=self.repo.git) as commands, \
                patch.object(self.repo, 'diff_text', side_effect=AssertionError('No diff rendering')), \
                patch.object(self.repo, 'blob_sizes', side_effect=AssertionError('No blob metadata')):
            review = self.repo.preview(['a.txt'], safety_checks=False, details=False)
            self.repo.commit(review, 'Compact fixture')
        self.assertEqual(review.files, ())
        self.assertEqual(review.patch, '')
        self.assertEqual(review.paths, ('a.txt',))
        self.assertTrue(review.tree)
        self.assertTrue(review.stamp)
        self.assertFalse(any('--numstat' in c.args or '--stat' in c.args
                             for c in commands.call_args_list))

    def test_disabled_scans_keep_stale_content_and_author_guards(self):
        self.file('a.txt', 'prepared\n')
        review = self.repo.preview(['a.txt'], safety_checks=False, details=False)
        self.file('a.txt', 'edited after preparation\n')
        with self.assertRaisesRegex(GitError, 'changed since review'):
            self.repo.commit(review, 'Must not commit a changed file')
        self.assertFalse(self.repo.staged())
        review = self.repo.preview(['a.txt'], safety_checks=False, details=False)
        self.git('config', 'user.email', 'changed@example.invalid')
        with self.assertRaisesRegex(GitError, 'identity changed'):
            self.repo.commit(review, 'Must not change approved author')
        self.assertEqual(self.repo.head(), review.head)
        self.assertFalse(self.repo.staged())

    def test_compact_unchecked_staged_commit_preserves_further_working_edits(self):
        self.file('a.txt', self.token() + '\nstaged version\n')
        self.git('add', 'a.txt')
        self.file('a.txt', 'later working edit\n')
        self.file('unselected.txt', 'leave this outside\n')
        review = self.repo.preview_staged(safety_checks=False, details=False)
        self.repo.commit(review, 'Only staged version')
        self.assertIn('staged version', self.git('show', 'HEAD:a.txt'))
        self.assertEqual((self.root / 'a.txt').read_text(), 'later working edit\n')
        self.assertNotIn('unselected.txt', self.git('ls-tree', '--name-only', 'HEAD'))
        self.assertFalse(self.repo.staged())

    def test_unchecked_selection_cannot_expand_a_file_into_a_directory(self):
        (self.root / 'a.txt').unlink()
        self.file('a.txt/child.txt', 'new child\n')
        with self.assertRaisesRegex(GitError, 'outside the selection'):
            self.repo.preview(['a.txt'], safety_checks=False, details=False)
        self.assertFalse(self.repo.staged())

    def test_optout_skips_scan_budgets_and_size_blocks_but_not_message_validity(self):
        self.file('a.txt', 'large relative to the fixture limit\n')
        with patch('git_backend.MAX_GIT_BLOB_BYTES', 16), \
                patch('safety.MAX_GIT_BLOB_BYTES', 16):
            checked = self.repo.preview(['a.txt'], details=False)
            self.assertTrue(any(f.severity == 'block' for f in checked.findings))
            with self.assertRaisesRegex(GitError, 'blocked'):
                self.repo.commit(checked, 'Size fixture')
        with patch('git_backend.MAX_SCAN_TOTAL', 0):
            with self.assertRaisesRegex(GitError, 'budget'):
                self.repo.preview(['a.txt'], details=False)
            unchecked = self.repo.preview(['a.txt'], safety_checks=False, details=False)
            for message in ('', 'invalid\x00message', '\ud800'):
                with self.subTest(message=repr(message)), self.assertRaises(GitError):
                    self.repo.commit(unchecked, message)
                self.assertFalse(self.repo.staged())
            self.repo.commit(unchecked, 'Explicit opt-out fixture')

    def test_malformed_options_do_not_disable_checks(self):
        self.file('a.txt', 'changed\n')
        for value in (None, '', 'false', 0, 1):
            with self.subTest(value=repr(value)):
                with self.assertRaisesRegex(GitError, 'True or False'):
                    self.repo.preview(['a.txt'], safety_checks=value)
                with self.assertRaisesRegex(GitError, 'True or False'):
                    self.repo.preview(['a.txt'], details=value)
                with self.assertRaisesRegex(GitError, 'True or False'):
                    self.repo.preview_staged(safety_checks=value)
                with self.assertRaisesRegex(GitError, 'True or False'):
                    self.repo.push_target(safety_checks=value)
        self.assertFalse(self.repo.staged())

    def test_push_optout_skips_historical_scans_but_remains_explicit(self):
        remote = self.remote()
        self.file('old-secret.txt', self.token())
        self.git('add', 'old-secret.txt'); self.git('commit', '-m', 'Old message ' + self.token())
        (self.root / 'old-secret.txt').unlink()
        self.git('add', '-A'); self.git('commit', '-m', 'Remove fixture from current tree')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            checked = self.repo.push_target()
            self.assertTrue(checked.safety_checked)
            with self.assertRaisesRegex(GitError, 'Push blocked'):
                self.repo.push(checked, lambda _: None)
            with patch.object(self.repo, 'outgoing_findings', side_effect=AssertionError('Outgoing scan disabled')):
                unchecked = self.repo.push_target(safety_checks=False)
                self.assertFalse(unchecked.safety_checked)
                self.assertEqual(unchecked.findings, ())
                self.assertEqual(unchecked.count, 2)
                self.repo.push(unchecked, lambda _: None)
        remote_head = subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', 'main']).decode().strip()
        self.assertEqual(remote_head, self.repo.head())

    def test_unchecked_push_still_rejects_a_changed_live_destination(self):
        remote = self.remote()
        self.file('a.txt', 'outgoing\n')
        self.git('add', 'a.txt'); self.git('commit', '-m', 'Outgoing')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target(safety_checks=False)
            peer = Path(self.tmp.name) / 'peer'
            subprocess.check_call(['git', 'clone', str(remote), str(peer)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            def peer_git(*args):
                return subprocess.check_output(['git', *args], cwd=peer, stderr=subprocess.STDOUT)
            peer_git('config', 'user.name', 'Peer')
            peer_git('config', 'user.email', 'peer@example.invalid')
            (peer / 'peer.txt').write_text('remote change\n')
            peer_git('add', 'peer.txt'); peer_git('commit', '-m', 'Incoming'); peer_git('push')
            with patch.object(self.repo, 'outgoing_findings', side_effect=AssertionError('Scan disabled')):
                with self.assertRaisesRegex(GitError, 'remote changed'):
                    self.repo.push(target, lambda _: None)
            with self.assertRaisesRegex(GitError, 'Remote contains commits missing locally'):
                self.repo.push_target(safety_checks=False)


if __name__ == '__main__':
    unittest.main(verbosity=2)
