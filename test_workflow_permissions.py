"""Permission discovery and consent flow; fixtures never contact GitHub."""
import json
import os
import subprocess
import sys
import threading
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import Mock, patch

import account
from account import Account, detect_account, helper_account, refresh_workflow_access
from git_backend import GitCancelled, GitError, operation, stream as real_stream


def response(headers=(), name='sample-user', body=None, status=b'HTTP/2.0 200 OK', newline=b'\r\n'):
    if body is None:
        body = json.dumps({'login': name, 'irrelevant_private_field': 'fixture-private-value'}).encode()
    lines = [status] + [key.encode() + b': ' + value.encode() for key, value in headers]
    return newline.join(lines) + newline * 2 + body


def completed(stdout):
    return subprocess.CompletedProcess([], 0, stdout, b'')


class WorkflowScopeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()
        patch('account.shutil.which', return_value='/fixture/tool').start()
        self.helper = patch('account.helper_account', return_value=Account('none')).start()
        patch('account.ssh_account', return_value=None).start()

    def discover(self, raw):
        with patch('account.command', return_value=completed(raw)) as command:
            found = detect_account()
        self.assertEqual(command.call_args.args[0], ['gh', 'api', '--hostname', 'github.com', '--include', 'user'])
        self.assertEqual(command.call_count, 1)
        self.assertNotIn('fixture-private-value', repr(found))
        return found

    def test_existing_account_constructor_is_backward_compatible(self):
        found = Account('cli', 'sample-user', 'Verified')
        self.assertIsNone(found.scopes)
        self.assertIsNone(found.workflow_access)

    def test_case_insensitive_header_and_http_version_are_supported(self):
        found = self.discover(response([('x-OAuTh-scOPes', 'repo, workflow, read:org, repo')],
                                       status=b'http/2 200 OK', newline=b'\n'))
        self.assertEqual((found.source, found.name), ('cli', 'sample-user'))
        self.assertEqual(found.scopes, ('read:org', 'repo', 'workflow'))
        self.assertIs(found.workflow_access, True)
        self.helper.assert_not_called()

    def test_missing_and_empty_scope_headers_are_distinct(self):
        unknown = self.discover(response())
        empty = self.discover(response([('X-OAuth-Scopes', ' \t')]))
        self.assertTrue(unknown.verified)
        self.assertIsNone(unknown.scopes)
        self.assertIsNone(unknown.workflow_access)
        self.assertEqual(empty.scopes, ())
        self.assertIs(empty.workflow_access, False)

    def test_workflow_requires_exact_scope_membership(self):
        for scopes in ('workflows', 'read:workflow', 'workflow_dispatch', 'Workflow', 'repo'):
            with self.subTest(scopes=scopes):
                found = self.discover(response([('X-OAuth-Scopes', scopes)]))
                self.assertIs(found.workflow_access, False)
        self.assertIsNone(self.discover(response([('X-Accepted-OAuth-Scopes', 'workflow')])).workflow_access)

    def test_malformed_or_duplicate_scope_headers_remain_unknown(self):
        fixtures = [
            response([('X-OAuth-Scopes', 'repo,,workflow')]),
            response([('X-OAuth-Scopes', 'repo workflow')]),
            response([('X-OAuth-Scopes', 'repo,workflow,')]),
            response([('X-OAuth-Scopes', 'workflow'), ('x-oauth-scopes', 'repo')]),
            response([('X-OAuth-Scopes', 'repo\r\n workflow')]),
            response([('X-OAuth-Scopes', 'workflow; credential=fixture-private-value')]),
        ]
        for raw in fixtures:
            with self.subTest(raw=raw[:90]):
                found = self.discover(raw)
                self.assertTrue(found.verified)
                self.assertIsNone(found.workflow_access)

    def test_informational_headers_do_not_supply_final_scopes(self):
        early = b'HTTP/1.1 100 Continue\r\nX-OAuth-Scopes: workflow\r\n\r\n'
        found = self.discover(early + response([('X-OAuth-Scopes', 'repo')]))
        self.assertIs(found.workflow_access, False)

    def test_invalid_identity_json_status_and_size_never_verify(self):
        fixtures = [
            response(body=b'{"login": ["sample-user"]}'),
            response(body=b'{"login": "bad_name"}'),
            response(body=b'not JSON'),
            response(body=b'[1, 2, 3]'),
            response(status=b'HTTP/1.1 401 Unauthorized'),
            response(body=b' ' * (account.MAX_ACCOUNT_BODY + 1)),
            b'HTTP/1.1 200 OK\n' + b'A' * (account.MAX_ACCOUNT_HEADERS + 1) + b'\n\n{}',
        ]
        for raw in fixtures:
            with self.subTest(length=len(raw)):
                found = self.discover(raw)
                self.assertFalse(found.verified)
                self.assertIsNone(found.workflow_access)

    def test_overlong_scope_header_does_not_invalidate_verified_identity(self):
        found = self.discover(response([('X-OAuth-Scopes', 'workflow,' + 'a' * account.MAX_SCOPE_HEADER)]))
        self.assertTrue(found.verified)
        self.assertIsNone(found.workflow_access)

    def test_environment_token_source_and_scope_are_separate(self):
        with patch.dict(os.environ, {'GH_TOKEN': 'fixture-private-value'}):
            found = self.discover(response([('X-OAuth-Scopes', 'workflow')]))
        self.assertEqual(found.source, 'environment')
        self.assertTrue(found.workflow_access)
        self.assertNotIn('fixture-private-value', repr(found))

    def test_environment_change_during_detection_is_not_mislabeled_as_cli(self):
        def changed(*args, **kwargs):
            os.environ['GH_TOKEN'] = 'fixture-private-value'
            return completed(response([('X-OAuth-Scopes', 'workflow')]))
        with patch('account.command', side_effect=changed):
            found = detect_account()
        self.assertEqual(found.source, 'unknown')
        self.assertIsNone(found.workflow_access)


