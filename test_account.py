import os
import json
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch, Mock
from account import (Account, detect_account, logout_account, ssh_account,
                     helper_account, helper_credentials, command, NoRedirect)


def result(code=0, stdout=b'', stderr=b''):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def included_user(name='example-user'):
    return b'HTTP/2.0 200 OK\r\nX-OAuth-Scopes: repo\r\n\r\n' + json.dumps({'login': name}).encode()


class AccountTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.which = patch('account.shutil.which', return_value='/usr/bin/tool')
        self.which.start()

    def tearDown(self):
        self.which.stop(); self.env.stop()

    @patch('account.helper_account')
    @patch('account.command', return_value=result(stdout=included_user()))
    def test_existing_cli(self, command, helper):
        self.assertEqual(detect_account().source, 'cli')
        self.assertEqual(detect_account().name, 'example-user')
        helper.assert_not_called()
        self.assertIn('--hostname', command.call_args.args[0])

    @patch('account.command', return_value=result(stdout=included_user()))
    def test_environment_token(self, command):
        with patch.dict(os.environ, {'GH_TOKEN':'test-secret'}):
            a = detect_account()
            self.assertEqual(a.source, 'environment')
            self.assertNotIn('test-secret', repr(a))
            with self.assertRaises(RuntimeError): logout_account(a)

    @patch('account.ssh_account', return_value=None)
    @patch('account.helper_account', return_value=Account('none'))
    @patch('account.command', return_value=result(1, stderr=b'run gh auth login'))
    def test_no_session(self, command, helper, ssh):
        self.assertEqual(detect_account().source, 'none')

    @patch('account.ssh_account', return_value=None)
    @patch('account.helper_account', return_value=Account('none'))
    @patch('account.command', return_value=result(1, stderr=b'network unreachable'))
    def test_network_failure_unknown(self, command, helper, ssh):
        self.assertEqual(detect_account().source, 'unknown')

    @patch('account.helper_account', return_value=Account('helper','existing'))
    @patch('account.command', return_value=result(1, stderr=b'run gh auth login'))
    def test_existing_helper(self, command, helper):
        self.assertEqual(detect_account().source, 'helper')

    @patch('account.command', return_value=result(1, stderr=b"Hi sample-user! You've successfully authenticated, but GitHub does not provide shell access."))
    def test_ssh_success_exit_one(self, command):
        self.assertEqual(ssh_account().name, 'sample-user')
        self.assertIn('StrictHostKeyChecking=yes', command.call_args.args[0])

    @patch('account.command')
    @patch('account.detect_account')
    def test_targeted_logout_and_recheck(self, detect, command):
        initial = Account('cli','sample-user')
        detect.side_effect = [initial, Account('none')]
        command.return_value = result()
        self.assertEqual(logout_account(initial).source, 'none')
        self.assertEqual(command.call_args.args[0], ['gh','auth','logout','--hostname','github.com','--user','sample-user'])
        self.assertEqual(detect.call_count, 2)

    @patch('account.command')
    @patch('account.detect_account', return_value=Account('cli','other-user'))
    def test_account_changed_blocks_logout(self, detect, command):
        with self.assertRaises(RuntimeError): logout_account(Account('cli','sample-user'))
        command.assert_not_called()

    @patch('account.command', return_value=result(1,stderr=b'test-secret'))
    @patch('account.detect_account', return_value=Account('cli','sample-user'))
    def test_logout_failure_sanitized(self, detect, command):
        with self.assertRaises(RuntimeError) as error: logout_account(Account('cli','sample-user'))
        self.assertNotIn('test-secret', str(error.exception))

    @patch('account.urllib.request.build_opener')
    @patch('account.helper_credentials', return_value={b'username':b'login',b'password':b'test-secret'})
    def test_helper_verification_no_returned_token(self, creds, opener):
        response=opener.return_value.open.return_value.__enter__.return_value
        response.read.return_value=b'{"login":"sample-user"}'
        a=helper_account()
        self.assertEqual((a.source,a.name),('helper','sample-user'))
        req=opener.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url,'https://api.github.com/user')
        self.assertNotIn('test-secret',repr(a))
        self.assertIsInstance(opener.call_args.args[0],NoRedirect)

    @patch('account.command', return_value=result())
    @patch('account.urllib.request.build_opener')
    @patch('account.helper_credentials', return_value={b'username':b'login',b'password':b'test-secret'})
    @patch('account.detect_account')
    def test_helper_logout_uses_credential_protocol(self, detect, creds, opener, command):
        a=Account('helper','sample-user'); detect.side_effect=[a,Account('none')]
        opener.return_value.open.return_value.__enter__.return_value.read.return_value=b'{"login":"sample-user"}'
        self.assertEqual(logout_account(a).source,'none')
        self.assertEqual(command.call_args.args[0][-2:],['credential','reject'])
        self.assertIn(b'host=github.com\nusername=login\n',command.call_args.kwargs['data'])
        self.assertNotIn('test-secret',str(command.call_args.args))

    @patch('account.command')
    @patch('account.urllib.request.build_opener')
    @patch('account.helper_credentials', return_value={b'username':b'login',b'password':b'test-secret'})
    @patch('account.detect_account', return_value=Account('helper','sample-user'))
    def test_helper_changed_blocks_logout(self, detect, creds, opener, command):
        opener.return_value.open.return_value.__enter__.return_value.read.return_value=b'{"login":"other-user"}'
        with self.assertRaises(RuntimeError): logout_account(Account('helper','sample-user'))
        command.assert_not_called()


