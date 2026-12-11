"""Real Tk GUI integration tests. Run under Xvfb or a native desktop.

These are deliberately skipped when Linux has no DISPLAY. Headless controller
tests live separately in test_workspace_controller.py and do not claim to
validate rendering, actual Tk bindings, dialogs or native desktop behavior.
"""
import gc
import os
import tempfile
import time
import unittest
import tkinter as tk
from pathlib import Path
from unittest.mock import patch
from github_commit_gui import App, Repository
import subprocess
from workspace import path_id


@unittest.skipUnless(os.name == 'nt' or os.environ.get('DISPLAY'),
                     'Real GUI tests require a native desktop or DISPLAY/Xvfb')
class GuiTests(unittest.TestCase):
    def setUp(self):
        self.root = None
        self.app = None
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = patch.dict(os.environ, {'XDG_CONFIG_HOME': self.tmp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(self.release_gui)
        self.path = Path(self.tmp.name) / 'project'
        self.path.mkdir()
        self.git('init', '-b', 'main')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.name', 'GUI Test')
        self.git('config', 'user.email', 'test@example.invalid')
        (self.path / 'README.md').write_text('initial\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial')
        (self.path / 'README.md').write_text('updated\n')
        (self.path / '.hidden').write_text('hidden\n')
        (self.path / '.env').write_text('test-only\n')
        self.root = tk.Tk()
        self.app = App(self.root, auto_auth=False)
        self.app.repo = Repository(self.path)
        self.app.reset_repository(self.app.repo.snapshot())
        self.app.navigate('workspace')
        self.root.update()

    def release_gui(self):
        # Destroying Tk widgets alone does not release the Python interpreter
        # graph. Keep it on this thread until workers stop, then collect cycles
        # here instead of leaving them for a later headless test's worker GC.
        root, app = self.root, self.app
        if root is None:
            return
        try:
            if app is None:
                root.destroy()
            else:
                with patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                        patch('github_commit_gui.messagebox.showinfo'), \
                        patch('github_commit_gui.messagebox.showwarning'), \
                        patch('github_commit_gui.messagebox.showerror'):
                    app.close()
                    deadline = time.monotonic() + 15
                    while not getattr(app, '_closed', False) or app.active_workers():
                        self.assertLess(time.monotonic(), deadline,
                                        'GUI shutdown did not finish before fixture cleanup')
                        root.update()
                        time.sleep(.005)
        finally:
            self.app = None
            self.root = None
            app = root = None
            gc.collect()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.path), *args], stderr=subprocess.STDOUT).decode().strip()

    def wait(self):
        deadline = time.monotonic() + 25
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        self.root.update()
        self.assertFalse(self.app.busy)

    def wait_for(self, predicate):
        """Advisory background reads do not own the foreground busy state."""
        deadline = time.monotonic() + 25
        while not predicate() and time.monotonic() < deadline:
            self.root.update()
            time.sleep(.02)
        self.root.update()
        self.assertTrue(predicate(), 'Expected background UI result did not arrive')

    def buttons(self, widget):
        for child in widget.winfo_children():
            if child.winfo_class() == 'TButton':
                yield child
            yield from self.buttons(child)

    def invoke_dialog(self, label):
        for child in self.root.winfo_children():
            if isinstance(child, tk.Toplevel):
                for button in self.buttons(child):
                    if button.cget('text') == label:
                        button.invoke()
                        return
        self.fail('Dialog button not found: ' + label)

    def review_dialog(self):
        return next(c for c in self.root.winfo_children()
                    if isinstance(c, tk.Toplevel) and hasattr(c, 'review_ack'))

    def approve_review(self):
        dlg = self.review_dialog()
        dlg.review_ack.set(True)
        dlg.left_out_ack.set(True)
        self.invoke_dialog('Approve review')

    def row(self, path):
        return next(i for i, raw in self.app.row_paths.items() if raw == path)

    def approval_button(self):
        return next(b for b in self.buttons(self.review_dialog())
                    if b.cget('text') == 'Approve review')

    def test_selection_filter_and_theme(self):
        a = self.app
        a.hidden_only.set(True)
        self.assertEqual({c.path for _, c in a.visible_changes()}, {'.hidden', '.env'})
        a.filter.set('Needs attention')
        self.assertEqual([c.path for _, c in a.visible_changes()], ['.env'])
        a.select_visible()
        self.assertEqual(a.selected, {'.env'})
        a.search.set('no match')
        self.assertEqual(a.visible_changes(), [])
        self.assertEqual(a.selected, {'.env'})
        for theme in ('Light', 'Midnight', 'Dark'):
            a.set_theme(theme)
            self.assertEqual(a.theme, theme)
        self.assertTrue(a.count.get().startswith('1 included'))

    def test_tree_review_and_commit(self):
        a = self.app
        a.table.selection_set(self.row('.hidden'))
        a.change_highlighted('include')
        self.assertEqual(a.selected, {'.hidden'})
        a.preview()
        self.wait()
        self.approve_review()
        self.assertIsNotNone(a.review)
        self.assertTrue(a.commit_btn.instate(['disabled']))
        self.assertIn('1 file approved', a.review_summary.get())
        a.message.insert('1.0','Commit hidden file'); self.root.update()
        self.assertTrue(a.commit_btn.instate(['!disabled']))
        with patch('github_commit_gui.messagebox.askyesno', return_value=True), patch('github_commit_gui.messagebox.showinfo'), patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('unexpected error')):
            a.do_commit()
            self.wait()
        self.assertEqual(self.git('log','-1','--format=%s'), 'Commit hidden file')
        self.assertEqual(self.git('show','--format=','--name-only','HEAD'), '.hidden')
        self.assertEqual({c.path for c in a.changes}, {'.env','README.md'})
        self.assertTrue(a.commit_btn.instate(['disabled']))

    def test_risk_confirmation_and_invalidation(self):
        a=self.app
        a.set_selected({'.env'})
        a.preview(); self.wait()
        dlg = self.review_dialog()
        dlg.left_out_ack.set(True)
        self.assertFalse(dlg.review_ack.get())
        self.invoke_dialog('Approve review')
        self.assertIsNone(a.review)
        self.approve_review()
        self.assertIsNotNone(a.review)
        a.set_selected({'.hidden'})
        self.assertIsNone(a.review)
        self.assertTrue(a.commit_btn.instate(['disabled']))

    def test_distinct_navigation_and_controls(self):
        a=self.app
        expected={'Workspace':'Review selected','Repository':'Open root folder','GitHub account':'Sign out','Settings':'Midnight','Activity log':'Clear log'}
        for title,label in expected.items():
            hits=[b for b in self.buttons(self.root) if b.cget('text')==label]
            self.assertEqual(len(hits),1,label)
        a.navigate('logs'); self.assertEqual(a.current_page,'logs')
        self.assertTrue(a.pages['logs'].winfo_manager()); self.assertFalse(a.pages['workspace'].winfo_manager())
        a.navigate('account'); self.assertFalse(a.refresh_btn.winfo_manager())
        a.navigate('history'); self.wait(); self.assertTrue(a.refresh_btn.winfo_manager())

    def test_startup_account_and_logout(self):
        from account import Account
        a=self.app
        with patch('github_commit_gui.detect_account',return_value=Account('cli','sample-user','verified')) as detect:
            a.startup_auth()
            self.wait_for(lambda: a.account.name == 'sample-user')
            detect.assert_called_once()
        self.assertIn('sample-user',a.auth.get())
        self.assertTrue(a.login_btn.instate(['disabled']))
        self.assertTrue(a.logout_btn.instate(['!disabled']))
        with patch('github_commit_gui.messagebox.askyesno',return_value=False), patch('github_commit_gui.logout_account') as logout:
            a.logout(); logout.assert_not_called()
        with patch('github_commit_gui.messagebox.askyesno',return_value=True), patch('github_commit_gui.messagebox.showinfo'), patch('github_commit_gui.logout_account',return_value=Account('none',detail='No account')) as logout:
            a.logout(); self.wait(); logout.assert_called_once()
        self.assertTrue(a.logout_btn.instate(['disabled']))
        self.assertTrue(a.login_btn.instate(['!disabled']))
        self.assertEqual(a.current_page,'account')
        a.apply_account(Account('environment','token-user'))
        self.assertTrue(a.logout_btn.instate(['disabled']))
        a.apply_account(Account('ssh','ssh-user'))
        self.assertTrue(a.logout_btn.instate(['disabled']))
        self.assertIn('SSH',a.auth.get())

    def test_workflow_access_has_one_control_and_preserves_workspace_draft(self):
        from account import Account
        a = self.app
        a.set_selected({'.hidden'})
        a.message.insert('1.0', 'Keep this commit draft')
        initial = Account('cli', 'sample-user', 'Verified account', ('repo',))
        enabled = Account('cli', 'sample-user', 'Verified scopes', ('repo', 'workflow'))
        with patch('github_commit_gui.env_token', return_value=''):
            a.apply_account(initial)
            a.navigate('account'); self.root.update()
            controls = [button for button in self.buttons(self.root)
                        if button.cget('text') == 'Enable workflow access…']
            self.assertEqual(controls, [a.workflow_btn])
            self.assertTrue(a.workflow_btn.winfo_viewable())
            self.assertTrue(a.workflow_btn.instate(['!disabled']))
            self.assertIn('missing', a.workflow_state.get().casefold())
            with patch.object(a, 'gh'), \
                    patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                    patch('github_commit_gui.messagebox.showinfo') as info, \
                    patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('unexpected error')), \
                    patch('github_commit_gui.refresh_workflow_access', return_value=(enabled, '')) as refresh:
                a.workflow_btn.invoke(); self.wait()
            refresh.assert_called_once()
            self.assertEqual(refresh.call_args.args[0], initial)
            info.assert_called_once()
            self.assertIn('Enabled', a.workflow_state.get())
            self.assertTrue(a.workflow_btn.instate(['disabled']))
            self.assertEqual(a.message.get('1.0', 'end-1c'), 'Keep this commit draft')
            self.assertEqual(a.selected, {'.hidden'})
            self.assertEqual(a.current_page, 'account')

    def test_history(self):
        a=self.app
        a.navigate('history'); self.wait()
        ids=a.history_table.get_children()
        self.assertEqual(len(ids),1)
        a.history_table.selection_set(ids[0])
        self.root.update(); self.wait()
        self.assertIn('Initial',a.history_text.get('1.0','end'))

    def test_auto_refresh_keeps_draft_selection_and_approved_review(self):
        a=self.app; a.set_selected({'.hidden'}); a.preview(); self.wait(); self.approve_review()
        review=a.review; a.message.insert('1.0','Keep my draft'); self.root.update()
        (self.path/'new.txt').write_text('outside')
        snapshot=a.repo.snapshot(review)
        a.finish_auto(a.repo,a.epoch,review,snapshot,None)
        self.assertIs(a.review,review); self.assertEqual(a.selected,{'.hidden'})
        self.assertEqual(a.message.get('1.0','end-1c'),'Keep my draft')
        self.assertIn('new.txt',{c.path for c in a.changes})
        self.assertFalse(a.busy); self.assertTrue(a.commit_btn.instate(['!disabled']))
        (self.path/'.hidden').write_text('changed')
        a.finish_auto(a.repo,a.epoch,review,a.repo.snapshot(review),None)
        self.assertIsNone(a.review); self.assertTrue(a.commit_btn.instate(['disabled']))
        self.assertEqual(a.message.get('1.0','end-1c'),'Keep my draft')

    def test_auto_refresh_ignores_stale_results_and_modal(self):
        a=self.app; snapshot=a.repo.snapshot(); old_epoch=a.epoch
        a.set_selected({'.hidden'})
        (self.path/'new.txt').write_text('new')
        a.finish_auto(a.repo,old_epoch,None,a.repo.snapshot(),None)
        self.assertNotIn('new.txt',{c.path for c in a.changes})
        # A real modal grab must defer both the automatic read and its result.
        modal = tk.Toplevel(self.root); modal.transient(self.root); modal.grab_set()
        with patch.object(a.repo,'snapshot') as read:
            a.auto_tick(); read.assert_not_called()
        a.finish_auto(a.repo,a.epoch,None,a.repo.snapshot(),None)
        self.assertNotIn('new.txt',{c.path for c in a.changes})
        modal.destroy()
        a.finish_auto(a.repo,a.epoch,None,a.repo.snapshot(),None)
        self.assertIn('new.txt',{c.path for c in a.changes})

    def test_auto_refresh_real_background_cycle(self):
        a=self.app; (self.path/'new.txt').write_text('new')
        self.root.after_cancel(a._auto_id); a.auto_tick()
        self.assertFalse(a.busy)
        deadline=time.monotonic()+8
        while a.auto_running and time.monotonic()<deadline:
            self.root.update(); time.sleep(.02)
        self.assertFalse(a.auto_running)
        self.assertIn('new.txt',{c.path for c in a.changes})
        self.assertTrue(a.auto_status.get().startswith('Auto-refresh: '))
        a.auto_enabled.set(False); a.toggle_auto()
        self.assertEqual(a.auto_status.get(),'Auto-refresh: off')

    def test_staged_workflow_one_review_control(self):
        a=self.app; self.git('add','.hidden'); a.refresh(); self.wait()
        self.assertEqual(a.review_btn.cget('text'),'Review staged')
        self.assertTrue(a.unstage_btn.winfo_manager())
        a.review_btn.invoke(); self.wait(); self.approve_review()
        self.assertEqual(a.review.mode,'staged')
        a.message.insert('1.0','Staged only')
        with patch('github_commit_gui.messagebox.askyesno',return_value=True), patch('github_commit_gui.messagebox.showinfo'), patch('github_commit_gui.messagebox.showerror',side_effect=AssertionError('unexpected error')):
            a.do_commit(); self.wait()
        self.assertEqual(self.git('show','--format=','--name-only','HEAD'),'.hidden')
        self.assertEqual(a.review_btn.cget('text'),'Review selected')
        self.assertFalse(a.unstage_btn.winfo_manager())

    def test_staged_selection_is_read_only_and_exact(self):
        a=self.app; a.set_selected({'.env'})
        self.git('add','.hidden'); a.refresh(); self.wait()
        self.assertEqual(a.active_selection(),{'.hidden'})
        self.assertEqual(a.table.heading('selected','text'),'Index')
        self.assertTrue(a.select_visible_btn.instate(['disabled']))
        self.assertTrue(a.select_all_btn.instate(['disabled']))
        self.assertTrue(a.count.get().startswith('1 staged'))
        a.filter.set('Included')
        self.assertEqual([c.path for _,c in a.visible_changes()],['.hidden'])
        a.toggle_ids(a.table.get_children()); a.clear_selection()
        self.assertEqual(a.active_selection(),{'.hidden'})
        self.assertEqual(a.selected,{'.env'})
        with patch('github_commit_gui.messagebox.askyesno',return_value=True):
            a.unstage(); self.wait()
        self.assertEqual(a.active_selection(),{'.env'})
        self.assertTrue(a.select_all_btn.instate(['!disabled']))

    def test_approval_and_message_gate(self):
        a=self.app; a.set_selected({'.hidden'}); a.preview(); self.wait()
        self.approve_review(); approved=a.review
        self.assertTrue(a.commit_btn.instate(['disabled']))
        a.message.insert('1.0','   '); self.root.update()
        self.assertTrue(a.commit_btn.instate(['disabled']))
        a.message.insert('end','Valid'); self.root.update()
        self.assertTrue(a.commit_btn.instate(['!disabled']))
        a.set_selected({'.hidden'})
        self.assertIs(a.review,approved)
        a.message.delete('1.0','end'); self.root.update()
        self.assertTrue(a.commit_btn.instate(['disabled']))
        a.set_selected({'.env'})
        self.assertIsNone(a.review)

    def test_commit_failure_keeps_workspace_and_message(self):
        a=self.app; a.set_selected({'.hidden'}); a.preview(); self.wait(); self.approve_review()
        a.message.insert('1.0','Keep after error'); self.root.update()
        from github_commit_gui import GitError
        with patch.object(a.repo,'commit',side_effect=GitError('Test failure')), patch('github_commit_gui.messagebox.askyesno',return_value=True), patch('github_commit_gui.messagebox.showerror'):
            a.do_commit(); self.wait()
        self.assertEqual(a.current_page,'workspace')
        self.assertEqual(a.message.get('1.0','end-1c'),'Keep after error')
        self.assertIsNone(a.review)
        self.assertEqual(a.message.cget('state'),'normal')

    def test_update_check_and_dependencies_preserve_draft(self):
        a=self.app
        a.message.insert('1.0','Keep draft')
        a.set_selected({'.hidden'})
        a.navigate('settings')
        with patch('github_commit_gui.tool_report',return_value={'git':('git version 2.47','git'),'gh':('Missing',''),'ssh':('Missing','')}):
            a.check_tools(); self.wait()
        self.assertIn('gh: Missing',a.tools_status.get())
        with patch('github_commit_gui.simpledialog.askstring',return_value='example/project'):
            a.configure_release()
        with patch('github_commit_gui.check_release',return_value=('v2.5.0',True,'https://github.com/example/project/releases/tag/v2.5.0')), patch('github_commit_gui.messagebox.askyesno',return_value=False):
            a.check_updates(); self.wait()
        self.assertIn('v2.5.0',a.release_status.get())
        self.assertEqual(a.selected,{'.hidden'})
        self.assertEqual(a.message.get('1.0','end-1c'),'Keep draft')

    def test_bulk_global_and_filtered_inclusion_and_hidden_counts(self):
        a = self.app
        a.set_selected({'.hidden'})
        a.search.set('README'); a.flush_render()
        a.select_visible()
        self.assertEqual(a.selected, {'.hidden', 'README.md'})
        self.assertIn('1 included outside', a.coverage.get())
        a.change_shown('exclude')
        self.assertEqual(a.selected, {'.hidden'})
        a.select_all_btn.invoke()
        self.assertEqual(a.selected, {'.hidden', '.env', 'README.md'})
        self.assertIn('3 included', a.count.get())
        self.assertIn('0 not included', a.count.get())
        self.assertIn('1 shown', a.coverage.get())
        self.assertIn('2 included outside', a.coverage.get())
        a.hidden_only.set(True); a.filter.set('Needs attention')
        a.clear_filters(); a.flush_render()
        self.assertEqual(a.search.get(), '')
        self.assertEqual(a.filter.get(), 'All changes')
        self.assertFalse(a.hidden_only.get())
        self.assertEqual(a.selected, {'.hidden', '.env', 'README.md'})

    def test_folder_tristate_and_filtered_scope_preserve_other_inclusions(self):
        a = self.app
        (self.path / 'src').mkdir()
        (self.path / 'src/a.py').write_text('first\n')
        (self.path / 'src/b.py').write_text('second\n')
        a.apply_snapshot(a.repo.snapshot())
        a.set_selected({'.hidden', 'src/a.py'})
        folder = path_id('src', folder=True)
        self.assertEqual(a.table.item(folder, 'values')[0], '◩')
        a.table.selection_set((folder, self.row('src/a.py')))
        a.change_highlighted('include')
        self.assertEqual(a.selected, {'.hidden', 'src/a.py', 'src/b.py'})
        self.assertEqual(a.table.item(folder, 'values')[0], '☑')
        a.search.set('src/b'); a.flush_render()
        self.assertEqual(a.row_scopes[folder], frozenset({'src/b.py'}))
        a.table.selection_set(folder)
        a.change_highlighted('exclude')
        self.assertEqual(a.selected, {'.hidden', 'src/a.py'})
        self.assertIn('2 included outside', a.coverage.get())

    def test_include_all_is_snapshot_and_new_changes_stay_excluded(self):
        a = self.app
        a.select_all()
        included = set(a.selected)
        a.message.insert('1.0', 'Keep this draft')
        (self.path / 'new-after-selection.txt').write_text('new content\n')
        a.finish_auto(a.repo, a.epoch, a.review, a.repo.snapshot(a.review), None)
        self.assertEqual(a.selected, included)
        self.assertNotIn('new-after-selection.txt', a.active_selection())
        self.assertIn('new-after-selection.txt', a.pending_paths)
        self.assertIn('1 newly detected', a.selection_notice.get())
        self.assertIn('1 not included', a.count.get())
        self.assertEqual(a.message.get('1.0', 'end-1c'), 'Keep this draft')

    def test_highlight_tracks_raw_path_across_refresh_and_view_switch(self):
        a = self.app
        iid = self.row('README.md')
        a.table.selection_set(iid); a.table.focus(iid)
        (self.path / '000-first.txt').write_text('sorts first\n')
        a.apply_snapshot(a.repo.snapshot())
        self.assertEqual(a.table.selection(), (iid,))
        self.assertEqual(a.row_paths[iid], 'README.md')
        self.assertEqual(a.table.focus(), iid)
        a.folder_view.set(False); a.flush_render()
        self.assertEqual(a.table.selection(), (iid,))
        self.assertEqual(a.row_paths[iid], 'README.md')
        self.assertEqual(a.selected, set())

    @unittest.skipIf(os.name == 'nt', 'Windows does not support newline/backslash fixture names')
    def test_escaped_filename_collision_never_moves_highlight_or_selection(self):
        a = self.app
        names = ('line\nname.txt', r'line\nname.txt')
        for name in names: (self.path / name).write_text('fixture\n')
        a.apply_snapshot(a.repo.snapshot())
        first, second = (self.row(name) for name in names)
        self.assertNotEqual(first, second)
        a.table.selection_set(first)
        a.change_highlighted('include')
        self.assertEqual(a.selected, {names[0]})
        a.apply_snapshot(a.repo.snapshot())
        self.assertEqual(a.table.selection(), (first,))
        self.assertEqual(a.row_paths[first], names[0])
        self.assertNotIn(names[1], a.selected)

    def test_inspection_is_read_only_and_preserves_approval(self):
        a = self.app
        a.set_selected({'.hidden'}); a.preview(); self.wait(); self.approve_review()
        approved = a.review
        a.message.insert('1.0', 'Keep draft while inspecting')
        index_before = a.repo.git('diff', '--cached', '--raw', '-z').stdout
        a.table.selection_set(self.row('README.md'))
        a.inspect_highlighted(); self.wait()
        self.assertIs(a.review, approved)
        self.assertEqual(a.selected, {'.hidden'})
        self.assertEqual(a.repo.git('diff', '--cached', '--raw', '-z').stdout, index_before)
        self.assertEqual(a.message.get('1.0', 'end-1c'), 'Keep draft while inspecting')
        self.invoke_dialog('Close')

    def test_left_out_changes_need_explicit_acknowledgement(self):
        a = self.app
        a.set_selected({'.hidden'}); a.preview(); self.wait()
        dlg = self.review_dialog()
        self.assertTrue(dlg.review_ack.get())
        self.assertFalse(dlg.left_out_ack.get())
        self.assertTrue(self.approval_button().instate(['disabled']))
        self.invoke_dialog('Approve review')
        self.assertIsNone(a.review)
        dlg.left_out_ack.set(True)
        self.assertTrue(self.approval_button().instate(['!disabled']))
        self.invoke_dialog('Approve review')
        self.assertEqual(a.review.paths, ('.hidden',))

    def test_blocking_finding_cannot_be_approved_or_logged_as_secret(self):
        a = self.app
        # A synthetic pattern fixture, not a real credential.
        token = 'ghp_' + 'A' * 36
        (self.path / 'unsafe.txt').write_text(token + '\n')
        a.apply_snapshot(a.repo.snapshot())
        a.set_selected({'unsafe.txt'}); a.preview(); self.wait()
        dlg = self.review_dialog()
        dlg.review_ack.set(True); dlg.left_out_ack.set(True)
        self.assertTrue(self.approval_button().instate(['disabled']))
        self.invoke_dialog('Approve review')
        self.assertIsNone(a.review)
        self.assertTrue(a.commit_btn.instate(['disabled']))
        self.assertNotIn(token, a.log.get('1.0', 'end-1c'))
        self.invoke_dialog('Cancel')

    def test_partial_staging_commits_only_the_staged_version(self):
        a = self.app
        self.git('add', '.hidden')
        (self.path / '.hidden').write_text('further working changes\n')
        a.refresh(); self.wait()
        self.assertEqual(a.active_selection(), {'.hidden'})
        self.assertIn('Staged + edits', a.table.item(self.row('.hidden'), 'values')[1])
        a.review_btn.invoke(); self.wait()
        self.assertFalse(self.review_dialog().left_out_ack.get())
        self.approve_review()
        a.message.insert('1.0', 'Exact staged content')
        with patch('github_commit_gui.messagebox.askyesno', return_value=True), \
                patch('github_commit_gui.messagebox.showerror', side_effect=AssertionError('unexpected error')):
            a.do_commit(); self.wait()
        self.assertEqual(self.git('show', 'HEAD:.hidden'), 'hidden')
        self.assertEqual((self.path / '.hidden').read_text(), 'further working changes\n')
        self.assertIn('.hidden', {c.path for c in a.changes})
        self.assertFalse(a.last_staged)

    def test_failed_status_disables_inclusion_and_commit_until_refresh(self):
        a = self.app
        a.set_selected({'.hidden'}); a.preview(); self.wait(); self.approve_review()
        a.message.insert('1.0', 'Preserve me')
        a.finish_auto(a.repo, a.epoch, a.review, None, 'fixture read failure')
        self.assertFalse(a.status_available)
        self.assertIsNone(a.review)
        self.assertTrue(a.select_all_btn.instate(['disabled']))
        self.assertTrue(a.commit_btn.instate(['disabled']))
        a.select_all()
        self.assertEqual(a.selected, {'.hidden'})
        a.apply_snapshot(a.repo.snapshot())
        self.assertTrue(a.status_available)
        self.assertTrue(a.select_all_btn.instate(['!disabled']))
        self.assertEqual(a.message.get('1.0', 'end-1c'), 'Preserve me')

    def test_workspace_status_card_follows_publish_without_duplicate_statusbar(self):
        a = self.app
        publish = a.push_btn.master.master
        self.root.update_idletasks()
        self.assertIs(a.workspace_status_card.master, publish.master)
        self.assertGreaterEqual(a.workspace_status_card.winfo_y(),
                                publish.winfo_y() + publish.winfo_height())
        self.assertFalse(a.statusbar.winfo_manager())
        a.navigate('repositories'); self.root.update_idletasks()
        self.assertTrue(a.statusbar.winfo_manager())
        a.navigate('workspace'); self.root.update_idletasks()
        self.assertFalse(a.statusbar.winfo_manager())

    def test_workspace_status_wraps_and_keeps_draft_across_themes(self):
        a = self.app
        a.set_selected({'.hidden'})
        a.message.insert('1.0', 'Preserve this draft')
        self.root.geometry('1200x720')
        self.root.update()
        for theme in ('Light', 'Midnight', 'Dark'):
            a.set_theme(theme)
            self.root.update_idletasks()
            self.assertTrue(a.workspace_status_card.winfo_manager())
            self.assertGreater(a.workspace_status_card.winfo_height(), 100)
            self.assertLessEqual(int(a.workspace_detail.cget('wraplength')),
                                 a.workspace_status_card.winfo_width())
            self.assertIn('local', a.workspace_refresh.cget('text').lower())
            self.assertEqual(a.message.get('1.0', 'end-1c'), 'Preserve this draft')
            self.assertEqual(a.selected, {'.hidden'})

    def test_checks_default_on_and_persist_independently_across_restart(self):
        from github_commit_gui import load_settings
        a = self.app
        self.assertEqual(a.check_options(), (True, True))
        a.exact_review_toggle.invoke()
        self.assertEqual(a.check_options(), (False, True))
        self.assertIs(load_settings()['exact_review'], False)
        self.assertIs(load_settings()['safety_checks'], True)
        a.safety_checks_toggle.invoke()
        self.assertEqual(a.check_options(), (False, False))
        other_root = tk.Toplevel(self.root)
        other = App(other_root, auto_auth=False)
        try:
            self.assertEqual(other.check_options(), (False, False))
        finally:
            other.close()

    def test_file_review_with_safety_off_is_labelled_and_never_approved_as_scanned(self):
        a = self.app
        a.safety_checks_toggle.invoke()
        a.set_selected({'.env'})
        a.message.insert('1.0', 'Keep this draft')
        a.preview(); self.wait()
        dlg = self.review_dialog()
        self.assertFalse(dlg.safety_checked)
        labels = [dlg.review_tabs.tab(tab, 'text') for tab in dlg.review_tabs.tabs()]
        self.assertIn('Safety (off)', labels)
        self.assertNotIn('Safety (0)', labels)
        self.assertIn('disabled', a.findings_text((), checked=False))
        self.assertNotIn('No supported secret patterns', a.findings_text((), checked=False))
        self.approve_review()
        self.assertFalse(a.review.safety_checked)
        self.assertIn('Safety checks off', a.review_summary.get())
        self.assertNotIn('warnings checked', a.review_summary.get())
        a.safety_checks_toggle.invoke()
        self.assertIsNone(a.review)
        self.assertEqual(a.selected, {'.env'})
        self.assertEqual(a.message.get('1.0', 'end-1c'), 'Keep this draft')


if __name__ == '__main__':
    unittest.main(verbosity=2)
