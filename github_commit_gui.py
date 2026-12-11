#!/usr/bin/env python3
"""Local Git review/commit GUI. Standard library only; Git and gh are external."""
import os
import json
from datetime import datetime
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, replace as dc_replace
from pathlib import Path, PurePosixPath
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, simpledialog

from account import Account, detect_account, logout_account, env_token

from platform_support import (VERSION, RESOURCE_ROOT, settings_path, external_env,
                              prepare_external_processes, process_options, stop_process,
                              tool_report, DOWNLOADS, release_repo, default_release_repo, check_release,
                              external_command, open_url)


from git_backend import (GitError, Change, Review, RemoteReview, Repository,
                         clean_text, display_path, safe_output, run, stream,
                         github_url, change_kind, sensitive_path)


THEMES = {
    'Dark': dict(bg='#0b101c', side='#131a2b', card='#161e30', field='#101726', border='#2b354b', fg='#edf1ff', muted='#a5afc6', accent='#6658e9', hover='#7969fc', green='#69d69b', red='#ff8594', amber='#f1c475', selected='#343164'),
    'Light': dict(bg='#eef1f7', side='#e4e9f4', card='#ffffff', field='#f7f8fc', border='#cdd5e5', fg='#19243a', muted='#53617a', accent='#5748d8', hover='#6959ec', green='#167743', red='#b82b43', amber='#946100', selected='#dcd7ff'),
    'Midnight': dict(bg='#080b14', side='#101326', card='#15182b', field='#0c1020', border='#303352', fg='#f2efff', muted='#aaa9c6', accent='#7754e8', hover='#8b69f5', green='#6ed8b2', red='#ff91a9', amber='#f3c67d', selected='#3a2a66'),
}


def config_path():
    return settings_path()