class WorkflowHelperScopeTests(unittest.TestCase):
    def test_https_helper_reads_scope_header_without_returning_credentials(self):
        headers = Message()
        headers['x-oauth-scopes'] = 'repo, workflow'
        with patch('account.helper_credentials', return_value={b'username': b'user', b'password': b'fixture-private-value'}), \
                patch('account.urllib.request.build_opener') as opener:
            reply = opener.return_value.open.return_value.__enter__.return_value
            reply.headers = headers
            reply.read.return_value = b'{"login":"sample-user"}'
            found = helper_account()
        self.assertEqual((found.source, found.name), ('helper', 'sample-user'))
        self.assertTrue(found.workflow_access)
        self.assertNotIn('fixture-private-value', repr(found))
        reply.read.assert_called_once_with(account.MAX_ACCOUNT_BODY + 1)

    def test_fine_grained_or_unreported_helper_scopes_are_unknown(self):
        with patch('account.helper_credentials', return_value={b'username': b'user', b'password': b'fixture-private-value'}), \
                patch('account.urllib.request.build_opener') as opener:
            reply = opener.return_value.open.return_value.__enter__.return_value
            reply.headers = Message()
            reply.read.return_value = b'{"login":"sample-user"}'
            found = helper_account()
        self.assertTrue(found.verified)
        self.assertIsNone(found.workflow_access)


class WorkflowPermissionRefreshTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {key: value for key, value in os.environ.items()
                               if key not in ('GH_TOKEN', 'GITHUB_TOKEN')}, clear=True).start()
        patch('account.shutil.which', return_value='/fixture/gh').start()
        self.before = Account('cli', 'sample-user', 'Verified', ('read:org', 'repo'))
        self.after = Account('cli', 'sample-user', 'Verified', ('read:org', 'repo', 'workflow'))

    def test_additive_refresh_uses_neutral_noninteractive_device_flow(self):
        seen = {}
        def authorize(args, on_line, **kwargs):
            seen.update(kwargs)
            self.assertEqual(args, ['gh', 'auth', 'refresh', '--hostname', 'github.com', '--scopes', 'workflow'])
            self.assertTrue(Path(kwargs['cwd']).is_dir())
            self.assertEqual(str(Path(kwargs['cwd']).parent), kwargs['env']['GIT_CEILING_DIRECTORIES'])
            self.assertNotEqual(kwargs['cwd'], os.getcwd())
            self.assertEqual(kwargs['env']['GH_PROMPT_DISABLED'], '1')
            self.assertEqual(kwargs['env']['GH_HOST'], 'github.com')
            for name in ('GIT_DIR', 'GIT_CONFIG_COUNT', 'GIT_CONFIG_VALUE_0', 'GH_DEBUG', 'DEBUG', 'GH_FORCE_TTY'):
                self.assertNotIn(name, kwargs['env'])
            on_line('Open this URL to continue in your web browser: https://github.com/login/device')
        with patch.dict(os.environ, {'GIT_DIR': '/fixture/repository', 'GIT_CONFIG_COUNT': '1',
                                    'GIT_CONFIG_VALUE_0': 'fixture-private-value', 'GH_DEBUG': 'api',
                                    'DEBUG': '1', 'GH_FORCE_TTY': '1'}), \
                patch('account.detect_account', side_effect=[self.before, self.after]) as detect, \
                patch('account.stream', side_effect=authorize) as stream:
            lines = []
            found, warning = refresh_workflow_access(self.before, lines.append)
        self.assertEqual(found, self.after)
        self.assertEqual(warning, '')
        self.assertEqual(detect.call_count, 2)
        stream.assert_called_once()
        self.assertFalse(Path(seen['cwd']).exists())
        self.assertIn('https://github.com/login/device', lines[0])

    def test_already_granted_permission_is_idempotent_after_fresh_check(self):
        with patch('account.detect_account', return_value=self.after), patch('account.stream') as stream:
            found, warning = refresh_workflow_access(self.before, Mock())
        self.assertEqual(found, self.after)
        self.assertEqual(warning, '')
        stream.assert_not_called()

    def test_wrong_account_non_cli_missing_cli_and_env_tokens_are_refused(self):
        with patch('account.detect_account', return_value=Account('cli', 'other-user')), patch('account.stream') as stream:
            with self.assertRaisesRegex(GitError, 'account changed'):
                refresh_workflow_access(self.before, Mock())
            stream.assert_not_called()
        for source in ('none', 'helper', 'environment', 'ssh', 'unknown'):
            with self.subTest(source=source), patch('account.stream') as stream:
                with self.assertRaises(GitError):
                    refresh_workflow_access(Account(source, 'sample-user'), Mock())
                stream.assert_not_called()
        with patch('account.shutil.which', return_value=None), patch('account.stream') as stream:
            with self.assertRaisesRegex(GitError, 'not installed'):
                refresh_workflow_access(self.before, Mock())
            stream.assert_not_called()
        with patch.dict(os.environ, {'GH_TOKEN': 'fixture-private-value'}), patch('account.stream') as stream:
            with self.assertRaises(GitError) as error:
                refresh_workflow_access(self.before, Mock())
            self.assertNotIn('fixture-private-value', str(error.exception))
            stream.assert_not_called()

    def test_environment_token_appearing_during_precheck_blocks_refresh(self):
        def check():
            os.environ['GITHUB_TOKEN'] = 'fixture-private-value'
            return self.before
        with patch('account.detect_account', side_effect=check), patch('account.stream') as stream:
            with self.assertRaises(GitError):
                refresh_workflow_access(self.before, Mock())
            stream.assert_not_called()

    def test_denial_preserves_verified_sign_in_and_does_not_echo_errors(self):
        with patch('account.detect_account', side_effect=[self.before, self.before]), \
                patch('account.stream', side_effect=GitError('fixture-private-value')):
            found, warning = refresh_workflow_access(self.before, Mock())
        self.assertEqual(found, self.before)
        self.assertIn('remain signed in', warning)
        self.assertNotIn('fixture-private-value', warning)
        self.assertFalse(found.workflow_access)

    def test_successful_command_does_not_claim_missing_or_unknown_permission(self):
        for scopes in (None, (), ('repo',)):
            after = Account('cli', 'sample-user', scopes=scopes)
            with self.subTest(scopes=scopes), \
                    patch('account.detect_account', side_effect=[self.before, after]), patch('account.stream'):
                found, warning = refresh_workflow_access(self.before, Mock())
            self.assertEqual(found, after)
            self.assertTrue(warning)
            self.assertIsNot(found.workflow_access, True)

    def test_failed_followup_remembers_identity_without_claiming_known_scopes(self):
        with patch('account.detect_account', side_effect=[self.before, GitError('fixture-private-value')]), patch('account.stream'):
            found, warning = refresh_workflow_access(self.before, Mock())
        self.assertEqual((found.source, found.name), ('cli', 'sample-user'))
        self.assertIsNone(found.scopes)
        self.assertIn('Last verified', found.detail)
        self.assertTrue(warning)
        self.assertNotIn('fixture-private-value', warning)

    def test_browser_or_concurrent_account_switch_never_confirms_original_account(self):
        other = Account('cli', 'other-user', scopes=('workflow',))
        with patch('account.detect_account', side_effect=[self.before, other]), patch('account.stream'):
            found, warning = refresh_workflow_access(self.before, Mock())
        self.assertEqual(found, other)
        self.assertIn('original GitHub CLI account was not confirmed', warning)

    def test_environment_token_during_authorization_returns_external_state(self):
        def authorize(*args, **kwargs):
            os.environ['GH_TOKEN'] = 'fixture-private-value'
        for after in (Account('environment', 'external-user', scopes=('workflow',)), self.after):
            with self.subTest(after=after.source), patch.dict(os.environ, {}, clear=False), \
                    patch('account.detect_account', side_effect=[self.before, after]), \
                    patch('account.stream', side_effect=authorize):
                os.environ.pop('GH_TOKEN', None)
                found, warning = refresh_workflow_access(self.before, Mock())
            self.assertEqual(found.source, 'environment')
            self.assertTrue(warning)
            self.assertNotIn('fixture-private-value', repr(found) + warning)

    def test_changed_existing_scopes_are_reported_after_additive_request(self):
        narrowed = Account('cli', 'sample-user', scopes=('repo', 'workflow'))
        with patch('account.detect_account', side_effect=[self.before, narrowed]), patch('account.stream'):
            found, warning = refresh_workflow_access(self.before, Mock())
        self.assertTrue(found.workflow_access)
        self.assertIn('previously reported OAuth scopes changed', warning)

    def test_refresh_uses_real_cancellable_stream_without_terminal_input(self):
        probe = ('import os,sys,json; print("! First copy your one-time code: TEST-CODE",flush=True); '
                 'print("Open this URL to continue in your web browser: https://github.com/login/device",flush=True); '
                 'print(json.dumps({"stdin_eof":sys.stdin.read()=="","prompt":os.environ.get("GH_PROMPT_DISABLED")}))')
        def local_command(args, on_line, **kwargs):
            return real_stream([sys.executable, '-c', probe], on_line, **kwargs)
        with patch('account.detect_account', side_effect=[self.before, self.after]), \
                patch('account.stream', side_effect=local_command):
            lines = []
            found, warning = refresh_workflow_access(self.before, lines.append)
        self.assertEqual(found, self.after)
        self.assertEqual(warning, '')
        self.assertEqual(json.loads(lines[-1]), {'stdin_eof': True, 'prompt': '1'})

    def test_cancelled_authorization_propagates_safely_without_signing_out(self):
        cancel = threading.Event()
        timer = threading.Timer(.15, cancel.set)
        def waiting_command(args, on_line, **kwargs):
            return real_stream([sys.executable, '-c', 'import time; time.sleep(20)'], on_line, **kwargs)
        with patch('account.detect_account', return_value=self.before) as detect, \
                patch('account.stream', side_effect=waiting_command):
            timer.start()
            try:
                with operation(cancel, timeout=5), self.assertRaises(GitCancelled):
                    refresh_workflow_access(self.before, Mock())
            finally:
                timer.cancel()
        self.assertEqual(detect.call_count, 1)
        self.assertEqual(self.before.name, 'sample-user')


if __name__ == '__main__':
    unittest.main(verbosity=2)
