import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import platform_support as p
from account import helper_env
from github_commit_gui import stream, GitError


class PlatformTests(unittest.TestCase):
    def test_settings_override(self):
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, {'XDG_CONFIG_HOME': path}):
            self.assertEqual(p.settings_path(), Path(path) / 'github-commit-gui/settings.json')

    @unittest.skipUnless(os.name == 'nt', 'Windows-specific settings path')
    def test_windows_default_settings(self):
        with tempfile.TemporaryDirectory() as path, patch.dict(os.environ, {'LOCALAPPDATA': path, 'XDG_CONFIG_HOME': ''}):
            self.assertEqual(p.settings_path(), Path(path) / 'github-commit-gui/settings.json')

    @unittest.skipIf(os.name == 'nt', 'POSIX loader environment')
    def test_frozen_loader_isolation(self):
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(p.external_env({'LD_LIBRARY_PATH': '/bundle', 'LD_LIBRARY_PATH_ORIG': '/system'})['LD_LIBRARY_PATH'], '/system')
            self.assertNotIn('LD_LIBRARY_PATH', p.external_env({'LD_LIBRARY_PATH': '/bundle'}))

    def test_helper_noninteractive(self):
        with patch.dict(os.environ, {'GIT_ASKPASS':'example', 'SSH_ASKPASS':'example'}):
            result = helper_env()
        self.assertNotIn('GIT_ASKPASS', result)
        self.assertNotIn('SSH_ASKPASS', result)
        self.assertEqual(result['GIT_TERMINAL_PROMPT'], '0')
        self.assertEqual(result['GCM_INTERACTIVE'], 'Never')

    def test_stream_success_and_timeout(self):
        output = []
        stream([sys.executable, '-c', 'print("hello")'], output.append, timeout=10)
        self.assertEqual(output, ['hello'])
        with self.assertRaisesRegex(GitError, 'timed out'):
            stream([sys.executable, '-c', 'import time; time.sleep(20)'], output.append, timeout=1)

    def test_dependency_report(self):
        result = p.tool_report()
        self.assertIn('git version', result['git'][0])
        self.assertTrue(result['git'][1])
        self.assertEqual(set(result), {'git','gh','ssh'})

    def test_release_source(self):
        self.assertEqual(p.release_repo('https://github.com/example/project.git'), 'example/project')
        for value in ('https://evil.com/example/project','https://github.com.evil/a/b','example/..','owner/a?secret','owner/a/b','owner/a#b'):
            with self.assertRaises(ValueError): p.release_repo(value)
        self.assertGreater(p.version_tuple('v2.10.0'), p.version_tuple('2.3.0'))
        with self.assertRaises(ValueError): p.version_tuple('v2.3.0-rc1')

    @patch('platform_support.urllib.request.build_opener')
    def test_release_check_without_credentials(self, opener):
        current = p.version_tuple(p.VERSION)
        next_version = f'v{current[0]}.{current[1]}.{current[2] + 1}'
        response = opener.return_value.open.return_value.__enter__.return_value
        response.read.return_value = json.dumps({'tag_name':next_version,'draft':False,'prerelease':False}).encode()
        with patch.dict(os.environ, {'GH_TOKEN':'test-secret'}):
            tag, newer, url = p.check_release('example/project')
        self.assertEqual((tag,newer,url), (next_version,True,f'https://github.com/example/project/releases/tag/{next_version}'))
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url,'https://api.github.com/repos/example/project/releases/latest')
        self.assertIsNone(request.get_header('Authorization'))
        self.assertIsInstance(opener.call_args.args[0], p.NoRedirect)
        response.read.return_value = b'{"tag_name":"v2.3.0"}'
        self.assertFalse(p.check_release('example/project')[1])
        response.read.return_value = b'{"tag_name":"v2.6.0","prerelease":true}'
        with self.assertRaises(ValueError): p.check_release('example/project')
