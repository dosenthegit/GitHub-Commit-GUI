"""Workflow-permission controller tests, with no live GitHub authorization.

Use the real task/controller methods and a temporary real Git repository. The
permission backend and dialogs are mocked; these are not native layout tests.
"""
import threading
import unittest
from unittest.mock import patch

from account import Account
from git_backend import GitCancelled, GitError
import test_workspace_controller as controller


class WorkflowAccountUITests(unittest.TestCase):
    def setUp(self):
        self.fixture = controller.WorkspaceControllerTests(methodName='runTest')
        self.fixture.setUp()
        self.fixture.enable_task_harness()
        self.fixture.enable_check_options()
        a = self.app = self.fixture.app
        for name in ('auth', 'auth_detail', 'workflow_state', 'workflow_detail'):
            setattr(a, name, controller.Variable())
        for name in ('login_btn', 'logout_btn', 'setup_btn', 'workflow_btn', 'workflow_state_label'):
            setattr(a, name, controller.Widget())
        a.buttons.extend((a.login_btn, a.logout_btn, a.setup_btn, a.workflow_btn))
        a.pages['account'] = controller.Widget()
        a.nav['account'] = controller.Widget()
        a.account = Account('none')
        a._account_generation = 0
        del a.update_account_buttons  # Restore the actual account controller.
        self.overrides = patch('github_commit_gui.env_token', return_value='')
        self.override = self.overrides.start()
        self.addCleanup(self.overrides.stop)
        self.patches = []
        for function in ('askyesno', 'showinfo', 'showwarning', 'showerror'):
            patched = patch('github_commit_gui.messagebox.' + function, return_value=True)
            setattr(self, function, patched.start())
            self.patches.append(patched)
        self.gh_patch = patch.object(a, 'gh')
        self.gh_patch.start()
        self.addCleanup(self.gh_patch.stop)

    def tearDown(self):
        for patched in self.patches:
            patched.stop()
        self.fixture.tearDown()

    def use_account(self, scopes=('repo',), source='cli', name='sample-user'):
        account = Account(source, name, 'Test account', scopes=scopes)
        self.app.apply_account(account)
        return account

    def approved_draft(self):
        review = self.fixture.approve_fixture({'.hidden'})
        self.app.message.value = 'Keep this uncommitted draft\n\nWith its full body.'
        return (review, self.app.message.value, set(self.app.selected), self.app.repo.head())

    def assert_draft_preserved(self, before):
        review, draft, selected, head = before
        self.assertIs(self.app.review, review)
        self.assertEqual(self.app.message.value, draft)
        self.assertEqual(self.app.selected, selected)
        self.assertEqual(self.app.repo.head(), head)
        self.assertEqual(self.app.check_options(), (True, True))

    def test_scope_and_source_states_gate_the_single_permission_action(self):
        cases = (
            ('cli', 'sample-user', ('repo', 'workflow'), 'Enabled for GitHub CLI', False),
            ('cli', 'sample-user', ('repo',), 'missing', True),
            ('cli', 'sample-user', (), 'missing', True),
            ('cli', 'sample-user', None, 'not verified', True),
            ('cli', '', ('workflow',), 'Sign in', False),
            ('environment', 'token-user', None, 'outside', False),
            ('environment', 'token-user', ('workflow',), 'environment token', False),
            ('helper', 'helper-user', None, 'not verified', False),
            ('helper', 'helper-user', ('workflow',), 'HTTPS credential', False),
            ('ssh', 'ssh-user', ('repo',), 'SSH', False),
            ('none', '', None, 'Sign in', False),
        )
        for source, name, scopes, status, enabled in cases:
            with self.subTest(source=source, scopes=scopes, name=name):
                self.use_account(scopes, source, name)
                self.assertIn(status.casefold(), self.app.workflow_state.get().casefold())
                self.assertEqual(self.app.workflow_btn.instate(['!disabled']), enabled)
                if source == 'ssh':
                    self.assertNotIn('missing', self.app.workflow_state.get().casefold())
                    self.assertIn('without an OAuth workflow scope', self.app.workflow_detail.get())

    def test_busy_or_already_enabled_account_cannot_start_another_permission_request(self):
        a = self.app
        with patch('github_commit_gui.refresh_workflow_access') as refresh:
            self.use_account(('repo', 'workflow'))
            a.enable_workflow_access()
            self.use_account(('repo',))
            a.busy = True
            a.update_account_buttons()
            a.enable_workflow_access()
            self.assertTrue(a.workflow_btn.instate(['disabled']))
            a.busy = False
        refresh.assert_not_called()
        self.askyesno.assert_not_called()

    def test_external_authentication_cannot_request_cli_scope_changes(self):
        a = self.app
        with patch('github_commit_gui.refresh_workflow_access') as refresh:
            for source in ('environment', 'helper', 'ssh', 'none'):
                self.use_account(None, source, '' if source == 'none' else 'external-user')
                a.enable_workflow_access()
        refresh.assert_not_called()
        self.askyesno.assert_not_called()

    def test_environment_override_disables_scope_and_https_setup(self):
        a = self.app
        self.use_account(('repo',))
        self.override.return_value = 'GH_TOKEN'
        a.update_account_buttons()
        self.assertTrue(a.workflow_btn.instate(['disabled']))
        self.assertTrue(a.setup_btn.instate(['disabled']))
        self.assertIn('outside', a.workflow_state.get())
        with patch('github_commit_gui.refresh_workflow_access') as refresh, \
                patch('github_commit_gui.stream') as stream, \
                patch('github_commit_gui.detect_account', return_value=Account('environment', 'token-user')):
            a.enable_workflow_access()
            a.setup_git()
            self.fixture.drain_tasks()
        refresh.assert_not_called()
        stream.assert_not_called()
        self.askyesno.assert_not_called()

    def test_declining_permission_confirmation_preserves_account_and_draft(self):
        a = self.app
        account = self.use_account()
        before = self.approved_draft()
        generation = a._account_generation
        self.askyesno.return_value = False
        with patch('github_commit_gui.refresh_workflow_access') as refresh:
            a.enable_workflow_access()
        refresh.assert_not_called()
        self.assertFalse(a.busy)
        self.assertIs(a.account, account)
        self.assertEqual(a._account_generation, generation)
        self.assert_draft_preserved(before)
        prompt = self.askyesno.call_args.args[1]
        self.assertIn('sample-user', prompt)
        self.assertIn('github.com', prompt)
        self.assertIn('additional workflow scope', prompt)

    def test_confirmed_permission_runs_in_worker_and_preserves_approved_work(self):
        a = self.app
        account = self.use_account()
        before = self.approved_draft()
        main_thread = threading.get_ident()
        worker_threads = []
        updated = Account('cli', account.name, 'Verified scopes', ('repo', 'workflow'))

        def grant(expected, on_line):
            self.assertEqual(expected, account)
            worker_threads.append(threading.get_ident())
            on_line('Workflow authorization completed')
            return updated, ''

        with patch('github_commit_gui.refresh_workflow_access', side_effect=grant) as refresh, \
                patch.object(a, 'setup_git') as setup, patch.object(a, 'do_push') as push, \
                patch.object(a, 'persist') as persist:
            a.enable_workflow_access()
            self.assertTrue(a.busy)
            self.fixture.drain_tasks()
        refresh.assert_called_once()
        self.assertTrue(worker_threads)
        self.assertNotEqual(worker_threads[0], main_thread)
        setup.assert_not_called(); push.assert_not_called(); persist.assert_not_called()
        self.assertEqual(a.account, updated)
        self.assertIn('Enabled', a.workflow_state.get())
        self.assertTrue(a.workflow_btn.instate(['disabled']))
        self.assertEqual(a.current_page, 'account')
        self.showinfo.assert_called_once()
        self.showwarning.assert_not_called(); self.showerror.assert_not_called()
        self.assert_draft_preserved(before)

    def test_missing_or_unreported_scope_is_never_reported_as_success(self):
        a = self.app
        for scopes, status in ((('repo',), 'missing'), (None, 'not verified')):
            with self.subTest(scopes=scopes):
                self.use_account()
                before = self.approved_draft()
                checked = Account('cli', 'sample-user', 'Rechecked account', scopes)
                self.showwarning.reset_mock(); self.showinfo.reset_mock()
                with patch('github_commit_gui.refresh_workflow_access',
                           return_value=(checked, 'GitHub did not confirm the workflow permission.')):
                    a.enable_workflow_access(); self.fixture.drain_tasks()
                self.assertIn(status, a.workflow_state.get().casefold())
                self.assertTrue(a.workflow_btn.instate(['!disabled']))
                self.showwarning.assert_called_once()
                self.showinfo.assert_not_called()
                self.assert_draft_preserved(before)

    def test_changed_returned_account_is_not_an_authorization_success(self):
        a = self.app
        self.use_account()
        before = self.approved_draft()
        other = Account('cli', 'different-user', 'Account changed', ('repo', 'workflow'))
        with patch('github_commit_gui.refresh_workflow_access', return_value=(other, '')):
            a.enable_workflow_access(); self.fixture.drain_tasks()
        self.showinfo.assert_not_called()
        self.showwarning.assert_called_once()
        self.assertIn('needs attention', a.status.get())
        self.assertEqual(a.account, other)
        self.assert_draft_preserved(before)

    def test_backend_account_change_failure_rechecks_without_touching_work(self):
        a = self.app
        self.use_account()
        before = self.approved_draft()
        newer = Account('cli', 'different-user', 'Current account', ('repo',))
        with patch('github_commit_gui.refresh_workflow_access',
                   side_effect=GitError('The active GitHub CLI account changed.')) as refresh, \
                patch('github_commit_gui.detect_account', return_value=newer) as detect:
            a.enable_workflow_access(); self.fixture.drain_tasks()
        refresh.assert_called_once(); detect.assert_called_once()
        self.showerror.assert_called_once(); self.showinfo.assert_not_called()
        self.assertEqual(a.account, newer)
        self.assertIn('missing', a.workflow_state.get().casefold())
        self.assert_draft_preserved(before)

    def test_cancelled_authorization_rechecks_permission_without_success_notice(self):
        a = self.app
        account = self.use_account()
        before = self.approved_draft()
        with patch('github_commit_gui.refresh_workflow_access',
                   side_effect=GitCancelled('Authorization stopped.')) as refresh, \
                patch('github_commit_gui.detect_account', return_value=account) as detect:
            a.enable_workflow_access(); self.fixture.drain_tasks()
        refresh.assert_called_once(); detect.assert_called_once()
        self.showerror.assert_not_called(); self.showinfo.assert_not_called()
        self.assertIn('missing', a.workflow_state.get().casefold())
        self.assert_draft_preserved(before)

    def test_existing_check_account_action_reloads_permission_status(self):
        a = self.app
        self.use_account(None)
        checked = Account('cli', 'sample-user', 'Verified scopes', ('repo', 'workflow'))
        with patch('github_commit_gui.detect_account', return_value=checked) as detect:
            a.auth_status(); self.fixture.drain_tasks()
        detect.assert_called_once()
        self.assertEqual(a.account, checked)
        self.assertIn('Enabled', a.workflow_state.get())
        self.assertTrue(a.workflow_btn.instate(['disabled']))

    def test_permission_request_invalidates_an_older_startup_account_result(self):
        a = self.app
        self.use_account()
        a._account_generation = 0
        with patch.object(a, 'background_read') as background:
            a.startup_auth()
        startup_callback = background.call_args.args[1]
        updated = Account('cli', 'sample-user', 'Verified scopes', ('repo', 'workflow'))
        with patch('github_commit_gui.refresh_workflow_access', return_value=(updated, '')):
            a.enable_workflow_access(); self.fixture.drain_tasks()
        startup_callback(Account('none', detail='Older startup result'), None)
        self.assertEqual(a.account, updated)
        self.assertIn('Enabled', a.workflow_state.get())

    def test_auth_output_can_only_queue_the_fixed_device_browser_action(self):
        a = self.app
        a.auth_line('Open https://example.invalid/untrusted')
        self.assertTrue(a.events.empty())
        a.auth_line('Open https://github.com/login/device to authorize')
        self.assertEqual(a.events.get_nowait(), ('browser',))
        self.assertTrue(a.events.empty())


if __name__ == '__main__':
    unittest.main()
