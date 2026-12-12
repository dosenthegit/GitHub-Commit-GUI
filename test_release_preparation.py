"""Release workflow detection and safe version preparation."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from git_backend import GitError, Repository


class ReleasePreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'project'
        self.root.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Release Test')
        self.git('config', 'user.email', 'release@example.invalid')
        files = {
            'platform_support.py': "VERSION = '2.6.0'\n",
            'packaging/windows.iss': '#define AppVersion "2.6.0"\n',
            'README.md': '# Project 2.6.0\nsource_2.6.0.deb\n',
            'docs/BUILD.md': 'Build 2.6.0\n',
            'docs/SAFETY.md': 'Project 2.6.0\n',
            'CHANGELOG.md': '# Changelog\n\n## 2.6.0 — Previous\n\n- Existing note\n',
            '.github/workflows/build-release.yml': (
                "on:\n  push:\n    tags: ['v*.*.*']\n"
                "jobs:\n  verify:\n    run: python -c 'from platform_support import VERSION'\n"
                "  release:\n    run: gh release create --draft\n"
            ),
        }
        for relative, content in files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial release source')
        self.repo = Repository(self.root)

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.STDOUT).strip()

    def test_detects_compatible_committed_draft_workflow(self):
        self.assertTrue(self.repo.release_workflow_enabled())
        workflow = self.root / '.github/workflows/build-release.yml'
        workflow.write_text('on: push\n', encoding='utf-8')
        self.git('add', '.')
        self.git('commit', '-m', 'Remove release workflow')
        self.assertFalse(self.repo.release_workflow_enabled())

    def test_release_overview_loads_latest_stable_tag_and_suggests_next(self):
        remote = Path(self.temp.name) / 'remote.git'
        subprocess.check_call(['git', 'init', '--bare', '--initial-branch=main', str(remote)],
                              stdout=subprocess.DEVNULL)
        self.git('tag', 'v2.6.1')
        self.git('push', str(remote), 'main', 'refs/tags/v2.6.1')
        with patch.object(self.repo, 'release_url', return_value=str(remote)):
            overview = self.repo.release_overview()
        self.assertTrue(overview['enabled'])
        self.assertEqual(overview['current'], 'v2.6.0')
        self.assertEqual(overview['previous'], 'v2.6.1')
        self.assertEqual(overview['proposed'], 'v2.6.2')

    def test_prepares_version_and_user_release_notes_in_tracked_files(self):
        with patch.object(self.repo, 'release_overview', return_value={
                'head': self.repo.head(), 'previous': 'v2.5.9'}):
            updated = self.repo.prepare_release_files('v2.7.0', 'Fix login\nAdd release preparation')
        self.assertEqual(set(updated), {'platform_support.py', 'packaging/windows.iss', 'README.md',
                                        'docs/BUILD.md', 'docs/SAFETY.md', 'CHANGELOG.md'})
        self.assertIn("VERSION = '2.7.0'", (self.root / 'platform_support.py').read_text(encoding='utf-8'))
        self.assertIn('#define AppVersion "2.7.0"', (self.root / 'packaging/windows.iss').read_text(encoding='utf-8'))
        self.assertIn('source_2.7.0.deb', (self.root / 'README.md').read_text(encoding='utf-8'))
        changelog = (self.root / 'CHANGELOG.md').read_text(encoding='utf-8')
        self.assertIn('## 2.7.0 \u2014 Release notes\n\n- Fix login\n- Add release preparation', changelog)
        self.assertTrue(self.repo.changes())

    def test_rejects_non_newer_tag_and_empty_notes_without_writing(self):
        for tag, notes in (('v2.6.0', 'Notes'), ('v2.7.0', '')):
            with patch.object(self.repo, 'release_overview', return_value={
                    'head': self.repo.head(), 'previous': 'v2.5.9'}):
                with self.assertRaises(GitError):
                    self.repo.prepare_release_files(tag, notes)
        self.assertFalse(self.repo.changes())


if __name__ == '__main__':
    unittest.main()