def load_settings():
    try:
        data = json.loads(config_path().read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(data):
    path = config_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.settings-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f: json.dump(data, f, indent=2)
        os.replace(name, path)
    finally:
        if os.path.exists(name): os.unlink(name)


from workspace_ui import WorkspaceUI


class App(WorkspaceUI):
    def __init__(self, window, auto_auth=True):
        self.window = window
        try:
            window.tk.call('package','require','msgcat')
            window.tk.call('::msgcat::mclocale','en')
        except tk.TclError: pass
        self.settings = load_settings()
        self.release_repository = self.settings.get('release_repository', default_release_repo())
        if not isinstance(self.release_repository, str): self.release_repository = ''
        self.release_status = tk.StringVar(value='Not checked')
        self.release_source = tk.StringVar(value=self.release_repository or 'Not configured')
        self.tools_status = tk.StringVar(value='Not checked')
        try:
            self.app_icon = tk.PhotoImage(file=str(RESOURCE_ROOT / 'assets' / 'icon.png'))
            window.iconphoto(True, self.app_icon)
        except (OSError, tk.TclError): pass
        self.theme = self.settings.get('theme', 'Dark')
        if self.theme not in THEMES: self.theme = 'Dark'
        self.palette = THEMES[self.theme]
        self.recent = [x for x in self.settings.get('recent', []) if isinstance(x, str)][:10] if isinstance(self.settings.get('recent', []), list) else []
        self.text_widgets = []
        self.window.title(f'GitHub Commit GUI {VERSION}')
        window.geometry('1400x900')
        window.minsize(1200, 720)
        self.repo = None
        self.changes = []
        self.selected = set()
        self.review = None
        self.busy = False
        self.auto_running = False
        self.epoch = 0
        self.last_head = None
        self.last_repo = None
        self.last_staged = False
        self.sync_summary = tk.StringVar(value='No repository open')
        self.selection_hint = tk.StringVar(value='Open a repository to begin.')
        self.review_summary = tk.StringVar(value='No review approved')
        self.push_hint = tk.StringVar(value='Open a repository to publish commits.')
        self.change_summary = tk.StringVar(value='No changes')
        self.history_head = None
        self.history_detail_oid = None
        self.auto_enabled = tk.BooleanVar(value=self.settings.get('auto_refresh', True) is not False)
        self.auto_status = tk.StringVar(value='Auto-refresh: on' if self.auto_enabled.get() else 'Auto-refresh: off')
        self.events = queue.Queue()
        self.buttons = []
        self.info = tk.StringVar(value='No repository selected. Open or clone a project on the Repository page.')
        self.repo_name = tk.StringVar(value='No repository selected')
        self.branch_name = tk.StringVar(value='—')
        self.remote_name = tk.StringVar(value='—')
        self.index_status = tk.StringVar(value='—')
        self.search = tk.StringVar()
        self.filter = tk.StringVar(value='All changes')
        self.hidden_only = tk.BooleanVar(value=False)
        self.review_state = tk.StringVar(value='Select files to begin.')
        self.account = Account('unknown', detail='Account has not been checked yet.')
        self.auth = tk.StringVar(value='GitHub: not checked')
        self.auth_detail = tk.StringVar(value=self.account.detail)
        self.author = tk.StringVar(value='Open a repository to read its effective Git identity.')
        self.current_page = 'workspace'
        self.count = tk.StringVar(value='0 selected')
        self.status = tk.StringVar(value='Ready')
        self.init_workspace()
        self.make_ui()
        self._poll_id = window.after(100, self.poll)
        window.protocol('WM_DELETE_WINDOW', self.close)
        self._auto_id = window.after(10000, self.auto_tick)
        if auto_auth:
            self._auth_id = window.after(250, self.startup_auth)
            self._deps_id = window.after(100, self.startup_tools)

    def button(self, parent, label, command, **kwargs):
        b = ttk.Button(parent, text=label, command=command, **kwargs)
        b.pack(side='left', padx=(0, 6), pady=3)
        self.buttons.append(b)
        return b

    def apply_theme(self):
        p = self.palette = THEMES[self.theme]
        self.window.configure(bg=p['bg'])
        st = ttk.Style(self.window); st.theme_use('clam')
        font_family = 'Segoe UI' if os.name == 'nt' else 'DejaVu Sans'
        st.configure('.', font=(font_family, 10), background=p['card'], foreground=p['fg'], bordercolor=p['border'], lightcolor=p['border'], darkcolor=p['border'], troughcolor=p['field'], fieldbackground=p['field'], focuscolor=p['accent'])
        st.configure('TFrame', background=p['bg']); st.configure('Card.TFrame', background=p['card'], borderwidth=1, relief='solid')
        st.configure('Inner.TFrame', background=p['card']); st.configure('Side.TFrame', background=p['side'])
        st.configure('TLabel', background=p['bg'], foreground=p['fg']); st.configure('Card.TLabel', background=p['card']); st.configure('Side.TLabel', background=p['side'])
        st.configure('Muted.TLabel', background=p['bg'], foreground=p['muted'], font=(font_family, 9))
        st.configure('CardMuted.TLabel', background=p['card'], foreground=p['muted'], font=(font_family, 9))
        st.configure('SideMuted.TLabel', background=p['side'], foreground=p['muted'], font=(font_family, 9))
        st.configure('Title.TLabel', background=p['bg'], font=(font_family, 20, 'bold'))
        st.configure('Section.TLabel', background=p['card'], font=(font_family, 12, 'bold'))
        st.configure('Compact.TButton', padding=(8,5))
        st.configure('Compact.TMenubutton', padding=(8,7), background=p['card'], foreground=p['fg'])
        st.configure('Attention.TLabel', background=p['card'], foreground=p['amber'], font=(font_family, 9))
        st.configure('Metric.TLabel', background=p['card'], font=(font_family, 22, 'bold'))
        st.configure('Brand.TLabel', background=p['side'], font=(font_family, 16, 'bold'))
        st.configure('Accent.TLabel', background=p['card'], foreground=p['green'], font=(font_family, 10, 'bold'))
        st.configure('TButton', background=p['card'], foreground=p['fg'], borderwidth=1, padding=(9,7), relief='flat')
        st.map('TButton', background=[('disabled',p['field']),('active',p['selected'])], foreground=[('disabled',p['muted'])])
        st.configure('Primary.TButton', background=p['accent'], foreground='#ffffff', bordercolor=p['accent'], padding=(12,8), font=(font_family,10,'bold'))
        st.map('Primary.TButton', background=[('disabled',p['field']),('active',p['hover'])], foreground=[('disabled',p['muted'])])
        st.configure('Nav.TButton', background=p['side'], anchor='w', padding=(12,11), borderwidth=0)
        st.configure('ActiveNav.TButton', background=p['selected'], anchor='w', padding=(12,11), borderwidth=0)
        st.configure('Treeview', background=p['field'], fieldbackground=p['field'], foreground=p['fg'], rowheight=32, borderwidth=0)
        st.map('Treeview', background=[('selected',p['selected'])], foreground=[('selected',p['fg'])])
        st.configure('Treeview.Heading', background=p['card'], foreground=p['muted'], padding=7, font=(font_family,9,'bold'))
        st.map('Treeview.Heading', background=[('active',p['selected'])])
        st.configure('TNotebook', background=p['card'], borderwidth=0, tabmargins=0)
        st.configure('TNotebook.Tab', padding=(12,7), background=p['field'], foreground=p['muted'])
        st.map('TNotebook.Tab', background=[('selected',p['selected'])], foreground=[('selected',p['fg'])])
        st.configure('TEntry', padding=7, insertcolor=p['fg']); st.configure('TCombobox', padding=6, arrowcolor=p['fg']); st.map('TCombobox', fieldbackground=[('readonly',p['field'])], foreground=[('readonly',p['fg'])])
        st.configure('TCheckbutton', background=p['card']); st.map('TCheckbutton', background=[('active',p['card'])])
        st.configure('TProgressbar', background=p['accent'])
        st.configure('TScrollbar', background=p['border'], troughcolor=p['field'], arrowcolor=p['muted'], bordercolor=p['field'], lightcolor=p['border'], darkcolor=p['border'])
        st.map('TScrollbar',background=[('active',p['selected'])])
        for t in self.text_widgets:
            if t.winfo_exists(): self.style_text(t)
        if hasattr(self, 'workspace_scroll'): self.workspace_scroll.configure(background=p['bg'])
        if hasattr(self, 'selection_menu'):
            self.selection_menu.configure(background=p['card'],foreground=p['fg'],
                                          activebackground=p['selected'],activeforeground=p['fg'])
        if hasattr(self, 'table'):
            self.render_rows()

    def style_text(self, widget):
        p = self.palette
        widget.configure(bg=p['field'], fg=p['fg'], insertbackground=p['fg'], selectbackground=p['selected'], selectforeground=p['fg'], relief='flat', bd=0, padx=10, pady=8, highlightthickness=1, highlightbackground=p['border'], highlightcolor=p['accent'])
        widget.tag_configure('added', foreground=p['green']); widget.tag_configure('removed', foreground=p['red']); widget.tag_configure('hunk', foreground=p['amber'])

    def card(self, parent, title, caption=None):
        panel = ttk.Frame(parent, style='Card.TFrame', padding=14)
        ttk.Label(panel, text=title, style='Section.TLabel').pack(anchor='w', pady=(0,4))
        if caption: ttk.Label(panel, text=caption, style='CardMuted.TLabel', wraplength=850).pack(anchor='w', pady=(0,10))
        return panel

    def make_ui(self):
        self.apply_theme()
        sidebar = ttk.Frame(self.window, style='Side.TFrame', padding=18, width=212); sidebar.pack(side='left', fill='y'); sidebar.pack_propagate(False)
        ttk.Label(sidebar, text='◈  GitHub', style='Brand.TLabel').pack(anchor='w', pady=(8,0))
        ttk.Label(sidebar, text='    COMMIT GUI', style='SideMuted.TLabel').pack(anchor='w', pady=(0,30))
        self.nav = {}; self.pages = {}
        for key,label in [('workspace','▤   Workspace'),('repositories','▱   Repository'),('history','◷   Commit history'),('account','♙   GitHub account'),('settings','⚙   Settings'),('logs','≡   Activity log')]:
            b = ttk.Button(sidebar, text=label, style='Nav.TButton', command=lambda k=key: self.navigate(k)); b.pack(fill='x', pady=4); self.nav[key]=b
        ttk.Label(sidebar, text='REPOSITORY', style='SideMuted.TLabel').pack(anchor='w', pady=(30,7))
        ttk.Label(sidebar, textvariable=self.repo_name, style='Side.TLabel', wraplength=175).pack(anchor='w')
        ttk.Label(sidebar, textvariable=self.branch_name, style='SideMuted.TLabel', wraplength=175).pack(anchor='w', pady=6)
        ttk.Label(sidebar, text=f'Version {VERSION}  •  Local app', style='SideMuted.TLabel').pack(side='bottom', anchor='w', pady=8)
        ttk.Label(sidebar, textvariable=self.auth, style='SideMuted.TLabel', wraplength=175).pack(side='bottom', anchor='w', pady=10)
        main = ttk.Frame(self.window, padding=(22,16)); main.pack(fill='both', expand=True)
        header = ttk.Frame(main); header.pack(fill='x', pady=(0,14))
        self.page_title = ttk.Label(header, text='Workspace', style='Title.TLabel'); self.page_title.pack(side='left')
        refresh_btn=ttk.Button(header,text='↻  Refresh',command=self.refresh); refresh_btn.pack(side='right'); self.buttons.append(refresh_btn)
        self.refresh_btn = refresh_btn; refresh_btn.configure(command=self.refresh_page)
        self.statusbar = ttk.Frame(main); self.statusbar.pack(side='bottom', fill='x', pady=(12,0))
        ttk.Label(self.statusbar, textvariable=self.status, style='Muted.TLabel').pack(side='left')
        ttk.Label(self.statusbar,textvariable=self.auto_status,style='Muted.TLabel').pack(side='right',padx=12)
        self.progress = ttk.Progressbar(self.statusbar, mode='indeterminate', length=125); self.progress.pack(side='right'); self.progress.pack_forget()
        self.page_host = ttk.Frame(main); self.page_host.pack(fill='both', expand=True)
        for k in ('workspace','repositories','history','account','settings','logs'):
            self.pages[k] = ttk.Frame(self.page_host)
        self.make_workspace(self.pages['workspace'])
        self.make_repositories(self.pages['repositories']); self.make_history(self.pages['history']); self.make_account(self.pages['account']); self.make_settings(self.pages['settings']); self.make_logs(self.pages['logs'])
        self.commit_btn.state(['disabled']); self.navigate('repositories')
        self.invalidate(); self.render_rows(); self.update_account_buttons(); self.update_workflow_buttons()

    def navigate(self, key):
        if self.busy and key != 'logs': return
        if key != self.current_page: self.epoch += 1
        self.current_page = key
        for page in self.pages.values(): page.pack_forget()
        self.pages[key].pack(fill='both',expand=True)
        for k,b in self.nav.items(): b.configure(style='ActiveNav.TButton' if k==key else 'Nav.TButton')
        self.page_title.configure(text={'workspace':'Workspace','repositories':'Repository','history':'Commit history','account':'GitHub account','settings':'Settings','logs':'Activity log'}[key])
        if key in ('workspace','repositories','history'):
            self.refresh_btn.pack(side='right')
        else:
            self.refresh_btn.pack_forget()
        if key=='workspace' and not self.workspace_layout_done:
            self.window.update_idletasks()
            self.workspace_pane.sashpos(0, int(self.workspace_pane.winfo_width()*0.60)); self.workspace_layout_done=True
        if key=='history' and self.repo: self.load_history()

    def refresh_page(self):
        if self.current_page == 'history':
            if self.repo: self.load_history()
        elif self.current_page in ('workspace','repositories') and self.repo: self.refresh()

    def make_repositories(self, parent):
        a=self.card(parent,'Open or create repository','Select a local project, clone from GitHub or initialize a new root folder.'); a.pack(fill='x',pady=(0,12))
        bar=ttk.Frame(a,style='Inner.TFrame'); bar.pack(fill='x')
        self.button(bar,'Open root folder',self.open_repo,style='Primary.TButton')
        self.button(bar,'GitHub repositories',self.browse_github)
        self.button(bar,'Clone by URL',self.clone)
        self.button(bar,'Recent',self.open_recent)
        self.button(bar,'Initialize',self.init_repo)
        ttk.Label(a,textvariable=self.info,style='CardMuted.TLabel',wraplength=950).pack(anchor='w',pady=(10,0))
        b=self.card(parent,'Remote','Fetch updates remote references only. Update changes local files using fast-forward only.'); b.pack(fill='x',pady=(0,12))
        bar=ttk.Frame(b,style='Inner.TFrame'); bar.pack(fill='x')
        self.origin_btn=self.button(bar,'Connect origin',self.connect_origin)
        self.fetch_btn=self.button(bar,'Fetch origin',self.fetch_origin)
        self.update_btn=self.button(bar,'Update from origin',self.update_origin)
        c=self.card(parent,'Branches','Switching or creating a branch requires a clean working tree.'); c.pack(fill='x',pady=(0,12))
        bar=ttk.Frame(c,style='Inner.TFrame'); bar.pack(fill='x')
        self.switch_btn=self.button(bar,'Switch branch',self.choose_branch)
        self.new_branch_btn=self.button(bar,'New branch',self.new_branch)

    def make_history(self,parent):
        panel=self.card(parent,'Local commit history','The latest 100 commits on the current branch. Read-only.'); panel.pack(fill='both',expand=True)
        self.history_table=ttk.Treeview(panel,columns=('hash','date','author','subject'),show='headings',height=12)
        for k,l,w in [('hash','Commit',100),('date','Date',110),('author','Author',160),('subject','Message',470)]:
            self.history_table.heading(k,text=l); self.history_table.column(k,width=w,stretch=k=='subject')
        self.history_table.pack(fill='both',expand=True,pady=8); self.history_table.bind('<<TreeviewSelect>>',self.show_commit)
        self.history_text=tk.Text(panel,height=8,font='TkFixedFont',state='disabled'); self.text_widgets.append(self.history_text); self.style_text(self.history_text); self.history_text.pack(fill='both',expand=True)

    def make_account(self,parent):
        a=self.card(parent,'GitHub sign-in','Existing CLI, HTTPS or SSH authentication is checked at startup. The app does not store tokens.'); a.pack(fill='x',pady=(0,12))
        ttk.Label(a,textvariable=self.auth,style='Section.TLabel').pack(anchor='w',pady=(4,4))
        ttk.Label(a,textvariable=self.auth_detail,style='CardMuted.TLabel',wraplength=950).pack(anchor='w',pady=(0,8))
        bar=ttk.Frame(a,style='Inner.TFrame'); bar.pack(fill='x')
        self.login_btn=self.button(bar,'Sign in',self.login,style='Primary.TButton')
        self.logout_btn=self.button(bar,'Sign out',self.logout)
        self.button(bar,'Check account',self.auth_status)
        self.setup_btn=self.button(bar,'Connect Git HTTPS',self.setup_git)
        self.logout_btn.state(['disabled']); self.setup_btn.state(['disabled'])
        b=self.card(parent,'Local Git identity','Git author name and email are not GitHub authentication.'); b.pack(fill='x',pady=(0,12))
        ttk.Label(b,textvariable=self.author,style='Card.TLabel',wraplength=950).pack(anchor='w',pady=5)
        bar=ttk.Frame(b,style='Inner.TFrame'); bar.pack(fill='x')
        self.identity_btn=self.button(bar,'Set repository identity…',self.configure_identity)
        c=self.card(parent,'SSH and other authentication methods','SSH keys, browser sessions, environment tokens and repository-specific credentials are managed separately.'); c.pack(fill='x')
        ttk.Label(c,text='Signing out affects system GitHub CLI or verified HTTPS credentials. SSH keys are never removed.\nThe HTTPS account may differ from the identity used for SSH pushes.',style='CardMuted.TLabel',wraplength=950).pack(anchor='w')

    def make_settings(self,parent):
        c=self.card(parent,'Appearance','Three themes with the same layout. Theme selection is saved locally.'); c.configure(padding=10); c.pack(fill='x',pady=(0,8))
        bar=ttk.Frame(c,style='Inner.TFrame'); bar.pack(fill='x')
        for theme in THEMES: ttk.Button(bar,text=theme,command=lambda t=theme:self.set_theme(t)).pack(side='left',padx=(0,8))
        r=self.card(parent,'Automatic refresh','Refresh local Git status every 10 seconds. No automatic fetch, pull, commit or push.'); r.configure(padding=10); r.pack(fill='x',pady=(0,8))
        ttk.Checkbutton(r,text='Enable auto-refresh',variable=self.auto_enabled,command=self.toggle_auto).pack(anchor='w')
        ttk.Label(r,textvariable=self.auto_status,style='CardMuted.TLabel').pack(anchor='w',pady=4)
        deps=self.card(parent,'System dependencies','Git is required for repositories. GitHub CLI enables sign-in and repository browsing. SSH is optional.'); deps.configure(padding=10); deps.pack(fill='x',pady=(0,8))
        ttk.Label(deps,textvariable=self.tools_status,style='CardMuted.TLabel',wraplength=950).pack(anchor='w',pady=4)
        bar=ttk.Frame(deps,style='Inner.TFrame'); bar.pack(fill='x')
        self.button(bar,'Check dependencies',self.check_tools)
        self.button(bar,'Install Git',lambda: self.dependency_help('git'))
        self.button(bar,'Install GitHub CLI',lambda: self.dependency_help('gh'))
        d=self.card(parent,'Application updates',f'GitHub Commit GUI {VERSION}  •  Windows / Linux. Checks use public GitHub Releases; no automatic download or installation.'); d.configure(padding=10); d.pack(fill='x')
        ttk.Label(d,textvariable=self.release_source,style='Card.TLabel').pack(anchor='w')
        ttk.Label(d,textvariable=self.release_status,style='CardMuted.TLabel',wraplength=950).pack(anchor='w',pady=4)
        bar=ttk.Frame(d,style='Inner.TFrame'); bar.pack(fill='x')
        self.button(bar,'Configure release source',self.configure_release)
        self.button(bar,'Check for updates',self.check_updates)

    def startup_tools(self):
        if self.busy:
            self._deps_id=self.window.after(400,self.startup_tools); return
        self.check_tools(startup=True)

    def check_tools(self,startup=False):
        if self.busy: return
        def finish(report):
            self.tools_status.set('  |  '.join(f'{name}: {detail}' for name,(detail,_) in report.items()))
            if startup and not report['git'][1]:
                self.navigate('settings')
                messagebox.showwarning('Git is missing','Install Git using Settings. Restart the application after installation to reload PATH.',parent=self.window)
        self.task('Checking dependencies…',tool_report,finish)

    def dependency_help(self,name):
        command = ('winget install --id Git.Git -e' if name=='git' else 'winget install --id GitHub.cli -e') if os.name=='nt' else ('sudo apt install git' if name=='git' else 'sudo apt install gh')
        if messagebox.askyesno('Install dependency',f'Run in a terminal (Windows: PowerShell; Linux: Debian/Ubuntu/Mint):\n\n{command}\n\nRestart this app after installation. Open the official download page?',parent=self.window):
            open_url(DOWNLOADS[name])

    def configure_release(self):
        value=simpledialog.askstring('Release source','Public GitHub repository (owner/repository):',initialvalue=self.release_repository,parent=self.window)
        if value is None: return
        try: self.release_repository=release_repo(value) if value.strip() else ''
        except ValueError as exc:
            messagebox.showerror('Release source',str(exc),parent=self.window); return
        self.release_source.set(self.release_repository or 'Not configured'); self.release_status.set('Not checked'); self.persist()

    def check_updates(self):
        if not self.release_repository:
            self.configure_release()
        if not self.release_repository or self.busy: return
        source=self.release_repository
        def finish(result):
            tag,newer,url=result
            self.release_status.set(f'New release: {tag}' if newer else f'No newer stable release (latest: {tag}).')
            if newer and messagebox.askyesno('Update available',f'{tag} is available from {source}. Open the release page?',parent=self.window): open_url(url)
        self.task('Checking public releases…',lambda:check_release(source),finish,lambda:self.release_status.set('Could not check releases. Verify the source and network.'))

    def make_logs(self,parent):
        panel=self.card(parent,'Activity log','Git output and errors. The in-memory log may contain local paths and temporary sign-in codes.'); panel.pack(fill='both',expand=True)
        bar=ttk.Frame(panel,style='Inner.TFrame'); bar.pack(fill='x')
        self.button(bar,'Clear log',lambda:self.set_text(self.log,''))
        self.login_link=ttk.Button(bar,text='Open GitHub sign-in page',command=lambda:open_url('https://github.com/login/device'))
        frame=ttk.Frame(panel,style='Inner.TFrame'); frame.pack(fill='both',expand=True,pady=(8,0))
        self.log=tk.Text(frame,wrap='none',font='TkFixedFont',state='disabled'); self.text_widgets.append(self.log); self.style_text(self.log)
        y=ttk.Scrollbar(frame,orient='vertical',command=self.log.yview); x=ttk.Scrollbar(frame,orient='horizontal',command=self.log.xview)
        self.log.configure(yscrollcommand=y.set,xscrollcommand=x.set)
        frame.rowconfigure(0,weight=1); frame.columnconfigure(0,weight=1)
        self.log.grid(row=0,column=0,sticky='nsew'); y.grid(row=0,column=1,sticky='ns'); x.grid(row=1,column=0,sticky='ew')

    def set_theme(self, theme):
        if self.busy: return
        self.theme=theme; self.apply_theme(); self.persist()

    def persist(self):
        try: save_settings({'theme':self.theme,'recent':self.recent,'auto_refresh':self.auto_enabled.get(),'folder_view':self.folder_view.get(),'release_repository':self.release_repository})
        except OSError as exc: self.status.set('Could not save settings: '+str(exc))

    def open_recent(self):
        if not self.recent: messagebox.showinfo('Recent','No recent projects.',parent=self.window); return
        self.select_dialog('Recent repositories',self.recent,self.load_repo)

    def select_dialog(self,title,items,callback):
        dlg=tk.Toplevel(self.window); dlg.configure(bg=self.palette['bg']); dlg.title(title); dlg.geometry('760x480'); dlg.transient(self.window); dlg.grab_set()
        panel=self.card(dlg,title); panel.pack(fill='both',expand=True,padx=12,pady=12)
        listframe=ttk.Frame(panel,style='Inner.TFrame'); listframe.pack(fill='both',expand=True,pady=8)
        tree=ttk.Treeview(listframe,show='tree',selectmode='browse'); tree.pack(side='left',fill='both',expand=True)
        scroll=ttk.Scrollbar(listframe,orient='vertical',command=tree.yview); scroll.pack(side='right',fill='y'); tree.configure(yscrollcommand=scroll.set)
        for i,item in enumerate(items): tree.insert('','end',iid=str(i),text=item)
        def choose():
            if not tree.selection(): return
            item=items[int(tree.selection()[0])]; dlg.destroy(); callback(item)
        tree.bind('<Double-1>',lambda e:choose()); ttk.Button(panel,text='Select',command=choose,style='Primary.TButton').pack(side='left'); ttk.Button(panel,text='Cancel',command=dlg.destroy).pack(side='right')

    def browse_github(self):
        def action():
            self.gh()
            env=dict(os.environ,GH_HOST='github.com',GH_PROMPT_DISABLED='1')
            owner=clean_text(run(['gh','api','--hostname','github.com','user','--jq','.login'],env=env).stdout).strip()
            data=json.loads(run(['gh','repo','list',owner,'--limit','100','--json','nameWithOwner,isPrivate'],env=env).stdout)
            return [x['nameWithOwner'] for x in data]
        def finish(items):
            if not items: messagebox.showinfo('GitHub','No owned repositories found.',parent=self.window); return
            self.select_dialog('GitHub repositories (up to 100 owned)',items,lambda name:self.clone_url('https://github.com/'+name+'.git'))
        self.task('Loading GitHub repositories…',action,finish)

    def apply_history(self,head,items):
        self.history_head=head
        selected=self.history_table.selection()
        old=self.history_table.get_children()
        new=tuple(x[0] for x in items)
        if old==new: return
        self.history_table.delete(*old)
        for oid,short,author,date,subject in items:
            self.history_table.insert('','end',iid=oid,values=(short,date,author,subject))
        if selected and selected[0] in new:
            self.history_table.selection_set(selected[0]); self.history_table.see(selected[0])
        else:
            self.history_detail_oid=None
            self.set_text(self.history_text,'Select a commit for details.' if items else 'No commits yet.')

    def load_history(self):
        if not self.require_repo(): return
        repo=self.repo
        self.task('Loading commit history…',lambda:(repo.head(),repo.history()),lambda result:self.apply_history(*result))

    def show_commit(self,event=None):
        if self.busy or not self.repo or not self.history_table.selection(): return
        oid=self.history_table.selection()[0]
        if oid==self.history_detail_oid: return
        repo=self.repo
        def finish(value):
            if self.repo is repo and self.history_table.selection()==(oid,):
                self.history_detail_oid=oid; self.set_text(self.history_text,value)
        self.task('Loading commit…',lambda:repo.commit_details(oid),finish)

    def fetch_origin(self):
        if not self.require_repo(): return
        repo,review=self.repo,self.review
        def action():
            repo.fetch(self.line); return repo.snapshot(review)
        self.task('Fetching origin…',action,lambda snap:(self.apply_snapshot(snap),self.navigate('repositories')),show_log=True)

    def update_origin(self):
        if not self.require_repo(): return
        repo=self.repo
        def confirm(target):
            if not target.count:
                messagebox.showinfo('Update','Already up to date.',parent=self.window); self.refresh(); return
            if not self.remote_dialog(target,'Update from origin','Incoming commits. Fast-forward only; no merge or rebase.'): return
            self.invalidate()
            self.task('Updating from origin…',lambda:repo.update(target,self.line),self.finish_remote,self.refresh,True)
        self.task('Checking incoming commits…',repo.update_target,confirm)

    def choose_branch(self):
        if not self.require_repo(): return
        self.task('Loading branches…',self.repo.branches,lambda items:self.select_dialog('Local branches',items,lambda b:self.change_branch(b,False)) if items else messagebox.showinfo('Branch','No local commit yet.',parent=self.window))

    def new_branch(self):
        if not self.require_repo(): return
        branch=simpledialog.askstring('New branch','Name of new local branch:',parent=self.window)
        if branch: self.change_branch(branch.strip(),True)

    def change_branch(self,branch,create):
        if not messagebox.askyesno('Branch',f'{"Create and switch to" if create else "Switch to"} {branch}? The working tree must be clean.',parent=self.window): return
        if not self.confirm_discard_draft(): return
        def action():
            self.repo.switch_branch(branch,create); return self.repo.snapshot()
        self.task('Switching branch…',action,self.reset_repository)


    def readonly_text(self, parent):
        frame = ttk.Frame(parent,style='Inner.TFrame'); frame.pack(fill='both',expand=True)
        t = tk.Text(frame, wrap='none', height=4, font='TkFixedFont', state='disabled'); self.text_widgets.append(t); self.style_text(t)
        y = ttk.Scrollbar(frame, orient='vertical', command=t.yview); x = ttk.Scrollbar(frame, orient='horizontal', command=t.xview)
        t.configure(yscrollcommand=y.set, xscrollcommand=x.set)
        frame.rowconfigure(0, weight=1); frame.columnconfigure(0, weight=1)
        t.grid(row=0, column=0, sticky='nsew'); y.grid(row=0, column=1, sticky='ns'); x.grid(row=1, column=0, sticky='ew')
        return t

    def set_text(self, widget, text, append=False):
        widget.configure(state='normal')
        if not append: widget.delete('1.0', 'end')
        widget.insert('end', text)
        if append: widget.see('end')
        widget.configure(state='disabled')

    def color_diff(self, widget, text):
        for i,line in enumerate(text.splitlines(),1):
            tag = 'added' if line.startswith('+') and not line.startswith('+++') else 'removed' if line.startswith('-') and not line.startswith('---') else 'hunk' if line.startswith('@@') else None
            if tag: widget.tag_add(tag,f'{i}.0',f'{i}.end')

    def line(self, text):
        self.events.put(('line', f'[{datetime.now():%H:%M:%S}] {safe_output(text)}'))

    def task(self, title, action, callback=None, error_callback=None, show_log=False):
        if self.busy: return
        self.epoch += 1
        self.busy = True; self.status.set(title); self.progress.pack(side='right'); self.progress.start(12)
        for b in self.buttons: b.state(['disabled'])
        self.message.configure(state='disabled')
        self.update_workflow_buttons()
        if show_log:
            self.navigate('logs'); self.set_text(self.log, '\n' + title + '\n', True)
        def worker():
            try:
                result = action()
                self.events.put(('done', result, callback))
            except Exception as exc:
                self.events.put(('error', safe_output(str(exc)), error_callback))
        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == 'ui':
                    event[1](event[2], event[3]); continue
                if event[0] == 'auto':
                    self.finish_auto(*event[1:]); continue
                if event[0] == 'browser':
                    try:
                        threading.Thread(target=open_url, args=('https://github.com/login/device',), kwargs={'new': 2}, daemon=True).start()
                    except Exception:
                        pass
                    continue
                if event[0] == 'line':
                    self.set_text(self.log, event[1] + '\n', True)
                    continue
                self.busy = False; self.progress.stop(); self.progress.pack_forget(); self.login_link.pack_forget()
                for b in self.buttons: b.state(['!disabled'])
                self.message.configure(state='normal')
                if event[0] == 'error':
                    self.status.set('Error – see log')
                    self.set_text(self.log, event[1] + '\n', True)
                    if self.current_page != 'workspace': self.navigate('logs')
                    messagebox.showerror('GitHub Commit GUI', event[1], parent=self.window)
                    if event[2]: event[2]()
                else:
                    self.status.set('Ready')
                    if event[2]: event[2](event[1])
                if self.busy or self.review is None: self.commit_btn.state(['disabled'])
                self.update_account_buttons(); self.update_workflow_buttons()
                if not self.busy and self.current_page=='history' and event[0]=='done': self.show_commit()
        except queue.Empty:
            pass
        self._poll_id = self.window.after(100, self.poll)

    def close(self):
        if self.busy:
            messagebox.showinfo('Operation in progress', 'Complete the Git operation before closing the application.', parent=self.window)
            return
        for attr in ('_poll_id','_layout_id','_auth_id','_auto_id','_deps_id','_render_id'):
            try:
                ident=getattr(self,attr)
                if ident is not None: self.window.after_cancel(ident)
            except (tk.TclError,AttributeError): pass
        self.window.destroy()

    def require_repo(self):
        if self.busy: return False
        if self.repo: return True
        messagebox.showinfo('Repository', 'Open a Git root folder first.', parent=self.window)
        return False

    def gh(self):
        if not shutil.which('gh'):
            raise GitError('GitHub CLI (gh) is missing. See the README for installation.')

    def update_account_buttons(self):
        if self.busy: return
        a=self.account
        self.login_btn.state(['disabled'] if a.source in ('cli','environment') and a.verified or env_token() else ['!disabled'])
        self.logout_btn.state(['!disabled'] if a.verified and a.source in ('cli','helper') and not env_token() else ['disabled'])
        self.setup_btn.state(['!disabled'] if a.verified and a.source=='cli' else ['disabled'])
        self.identity_btn.state(['!disabled'] if self.repo else ['disabled'])

    def configure_identity(self):
        if not self.require_repo(): return
        repo=self.repo
        name=simpledialog.askstring('Repository author','Author name for this repository only:',initialvalue=self._identity[0],parent=self.window)
        if name is None: return
        email=simpledialog.askstring('Repository author','Author email (a GitHub noreply address is also accepted):',initialvalue=self._identity[1],parent=self.window)
        if email is None: return
        name,email=name.strip(),email.strip()
        if (not name or not re.fullmatch(r'[^@\s]+@[^@\s]+',email)
                or any(ord(c)<32 or ord(c)==127 or c in '<>' for c in name+email)
                or len(name)>200 or len(email)>254):
            messagebox.showerror('Repository author','Enter a name and a valid author email without line breaks or angle brackets.',parent=self.window); return
        if not messagebox.askyesno('Save repository identity',f'{name} <{email}>\n\nSave this identity for:\n{repo.root}\n\nGlobal Git settings will not change.',parent=self.window): return
        self.invalidate()
        def action():
            repo.git('config','--local','--','user.name',name)
            repo.git('config','--local','--','user.email',email)
            return repo.snapshot()
        self.task('Saving repository identity…',action,self.apply_snapshot,self.refresh)

    def apply_account(self, account):
        self.account=account
        self.auth.set('GitHub: '+ (('SSH: '+account.name if account.source=='ssh' else 'signed in as '+account.name) if account.verified else 'no verified sign-in' if account.source=='none' else 'not verified'))
        self.auth_detail.set(account.detail + (' Environment tokens must be removed outside the app.' if account.source=='environment' else ''))
        self.update_account_buttons()

    def startup_auth(self):
        if self.busy:
            self._auth_id=self.window.after(300,self.startup_auth); return
        self.auth_status()

    def auth_status(self):
        if self.busy: return
        self.auth.set('GitHub: checking…')
        self.task('Checking existing GitHub authentication…', detect_account, self.apply_account,
                  lambda:self.apply_account(Account('unknown',detail='Could not verify the account.')))

    def setup_git(self):
        if self.busy or self.account.source!='cli' or not self.account.verified: return
        if not messagebox.askyesno('Connect Git HTTPS','Use GitHub CLI as the credential helper for github.com? This changes the system Git configuration for GitHub.',parent=self.window): return
        def action():
            self.gh(); stream(['gh','auth','setup-git','--hostname','github.com'],self.line)
            return detect_account()
        self.task('Connecting Git HTTPS…',action,lambda a:(self.apply_account(a),self.navigate('account')),show_log=True)

    def logout(self):
        if self.busy or not self.account.verified or self.account.source not in ('cli','helper') or env_token(): return
        account=self.account
        detail=('GitHub CLI signs out the account system-wide. Depending on the CLI version, OAuth tokens may be revoked and stored HTTPS credentials cleared.' if account.source=='cli' else 'Git will request removal of stored HTTPS credentials for github.com from system credential helpers. The token is not revoked.')
        if not messagebox.askyesno('Sign out of GitHub',f'Sign out {account.name}?\n\n{detail}\nOther Git applications using these credentials may be affected. SSH and browser sessions are unchanged.',parent=self.window): return
        def finish(result):
            self.apply_account(result); self.navigate('account')
            messagebox.showinfo('Sign-out', 'Verification still found an authenticated account: '+result.name if result.verified else 'Sign-out command completed. '+result.detail,parent=self.window)
        self.task('Signing out of GitHub…',lambda:logout_account(account),finish,lambda:self.apply_account(Account('unknown',detail='Could not confirm sign-out. Check the account again.')))

    def login(self):
        if self.busy or env_token() or (self.account.verified and self.account.source in ('cli','environment')): return
        if not messagebox.askokcancel('GitHub sign-in', 'GitHub CLI displays a one-time code in the log. Open the GitHub sign-in page from the activity log if the browser does not open automatically. GitHub CLI will be configured as the HTTPS credential helper for github.com. Continue?', parent=self.window): return
        workflow = messagebox.askyesno('GitHub Actions', 'Grant GitHub CLI workflow permission to push changes under .github/workflows? Choose No if not needed.', parent=self.window)
        def action():
            self.gh()
            args = ['gh', 'auth', 'login', '--hostname', 'github.com', '--git-protocol', 'https', '--web']
            if workflow: args += ['--scopes', 'workflow']
            def auth_line(line):
                self.line(line)
                if 'https://github.com/login/device' in line:
                    self.events.put(('browser',))
            stream(args, auth_line, timeout=300)
            stream(['gh', 'auth', 'setup-git', '--hostname', 'github.com'], self.line)
            return detect_account()
        self.login_link.pack(side='left',padx=6)
        self.task('Signing in to GitHub…', action, lambda result:(self.apply_account(result),self.navigate('account')), lambda: self.apply_account(Account('unknown',detail='Could not verify sign-in.')), True)

    def open_repo(self):
        path = filedialog.askdirectory(title='Select local Git root folder', parent=self.window)
        if path: self.load_repo(path)

    def confirm_discard_draft(self):
        return not self.message.get('1.0','end-1c').strip() or messagebox.askyesno('Uncommitted draft','Opening another repository or switching branches clears the current commit message and selection. Continue?',parent=self.window)

    def load_repo(self, path):
        if not self.confirm_discard_draft(): return
        def action():
            repo = Repository(path)
            return repo, repo.snapshot()
        def finish(result):
            self.repo, info = result
            self.reset_repository(info); self.navigate('workspace')
        self.task('Opening repository…', action, finish)

    def clone(self):
        value = simpledialog.askstring('Clone GitHub repository', 'GitHub repository (HTTPS or SSH):', parent=self.window)
        if not value: return
        self.clone_url(value)

    def clone_url(self,value):
        try: url = github_url(value)
        except GitError as exc:
            messagebox.showerror('Error', str(exc), parent=self.window); return
        parent = filedialog.askdirectory(title='Select destination folder for clone', parent=self.window)
        if not parent: return
        name = url.rsplit('/', 1)[-1].removesuffix('.git')
        if name in ('', '.', '..'):
            messagebox.showerror('Error', 'Invalid repository name.', parent=self.window); return
        target = os.path.join(parent, name)
        if os.path.lexists(target):
            messagebox.showerror('Error', 'Destination already exists. Use Open root folder instead.', parent=self.window); return
        if not self.confirm_discard_draft(): return
        def action():
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') or k in ('GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_ASKPASS', 'GIT_SSL_CAINFO', 'GIT_SSL_CAPATH')}; env['GIT_TERMINAL_PROMPT'] = '0'
            stream(['git', 'clone', '--', url, target], self.line, env=env)
            repo = Repository(target); return repo, repo.snapshot()
        def finish(result):
            self.repo, info = result; self.reset_repository(info); self.navigate('workspace')
        self.task('Cloning repository…', action, finish, show_log=True)

    def init_repo(self):
        path = filedialog.askdirectory(title='Select an existing local project folder to initialize', parent=self.window)
        if not path or not self.confirm_discard_draft(): return
        if not messagebox.askyesno('Initialize Git repository', f'Create a new local Git repository (main) in:\n{path}\n\nNo files will be uploaded. Connect origin to a new empty GitHub repository afterward. Clone instead if GitHub already contains history.', parent=self.window): return
        def action():
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            if os.path.lexists(os.path.join(path, '.git')):
                raise GitError('The folder already contains .git. Use Open root folder.')
            probe = run(['git', 'rev-parse', '--is-inside-work-tree'], path, env, allowed=(0, 128))
            if probe.returncode == 0:
                raise GitError('The folder is already inside a Git repository. Open its root folder instead.')
            run(['git', 'init', '-b', 'main'], path, env)
            repo = Repository(path); return repo, repo.snapshot()
        def finish(result):
            self.repo, info = result; self.reset_repository(info); self.navigate('workspace')
        self.task('Initializing local Git repository…', action, finish)

    def connect_origin(self):
        if not self.require_repo(): return
        value = simpledialog.askstring('Connect origin', 'GitHub repository (HTTPS or SSH). Only when origin is missing:', parent=self.window)
        if not value: return
        try: url = github_url(value)
        except GitError as exc:
            messagebox.showerror('Error', str(exc), parent=self.window); return
        if not messagebox.askyesno('Connect origin', f'Add origin for:\n{self.repo.root}\n\n{url}\n\nExisting origin will not be overwritten.', parent=self.window): return
        repo = self.repo
        def action():
            repo.git('remote', 'add', 'origin', url)
            return repo.snapshot(self.review)
        self.task('Connecting origin…', action, self.apply_snapshot)

    def invalidate(self):
        self.review = None; self.commit_btn.state(['disabled'])
        self.review_summary.set('No review approved')
        if self.status.get()=='Review approved': self.status.set('Review cleared')
        self.review_state.set('Select files and review the exact changes before committing.')

    def reset_repository(self,snapshot):
        self.message.delete('1.0','end')
        self.selected.clear(); self.pending_paths.clear(); self._removed_selection=0; self.invalidate()
        self.history_head=None; self.history_detail_oid=None
        self.history_table.delete(*self.history_table.get_children())
        self.set_text(self.history_text,'Refresh history for the current repository.')
        self.last_repo=None; self.last_head=None
        self.apply_snapshot(snapshot)
        self.render_rows()
        self.recent=[self.repo.root]+[x for x in self.recent if x!=self.repo.root][:9]; self.persist()


    def message_changed(self,event=None):
        if self.message.edit_modified():
            self.message.edit_modified(False)
            self.update_workflow_buttons()


    def toggle_auto(self):
        self.epoch += 1
        self.auto_status.set('Auto-refresh: on' if self.auto_enabled.get() else 'Auto-refresh: off')
        self.persist()

    def auto_tick(self):
        self._auto_id = self.window.after(10000,self.auto_tick)
        if (not self.auto_enabled.get() or self.busy or self.auto_running or not self.repo
                or self.window.grab_current() is not None
                or self.current_page not in ('workspace','repositories','history','account')): return
        repo,epoch,review = self.repo,self.epoch,self.review
        history_needed=self.current_page=='history'
        history_head=self.history_head
        self.auto_running=True
        def worker():
            try:
                result=repo.snapshot(review); error=None
                history=repo.history() if history_needed and result[1]!=history_head else None
            except Exception as exc: result=None; history=None; error=safe_output(str(exc))
            self.events.put(('auto',repo,epoch,review,result,error,history))
        threading.Thread(target=worker,daemon=True).start()

    def finish_auto(self,repo,epoch,review,result,error,history=None):
        self.auto_running=False
        if (not self.auto_enabled.get() or self.busy or self.repo is not repo or self.epoch!=epoch
                or self.review is not review or self.window.grab_current() is not None): return
        if error:
            self.status_available = False
            self.auto_status.set('Auto-refresh unavailable; retrying automatically')
            if self.review:
                self.invalidate(); self.review_state.set('Status unavailable. Review again before committing.')
            self.update_workflow_buttons()
            return
        self.apply_snapshot(result)
        if history is not None and self.current_page=='history': self.apply_history(result[1],history)
        self.auto_status.set('Auto-refresh: '+datetime.now().strftime('%H:%M:%S'))

    def apply_snapshot(self,snapshot):
        info,head,author,valid=snapshot
        branch,remote,changes,staged,sync=info
        old_branch=self.branch_name.get()
        old_changes=self.changes
        old_selected=set(self.selected)
        old_identity=self._identity
        old_staged=self.last_staged
        old_pending=set(self.pending_paths)
        old_removed=self._removed_selection
        same_repo=self.last_repo is self.repo
        self.status_available=True; self._identity=author
        branch_changed=self.last_repo is self.repo and old_branch!=branch
        self.last_head=head; self.last_repo=self.repo; self.last_staged=staged
        self.changes=changes
        if branch_changed:
            self.selected.clear(); self.pending_paths.clear(); self._removed_selection=0
        elif same_repo:
            self.pending_paths.update({c.path for c in changes}-{c.path for c in old_changes})
        self.pending_paths.intersection_update(c.path for c in changes)
        self.selected.intersection_update(c.path for c in changes)
        if same_repo and not branch_changed:
            self._removed_selection += len(old_selected-self.selected)
        self.info.set(f'{self.repo.root}  •  {branch}\nOrigin: {remote}' + ('  •  Staged changes exist' if staged else '')+'  •  '+sync)
        self.repo_name.set(os.path.basename(self.repo.root)); self.branch_name.set(branch); self.remote_name.set(remote)
        self.index_status.set(('Staged changes exist' if staged else 'Index clean')+'  •  '+sync)
        self.sync_summary.set('Sync: '+sync)
        self.author.set(f'Author: {author[0] or "Name missing"} · {author[1] or "Email missing"}')
        if self.review and (not valid or branch_changed or old_identity != author):
            self.invalidate(); self.review_state.set('Changes detected. Review again before committing.')
            self.status.set('Review invalidated by changes')
        if (changes!=old_changes or self.selected!=old_selected or old_staged!=staged
                or old_pending!=self.pending_paths or old_removed!=self._removed_selection or not same_repo):
            self.render_rows()
        if branch_changed and not self.review: self.review_state.set('Branch changed. Select and review files again.')
        self.update_workflow_buttons()

    def refresh(self):
        if self.busy: return
        if self.require_repo():
            repo,review=self.repo,self.review
            self.task('Reading Git status…', lambda:repo.snapshot(review), self.apply_snapshot, self.status_failed)


    def do_commit(self):
        if self.busy or not self.require_repo() or not self.review or not self.status_available: return
        if not all(self._identity):
            messagebox.showwarning('Git identity', 'Set repository identity on the GitHub account page before committing.', parent=self.window); return
        if any(f.severity=='block' for f in self.review.findings): return
        message = self.message.get('1.0', 'end-1c').strip()
        if not message:
            messagebox.showwarning('Commit message', 'Enter a commit message first.', parent=self.window); return
        review,repo = self.review,self.repo
        def finish(output):
            self.set_text(self.log, output + '\n', True)
            self.message.delete('1.0', 'end'); self.selected.difference_update(review.paths); self.render_rows()
            self.navigate('workspace')
            if 'WARNING:' in output: messagebox.showwarning('Commit completed with warning',output[:5000],parent=self.window)
            def refreshed(snapshot):
                self.apply_snapshot(snapshot); self.status.set('Local commit created. Review push when ready.')
            self.task('Refreshing after commit…',repo.snapshot,refreshed,self.status_failed)
        def confirm(snapshot):
            self.apply_snapshot(snapshot)
            if self.review is not review or not snapshot[3]:
                messagebox.showwarning('Review changed','Files, branch, identity or staging changed. Review the current versions again.',parent=self.window)
                return
            omitted={c.path for c in self.changes}-set(review.paths)
            further=[c for c in self.changes if c.path in review.paths and review.mode=='staged' and c.status[1]!=' ']
            context=f'{len(omitted)} other changed file(s) stay outside this commit.'
            if further: context+=f' Further working edits in {len(further)} staged file(s) also stay outside.'
            prompt=(f'Commit {len(review.paths)} reviewed files locally on {review.branch}?\n'
                    f'{self.author.get()}\n\n{message}\n\n{context}\n\nNo automatic push will occur.')
            if not messagebox.askyesno('Confirm commit',prompt,parent=self.window): return
            self.invalidate()
            self.task('Creating local commit…',lambda:repo.commit(review,message),finish,self.refresh)
        self.task('Checking reviewed versions and remaining changes…',lambda:repo.snapshot(review),confirm,self.status_failed)

    def unstage(self):
        if not self.require_repo(): return
        if not messagebox.askyesno('Unstage', 'Unstage ALL changes? Working files will not change. Previously partially staged versions will be removed from the index.', parent=self.window): return
        self.invalidate()
        def action():
            self.repo.unstage(); return self.repo.snapshot()
        self.task('Unstaging…', action, self.apply_snapshot)

    def remote_dialog(self,target,title,description):
        dlg=tk.Toplevel(self.window); dlg.configure(bg=self.palette['bg']); dlg.title(title); self.fit_dialog(dlg,940,660,720,520); dlg.transient(self.window); dlg.grab_set()
        panel=self.card(dlg,title,description); panel.pack(fill='both',expand=True,padx=12,pady=12)
        ttk.Label(panel,text=f'{target.url}\nBranch: {target.branch}  •  {target.count} commits\nLocal: {target.head[:12]}  •  Remote: {target.remote[:12] or "new branch"}',style='Card.TLabel',wraplength=760).pack(anchor='w',pady=8)
        bar=ttk.Frame(panel,style='Inner.TFrame'); bar.pack(side='bottom',fill='x',pady=8)
        checks=ttk.Frame(panel,style='Inner.TFrame'); checks.pack(side='bottom',fill='x',pady=4)
        tabs=ttk.Notebook(panel); tabs.pack(fill='both',expand=True)
        entries=[('Commits (latest 100)',target.commits),('Net file changes',target.files)]
        if title=='Review push': entries.append((f'Safety ({len(target.findings)})',self.findings_text(target.findings)))
        for name,value in entries:
            frame=ttk.Frame(tabs); tabs.add(frame,text=name)
            t=tk.Text(frame,wrap='none',font='TkFixedFont',height=12); self.style_text(t); t.insert('1.0',value); t.configure(state='disabled')
            y=ttk.Scrollbar(frame,orient='vertical',command=t.yview); x=ttk.Scrollbar(frame,orient='horizontal',command=t.xview)
            t.configure(yscrollcommand=y.set,xscrollcommand=x.set)
            frame.rowconfigure(0,weight=1); frame.columnconfigure(0,weight=1)
            t.grid(row=0,column=0,sticky='nsew'); y.grid(row=0,column=1,sticky='ns'); x.grid(row=1,column=0,sticky='ew')
        blocks=[f for f in target.findings if f.severity=='block']
        warnings=[f for f in target.findings if f.severity=='warning']
        acknowledged=tk.BooleanVar(value=not bool(warnings)); approved=[False]
        if blocks:
            ttk.Label(checks,text=f'Push blocked: {len(blocks)} blocking finding(s). Inspect Safety and correct the outgoing history.',
                      style='Attention.TLabel',wraplength=850).pack(anchor='w')
            tabs.select(len(entries)-1)
        elif warnings:
            ttk.Checkbutton(checks,text='I have checked the Safety warnings for all outgoing commits.',variable=acknowledged).pack(anchor='w')
        def yes():
            if blocks or not acknowledged.get(): return
            approved[0]=True; dlg.destroy()
        confirm_btn=ttk.Button(bar,text='Confirm push' if title=='Review push' else 'Confirm update',style='Primary.TButton',command=yes)
        confirm_btn.pack(side='left')
        def gate(*_): confirm_btn.state(['!disabled'] if not blocks and acknowledged.get() else ['disabled'])
        acknowledged.trace_add('write',gate); gate()
        ttk.Button(bar,text='Cancel',command=dlg.destroy).pack(side='right')
        dlg.bind('<Escape>',lambda e:dlg.destroy())
        self.window.wait_window(dlg)
        return approved[0]

    def finish_remote(self,warning):
        self.navigate('workspace')
        if warning:
            self.line(warning); messagebox.showwarning('Remote operation completed',warning,parent=self.window)
        else: messagebox.showinfo('Remote operation completed','Git reported success.',parent=self.window)
        self.refresh()

    def do_push(self):
        if not self.require_repo(): return
        repo=self.repo
        def confirm(target):
            if not target.count:
                messagebox.showinfo('Push','Nothing to push.',parent=self.window); self.refresh(); return
            if not self.remote_dialog(target,'Review push','All outgoing commits will be published, not just the latest. Older commits may contain data absent from the net diff. No force push.'): return
            def finish(warning):
                if warning:
                    self.line(warning); messagebox.showwarning('Push completed with warning',warning,parent=self.window)
                def refreshed(snapshot):
                    self.apply_snapshot(snapshot); self.status.set('Push completed.' if not warning else 'Push completed with warning. See Activity log.')
                approved=self.review
                self.task('Refreshing after push…',lambda:repo.snapshot(approved),refreshed)
            self.task('Pushing to GitHub…',lambda:repo.push(target,self.line),finish,self.refresh)
        self.task('Checking push target…',repo.push_target,confirm)


if __name__ == '__main__':
    import sys
    root = tk.Tk()
    prepare_external_processes()
    app = App(root, auto_auth='--smoke-test' not in sys.argv)
    if '--smoke-test' in sys.argv:
        root.update_idletasks()
        # Exercise all page construction without network or changing user repos.
        for page in app.pages: app.navigate(page)
        root.update_idletasks()
        if not run(['git','--version']).stdout.startswith(b'git version'):
            raise GitError('Bundled smoke test could not execute Git.')
        app.close()
    else:
        root.mainloop()
