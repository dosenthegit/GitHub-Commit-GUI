"""Workspace UI: explicit path inclusion, immutable reviews and clear scope."""
import os
import re
import threading
import time
from datetime import datetime
from pathlib import PurePosixPath
import tkinter as tk
from tkinter import ttk, messagebox

from git_backend import (Change, display_path, change_kind, sensitive_path, safe_output,
                         operation, GitCancelled, is_github_remote)
from workspace import (FILTERS, CONFLICTS, has_staged, has_unstaged, filtered_changes,
                       grouped_rows, check_state, selection_totals, change_selection,
                       status_label, workspace_status)


# These are application-owned titles, never Git output or user content. Routine
# snapshot checks must not replace the outcome of an actual commit or push.
STATUS_CHECK_TASKS = frozenset(('Reading Git status…', 'Refreshing after commit…',
                                'Refreshing after push…'))
WORKSPACE_FAILURES = {
    'Preparing exact review and safety checks…': 'Review could not be prepared',
    'Preparing exact review…': 'Review could not be prepared',
    'Preparing commit and safety checks…': 'Commit preparation did not complete',
    'Preparing commit…': 'Commit preparation did not complete',
    'Checking reviewed versions and remaining changes…': 'Commit check did not complete',
    'Creating local commit…': 'Commit did not complete; check Activity log',
    'Checking push target…': 'Push check did not complete',
    'Pushing to GitHub…': 'Push did not complete; check Activity log',
    'Fetching origin…': 'Fetch did not complete',
    'Checking incoming commits…': 'Update check did not complete',
    'Updating from origin…': 'Update did not complete; check Activity log',
    'Unstaging…': 'Unstage did not complete',
    'Switching branch…': 'Branch change did not complete',
    'Connecting origin…': 'Origin could not be connected',
    'Saving repository identity…': 'Commit identity could not be saved',
    'Opening repository…': 'Repository could not be opened',
    'Cloning repository…': 'Repository could not be cloned',
    'Initializing local Git repository…': 'Repository could not be initialized',
}