@unittest.skipUnless(shutil.which('git'), 'Git is required for account isolation tests')
class AccountIsolationTests(unittest.TestCase):
    """Use real Git helpers; never access the user's credentials or the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'repository'
        self.repo.mkdir()
        self.home = self.base / 'home'
        self.home.mkdir()
        (self.home / '.config').mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith('GIT_') and key not in ('GH_TOKEN', 'GITHUB_TOKEN')}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                   XDG_CONFIG_HOME=str(self.home / '.config'))
        self.env = patch.dict(os.environ, env, clear=True)
        self.env.start()
        self.git = shutil.which('git')
        self.run_git('init', str(self.repo))
        self.helper = self.base / 'helper.py'
        self.helper.write_text(
            'import sys\nfrom pathlib import Path\n'
            'Path(sys.argv[1]).write_text(sys.argv[-1])\n'
            'if sys.argv[-1] == "get":\n'
            ' print("username=isolated-user")\n'
            ' print("password=dummy-test-credential")\n', encoding='utf-8')
        self.global_marker = self.base / 'global-helper-called'
        self.local_marker = self.base / 'repository-helper-called'
        # An empty entry clears any real system helper before the fixture.
        self.run_git('config', '--file', str(self.home / '.gitconfig'), '--add', 'credential.helper', '')
        self.run_git('config', '--file', str(self.home / '.gitconfig'), '--add',
                     'credential.helper', self.helper_setting(self.global_marker))
        self.run_git('-C', str(self.repo), 'config', '--add', 'credential.helper', '')
        self.run_git('-C', str(self.repo), 'config', '--add',
                     'credential.helper', self.helper_setting(self.local_marker))

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_git(self, *args):
        return subprocess.run([self.git, *args], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, check=True, timeout=10)

    def helper_setting(self, marker):
        return '!' + shlex.join([Path(sys.executable).as_posix(),
                                 self.helper.as_posix(), marker.as_posix()])

    def test_account_helper_ignores_launch_and_temp_parent_repository(self):
        original = os.getcwd()
        which = shutil.which
        try:
            os.chdir(self.repo)
            # Even the fresh neutral directory is placed under the malicious
            # repository; the Git discovery ceiling must prevent walking up.
            # shutil is shared with the Windows command resolver, which also
            # calls which() with an explicit path keyword.
            with patch('tempfile.tempdir', str(self.repo)), \
                    patch('account.shutil.which', side_effect=lambda name, *args, **kwargs:
                          which(name, *args, **kwargs) if name == 'git' else None), \
                    patch('account.urllib.request.build_opener') as opener:
                opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"login":"isolated-user"}'
                account = detect_account()
        finally:
            os.chdir(original)
        self.assertEqual((account.source, account.name), ('helper', 'isolated-user'))
        self.assertNotIn('dummy-test-credential', repr(account))
        self.assertEqual(self.global_marker.read_text(), 'get')
        self.assertFalse(self.local_marker.exists())

    def test_git_environment_overrides_cannot_select_repository_helper(self):
        with patch.dict(os.environ, {
                'GIT_DIR': str(self.repo / '.git'), 'GIT_WORK_TREE': str(self.repo),
                'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'credential.helper',
                'GIT_CONFIG_VALUE_0': self.helper_setting(self.local_marker)}):
            attrs = helper_credentials()
        self.assertEqual(attrs[b'username'], b'isolated-user')
        self.assertTrue(self.global_marker.exists())
        self.assertFalse(self.local_marker.exists())

    def test_account_command_has_neutral_cwd_and_keeps_user_configuration(self):
        probe = ('import os,json; print(json.dumps({"cwd":os.getcwd(),'
                 '"home":os.environ.get("HOME"),"ssh":os.environ.get("SSH_AUTH_SOCK"),'
                 '"gh":os.environ.get("GH_CONFIG_DIR"),'
                 '"ceiling":os.environ.get("GIT_CEILING_DIRECTORIES")}))')
        with patch.dict(os.environ, {'SSH_AUTH_SOCK': '/test/agent.sock',
                                    'GH_CONFIG_DIR': str(self.home / 'gh')}):
            response = command([sys.executable, '-c', probe])
        payload = json.loads(response.stdout)
        self.assertNotEqual(payload['cwd'], os.getcwd())
        self.assertEqual(str(Path(payload['cwd']).parent), payload['ceiling'])
        self.assertFalse(Path(payload['cwd']).exists())
        self.assertEqual(payload['home'], str(self.home))
        self.assertEqual(payload['ssh'], '/test/agent.sock')
        self.assertEqual(payload['gh'], str(self.home / 'gh'))

    def test_account_wait_can_be_cancelled_without_exposing_credentials(self):
        from git_backend import operation, GitCancelled
        cancel = threading.Event()
        timer = threading.Timer(.15, cancel.set)
        started = time.monotonic()
        timer.start()
        try:
            with operation(cancel, timeout=10), self.assertRaises(GitCancelled) as error:
                command([sys.executable, '-c',
                         'import time; print("dummy-private-output", flush=True); time.sleep(20)'], timeout=10)
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 3)
        self.assertNotIn('dummy-private-output', str(error.exception))

    @unittest.skipIf(os.name == 'nt', 'POSIX process-group assertion')
    def test_timeout_stops_helper_descendants_and_does_not_expose_output(self):
        marker = self.base / 'late-helper-output'
        child = 'import time; from pathlib import Path; time.sleep(1); Path(%r).write_text("late")' % str(marker)
        parent = ('import subprocess,sys; '
                  'subprocess.Popen([sys.executable,"-c",%r]); '
                  'print("dummy-private-output",flush=True)') % child
        with self.assertRaises(subprocess.TimeoutExpired) as error:
            command([sys.executable, '-c', parent], timeout=.2)
        self.assertIsNone(error.exception.output)
        self.assertIsNone(error.exception.stderr)
        time.sleep(1.05)
        self.assertFalse(marker.exists())


if __name__ == '__main__': unittest.main()
