"""Real Git regressions for exact reviews, publication scans and process limits."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from git_backend import Repository, GitError, run, stream, display_path, safe_output


class GitSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'project'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.name', 'Review Test')
        self.git('config', 'user.email', 'review@example.invalid')
        self.file('a.txt', 'original\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial')
        self.repo = Repository(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, data=None):
        return subprocess.check_output(['git', *args], cwd=self.root, input=data,
                                       stderr=subprocess.STDOUT).decode('utf-8', 'replace').strip()

    def file(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    def remote(self):
        remote = Path(self.tmp.name) / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '-b', 'main', str(remote)], stdout=subprocess.DEVNULL)
        self.git('remote', 'add', 'origin', str(remote))
        self.git('push', 'origin', 'main')
        return remote

    @staticmethod
    def fake_token():
        return 'ghp_' + 'Ab12' * 9

    def test_exact_metadata_and_immutable_individual_patch(self):
        self.file('a.txt', 'reviewed\n')
        self.file('folder/å [literal].txt', 'new\n')
        review = self.repo.preview(['a.txt', 'folder/å [literal].txt'])
        files = {f.path: f for f in review.files}
        self.assertEqual(set(files), set(review.paths))
        self.assertEqual((files['a.txt'].status, files['a.txt'].additions, files['a.txt'].deletions), ('M', 1, 1))
        self.assertEqual(files['folder/å [literal].txt'].status, 'A')
        self.assertEqual(review.author, ('Review Test', 'review@example.invalid'))
        self.file('a.txt', 'changed after review\n')
        details = self.repo.review_file_patch(review, 'a.txt')
        self.assertIn('+reviewed', details)
        self.assertNotIn('+changed after review', details)
        self.assertFalse(self.repo.staged())
        with self.assertRaises(GitError):
            self.repo.review_file_patch(review, 'not-selected.txt')

    def test_content_blocks_commit_without_staging(self):
        self.file('ordinary-example.txt', self.fake_token())
        head = self.repo.head()
        review = self.repo.preview(['ordinary-example.txt'])
        self.assertTrue(any(f.severity == 'block' and f.code == 'github-token' for f in review.findings))
        self.assertNotIn(self.fake_token(), '\n'.join(f.message for f in review.findings))
        with self.assertRaisesRegex(GitError, 'blocked by the safety check'):
            self.repo.commit(review, 'Must not commit')
        self.assertEqual(self.repo.head(), head)
        self.assertFalse(self.repo.staged())

    def test_secret_in_commit_message_is_blocked_before_staging(self):
        self.file('a.txt', 'clean new content\n')
        review = self.repo.preview(['a.txt'])
        with self.assertRaisesRegex(GitError, 'Commit message'):
            self.repo.commit(review, 'Accidentally pasted ' + self.fake_token())
        self.assertFalse(self.repo.staged())
        self.assertEqual(self.repo.head(), review.head)

    def test_long_unicode_message_is_preserved_and_invalid_message_does_not_stage(self):
        self.file('a.txt', 'reviewed content\n')
        review = self.repo.preview(['a.txt'])
        with self.assertRaisesRegex(GitError, 'NUL'):
            self.repo.commit(review, 'invalid\x00message')
        self.assertFalse(self.repo.staged())
        message = 'Detailed review\n\n' + 'Changes verified · åäö\n' * 2500
        self.repo.commit(review, message)
        self.assertEqual(self.git('log', '-1', '--format=%B'), message.strip())

    def test_secret_in_old_outgoing_commit_message_is_blocked(self):
        self.remote()
        self.file('a.txt', 'clean file\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Fixture message ' + self.fake_token())
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
            self.assertTrue(any(f.path.startswith('Commit message ') and f.severity == 'block' for f in target.findings))
            with self.assertRaisesRegex(GitError, 'Push blocked'):
                self.repo.push(target, lambda _: None)

    def test_exact_staged_blob_scanned_instead_of_working_file(self):
        self.file('a.txt', 'clean staged version\n')
        self.git('add', 'a.txt')
        self.file('a.txt', self.fake_token())
        review = self.repo.preview_staged()
        self.assertFalse(any(f.severity == 'block' for f in review.findings))
        self.repo.commit(review, 'Only clean staged content')
        self.assertEqual(self.git('show', 'HEAD:a.txt'), 'clean staged version')
        self.assertEqual((self.root / 'a.txt').read_text(), self.fake_token())

    def test_secret_in_staged_version_is_not_hidden_by_working_fix(self):
        self.file('a.txt', self.fake_token())
        self.git('add', 'a.txt')
        self.file('a.txt', 'clean working version\n')
        review = self.repo.preview_staged()
        with self.assertRaisesRegex(GitError, 'blocked'):
            self.repo.commit(review, 'Must not commit staged secret')
        self.assertEqual(self.git('show', ':a.txt'), self.fake_token())
        self.assertEqual((self.root / 'a.txt').read_text(), 'clean working version\n')

    def test_author_change_invalidates_review_and_commit(self):
        self.file('a.txt', 'updated\n')
        review = self.repo.preview(['a.txt'])
        self.git('config', 'user.email', 'other@example.invalid')
        self.assertFalse(self.repo.snapshot(review)[3])
        with self.assertRaisesRegex(GitError, 'identity changed'):
            self.repo.commit(review, 'Wrong author')
        self.assertFalse(self.repo.staged())

    def test_config_cannot_hide_staged_submodule_from_review(self):
        original = self.repo.head()
        self.git('update-index', '--add', '--cacheinfo', '160000,' + original + ',nested')
        self.git('commit', '-m', 'Initial nested link')
        self.file('a.txt', 'next\n')
        self.git('add', 'a.txt')
        self.git('update-index', '--cacheinfo', '160000,' + self.repo.head() + ',nested')
        self.git('config', 'diff.ignoreSubmodules', 'all')
        self.git('config', 'submodule.nested.ignore', 'all')
        self.assertIn('nested', self.repo.index_paths())
        with self.assertRaisesRegex(GitError, 'submodule'):
            self.repo.preview_staged()

    def test_branch_name_is_not_confused_by_same_named_tag(self):
        self.git('tag', 'main')
        self.assertEqual(self.repo.branch(), 'main')
        self.assertEqual(self.repo.branches(), ['main'])
        self.file('a.txt', 'updated\n')
        review = self.repo.preview(['a.txt'])
        self.assertEqual(review.branch, 'main')
        self.repo.commit(review, 'Correct local branch')

    def test_large_diff_preview_has_an_explicit_truncation_marker(self):
        self.file('a.txt', '\n'.join('line ' + str(i) for i in range(1000)))
        review = self.repo.preview(['a.txt'])
        text, truncated = self.repo.diff_text(review.head, review.tree, limit=64)
        self.assertTrue(truncated)
        self.assertIn('Preview truncated', text)

    def test_shallow_history_cannot_skip_push_scan(self):
        remote = self.remote()
        original = self.repo.head()
        self.file('a.txt', 'next\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Next')
        (self.root / '.git/shallow').write_text(original + '\n')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            with self.assertRaisesRegex(GitError, 'shallow repository'):
                self.repo.push_target()
        self.assertEqual(subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', 'main']).decode().strip(), original)

    def test_outgoing_scan_finds_secret_removed_before_tip(self):
        remote = self.remote()
        original = self.repo.head()
        self.file('temporary.txt', self.fake_token())
        self.git('add', 'temporary.txt')
        self.git('commit', '-m', 'Old secret fixture')
        self.git('rm', 'temporary.txt')
        self.git('commit', '-m', 'Removed fixture')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
            self.assertEqual(target.count, 2)
            self.assertFalse(target.files.strip())
            self.assertTrue(any(f.path == 'temporary.txt' and f.severity == 'block' for f in target.findings))
            with self.assertRaisesRegex(GitError, 'Push blocked'):
                self.repo.push(target, lambda _: None)
        published = subprocess.check_output(['git', '--git-dir', str(remote), 'rev-parse', 'main']).decode().strip()
        self.assertEqual(published, original)

    def test_outgoing_scan_includes_merged_side_history(self):
        self.remote()
        self.git('switch', '-c', 'side')
        self.file('side-only.txt', self.fake_token())
        self.git('add', '.')
        self.git('commit', '-m', 'Side fixture')
        self.git('rm', 'side-only.txt')
        self.git('commit', '-m', 'Remove side fixture')
        self.git('switch', 'main')
        self.file('main-only.txt', 'clean\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Main progress')
        self.git('merge', '--no-ff', 'side', '-m', 'Merge side')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
        self.assertNotIn('side-only.txt', target.files)
        self.assertTrue(any(f.path == 'side-only.txt' and f.severity == 'block' for f in target.findings))

    def test_merge_diff_config_cannot_hide_merge_only_secret(self):
        base = self.repo.head()
        self.git('switch', '-c', 'side')
        self.file('side.txt', 'clean side\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Side')
        side = self.repo.head()
        self.git('switch', 'main')
        self.file('main.txt', 'clean main\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Main')
        main = self.repo.head()
        self.file('merge-only.txt', self.fake_token())
        self.git('add', '.')
        tree = self.git('write-tree')
        merged = self.git('commit-tree', tree, '-p', main, '-p', side, '-m', 'Merge resolution fixture')
        self.git('update-ref', 'refs/heads/main', merged)
        self.git('config', 'log.diffMerges', 'off')
        findings = self.repo.outgoing_findings(merged, base)
        self.assertTrue(any(f.path == 'merge-only.txt' and f.severity == 'block' for f in findings))

    def test_remote_existing_objects_are_excluded_from_outgoing_scan(self):
        self.file('existing.txt', self.fake_token())
        self.git('add', '.')
        self.git('commit', '-m', 'Already published fixture')
        self.remote()
        self.file('a.txt', 'clean new content\n')
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'Clean outgoing change')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
        self.assertEqual(target.count, 1)
        self.assertFalse(any(f.severity == 'block' for f in target.findings))

    def test_replacement_ref_cannot_hide_published_blob(self):
        self.remote()
        self.file('a.txt', self.fake_token())
        self.git('add', 'a.txt')
        self.git('commit', '-m', 'Unsafe external commit fixture')
        original_blob = self.git('rev-parse', 'HEAD:a.txt')
        replacement_blob = self.git('hash-object', '-w', '--stdin', data=b'replacement without credential\n')
        self.git('replace', original_blob, replacement_blob)
        self.assertEqual(self.git('cat-file', '-p', original_blob), 'replacement without credential')
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
        self.assertTrue(any(f.severity == 'block' for f in target.findings))

    def test_scan_budget_failure_is_closed(self):
        self.file('a.txt', 'a meaningful change\n')
        with patch('git_backend.MAX_SCAN_TOTAL', 8):
            with self.assertRaisesRegex(GitError, 'scan budget'):
                self.repo.preview(['a.txt'])
        self.assertFalse(self.repo.staged())
        self.assertEqual(self.git('log', '-1', '--format=%s'), 'Initial')

    def test_size_limit_uses_blob_size_without_loading_huge_file(self):
        with (self.root / 'huge.bin').open('wb') as handle:
            handle.truncate(100 * 1024 * 1024 + 1)
        review = self.repo.preview(['huge.bin'])
        self.assertEqual(review.files[0].size, 100 * 1024 * 1024 + 1)
        self.assertTrue(any(f.code == 'file-too-large' and f.severity == 'block' for f in review.findings))
        self.assertIn('exceeds', review.patch)
        self.assertFalse(self.repo.staged())

    def test_inspector_keeps_staged_and_working_diffs_separate(self):
        self.file('a.txt', 'staged only\n')
        self.git('add', 'a.txt')
        tree = self.git('write-tree')
        self.file('a.txt', 'worktree only\n')
        text = self.repo.inspect_file('a.txt')
        self.assertIn('STAGED / INDEX VERSION', text)
        self.assertIn('WORKING TREE CHANGES', text)
        self.assertIn('+staged only', text)
        self.assertIn('+worktree only', text)
        self.assertEqual(self.git('write-tree'), tree)

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink creation without elevated privileges')
    def test_untracked_inspector_does_not_follow_symlink(self):
        outside = Path(self.tmp.name) / 'outside-secret.txt'
        outside.write_text('must never appear in preview\n')
        (self.root / 'link.txt').symlink_to(outside)
        text = self.repo.inspect_file('link.txt')
        self.assertIn('SYMBOLIC LINK', text)
        self.assertNotIn('must never appear', text)
        review = self.repo.preview(['link.txt'])
        self.assertTrue(any(f.code == 'symlink' for f in review.findings))

    def test_untracked_preview_is_bounded_and_read_only(self):
        self.file('new.txt', 'content\n' * 100)
        with patch('git_backend.MAX_FILE_PATCH', 32):
            text = self.repo.inspect_file('new.txt')
        self.assertIn('Preview truncated', text)
        self.assertLess(len(text), 300)
        self.assertFalse(self.repo.staged())

    @unittest.skipIf(os.name == 'nt', 'POSIX executable hook')
    def test_hook_changes_are_reported_and_cannot_bypass_push_scan(self):
        self.remote()
        self.file('a.txt', 'approved\n')
        review = self.repo.preview(['a.txt'])
        self.file('injected.txt', self.fake_token())
        hook = self.root / '.git/hooks/pre-commit'
        hook.write_text('#!/bin/sh\ngit add injected.txt\n')
        hook.chmod(0o755)
        output = self.repo.commit(review, 'Approved file only')
        self.assertIn('WARNING:', output)
        self.assertIn('already exists locally', output)
        with patch('git_backend.git_remote_url', side_effect=lambda url: url):
            target = self.repo.push_target()
            self.assertTrue(any(f.code == 'commit-changed-after-review' for f in target.findings))
            with self.assertRaisesRegex(GitError, 'Push blocked'):
                self.repo.push(target, lambda _: None)

    def test_control_characters_cannot_spoof_display_path(self):
        self.assertEqual(display_path('a\nb\t.txt'), 'a\\nb\\t.txt')
        self.assertEqual(display_path('normal\u202ekey.txt'), 'normal\\u202ekey.txt')


class ProcessSafetyTests(unittest.TestCase):
    def test_log_redaction_covers_jwt_tail_and_streamed_private_key(self):
        token = 'ghs_123_' + 'Abcdef01234' + '.' + 'Payload12345' + '.' + 'Signature12345'
        redacted = safe_output('credential=' + token)
        self.assertNotIn('Payload12345', redacted)
        self.assertNotIn('Signature12345', redacted)
        self.assertIn('[redacted', redacted)
        body = 'QUJD' * 24
        lines = ['before', '-----BEGIN PRIVATE KEY-----', body, '-----END PRIVATE KEY-----', 'after']
        code = 'import time; lines=' + repr(lines) + '\nfor line in lines: print(line,flush=True); time.sleep(.02)'
        output = []
        stream([sys.executable, '-c', code], output.append)
        self.assertNotIn(body, '\n'.join(output))
        self.assertIn('before', output)
        self.assertIn('after', output)

    def test_captured_output_is_bounded_and_truncation_explicit(self):
        command = [sys.executable, '-c', 'print("x" * 100000)']
        result = run(command, max_output=64, truncate=True)
        self.assertEqual(len(result.stdout), 64)
        self.assertTrue(result.stdout_truncated)
        with self.assertRaisesRegex(GitError, 'safety limit'):
            run(command, max_output=64)

    @unittest.skipIf(os.name == 'nt', 'POSIX process-group/orphan verification')
    def test_finished_parent_is_not_failed_by_inherited_pipes(self):
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / 'survived.txt'
            child_code = 'import time,pathlib; time.sleep(.8); pathlib.Path(' + repr(str(marker)) + ').write_text("finished")'
            parent_code = 'import subprocess,sys; subprocess.Popen([sys.executable,"-c",' + repr(child_code) + ']); print("parent finished",flush=True)'
            for name in ('captured', 'streamed'):
                with self.subTest(name=name):
                    started = time.monotonic()
                    if name == 'captured':
                        result = run([sys.executable, '-c', parent_code], timeout=.2)
                        self.assertEqual(result.returncode, 0)
                        self.assertIn(b'parent finished', result.stdout)
                        self.assertTrue(result.inherited_pipes_closed)
                    else:
                        output = []
                        stream([sys.executable, '-c', parent_code], output.append, timeout=.2)
                        self.assertIn('parent finished', output)
                    self.assertLess(time.monotonic() - started, .75)
                    # A successful hook's background work is not cancelled just
                    # because it inherited stdout. Only our pipe ends close.
                    deadline = time.monotonic() + 2
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue(marker.exists())
                    marker.unlink()


if __name__ == '__main__':
    unittest.main(verbosity=2)
