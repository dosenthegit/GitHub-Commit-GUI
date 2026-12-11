import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from git_backend import Repository, GitError, github_url, change_kind, sensitive_path, Change
from github_commit_gui import load_settings, save_settings
from unittest.mock import patch


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git('init', '-b', 'main')
        self.git('config', 'core.autocrlf', 'false')
        self.git('config', 'user.name', 'GUI Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.repo = Repository(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, stderr=subprocess.STDOUT).decode().strip()

    def file(self, name, text):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def initial(self):
        self.file('old.txt', 'old\n')
        self.file('edit.txt', 'old\n')
        self.git('add', '.')
        self.git('commit', '-m', 'Initial')

    def test_initial_hidden_selection_and_ignore(self):
        self.file('.gitignore', '.env\n')
        self.file('.env', 'SECRET')
        self.file('.github/workflows/test.yml', 'name: test\n')
        self.file('.hidden', 'hidden\n')
        self.file('unselected', 'other\n')
        paths = {c.path for c in self.repo.changes()}
        self.assertIn('.github/workflows/test.yml', paths)
        self.assertIn('.hidden', paths)
        self.assertNotIn('.env', paths)
        review = self.repo.preview(['.gitignore', '.hidden', '.github/workflows/test.yml'])
        self.assertFalse(self.repo.staged())
        self.assertIn('+hidden', review.patch)
        self.repo.commit(review, 'First commit')
        self.assertEqual(set(self.git('ls-tree', '-r', '--name-only', 'HEAD').splitlines()), {'.gitignore', '.hidden', '.github/workflows/test.yml'})
        self.assertEqual({c.path for c in self.repo.changes()}, {'unselected'})

    def test_modify_delete_and_literal_path(self):
        self.initial()
        (self.root / 'old.txt').unlink()
        self.file('edit.txt', 'new\n')
        self.file('weird [x].txt', 'literal\n')
        self.file('weird x.txt', 'unselected\n')
        self.file('other.txt', 'unselected\n')
        review = self.repo.preview(['old.txt', 'edit.txt', 'weird [x].txt'])
        self.assertIn('deleted file mode', review.patch)
        self.assertIn('+new', review.patch)
        self.repo.commit(review, 'Modify, delete, add')
        self.assertEqual(self.git('rev-parse', 'HEAD^{tree}'), review.tree)
        self.assertEqual({c.path for c in self.repo.changes()}, {'other.txt', 'weird x.txt'})

    def test_changed_after_review(self):
        self.initial()
        self.file('edit.txt', 'review\n')
        review = self.repo.preview(['edit.txt'])
        self.file('edit.txt', 'changed\n')
        with self.assertRaises(GitError): self.repo.commit(review, 'Should fail')
        self.assertEqual(self.repo.head(), review.head)
        self.assertFalse(self.repo.staged())

    def test_preexisting_stage_protected(self):
        self.initial()
        self.file('edit.txt', 'staged\n')
        self.git('add', 'edit.txt')
        self.file('another.txt', 'other\n')
        with self.assertRaises(GitError): self.repo.preview(['another.txt'])
        self.assertEqual(self.git('diff', '--cached', '--name-only'), 'edit.txt')
        self.repo.unstage()
        self.assertFalse(self.repo.staged())
        self.assertEqual((self.root / 'edit.txt').read_text(), 'staged\n')

    def test_branch_changed_after_review(self):
        self.initial()
        self.file('edit.txt', 'new\n')
        review = self.repo.preview(['edit.txt'])
        self.git('switch', '-c', 'other')
        with self.assertRaises(GitError): self.repo.commit(review, 'Should fail')
        self.assertFalse(self.repo.staged())

    def test_unrelated_change_after_review(self):
        self.initial()
        self.file('edit.txt', 'selected\n')
        review = self.repo.preview(['edit.txt'])
        self.file('.new-unselected', 'later\n')
        self.repo.commit(review, 'Only selected')
        self.assertEqual({c.path for c in self.repo.changes()}, {'.new-unselected'})

    def test_nested_repo_blocked(self):
        self.initial()
        nested = self.root / 'nested'
        nested.mkdir()
        subprocess.run(['git', 'init', '-b', 'main', str(nested)], check=True, stdout=subprocess.DEVNULL)
        subprocess.run(['git', '-C', str(nested), '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '--allow-empty', '-m', 'init'], check=True, stdout=subprocess.DEVNULL)
        with self.assertRaises(GitError): self.repo.preview([c.path for c in self.repo.changes()])
        self.assertFalse(self.repo.staged())

    def test_remote_validation(self):
        self.assertEqual(github_url('https://github.com/a/b.git'), 'https://github.com/a/b.git')
        self.assertEqual(github_url('git@github.com:a/b.git'), 'git@github.com:a/b.git')
        for url in ('https://token@github.com/a/b', 'https://github.com.evil/a/b', 'ext::bad'):
            with self.assertRaises(GitError): github_url(url)

    def test_no_changes(self):
        self.initial()
        with self.assertRaises(GitError): self.repo.preview([])

    def test_history_and_commit_details(self):
        self.initial()
        self.file('edit.txt', 'new')
        self.repo.commit(self.repo.preview(['edit.txt']), 'Second commit')
        history = self.repo.history()
        self.assertEqual([x[4] for x in history], ['Second commit', 'Initial'])
        self.assertEqual(history[0][0], self.repo.head())
        self.assertIn('Second commit', self.repo.commit_details(history[0][0]))
        with self.assertRaises(GitError): self.repo.commit_details('--all')

    def test_clean_branch_switch(self):
        self.initial()
        self.repo.switch_branch('feature/test', create=True)
        self.assertEqual(self.repo.branch(), 'feature/test')
        self.assertEqual(set(self.repo.branches()), {'main', 'feature/test'})
        self.repo.switch_branch('main')
        self.assertEqual(self.repo.branch(), 'main')

    def test_dirty_branch_switch_blocked(self):
        self.initial()
        self.file('.hidden', 'untracked')
        with self.assertRaises(GitError): self.repo.switch_branch('feature/test', create=True)
        self.assertEqual(self.repo.branch(), 'main')
        self.assertTrue((self.root / '.hidden').exists())

    def test_branch_name_validation(self):
        self.initial()
        for name in ('--force', '@{-1}', 'bad name'):
            with self.assertRaises(GitError): self.repo.switch_branch(name, create=True)
        self.assertEqual(self.repo.branch(), 'main')

    def test_risk_names_and_change_status(self):
        for name in ('.env', 'a/.env.production', 'private.key', '.npmrc', 'id_ed25519'):
            self.assertTrue(sensitive_path(name),name)
        for name in ('.env.example', '.gitignore', '.github/workflows/build.yml', 'README.md'):
            self.assertFalse(sensitive_path(name),name)
        self.assertEqual(change_kind(Change('??','new')), 'New')
        self.assertEqual(change_kind(Change(' D','old')), 'Deleted')
        self.assertEqual(change_kind(Change(' M','edit')), 'Modified')

    def test_local_settings(self):
        with patch.dict(os.environ, {'XDG_CONFIG_HOME':str(self.root)}):
            self.assertEqual(load_settings(), {})
            save_settings({'theme':'Light','recent':['/tmp/test']})
            self.assertEqual(load_settings(), {'theme':'Light','recent':['/tmp/test']})
            path=self.root/'github-commit-gui'/'settings.json'
            if os.name != "nt": self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.write_text('broken')
            self.assertEqual(load_settings(), {})

    def test_sync_status_local_refs(self):
        self.initial()
        self.git('update-ref','refs/remotes/origin/main','HEAD')
        self.git('remote','add','origin','https://github.com/example/project.git')
        self.git('branch','--set-upstream-to=origin/main','main')
        self.assertIn('0 ahead / 0 behind', self.repo.sync_status())
        self.file('edit.txt','new')
        self.repo.commit(self.repo.preview(['edit.txt']),'New')
        self.assertIn('1 ahead / 0 behind',self.repo.sync_status())

    def test_fetch_rejects_non_github_remote(self):
        self.initial()
        self.git('remote','add','origin','https://example.invalid/a/b')
        with self.assertRaises(GitError): self.repo.fetch(lambda _: None)

    def test_partial_stage_commits_only_index(self):
        self.initial()
        self.file('edit.txt','staged version\n'); self.git('add','edit.txt')
        self.file('edit.txt','working version\n'); self.file('unselected','outside\n')
        review=self.repo.preview_staged()
        self.assertIn('+staged version',review.patch)
        self.assertNotIn('working version',review.patch)
        self.assertTrue(self.repo.snapshot(review)[3])
        self.repo.commit(review,'Staged only')
        self.assertEqual(self.git('show','HEAD:edit.txt'),'staged version')
        self.assertEqual((self.root/'edit.txt').read_text(),'working version\n')
        self.assertEqual({c.path for c in self.repo.changes()},{'edit.txt','unselected'})

    def test_staged_review_invalidated_by_external_stage(self):
        self.initial(); self.file('edit.txt','one'); self.git('add','edit.txt')
        review=self.repo.preview_staged()
        self.file('edit.txt','two'); self.git('add','edit.txt')
        self.assertFalse(self.repo.snapshot(review)[3])
        with self.assertRaises(GitError): self.repo.commit(review,'stale')
        self.assertEqual(self.git('show',':edit.txt'),'two')

    def test_snapshot_preserves_review_on_unrelated_changes(self):
        self.initial(); self.file('edit.txt','one')
        review=self.repo.preview(['edit.txt'])
        self.file('other','outside')
        self.assertTrue(self.repo.snapshot(review)[3])
        self.file('edit.txt','two')
        self.assertFalse(self.repo.snapshot(review)[3])

    def test_file_replaced_by_directory_does_not_expand_selection(self):
        self.initial(); (self.root/'old.txt').unlink(); self.file('old.txt/new','new')
        with self.assertRaises(GitError): self.repo.preview(['old.txt'])
        self.assertFalse(self.repo.staged())
        review=self.repo.preview(['old.txt','old.txt/new'])
        self.assertEqual(set(review.paths),{'old.txt','old.txt/new'})
        self.repo.commit(review,'Replace file with directory')
        self.assertEqual(self.git('show','HEAD:old.txt/new'),'new')

    def test_detached_head_can_recover_by_switching(self):
        self.initial(); self.git('switch','--detach','HEAD')
        self.repo.switch_branch('main'); self.assertEqual(self.repo.branch(),'main')

    def test_local_remote_roundtrip_and_divergence(self):
        self.initial()
        with tempfile.TemporaryDirectory() as td:
            remote=Path(td)/'remote.git'; peer=Path(td)/'peer'
            subprocess.check_call(['git','init','--bare','-b','main',str(remote)],stdout=subprocess.DEVNULL)
            self.git('remote','add','origin',str(remote))
            # Local bare repository stands in for GitHub; production URL validation remains enabled.
            with patch('git_backend.github_url',side_effect=lambda u:u):
                target=self.repo.push_target()
                self.assertEqual(target.count,1); self.assertIn('edit.txt',target.files)
                self.assertEqual(self.repo.push(target,lambda _:None),'')
                self.assertIn('0 ahead / 0 behind',self.repo.sync_status())
                self.assertEqual(self.repo.push_target().count,0)
                subprocess.check_call(['git','clone',str(remote),str(peer)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                def peer_git(*args):
                    return subprocess.check_output(['git','-C',str(peer),*args],stderr=subprocess.STDOUT).decode().strip()
                peer_git('config','user.name','Peer'); peer_git('config','user.email','peer@example.invalid')
                (peer/'incoming.txt').write_text('incoming'); peer_git('add','.'); peer_git('commit','-m','Incoming'); peer_git('push')
                with self.assertRaises(GitError): self.repo.push_target()
                update=self.repo.update_target(); self.assertEqual(update.count,1); self.assertIn('incoming.txt',update.files)
                self.assertEqual(self.repo.update(update,lambda _:None),'')
                self.assertEqual((self.root/'incoming.txt').read_text(),'incoming')
                self.assertIn('0 ahead / 0 behind',self.repo.sync_status())
                self.file('local.txt','local'); self.repo.commit(self.repo.preview(['local.txt']),'Local')
                old_target=self.repo.push_target()
                (peer/'remote.txt').write_text('remote'); peer_git('add','.'); peer_git('commit','-m','Remote'); peer_git('push')
                with self.assertRaises(GitError): self.repo.push(old_target,lambda _:None)
                with self.assertRaises(GitError): self.repo.update_target()
                self.assertFalse((self.root/'remote.txt').exists())
                self.assertTrue((self.root/'local.txt').exists())



if __name__ == '__main__':
    unittest.main(verbosity=2)