class WorkspaceUI:
    def modal_active(self):
        """Query Tcl directly: native dialogs are not Python widget objects."""
        window = self.window
        if hasattr(window, 'tk'):
            try:
                return bool(window.tk.call('grab', 'current', window._w))
            except tk.TclError:
                return False
        # Lightweight controller hosts can supply the public Tk-compatible API.
        return window.grab_current() is not None

    def init_workspace(self):
        self.folder_view = tk.BooleanVar(value=self.settings.get('folder_view', True) is not False)
        self.exact_review = tk.BooleanVar(value=self.settings.get('exact_review', True) is not False)
        self.safety_checks = tk.BooleanVar(value=self.settings.get('safety_checks', True) is not False)
        self._check_options = self.check_options()
        self.selection_notice = tk.StringVar()
        self.coverage = tk.StringVar()
        self.empty_hint = tk.StringVar()
        self.pending_paths = set()
        self.row_scopes = {}
        self.row_paths = {}
        self.folder_ids = set()
        self._render_id = None
        self._last_checkbox = None
        self._identity = ('', '')
        self.status_available = False
        self._removed_selection = 0
        self._workspace_operation = ''
        self._workspace_activity = None
        self._workspace_action_failed = False
        self._workspace_checked_at = None
        self._workspace_progress_active = False
        self._workspace_modal = False

    def make_workspace(self, outer):
        pane = ttk.Panedwindow(outer, orient='horizontal')
        pane.pack(fill='both', expand=True)
        top = self.card(pane, '1   Choose changes')
        pane.add(top, weight=3)
        ttk.Label(top, textvariable=self.change_summary, style='CardMuted.TLabel').pack(anchor='w', pady=(0, 5))

        filters = ttk.Frame(top, style='Inner.TFrame'); filters.pack(fill='x', pady=(0, 5))
        ttk.Label(filters, text='Search', style='CardMuted.TLabel').pack(side='left', padx=(0, 6))
        self.search_entry = ttk.Entry(filters, textvariable=self.search, width=14)
        self.search_entry.pack(side='left', fill='x', expand=True, padx=(0, 6))
        self.search_entry.bind('<Escape>', lambda e: self.clear_filters())
        ttk.Combobox(filters, textvariable=self.filter, values=FILTERS,
                     state='readonly', width=14).pack(side='left')
        choices = ttk.Frame(top, style='Inner.TFrame'); choices.pack(fill='x', pady=(0, 5))
        ttk.Checkbutton(choices, text='Folder view', variable=self.folder_view).pack(side='left')
        ttk.Checkbutton(choices, text='Hidden files only', variable=self.hidden_only).pack(side='left', padx=8)
        self.clear_filters_btn = ttk.Button(choices, text='Clear filters', command=self.clear_filters, style='Compact.TButton')
        self.clear_filters_btn.pack(side='right')

        toolbar = ttk.Frame(top, style='Inner.TFrame'); toolbar.pack(fill='x', pady=(0, 5))
        self.select_all_btn = self.button(toolbar, 'Include all changes', self.select_all, style='Primary.TButton')
        self.select_visible_btn = self.button(toolbar, 'Include shown', self.select_visible, style='Compact.TButton')
        self.selection_menu_btn = ttk.Menubutton(toolbar, text='Selection ▾', style='Compact.TMenubutton')
        self.selection_menu_btn.pack(side='left', padx=(0, 6), pady=3)
        self.selection_menu = tk.Menu(self.selection_menu_btn, tearoff=False,
                                      background=self.palette['card'], foreground=self.palette['fg'],
                                      activebackground=self.palette['selected'], activeforeground=self.palette['fg'])
        self.selection_menu_btn.configure(menu=self.selection_menu)
        self.selection_menu.add_command(label='Include highlighted rows', command=lambda: self.change_highlighted('include'))
        self.selection_menu.add_command(label='Exclude highlighted rows', command=lambda: self.change_highlighted('exclude'))
        self.selection_menu.add_separator()
        self.selection_menu.add_command(label='Exclude shown files', command=lambda: self.change_shown('exclude'))
        self.selection_menu.add_command(label='Invert shown files', command=lambda: self.change_shown('invert'))
        self.selection_menu.add_separator()
        self.selection_menu.add_command(label='Expand all folders', command=lambda: self.expand_folders(True))
        self.selection_menu.add_command(label='Collapse folders', command=lambda: self.expand_folders(False))
        self.clear_btn = self.button(toolbar, 'Clear all', self.clear_selection, style='Compact.TButton')
        self.selection_hint_label = ttk.Label(top, textvariable=self.selection_hint, style='CardMuted.TLabel', wraplength=540)
        self.selection_hint_label.pack(anchor='w', pady=(0, 4))

        frame = ttk.Frame(top, style='Inner.TFrame'); frame.pack(fill='both', expand=True)
        self.table = ttk.Treeview(frame, columns=('selected', 'status', 'risk'),
                                  show='tree headings', selectmode='extended', height=5)
        self.table.heading('#0', text='Files and folders')
        self.table.column('#0', width=290, minwidth=160, stretch=True)
        for key, label, width in [('selected', 'Include', 64), ('status', 'Change', 125), ('risk', 'Name check', 80)]:
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=width, stretch=False,
                              anchor='center' if key != 'status' else 'w')
        self.table.heading('selected', command=self.toggle_shown)
        sc = ttk.Scrollbar(frame, orient='vertical', command=self.table.yview)
        xs = ttk.Scrollbar(frame, orient='horizontal', command=self.table.xview)
        self.table.configure(yscrollcommand=sc.set, xscrollcommand=xs.set)
        frame.rowconfigure(0, weight=1); frame.columnconfigure(0, weight=1)
        self.table.grid(row=0, column=0, sticky='nsew')
        sc.grid(row=0, column=1, sticky='ns'); xs.grid(row=1, column=0, sticky='ew')
        self.table.bind('<Button-1>', self.click_checkbox)
        self.table.bind('<Double-1>', self.inspect_double)
        self.table.bind('<space>', self.toggle_highlighted)
        self.table.bind('<Return>', self.inspect_highlighted)
        self.table.bind('<Control-a>', self.highlight_all)
        self.table.bind('<Control-A>', self.highlight_all)
        self.table.bind('<<TreeviewSelect>>', lambda e: self.update_selection_controls())
        self.empty_label = ttk.Label(top, textvariable=self.empty_hint, style='CardMuted.TLabel')
        self.empty_label.pack(anchor='w', pady=(4, 0))
        self.count_label = ttk.Label(top, textvariable=self.count, style='Card.TLabel')
        self.count_label.pack(anchor='w', pady=(5, 0))
        self.coverage_label = ttk.Label(top, textvariable=self.coverage, style='CardMuted.TLabel', wraplength=540)
        self.coverage_label.pack(anchor='w', pady=(3, 0))
        self.notice_label = ttk.Label(top, textvariable=self.selection_notice, style='Attention.TLabel', wraplength=540)
        self.notice_label.pack(anchor='w', pady=(3, 0))
        helpbar = ttk.Frame(top, style='Inner.TFrame'); helpbar.pack(fill='x', pady=(4, 0))
        self.workspace_helpbar = helpbar
        self.inspect_btn = self.button(helpbar, 'Inspect file', self.inspect_highlighted, style='Compact.TButton')
        ttk.Label(helpbar, text='Ctrl/Shift: highlight · Space: include · Enter: inspect',
                  style='CardMuted.TLabel', wraplength=350).pack(side='left', padx=4)

        right = ttk.Frame(pane); pane.add(right, weight=2)
        # A long identity/message or a small screen must never hide Publish.
        right.rowconfigure(0, weight=1); right.columnconfigure(0, weight=1)
        canvas = tk.Canvas(right, width=360, highlightthickness=0, borderwidth=0,
                           yscrollincrement=18, background=self.palette['bg'])
        canvas.grid(row=0, column=0, sticky='nsew')
        right_scroll = ttk.Scrollbar(right, orient='vertical', command=canvas.yview)
        right_scroll.grid(row=0, column=1, sticky='ns')
        canvas.configure(yscrollcommand=right_scroll.set)
        content = ttk.Frame(canvas)
        content_window = canvas.create_window((0, 0), window=content, anchor='nw')
        def resize_content(event=None):
            canvas.configure(scrollregion=canvas.bbox('all'))
            if content.winfo_reqheight() > canvas.winfo_height(): right_scroll.grid()
            else: right_scroll.grid_remove()
        content.bind('<Configure>', resize_content)
        def resize_canvas(event):
            canvas.itemconfigure(content_window, width=event.width); resize_content()
        canvas.bind('<Configure>', resize_canvas)
        self.workspace_scroll = canvas
        bottom = self.card(content, '2   Review & commit'); bottom.configure(padding=12)
        bottom.pack(fill='x', pady=(0, 10))
        options = ttk.Frame(bottom, style='Inner.TFrame'); options.pack(fill='x', pady=(2, 5))
        self.exact_review_toggle = ttk.Checkbutton(options, text='Exact review', variable=self.exact_review,
                                                 command=self.checks_changed)
        self.exact_review_toggle.pack(side='left', padx=(0, 16))
        self.safety_checks_toggle = ttk.Checkbutton(options, text='Safety checks', variable=self.safety_checks,
                                                  command=self.checks_changed)
        self.safety_checks_toggle.pack(side='left')
        self.buttons.extend((self.exact_review_toggle, self.safety_checks_toggle))
        self.checks_hint_label = ttk.Label(bottom, style='CardMuted.TLabel', wraplength=350)
        self.checks_hint_label.pack(anchor='w', fill='x', pady=(0, 8))
        self.review_state_label = ttk.Label(bottom, textvariable=self.review_state, style='CardMuted.TLabel', wraplength=350)
        self.review_state_label.pack(anchor='w', pady=(0, 5))
        reviewbar = ttk.Frame(bottom, style='Inner.TFrame'); reviewbar.pack(fill='x')
        self.review_btn = self.button(reviewbar, 'Review selected', self.preview, style='Primary.TButton')
        self.unstage_btn = self.button(reviewbar, 'Unstage all…', self.unstage, style='Compact.TButton')
        self.unstage_btn.pack_forget()
        self.approved_label = ttk.Label(bottom, textvariable=self.review_summary, style='Card.TLabel', wraplength=350)
        self.approved_label.pack(anchor='w', pady=(8, 4))
        self.author_label = ttk.Label(bottom, textvariable=self.author, style='CardMuted.TLabel', wraplength=350)
        self.author_label.pack(anchor='w', pady=(0, 8))
        ttk.Label(bottom, text='Commit message', style='Section.TLabel').pack(anchor='w', pady=(0, 5))
        editor = ttk.Frame(bottom, style='Inner.TFrame'); editor.pack(fill='x', pady=(0, 6))
        self.message = tk.Text(editor, height=4, width=24, wrap='word', undo=True,
                               font=('Segoe UI' if os.name == 'nt' else 'DejaVu Sans', 10))
        self.text_widgets.append(self.message); self.style_text(self.message)
        scroll = ttk.Scrollbar(editor, orient='vertical', command=self.message.yview)
        scroll.pack(side='right', fill='y'); self.message.configure(yscrollcommand=scroll.set)
        self.message.pack(side='left', fill='both', expand=True)
        self.message.bind('<<Modified>>', self.message_changed)
        actions = ttk.Frame(bottom, style='Inner.TFrame'); actions.pack(fill='x')
        self.commit_btn = self.button(actions, 'Commit locally', self.do_commit, style='Primary.TButton')
        ttk.Label(actions, text='No automatic push', style='CardMuted.TLabel').pack(side='left', padx=4)
        publish = self.card(content, '3   Publish'); publish.configure(padding=12); publish.pack(fill='x')
        self.push_hint_label = ttk.Label(publish, textvariable=self.push_hint, style='CardMuted.TLabel', wraplength=350)
        self.push_hint_label.pack(anchor='w', pady=(0, 5))
        pushbar = ttk.Frame(publish, style='Inner.TFrame'); pushbar.pack(fill='x')
        self.push_btn = self.button(pushbar, 'Review push', self.do_push)
        self.make_workspace_status(content)
        self.workspace_pane = pane; self.workspace_layout_done = False
        top.bind('<Configure>', lambda e: self.wrap_labels(e.width - 30, (self.selection_hint_label,
            self.coverage_label, self.notice_label)))
        bottom.bind('<Configure>', lambda e: self.wrap_labels(e.width - 28, (self.review_state_label,
            self.approved_label, self.author_label, self.push_hint_label, self.checks_hint_label)))
        def wheel(event):
            direction = -1 if getattr(event, 'num', None) == 4 or getattr(event, 'delta', 0) > 0 else 1
            if content.winfo_reqheight() > canvas.winfo_height(): canvas.yview_scroll(direction * 3, 'units')
            return 'break'
        def bind_scroll(widget):
            if widget.winfo_class() in ('Text', 'TScrollbar'): return
            widget.bind('<MouseWheel>', wheel, add='+')
            widget.bind('<Button-4>', wheel, add='+'); widget.bind('<Button-5>', wheel, add='+')
            for child in widget.winfo_children(): bind_scroll(child)
        bind_scroll(content); canvas.bind('<MouseWheel>', wheel)
        for var in (self.search, self.filter, self.hidden_only):
            var.trace_add('write', lambda *_: self.schedule_render())
        self.folder_view.trace_add('write', self.view_changed)

    def check_options(self):
        # Older settings and malformed values default to both checks enabled.
        exact = getattr(self, 'exact_review', None)
        safety = getattr(self, 'safety_checks', None)
        return (exact.get() is not False if exact is not None else True,
                safety.get() is not False if safety is not None else True)

    def checks_changed(self):
        previous = getattr(self, '_check_options', (True, True))
        if self.busy or self.modal_active():
            self.exact_review.set(previous[0]); self.safety_checks.set(previous[1])
            return
        current = self.check_options()
        if current == previous: return
        self._check_options = current
        self.epoch += 1
        self.invalidate()
        self.update_workflow_buttons()
        if self.persist() is False:
            self.record_workspace_activity('Options apply to this session; settings could not be saved', 'warning')

    def matching_review(self):
        if self.review and self.review.safety_checked == self.check_options()[1]:
            return self.review
        return None

    def update_check_controls(self):
        exact, safety = self.check_options()
        for name in ('exact_review_toggle', 'safety_checks_toggle'):
            control = getattr(self, name, None)
            if control is not None: control.state(['disabled'] if self.busy else ['!disabled'])
        label = getattr(self, 'checks_hint_label', None)
        if label is not None:
            if exact and safety:
                text = 'Require file review before commit. Safety scans also cover outgoing commits.'
            elif safety:
                text = 'Exact review is optional. Safety checks run before commit and push.'
            elif exact:
                text = 'Safety checks are off. Exact file review is still required.'
            else:
                text = 'Both checks are off. Commit directly after confirming the selected changes.'
            label.configure(text=text, style='CardMuted.TLabel' if exact and safety else 'Attention.TLabel')

    def make_workspace_status(self, parent):
        card = self.workspace_status_card = ttk.Frame(parent, style='Card.TFrame', padding=14)
        card.pack(fill='x', pady=(10, 0))
        heading = ttk.Frame(card, style='Inner.TFrame'); heading.pack(fill='x')
        ttk.Label(heading, text='Workspace status', style='Section.TLabel').pack(side='left')
        self.workspace_badge = ttk.Label(heading, style='WorkspaceNeutralBadge.TLabel')
        self.workspace_badge.pack(side='right', padx=(10, 0))
        self.workspace_headline = ttk.Label(card, style='WorkspaceHeadline.TLabel', wraplength=350)
        self.workspace_headline.pack(anchor='w', fill='x', pady=(14, 5))
        self.workspace_detail = ttk.Label(card, style='CardMuted.TLabel', wraplength=350)
        self.workspace_detail.pack(anchor='w', fill='x')
        # Reserve a thin track so starting an operation does not move the card.
        track = ttk.Frame(card, style='Inner.TFrame', height=4)
        track.pack(fill='x', pady=(12, 12)); track.pack_propagate(False)
        self.workspace_progress = ttk.Progressbar(track, mode='indeterminate',
                                                  style='Workspace.Horizontal.TProgressbar')
        self.workspace_progress.pack(fill='both', expand=True)
        summary = ttk.Frame(card, style='Inner.TFrame'); summary.pack(fill='x')
        summary.columnconfigure(1, weight=1)
        ttk.Label(summary, text='Sync', style='CardMuted.TLabel').grid(row=0, column=0, sticky='nw', padx=(0, 14), pady=(0, 8))
        self.workspace_sync = ttk.Label(summary, style='Card.TLabel', wraplength=260)
        self.workspace_sync.grid(row=0, column=1, sticky='ew', pady=(0, 8))
        ttk.Label(summary, text='Last activity', style='CardMuted.TLabel').grid(row=1, column=0, sticky='nw', padx=(0, 14))
        self.workspace_activity = ttk.Label(summary, style='CardMuted.TLabel', wraplength=260)
        self.workspace_activity.grid(row=1, column=1, sticky='ew')
        self.workspace_checked = ttk.Label(card, style='CardMuted.TLabel', wraplength=350)
        self.workspace_checked.pack(anchor='w', fill='x', pady=(14, 0))
        self.workspace_refresh = ttk.Label(card, style='CardMuted.TLabel', wraplength=350)
        self.workspace_refresh.pack(anchor='w', fill='x', pady=(3, 0))
        card.bind('<Configure>', lambda e: self.wrap_labels(e.width - 30,
            (self.workspace_headline, self.workspace_detail, self.workspace_checked, self.workspace_refresh)))
        summary.bind('<Configure>', lambda e: self.wrap_labels(e.width - 108,
            (self.workspace_sync, self.workspace_activity)))

    def record_workspace_activity(self, text, tone='neutral'):
        """Keep one in-memory outcome; never copy command output into this card."""
        text = display_path(safe_output(text))
        self._workspace_activity = (text[:180], tone, datetime.now())
        self._workspace_action_failed = tone == 'error'
        self.render_workspace_status()

    def workspace_task_started(self, title):
        self._workspace_operation = title
        if title not in STATUS_CHECK_TASKS:
            self._workspace_action_failed = False

    def workspace_task_finished(self, title, failed=False):
        self._workspace_operation = ''
        if failed and title in WORKSPACE_FAILURES:
            self.record_workspace_activity(WORKSPACE_FAILURES[title], 'error')
        else:
            self.render_workspace_status()

    def render_workspace_status(self):
        """Render cached UI state only: no Git calls, file reads or new timers."""
        if not hasattr(self, 'workspace_status_card'): return
        exact, safety = self.check_options()
        approved = self.matching_review()
        state = workspace_status(repository=bool(self.repo), busy=self.busy,
            operation=getattr(self, '_workspace_operation', ''), available=self.status_available,
            branch=self.branch_name.get(), conflicts=any(c.status in CONFLICTS for c in self.changes),
            changes=len(self.changes), included=len(self.active_selection()), staged=self.last_staged,
            reviewed=bool(approved), blocked=bool(safety and approved and any(f.severity == 'block' for f in approved.findings)),
            identity=all(self._identity), message=bool(self.message.get('1.0', 'end-1c').strip()),
            head=bool(self.last_head), remote=self.remote_name.get().startswith(('https://github.com/', 'git@github.com:')),
            sync=self.sync_summary.get(), activity_failed=getattr(self, '_workspace_action_failed', False),
            exact_review=exact, safety_checks=safety)
        self._workspace_status_view = state
        self.workspace_badge.configure(text=state.badge, style=f'Workspace{state.tone.title()}Badge.TLabel')
        self.workspace_headline.configure(text=state.title)
        detail = state.detail
        if self.busy and getattr(self, '_operation_started', None) is not None:
            detail = self.operation_status_text()
        self.workspace_detail.configure(text=detail)
        sync = self.sync_summary.get().removeprefix('Sync: ')
        counts = re.match(r'^(\d+) ahead / (\d+) behind(?:\s|$)', sync)
        if not self.repo: sync = 'Open a repository first'
        elif not self.status_available: sync = 'Unavailable until local status is refreshed'
        elif counts: sync = f'{counts[1]} ahead · {counts[2]} behind (local refs)'
        elif ': not fetched / new branch' in sync: sync = 'Not fetched / new branch (local refs)'
        else: sync = display_path(safe_output(sync))[:160]
        self.workspace_sync.configure(text=sync)
        activity = getattr(self, '_workspace_activity', None)
        if activity:
            text, tone, when = activity
            stamp = when.strftime('%H:%M:%S' if when.date() == datetime.now().date() else '%d %b %H:%M')
            self.workspace_activity.configure(text=f'{stamp} · {text}', style=f'Workspace{tone.title()}.TLabel')
        else:
            self.workspace_activity.configure(text='No actions in this repository yet', style='CardMuted.TLabel')
        checked = getattr(self, '_workspace_checked_at', None)
        if not self.repo: checked_text = 'Local status: waiting for a repository'
        elif not checked: checked_text = 'Local status has not been read yet'
        else:
            stamp = checked.strftime('%H:%M:%S' if checked.date() == datetime.now().date() else '%d %b %H:%M')
            checked_text = ('Local status checked ' if self.status_available else 'Last successful local check ') + stamp
        self.workspace_checked.configure(text=checked_text)
        if not self.auto_enabled.get(): refresh = 'Auto-refresh off · Use Refresh to check local changes'
        elif self.busy or self.modal_active(): refresh = 'Auto-refresh paused during this operation'
        elif self.repo and not self.status_available: refresh = 'Auto-refresh unavailable · Retrying automatically'
        elif not self.repo: refresh = 'Auto-refresh starts when a repository is open'
        else: refresh = 'Auto-refresh on · Local changes only'
        self.workspace_refresh.configure(text=refresh)
        animate = self.busy and self.current_page == 'workspace'
        if animate != getattr(self, '_workspace_progress_active', False):
            if animate: self.workspace_progress.start(12)
            else: self.workspace_progress.stop(); self.workspace_progress.configure(value=0)
            self._workspace_progress_active = animate

    def view_changed(self, *_):
        self.schedule_render(); self.persist()

    @staticmethod
    def wrap_labels(width, labels):
        for label in labels: label.configure(wraplength=max(180, width))

    def fit_dialog(self, dlg, width, height, min_width=700, min_height=450):
        screen_w, screen_h = self.window.winfo_screenwidth(), self.window.winfo_screenheight()
        width, height = min(width, max(500, screen_w - 80)), min(height, max(400, screen_h - 100))
        dlg.geometry(f'{width}x{height}+{max(0,(screen_w-width)//2)}+{max(0,(screen_h-height)//2-20)}')
        dlg.minsize(min(min_width,width), min(min_height,height))

    def schedule_render(self):
        if self._render_id is not None: self.window.after_cancel(self._render_id)
        self._render_id = self.window.after(120, self.flush_render)

    def flush_render(self):
        self._render_id = None
        self.render_rows(); self.update_workflow_buttons()

    def visible_changes(self):
        return filtered_changes(self.changes, self.active_selection(), self.search.get(),
                                self.filter.get(), self.hidden_only.get(), sensitive_path)

    def active_selection(self):
        return {c.path for c in self.changes if has_staged(c)} if self.last_staged else set(self.selected)

    def can_select(self):
        return bool(self.repo and self.status_available and not self.busy and not self.last_staged
                    and not getattr(self, '_tree_rendering', False)
                    and self.branch_name.get() not in ('(detached HEAD)', '—')
                    and not any(c.status in CONFLICTS for c in self.changes))

    def clear_filters(self):
        self.search.set(''); self.filter.set('All changes'); self.hidden_only.set(False)

    def set_selected(self, paths):
        if not self.can_select(): return
        paths = set(paths) & {c.path for c in self.changes}
        self.pending_paths.difference_update(paths)
        self._removed_selection = 0
        if paths == self.selected:
            self.render_rows(); self.update_workflow_buttons(); return
        self.epoch += 1
        self.selected = paths; self.invalidate(); self.render_rows(); self.update_workflow_buttons()

    def select_all(self):
        self.set_selected(c.path for c in self.changes)

    def select_visible(self):
        self.change_shown('include')

    def clear_selection(self):
        self.set_selected(set())

    def change_shown(self, action):
        scope = {c.path for _, c in self.visible_changes()}
        self.set_selected(change_selection(self.selected, scope, action))

    def toggle_shown(self):
        self.change_shown('toggle')

    def highlighted_paths(self):
        return set().union(*(self.row_scopes.get(i, set()) for i in self.table.selection()))

    def change_highlighted(self, action):
        self.set_selected(change_selection(self.selected, self.highlighted_paths(), action))

    def toggle_ids(self, rows):
        scope = set().union(*(self.row_scopes.get(i, set()) for i in rows))
        self.set_selected(change_selection(self.selected, scope, 'toggle'))

    def toggle_highlighted(self, event=None):
        self.change_highlighted('toggle'); return 'break'

    def click_checkbox(self, event):
        if self.table.identify_region(event.x, event.y) != 'cell' or self.table.identify_column(event.x) != '#1': return
        row = self.table.identify_row(event.y)
        if row:
            self._last_checkbox = row
            self.table.focus(row)
            self.toggle_ids((row,))
        return 'break'

    def inspect_double(self, event):
        if self.table.identify_column(event.x) == '#1': return 'break'
        row = self.table.identify_row(event.y)
        if row in self.row_paths:
            self.table.selection_set(row); self.inspect_highlighted(); return 'break'

    def highlight_all(self, event=None):
        if getattr(self, '_tree_rendering', False): return 'break'
        self.table.selection_set(tuple(self.row_scopes)); return 'break'

    def expand_folders(self, expanded):
        for iid in self.folder_ids:
            if self.table.exists(iid): self.table.item(iid, open=expanded or not self.table.parent(iid))

    def render_rows(self):
        if not hasattr(self, 'table'): return
        if self._render_id is not None:
            self.window.after_cancel(self._render_id); self._render_id = None
        pending = getattr(self, '_row_render_id', None)
        if pending is not None:
            self.window.after_cancel(pending); self._row_render_id = None
        if getattr(self, '_tree_rendering', False):
            top, highlighted, focused, opened = self._row_view_state
            highlighted = set(self.table.selection()) or highlighted
            focused = self.table.focus() or focused
            opened = dict(opened, **{i: bool(self.table.item(i, 'open')) for i in self.folder_ids if self.table.exists(i)})
        else:
            top = self.table.yview()[0] if self.table.get_children() else 0
            highlighted = set(self.table.selection()); focused = self.table.focus()
            opened = {i: bool(self.table.item(i, 'open')) for i in self.folder_ids if self.table.exists(i)}
        self._row_view_state = (top, highlighted, focused, opened)
        self._row_generation = getattr(self, '_row_generation', 0) + 1
        generation = self._row_generation
        self.table.delete(*self.table.get_children())
        self.row_scopes = {}; self.row_paths = {}; self.folder_ids = set()
        active = self.active_selection()
        visible = self.visible_changes()
        shown = {c.path for _, c in visible}
        self.table.heading('selected', text='Index' if self.last_staged else 'Include')
        self.table.heading('#0', text='Files and folders' if self.folder_view.get() else 'File path')
        for label, color in [('New','green'), ('Deleted','red'), ('Modified','amber'), ('Conflict','red'), ('Risk','amber')]:
            self.table.tag_configure(label, foreground=self.palette[color])
        self.table.tag_configure('Folder', foreground=self.palette['muted'])
        rows = grouped_rows([c for _, c in visible], self.folder_view.get())
        payload = []
        for row in rows:
            self.row_scopes[row.iid] = row.paths
            checked = check_state(row.paths, active)
            if row.path:
                self.row_paths[row.iid] = row.path
                change = Change(row.status, row.path)
                risk = sensitive_path(row.path)
                label = status_label(change)
                tag = 'Risk' if risk and change_kind(change) != 'Conflict' else change_kind(change)
                attention = 'Check name' if risk else ''
            else:
                self.folder_ids.add(row.iid)
                label = f'{len(row.paths & active)}/{len(row.paths)} included'
                attention = ''; tag = 'Folder'
            payload.append((row, checked, label, attention, tag))
        self._tree_rendering = bool(len(payload) > 400 and hasattr(self.table, 'tk'))
        cursor = [0]
        def insert_chunk():
            if generation != self._row_generation or getattr(self, '_closing', False): return
            self._row_render_id = None
            deadline = time.monotonic() + .008
            count = 0
            while cursor[0] < len(payload):
                row, checked, label, attention, tag = payload[cursor[0]]
                self.table.insert(row.parent, 'end', iid=row.iid, text=display_path(row.label),
                                  values=(checked, label, attention), tags=(tag,),
                                  open=opened.get(row.iid, not row.parent or len(shown) <= 80))
                cursor[0] += 1; count += 1
                if self._tree_rendering and (count >= 160 or time.monotonic() >= deadline): break
            if cursor[0] < len(payload):
                self._row_render_id = self.window.after(1, insert_chunk)
                return
            self._tree_rendering = False
            existing = set(self.row_scopes)
            highlighted_now = set(self.table.selection()) or highlighted
            focused_now = self.table.focus() or focused
            self.table.selection_set(tuple(highlighted_now & existing))
            if focused_now in existing: self.table.focus(focused_now)
            self.table.yview_moveto(top)
            self.update_selection_controls()
        insert_chunk()
        totals = selection_totals(self.changes, active, shown)
        self.count.set(f'{totals["included"]} {"staged" if self.last_staged else "included"}  ·  '
                       f'{totals["excluded"]} not included  ·  {totals["total"]} total changes')
        self.coverage.set(f'{totals["shown"]} shown · {totals["outside_filter"]} included outside these filters.'
                          + (' Further working edits stay outside the staged commit.' if self.last_staged else ''))
        pending = self.pending_paths - active
        notice = f'{len(pending)} newly detected change(s) are not included.' if pending else ''
        if self._removed_selection: notice += f' {self._removed_selection} included path(s) became clean or disappeared.'
        self.selection_notice.set(notice.strip())
        self.empty_hint.set('No matching files. Clear filters to see all changes.' if self.changes and not shown
                            else 'Working tree clean.' if self.repo and not self.changes else '')
        self.change_summary.set(' · '.join(f'{sum(change_kind(c)==kind for c in self.changes)} {name}'
                                  for kind, name in [('New','new'), ('Modified','modified'), ('Deleted','deleted'), ('Conflict','conflicts')]))
        if self.empty_hint.get(): self.empty_label.pack(before=self.count_label, anchor='w', pady=(4, 0))
        else: self.empty_label.pack_forget()
        if notice.strip(): self.notice_label.pack(before=self.workspace_helpbar, anchor='w', pady=(3, 0))
        else: self.notice_label.pack_forget()
        self.update_selection_controls()

    def update_selection_controls(self):
        if not hasattr(self, 'inspect_btn'): return
        can_select = self.can_select()
        shown = {c.path for _, c in self.visible_changes()}
        for button, enabled in ((self.select_all_btn, can_select and bool(self.changes)),
             (self.select_visible_btn, can_select and bool(shown - self.selected)),
             (self.clear_btn, can_select and bool(self.selected))):
            button.state(['!disabled'] if enabled else ['disabled'])
        self.select_all_btn.configure(text=f'Include all ({len(self.changes)})')
        self.select_all_btn.configure(style='Primary.TButton' if can_select and not self.selected else 'Compact.TButton')
        self.selection_menu_btn.state(['!disabled'] if self.repo and not self.busy and not getattr(self, '_tree_rendering', False) else ['disabled'])
        highlight = bool(self.highlighted_paths())
        for index, enabled in ((0, can_select and highlight), (1, can_select and highlight),
                               (3, can_select and bool(shown)), (4, can_select and bool(shown))):
            self.selection_menu.entryconfigure(index, state='normal' if enabled else 'disabled')
        selected_files = [i for i in self.table.selection() if i in self.row_paths]
        self.inspect_btn.state(['!disabled'] if self.repo and not self.busy and len(selected_files) == 1 else ['disabled'])
        filtered = bool(self.search.get() or self.filter.get() not in ('All', 'All changes') or self.hidden_only.get())
        self.clear_filters_btn.state(['!disabled'] if filtered else ['disabled'])

    def update_workflow_buttons(self):
        self.update_check_controls()
        self.render_workspace_status()
        if self.busy:
            if hasattr(self, 'selection_menu_btn'): self.selection_menu_btn.state(['disabled'])
            return
        self.update_selection_controls()
        attached = bool(self.repo and self.branch_name.get() not in ('(detached HEAD)', '—'))
        conflicts = any(c.status in CONFLICTS for c in self.changes)
        ready = bool(attached and self.status_available and not conflicts and self.active_selection())
        exact, safety = self.check_options()
        approved = self.matching_review()
        review_label = 'Review staged' if self.last_staged else 'Review selected'
        self.review_btn.configure(text=review_label if exact else review_label + ' (optional)',
                                  command=lambda: self.preview(staged=self.last_staged),
                                  style='Primary.TButton' if exact and not approved else 'TButton')
        self.review_btn.state(['!disabled'] if ready else ['disabled'])
        has_message = bool(self.message.get('1.0', 'end-1c').strip())
        blocked = safety and approved and any(f.severity == 'block' for f in approved.findings)
        self.commit_btn.state(['!disabled'] if ready and (approved or not exact) and has_message and all(self._identity) and not blocked else ['disabled'])
        self.commit_btn.configure(style='Primary.TButton' if approved or not exact else 'TButton')
        if self.repo and self.last_staged:
            self.unstage_btn.pack(side='left', padx=(0, 6), pady=3)
            self.unstage_btn.state(['!disabled'] if attached and self.status_available and not conflicts else ['disabled'])
            self.selection_hint.set('Staged mode: the existing Git index defines the commit. Unstage explicitly to choose working files.')
        else:
            self.unstage_btn.pack_forget(); self.unstage_btn.state(['disabled'])
            self.selection_hint.set('Include all uses the whole project. Folder boxes and Include shown use the current filters.')
        if not self.repo:
            self.selection_hint.set('Open or clone a project on the Repository page.')
            self.review_state.set('Open a repository to begin.')
        elif not self.status_available:
            self.review_state.set('Status unavailable. Refresh successfully before continuing.')
        elif conflicts:
            self.review_state.set('Conflicts need resolution outside this app. No commit can be created.')
        elif not attached:
            self.review_state.set('Detached HEAD. Switch to a branch on the Repository page.')
        elif approved:
            self.review_state.set('Set repository identity on the GitHub account page.' if not all(self._identity)
                else 'Ready to commit the approved versions.' if has_message else 'Review approved. Enter a commit message.')
        elif not exact and self.active_selection():
            self.review_state.set('Set repository identity on the GitHub account page.' if not all(self._identity)
                else 'Ready to prepare the selected changes for commit.' if has_message
                else 'Enter a commit message for the selected changes.')
        elif self.last_staged:
            self.review_state.set('Review the exact staged versions. Further working edits will stay outside this commit.')
        elif not self.changes:
            self.review_state.set('Working tree clean. Nothing to commit.')
        elif self.review_state.get().startswith(('Changes detected', 'Branch changed')):
            pass
        elif self.selected:
            self.review_state.set(f'{len(self.selected)} included. Review their contents' + (' and safety checks.' if safety else '. Safety checks are off.'))
        else:
            self.review_state.set('Include all changes, folders, or individual files to begin.')
        remote = self.remote_name.get()
        supported = bool(remote and not remote.startswith(('(', '—')))
        self.push_btn.state(['!disabled'] if attached and self.status_available and self.last_head and supported and not conflicts else ['disabled'])
        self.push_btn.configure(style='Primary.TButton' if attached and self.status_available and self.last_head
            and supported and not conflicts and not ready and re.search(r'Sync: [1-9]\d* ahead',self.sync_summary.get()) else 'TButton')
        if not self.repo: hint = 'Open a repository to publish commits.'
        elif not supported: hint = 'Configure a Git origin on the Repository page.'
        elif not attached: hint = 'Switch to a branch before pushing.'
        elif not self.last_head: hint = 'Create the first local commit before pushing.'
        else: hint = 'Check the live destination and every outgoing commit before publishing.'
        self.push_hint.set(hint)
        self.origin_btn.state(['!disabled'] if self.repo and remote == '(no origin configured)' else ['disabled'])
        self.identity_btn.state(['!disabled'] if self.repo else ['disabled'])
        self.fetch_btn.state(['!disabled'] if self.repo and supported else ['disabled'])
        self.update_btn.state(['!disabled'] if attached and self.status_available and self.last_head and supported and not self.changes else ['disabled'])
        self.switch_btn.state(['!disabled'] if self.repo and self.status_available and self.last_head and not self.changes else ['disabled'])
        self.new_branch_btn.state(['!disabled'] if self.repo and self.status_available and self.last_head and not self.changes else ['disabled'])
        release_enabled = bool(getattr(self, 'repo_release_enabled', False))
        can_tag_release = bool(self.repo and release_enabled and self.status_available
                               and attached and self.last_head and is_github_remote(remote)
                               and not self.changes and not self.last_staged)
        release_tag_btn = getattr(self, 'release_tag_btn', None)
        if release_tag_btn is not None:
            release_tag_btn.state(['!disabled'] if can_tag_release else ['disabled'])
            prepare_btn = getattr(self, 'release_prepare_btn', None)
            can_prepare = bool(self.repo and release_enabled and self.status_available
                               and attached and self.last_head and is_github_remote(remote)
                               and not self.changes and not self.last_staged)
            if prepare_btn is not None:
                prepare_btn.state(['!disabled'] if can_prepare else ['disabled'])
            if is_github_remote(remote):
                self.release_card.pack(fill='x')
            else:
                self.release_card.pack_forget()

    def background_read(self, action, callback, cancel_event=None):
        cancel_event = cancel_event or threading.Event()
        if getattr(self, '_closing', False) or getattr(self, '_close_when_idle', False):
            cancel_event.set()
            return cancel_event
        if not hasattr(self, '_background_cancels'): self._background_cancels = set()
        self._background_cancels.add(cancel_event)
        def finish(result, error):
            self._background_cancels.discard(cancel_event)
            if not getattr(self, '_closing', False) and not getattr(self, '_close_when_idle', False):
                callback(result, error)
        def worker():
            try:
                with operation(cancel_event, timeout=60):
                    result, error = action(), None
            except GitCancelled:
                result, error = None, 'Read cancelled.'
            except Exception as exc: result, error = None, safe_output(str(exc))
            self.events.put(('ui', finish, result, error))
        try:
            self.start_worker(worker)
        except Exception as exc:
            self._background_cancels.discard(cancel_event)
            self.events.put(('ui', finish, None, safe_output(str(exc))))
        return cancel_event

    def inspect_highlighted(self, event=None):
        if self.busy or not self.repo: return 'break'
        files = [self.row_paths[i] for i in self.table.selection() if i in self.row_paths]
        if len(files) != 1: return 'break'
        path, repo = files[0], self.repo
        def finish(value):
            dlg = tk.Toplevel(self.window); dlg.configure(bg=self.palette['bg']); dlg.title('Inspect file — ' + display_path(path))
            self.fit_dialog(dlg,1000,680); dlg.transient(self.window); dlg.grab_set()
            title=ttk.Label(dlg, text=display_path(path) + '\nRead-only inspection. This does not change inclusion or staging.',
                      padding=12, wraplength=920)
            title.pack(anchor='w',fill='x')
            title.bind('<Configure>',lambda e:title.configure(wraplength=max(180,e.width-28)))
            text = self.readonly_text(dlg); self.set_text(text, value); self.color_diff(text, value)
            ttk.Button(dlg, text='Close', command=dlg.destroy).pack(anchor='e', padx=12, pady=10)
            dlg.bind('<Escape>', lambda e: dlg.destroy())
        self.task('Reading file changes…', lambda: repo.inspect_file(path), finish)
        return 'break'

    def status_failed(self):
        self.status_available = False
        self.invalidate(); self.update_workflow_buttons()

    def preview(self, staged=False):
        if self.busy or not self.require_repo() or not self.status_available: return
        self.invalidate()
        repo, paths = self.repo, tuple(sorted(self.selected))
        options = self.check_options()
        def action():
            review = (repo.preview_staged(safety_checks=options[1], include_patch=False) if staged
                      else repo.preview(paths, safety_checks=options[1], include_patch=False))
            return review, tuple(repo.changes())
        def finish(result):
            if self.repo is not repo or self.check_options() != options: return
            review, context = result
            if any(f.severity == 'block' for f in review.findings):
                self.record_workspace_activity('Review blocked; check the Safety findings', 'warning')
            self.review_dialog(review, context)
        title = 'Preparing exact review and safety checks…' if options[1] else 'Preparing exact review…'
        self.task(title, action, finish, self.refresh)

    @staticmethod
    def findings_text(findings, checked=True):
        if not checked:
            return ('Safety checks are disabled. Content, credentials and file-size limits were not scanned.\n'
                    'No safety result is available for these versions.\n')
        intro = ('Checks inspect exact Git content locally. They detect a limited set of patterns; '\
                 'they do not verify credentials or guarantee that all secrets were found.\n'
                 'Binary, non-UTF-8, large and incomplete scans require attention. '
                 'Matched source values are omitted from this findings list.\n\n')
        if not findings: return intro + 'No supported secret patterns or other configured warnings detected.\n'
        return intro + '\n\n'.join(f'{f.severity.upper()} · {display_path(f.path)}'
            + (f' · line {f.line}' if f.line else '') + f'\n{f.message}' for f in findings)

    def review_dialog(self, review, context):
        options = self.check_options()
        repo = self.repo
        paths = set(review.paths)
        excluded = tuple(c for c in context if c.path not in paths)
        further = tuple(c for c in context if c.path in paths and review.mode == 'staged' and has_unstaged(c))
        blocks = tuple(f for f in review.findings if f.severity == 'block')
        warnings = tuple(f for f in review.findings if f.severity == 'warning')
        author = getattr(review, 'author', ()) or self._identity
        dlg = tk.Toplevel(self.window); dlg.configure(bg=self.palette['bg'])
        dlg.title('Review changes before commit'); self.fit_dialog(dlg,1120,760,820,580)
        dlg.transient(self.window); dlg.grab_set()
        ttk.Label(dlg, text='Review the exact commit', style='Title.TLabel', padding=(12, 10)).pack(anchor='w')
        detail = (f'Branch: {review.branch}  ·  {len(review.paths)} included  ·  {len(excluded)} not included'
                  + (f'  ·  {len(further)} with further unstaged edits' if further else '')
                  + f'\nAuthor: {author[0] or "Name missing"} <{author[1] or "Email missing"}>  ·  '
                  + ('Existing staged versions' if review.mode == 'staged' else 'Selected working-file versions'))
        detail_label=ttk.Label(dlg, text=detail, padding=(12, 0), wraplength=1040)
        detail_label.pack(anchor='w',fill='x',pady=(0,8))
        detail_label.bind('<Configure>',lambda e:detail_label.configure(wraplength=max(180,e.width-28)))
        bar = ttk.Frame(dlg, padding=(12, 8)); bar.pack(side='bottom', fill='x')
        checks = ttk.Frame(dlg, padding=(12, 5)); checks.pack(side='bottom', fill='x')
        tabs = ttk.Notebook(dlg); tabs.pack(fill='both', expand=True, padx=12)
        files_page = ttk.Frame(tabs); tabs.add(files_page, text=f'Changes ({len(paths)})')
        split = ttk.Panedwindow(files_page, orient='horizontal'); split.pack(fill='both', expand=True)
        file_panel = ttk.Frame(split, padding=(0, 6, 8, 0)); split.add(file_panel, weight=1)
        filter_value = tk.StringVar()
        ttk.Label(file_panel, text='Find an included file', style='Muted.TLabel').pack(anchor='w', pady=(0, 4))
        ttk.Entry(file_panel, textvariable=filter_value).pack(fill='x', pady=(0, 6))
        listframe = ttk.Frame(file_panel); listframe.pack(fill='both', expand=True)
        files = ttk.Treeview(listframe, columns=('path', 'change'), show='headings', selectmode='browse')
        files.heading('path', text='Included file'); files.column('path', width=250, minwidth=140)
        files.heading('change', text='Change'); files.column('change', width=60, minwidth=60, stretch=False)
        scroll = ttk.Scrollbar(listframe, orient='vertical', command=files.yview)
        files.configure(yscrollcommand=scroll.set); scroll.pack(side='right', fill='y')
        files.pack(fill='both', expand=True)
        diff_panel = ttk.Frame(split, padding=(6, 6, 0, 0)); split.add(diff_panel, weight=2)
        file_info = tk.StringVar(value='Select a file to inspect its exact reviewed versions.')
        file_label=ttk.Label(diff_panel,textvariable=file_info,wraplength=650)
        file_label.pack(anchor='w',fill='x',pady=(0,6))
        diff_panel.bind('<Configure>',lambda e:file_label.configure(wraplength=max(180,e.width-14)))
        diff = self.readonly_text(diff_panel)
        rows = {str(i): f for i, f in enumerate(review.files)}
        request = [0]; alive = [True]; reader = {'running': False, 'wanted': None, 'cancel': None}
        list_job = [None]; list_generation = [0]

        def read_latest():
            if reader['running'] or not reader['wanted'] or not alive[0]: return
            item, seq = reader['wanted'], request[0]
            reader['running'] = True
            def finish(value, error):
                reader['running'] = False
                if not alive[0]: return
                if request[0] == seq:
                    self.set_text(diff, error or value)
                    if not error: self.color_diff(diff, value)
                else:
                    read_latest()
            reader['cancel'] = self.background_read(lambda: repo.review_file_patch(review, item.path), finish)

        def choose(event=None):
            if not alive[0] or not files.selection(): return
            item = rows[files.selection()[0]]
            if reader['cancel'] is not None: reader['cancel'].set()
            request[0] += 1; reader['wanted'] = item
            count = 'binary / non-text' if item.binary else f'+{item.additions or 0} / −{item.deletions or 0}'
            file_info.set(f'{display_path(item.path)}\n{count}  ·  {item.size:,} bytes in reviewed version')
            self.set_text(diff, 'Reading the immutable reviewed diff…')
            read_latest()

        def filter_files(*_):
            if not alive[0]: return
            if list_job[0] is not None:
                dlg.after_cancel(list_job[0]); list_job[0] = None
            list_generation[0] += 1
            generation = list_generation[0]
            selected = files.selection(); selected = selected[0] if selected else None
            files.delete(*files.get_children())
            term = filter_value.get().casefold()
            matches = [(iid, f) for iid, f in rows.items() if term in f.path.casefold()]
            cursor = [0]
            def insert_files():
                if not alive[0] or generation != list_generation[0]: return
                list_job[0] = None
                end = min(cursor[0] + 160, len(matches))
                for iid, f in matches[cursor[0]:end]:
                    files.insert('', 'end', iid=iid, values=(display_path(f.path), f.status))
                cursor[0] = end
                if end < len(matches):
                    list_job[0] = dlg.after(1, insert_files); return
                available = files.get_children()
                live = files.selection()
                if live and live[0] in available: pass
                elif selected in available: files.selection_set(selected)
                elif available: files.selection_set(available[0])
                else:
                    request[0] += 1; reader['wanted'] = None
                    if reader['cancel'] is not None: reader['cancel'].set()
                    file_info.set('No included files match this search.'); self.set_text(diff, '')
            insert_files()
        files.bind('<<TreeviewSelect>>', choose)
        filter_value.trace_add('write', filter_files)

        left_page = ttk.Frame(tabs); tabs.add(left_page, text=f'Left out ({len(excluded)})')
        left = self.readonly_text(left_page)
        left_text = (f'{len(excluded)} changed file(s) are outside this commit. This list was captured when review was prepared.\n\n'
                     + '\n'.join(f'{display_path(c.path)}  — {status_label(c)}' for c in excluded))
        if further:
            left_text += '\n\nThese staged files also have WORKING edits that are outside the commit:\n'
            left_text += '\n'.join(display_path(c.path) for c in further)
        if not excluded and not further: left_text += 'All currently detected changes are represented in this review.\n'
        self.set_text(left, left_text)
        safety_page = ttk.Frame(tabs)
        tabs.add(safety_page, text=f'Safety ({len(review.findings)})' if review.safety_checked else 'Safety (off)')
        safety_text = self.readonly_text(safety_page)
        self.set_text(safety_text, self.findings_text(review.findings, checked=review.safety_checked))
        summary_page = ttk.Frame(tabs); tabs.add(summary_page, text='Summary')
        summary = self.readonly_text(summary_page)
        self.set_text(summary, detail + f'\n\nReviewed Git tree: {review.tree}\n\n{review.summary}'
                      + ('\nLarge combined diff: use the per-file navigator.\n' if review.patch_truncated else ''))

        acknowledge = tk.BooleanVar(value=not bool(warnings))
        acknowledge_left = tk.BooleanVar(value=not bool(excluded or further))
        if blocks:
            ttk.Label(checks, text=f'Commit blocked: {len(blocks)} blocking finding(s). Open Safety, correct the files and review again.',
                      style='Attention.TLabel', wraplength=1020).pack(anchor='w')
            tabs.select(safety_page)
        elif review.safety_checked:
            ttk.Label(checks, text=f'{len(warnings)} warning(s). Approval applies only to these reviewed versions.',
                      wraplength=1020).pack(anchor='w')
        else:
            ttk.Label(checks, text='Safety checks are off. Approval covers the file review only.',
                      style='Attention.TLabel', wraplength=1020).pack(anchor='w')
        if warnings:
            ttk.Checkbutton(checks, text='I have checked the Safety warnings and the affected files.', variable=acknowledge).pack(anchor='w', pady=(4, 0))
        if excluded or further:
            ttk.Checkbutton(checks, text='I intend to leave the changes listed under Left out outside this commit.',
                            variable=acknowledge_left).pack(anchor='w', pady=(4, 0))

        def close():
            alive[0] = False; request[0] += 1
            if reader['cancel'] is not None: reader['cancel'].set()
            if list_job[0] is not None: dlg.after_cancel(list_job[0])
            dlg.destroy()
            self.render_workspace_status()
        def approve():
            if blocks or not acknowledge.get() or not acknowledge_left.get(): return
            if self.repo is not repo or self.check_options() != options or review.safety_checked != options[1]:
                close(); self.invalidate(); self.update_workflow_buttons(); return
            self.epoch += 1; self.review = review
            checks_text = f'{len(warnings)} warnings checked' if review.safety_checked else 'Safety checks off'
            self.review_summary.set(f'{len(review.paths)} {"file" if len(review.paths)==1 else "files"} approved · {checks_text}')
            self.status.set('Review approved')
            self.record_workspace_activity('Review approved' if review.safety_checked else 'File review approved; safety checks off',
                                           'success' if review.safety_checked else 'warning')
            close(); self.update_workflow_buttons(); self.message.focus_set()
        approve_btn = ttk.Button(bar, text='Approve review', command=approve, style='Primary.TButton')
        approve_btn.pack(side='left')
        ttk.Button(bar, text='Cancel', command=close).pack(side='right')
        def gate(*_):
            approve_btn.state(['!disabled'] if not blocks and acknowledge.get() and acknowledge_left.get() else ['disabled'])
        acknowledge.trace_add('write', gate); acknowledge_left.trace_add('write', gate); gate()
        # References also make real GUI regression tests able to exercise acknowledgements.
        dlg.review_ack = acknowledge; dlg.left_out_ack = acknowledge_left
        dlg.review_files = files; dlg.review_tabs = tabs; dlg.review_diff = diff
        dlg.safety_checked = review.safety_checked
        dlg.protocol('WM_DELETE_WINDOW', close); dlg.bind('<Escape>', lambda e: close())
        filter_files()
        dlg.update_idletasks(); split.sashpos(0, 360)

    def safety_confirmation(self, findings):
        """Acknowledge enabled scanner findings without requiring a file review."""
        if not findings: return True
        blocks = tuple(f for f in findings if f.severity == 'block')
        dlg = tk.Toplevel(self.window); dlg.configure(bg=self.palette['bg'])
        dlg.title('Safety checks before commit'); self.fit_dialog(dlg, 900, 600, 650, 420)
        dlg.transient(self.window); dlg.grab_set()
        panel = self.card(dlg, 'Commit blocked' if blocks else 'Check safety findings',
                          'Resolve blocking findings before committing.' if blocks else 'Check the findings before the final commit confirmation.')
        panel.pack(fill='both', expand=True, padx=12, pady=12)
        actions = ttk.Frame(panel, style='Inner.TFrame'); actions.pack(side='bottom', fill='x', pady=(10, 0))
        acknowledge = tk.BooleanVar(value=False); accepted = [False]
        if not blocks:
            ttk.Checkbutton(panel, text='I have checked the Safety warnings and affected files.',
                            variable=acknowledge).pack(side='bottom', anchor='w', pady=(8, 0))
        details = self.readonly_text(panel); self.set_text(details, self.findings_text(findings))
        def finish():
            if blocks or not acknowledge.get(): return
            accepted[0] = True; dlg.destroy()
        proceed = ttk.Button(actions, text='Continue to confirmation', command=finish, style='Primary.TButton')
        proceed.pack(side='left')
        ttk.Button(actions, text='Close' if blocks else 'Cancel', command=dlg.destroy).pack(side='right')
        def gate(*_): proceed.state(['!disabled'] if not blocks and acknowledge.get() else ['disabled'])
        acknowledge.trace_add('write', gate); gate()
        dlg.safety_ack = acknowledge; dlg.safety_continue = proceed
        dlg.bind('<Escape>', lambda e: dlg.destroy())
        self.render_workspace_status(); self.window.wait_window(dlg); self.render_workspace_status()
        return accepted[0]
