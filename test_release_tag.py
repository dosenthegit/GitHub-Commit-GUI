"""Release tag integration with a local bare remote."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from git_backend import GitError, Repository


class ReleaseTagTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / 'project'
        self.remote = Path(directory.name) / 'remote.git'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('init', '--bare', '-b', 'main', str(self.remote))
        self.git('config', 'user.name', 'Release Test')
        self.git('config', 'user.email', 'release@example.invalid')
        self.git('commit', '--allow-empty', '-m', 'Initial')
        self.repo = Repository(self.root)
        remote_url = patch.object(self.repo, 'release_url', return_value=self.remote.as_uri())
        remote_url.start()
        self.addCleanup(remote_url.stop)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.STDOUT).strip()

    def test_publishes_only_reviewed_tag_and_blocks_duplicates(self):
        with self.assertRaisesRegex(GitError, 'Publish this commit'):
            self.repo.release_tag_target('v2.5.9')
        self.git('push', self.remote.as_uri(), 'main')
        self.git('tag', 'unrelated')
        plan = self.repo.release_tag_target('v2.5.9')
        result = self.repo.publish_release_tag(plan, lambda line: None)
        self.assertIn('was published', result)
        self.assertEqual(self.git('--git-dir', str(self.remote), 'tag', '--list'), b'v2.5.9')
        self.assertEqual(self.git('--git-dir', str(self.remote), 'cat-file', '-t', 'refs/tags/v2.5.9'), b'tag')
        with self.assertRaisesRegex(GitError, 'already exists'):
            self.repo.release_tag_target('v2.5.9')

    def test_reuses_matching_local_tag_and_rejects_changed_head(self):
        self.git('push', self.remote.as_uri(), 'main')
        self.git('tag', '-a', 'v2.5.9', '-m', 'Release')
        plan = self.repo.release_tag_target('v2.5.9')
        self.assertEqual(plan.local_tag_oid.encode(), self.git('rev-parse', 'refs/tags/v2.5.9'))
        self.git('commit', '--allow-empty', '-m', 'New commit')
        with self.assertRaisesRegex(GitError, 'changed'):
            self.repo.publish_release_tag(plan, lambda line: None)
        self.git('reset', '--soft', plan.head)
        self.assertIn('was published', self.repo.publish_release_tag(plan, lambda line: None))
