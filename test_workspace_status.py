"""Status guidance must agree with local commit gates and cached remote evidence."""
import unittest

from workspace import workspace_status


class WorkspaceStatusTests(unittest.TestCase):
    def status(self, **overrides):
        state = dict(repository=True, available=True, branch='main', changes=2,
                     included=2, reviewed=True, identity=True, message=True,
                     head=True, remote=True)
        state.update(overrides)
        return workspace_status(**state)

    def test_running_operation_replaces_idle_or_unavailable_guidance(self):
        result = self.status(busy=True, available=False,
                             operation='Preparing exact review and safety checks…')
        self.assertEqual(result.tone, 'active')
        self.assertEqual(result.title, 'Preparing exact review and safety checks…')
        self.assertNotIn('commit', result.detail)
        # Opening a repository is a real operation even before repo is assigned.
        result = workspace_status(busy=True, operation='Opening repository…')
        self.assertEqual(result.badge, 'Working')
        self.assertEqual(result.title, 'Opening repository…')

    def test_stale_approval_does_not_override_repository_and_status_gates(self):
        for state, expected in (
            ({'repository': False}, 'Open a repository'),
            ({'available': False}, 'Refresh required'),
            ({'conflicts': True}, 'Resolve conflicts'),
            ({'branch': '(detached HEAD)'}, 'Choose a branch'),
            ({'branch': '—'}, 'Choose a branch'),
            ({'blocked': True}, 'Commit blocked'),
        ):
            with self.subTest(state=state):
                result = self.status(**state)
                self.assertEqual(result.title, expected)
                self.assertNotEqual(result.badge, 'Ready')

    def test_recovery_refresh_cannot_hide_a_previous_operation_failure(self):
        result = self.status(activity_failed=True)
        self.assertEqual(result.title, 'Last operation failed')
        self.assertEqual(result.tone, 'error')
        self.assertIn('Activity log', result.detail)
        # A recovered clean snapshot alone also cannot turn the result green.
        result = self.status(changes=0, included=0, reviewed=False,
                             activity_failed=True)
        self.assertEqual(result.tone, 'error')
        self.assertEqual(result.title, 'Last operation failed')

    def test_unavailable_snapshot_is_distinct_from_failed_commit_or_push(self):
        result = self.status(available=False, activity_failed=True)
        self.assertEqual(result.title, 'Refresh required')
        self.assertNotIn('commit failed', result.detail.lower())
        self.assertNotIn('push failed', result.detail.lower())

    def test_local_commit_readiness_does_not_require_a_remote(self):
        result = self.status(remote=False)
        self.assertEqual(result.title, 'Ready to commit')
        self.assertEqual(result.tone, 'success')
        self.assertIn('separate step', result.detail)
        self.assertEqual(self.status(identity=False).title, 'Set commit identity')
        self.assertEqual(self.status(message=False).title, 'Add a commit message')

    def test_selection_and_message_without_approval_only_allow_review(self):
        result = self.status(reviewed=False)
        self.assertEqual(result.title, 'Ready to review')
        self.assertNotEqual(result.badge, 'Ready')
        self.assertIn('safety', result.detail)
        result = self.status(included=0)
        self.assertEqual(result.title, 'Choose changes')

    def test_staged_guidance_preserves_distinction_from_further_working_edits(self):
        result = self.status(reviewed=False, staged=True)
        self.assertEqual(result.title, 'Review staged changes')
        self.assertIn('Further working edits stay outside', result.detail)
        self.assertEqual(self.status(staged=True).title, 'Ready to commit')

    def test_local_change_workflow_takes_precedence_over_cached_publish_hints(self):
        sync = '12 ahead / 0 behind • origin/main (local refs)'
        self.assertEqual(self.status(reviewed=False, sync=sync).title, 'Ready to review')
        result = self.status(reviewed=False, included=0, sync=sync)
        self.assertEqual(result.title, 'Choose changes')

    def test_new_empty_repository_is_not_presented_as_finished_work(self):
        result = self.status(changes=0, included=0, reviewed=False,
                             head=False, remote=False)
        self.assertEqual(result.title, 'Add your first files')
        self.assertNotEqual(result.tone, 'success')
        self.assertIn('first commit', result.detail)

    def test_cached_remote_state_never_becomes_a_verified_github_claim(self):
        for sync in ('0 ahead / 0 behind • origin/main (local refs)',
                     'origin/main: not fetched / new branch',
                     'Could not read remote status', ''):
            with self.subTest(sync=sync):
                result = self.status(changes=0, included=0, reviewed=False, sync=sync)
                self.assertEqual(result.title, 'Working tree clean')
                self.assertIn('local', result.detail.lower())
                self.assertIn('checks GitHub', result.detail)
                self.assertNotIn('up to date', result.detail.lower())
                self.assertNotIn('connected', result.detail.lower())

    def test_ahead_cached_branch_suggests_live_review_before_publish(self):
        result = self.status(changes=0, included=0, reviewed=False,
                             sync='Sync: 2 ahead / 0 behind • origin/main (local refs)')
        self.assertEqual(result.title, 'Review outgoing commits')
        self.assertIn('Local references', result.detail)
        self.assertIn('live destination', result.detail)
        self.assertNotIn('published', result.detail)

    def test_incoming_or_diverged_cached_history_requires_fetch_guidance(self):
        for sync in ('0 ahead / 2 behind • origin/main (local refs)',
                     '3 ahead / 2 behind • origin/main (local refs)'):
            with self.subTest(sync=sync):
                result = self.status(changes=0, included=0, reviewed=False, sync=sync)
                self.assertEqual(result.tone, 'warning')
                self.assertIn('Local references', result.detail)
                self.assertIn('Fetch', result.detail)
                self.assertNotIn('force', result.detail)

    def test_clean_local_only_repository_explains_optional_publish_setup(self):
        result = self.status(changes=0, included=0, reviewed=False, remote=False)
        self.assertEqual(result.title, 'Working tree clean')
        self.assertIn('when you are ready to publish', result.detail)
        self.assertNotIn('sign in', result.detail.lower())

    def test_exact_review_and_safety_checks_control_independent_steps(self):
        for exact, safety, title in (
            (True, True, 'Ready to review'),
            (True, False, 'Ready to review'),
            (False, True, 'Ready to commit'),
            (False, False, 'Ready to commit'),
        ):
            with self.subTest(exact_review=exact, safety_checks=safety):
                result = self.status(reviewed=False, exact_review=exact, safety_checks=safety)
                self.assertEqual(result.title, title)
                self.assertNotIn('approved', result.detail.lower())
                if not safety:
                    self.assertIn('safety checks are off', result.detail.lower())
                    self.assertEqual(result.tone, 'warning')
                elif not exact:
                    self.assertIn('Safety checks run before', result.detail)
                    self.assertNotEqual(result.tone, 'success')

    def test_skipped_detailed_review_still_enforces_repository_and_commit_gates(self):
        for overrides, title in (
            ({'repository': False}, 'Open a repository'),
            ({'available': False}, 'Refresh required'),
            ({'conflicts': True}, 'Resolve conflicts'),
            ({'branch': '(detached HEAD)'}, 'Choose a branch'),
            ({'identity': False}, 'Set commit identity'),
            ({'message': False}, 'Add a commit message'),
            ({'included': 0}, 'Choose changes'),
        ):
            for safety in (True, False):
                with self.subTest(safety_checks=safety, overrides=overrides):
                    result = self.status(reviewed=False, exact_review=False,
                                         safety_checks=safety, **overrides)
                    self.assertEqual(result.title, title)
                    self.assertNotEqual(result.badge, 'Ready')

    def test_file_approval_with_safety_disabled_never_claims_scan_success(self):
        result = self.status(safety_checks=False)
        self.assertEqual(result.title, 'Ready to commit')
        self.assertEqual(result.tone, 'warning')
        self.assertIn('file review is approved', result.detail.lower())
        self.assertIn('Safety checks are off', result.detail)
        self.assertNotIn('findings', result.detail)
        self.assertNotIn('passed', result.detail.lower())
        self.assertIn('Safety checks are off', self.status(safety_checks=False, message=False).detail)

    def test_staged_selection_can_commit_without_detailed_approval_when_disabled(self):
        for safety in (True, False):
            with self.subTest(safety_checks=safety):
                result = self.status(staged=True, reviewed=False,
                                     exact_review=False, safety_checks=safety)
                self.assertEqual(result.title, 'Ready to commit')
                self.assertNotIn('approved', result.detail.lower())
        result = self.status(staged=True, reviewed=False, safety_checks=False)
        self.assertEqual(result.title, 'Review staged changes')
        self.assertIn('further working edits stay outside', result.detail.lower())
        self.assertIn('Safety checks are off', result.detail)

    def test_skipped_review_message_and_selection_prompts_do_not_claim_approval(self):
        result = self.status(reviewed=False, exact_review=False, message=False)
        self.assertEqual(result.title, 'Add a commit message')
        self.assertNotIn('approved', result.detail.lower())
        result = self.status(reviewed=False, exact_review=False, included=0)
        self.assertEqual(result.title, 'Choose changes')
        self.assertIn('local commit', result.detail)
        self.assertNotIn('review', result.detail.lower())


if __name__ == '__main__':
    unittest.main()
