"""Pure Workspace selection and grouping rules, shared by the GUI and tests.

Inclusion is always a snapshot of literal Git paths, never a persistent glob or
directory rule. A filter affects the shown scope only. It cannot change which
paths are included, or narrow the explicit whole-repository action.
"""
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import PurePosixPath


CONFLICTS = frozenset(('DD', 'AU', 'UD', 'UA', 'DU', 'AA', 'UU'))
FILTERS = ('All changes', 'Included', 'Not included', 'New', 'Modified',
           'Deleted', 'Conflicts', 'Sensitive names', 'Staged', 'Further edits')


def has_staged(change):
    return change.status not in CONFLICTS and change.status[0] not in (' ', '?', '!')


def has_unstaged(change):
    return change.status == '??' or (change.status not in CONFLICTS and change.status[1] != ' ')


def kind_of(change):
    if change.status in CONFLICTS: return 'Conflict'
    if change.status == '??' or 'A' in change.status: return 'New'
    if 'D' in change.status: return 'Deleted'
    return 'Modified'


def status_label(change):
    if change.status in CONFLICTS: return 'Conflict'
    if change.status == '??': return 'Untracked'
    if has_staged(change) and has_unstaged(change): return 'Staged + edits'
    if has_staged(change): return 'Staged ' + kind_of(change).lower()
    return kind_of(change)


def filtered_changes(changes, included, query='', kind='All changes', hidden=False, risk=lambda p: False):
    term = query.strip().casefold()
    included = set(included)
    result = []
    for i, change in enumerate(changes):
        path = change.path
        if term not in path.casefold(): continue
        if hidden and not any(p.startswith('.') for p in PurePosixPath(path).parts): continue
        match = (kind in ('All changes', 'All') or kind == kind_of(change)
                 or kind == 'Conflicts' and change.status in CONFLICTS
                 or kind in ('Included', 'Selected') and path in included
                 or kind == 'Not included' and path not in included
                 or kind in ('Needs attention', 'Risk') and (risk(path) or change.status in CONFLICTS)
                 or kind == 'Sensitive names' and risk(path)
                 or kind == 'Staged' and has_staged(change)
                 or kind == 'Further edits' and has_staged(change) and has_unstaged(change))
        if match: result.append((i, change))
    return result


def path_id(path, folder=False):
    # Display escaping may collide; IDs must always come from the original bytes.
    return ('d_' if folder else 'f_') + hashlib.sha256(os.fsencode(path)).hexdigest()


def check_state(scope, included):
    if not scope: return '☐'
    if not isinstance(included, (set, frozenset)): included = set(included)
    count = sum(path in included for path in scope)
    return '☐' if not count else '☑' if count == len(scope) else '◩'


@dataclass(frozen=True)
class PathRow:
    iid: str
    parent: str
    label: str
    paths: frozenset
    path: str = ''
    status: str = ''


def grouped_rows(changes, folders=True):
    """Return a tree over exactly the supplied (possibly filtered) changes."""
    if not folders:
        return tuple(PathRow(path_id(c.path), '', c.path, frozenset((c.path,)), c.path, c.status)
                     for c in sorted(changes, key=lambda c: c.path))
    if not changes: return ()
    scopes = {'': set()}
    children = {}
    files = {}
    for change in changes:
        parts = PurePosixPath(change.path).parts
        scopes[''].add(change.path)
        parent = ''
        for i in range(1, len(parts)):
            folder = '/'.join(parts[:i])
            scopes.setdefault(folder, set()).add(change.path)
            children.setdefault(parent, set()).add(folder)
            parent = folder
        files.setdefault(parent, []).append(change)
    rows = [PathRow(path_id('', True), '', 'All shown changes', frozenset(scopes['']))]
    def walk(folder):
        parent = path_id(folder, True)
        for child in sorted(children.get(folder, ())):
            rows.append(PathRow(path_id(child, True), parent, PurePosixPath(child).name + '/',
                                frozenset(scopes[child])))
            walk(child)
        for change in sorted(files.get(folder, ()), key=lambda c: c.path):
            rows.append(PathRow(path_id(change.path), parent, PurePosixPath(change.path).name,
                                frozenset((change.path,)), change.path, change.status))
    walk('')
    return tuple(rows)


def selection_totals(changes, included, shown):
    all_paths = {c.path for c in changes}
    included = set(included) & all_paths
    shown = set(shown)
    return {'included': len(included), 'total': len(all_paths),
            'excluded': len(all_paths - included), 'shown': len(shown),
            'outside_filter': len(included - shown)}


def change_selection(current, scope, action):
    current, scope = set(current), set(scope)
    if action == 'include': return current | scope
    if action == 'exclude': return current - scope
    if action == 'invert': return current ^ scope
    if action == 'toggle': return current - scope if scope <= current else current | scope
    raise ValueError('Unknown selection action')


@dataclass(frozen=True)
class WorkspaceStatus:
    """A short, read-only presentation of the next useful Workspace action."""
    tone: str
    badge: str
    title: str
    detail: str


def workspace_status(*, repository=False, busy=False, operation='', available=False,
                     branch='—', conflicts=False, changes=0, included=0, staged=False,
                     reviewed=False, blocked=False, identity=False, message=False,
                     head=False, remote=False, sync='', activity_failed=False,
                     exact_review=True, safety_checks=True):
    """Describe current local state without querying Git or changing workflow gates.

    ``operation`` is an application-owned task title, never command output.
    ``sync`` describes cached local remote references; it is not a network check.
    The caller owns activity lifetime, including clearing a previous failure when
    the user starts a new explicit action or opens another repository.
    Exact review is the detailed pre-commit approval step. Turning it off leaves
    commit identity, message and repository guards intact; safety scanning is a
    separate option and is never implied to have run by an unreviewed selection.
    """
    if busy:
        return WorkspaceStatus('active', 'Working', operation or 'Operation in progress',
                               'Wait for this operation to finish before making changes.')
    if not repository:
        return WorkspaceStatus('neutral', 'Get started', 'Open a repository',
                               'Open, clone or initialize a project on the Repository page.')
    if not available:
        return WorkspaceStatus('warning', 'Attention', 'Refresh required',
                               'The current local status is unavailable. Refresh before continuing.')
    if conflicts:
        return WorkspaceStatus('error', 'Blocked', 'Resolve conflicts',
                               'Resolve the conflicting files outside this app, then refresh.')
    if branch in ('', '—', '(detached HEAD)'):
        return WorkspaceStatus('warning', 'Attention', 'Choose a branch',
                               'Switch to a branch on the Repository page before committing or publishing.')
    if activity_failed:
        return WorkspaceStatus('error', 'Attention', 'Last operation failed',
                               'Check Activity log for the cause before trying the operation again.')
    if blocked:
        return WorkspaceStatus('error', 'Blocked', 'Commit blocked',
                               'Correct the blocking safety findings, then review the changes again.')
    # An old approval without any active scope must never advertise a valid commit.
    if included and (reviewed or not exact_review):
        if not identity:
            return WorkspaceStatus('warning', 'Attention', 'Set commit identity',
                                   'Set the commit author name and email on the GitHub account page.')
        if not message:
            if not exact_review:
                detail = ('Describe the selected changes before committing. Exact review is off.'
                          if safety_checks else
                          'Describe the selected changes before committing. Exact review and safety checks are off.')
                return WorkspaceStatus('neutral' if safety_checks else 'warning',
                                       'Next step', 'Add a commit message', detail)
            return WorkspaceStatus('neutral', 'Next step', 'Add a commit message',
                                   'The review is approved. Describe the change before committing.'
                                   if safety_checks else
                                   'The file review is approved. Add a commit message. Safety checks are off.')
        if not exact_review:
            if safety_checks:
                return WorkspaceStatus('neutral', 'Ready', 'Ready to commit',
                                       'Exact review is off. Safety checks run before the final commit confirmation.')
            return WorkspaceStatus('warning', 'Checks off', 'Ready to commit',
                                   'Exact review and safety checks are off. Confirm the selected changes before committing locally.')
        if not safety_checks:
            return WorkspaceStatus('warning', 'Checks off', 'Ready to commit',
                                   'The file review is approved. Safety checks are off. Publishing is a separate step.')
        return WorkspaceStatus('success', 'Ready', 'Ready to commit',
                               'Commit locally to save the approved versions. Publishing is a separate step.')
    if included:
        if staged:
            return WorkspaceStatus('neutral' if safety_checks else 'warning', 'Next step',
                                   'Review staged changes',
                                   'Review the staged versions. Further working edits stay outside this commit.'
                                   if safety_checks else
                                   'Review the staged versions. Safety checks are off; further working edits stay outside this commit.')
        return WorkspaceStatus('neutral' if safety_checks else 'warning', 'Next step',
                               'Ready to review',
                               'Review the included changes and safety findings before committing.'
                               if safety_checks else
                               'Review the included changes before committing. Safety checks are off.')
    if changes:
        return WorkspaceStatus('neutral', 'Next step', 'Choose changes',
                               'Include all changes, folders or individual files to prepare a review.'
                               if exact_review else
                               'Include all changes, folders or individual files to prepare a local commit.')
    if not head:
        return WorkspaceStatus('neutral', 'Get started', 'Add your first files',
                               'Copy files into this repository to prepare the first commit.')
    if not remote:
        return WorkspaceStatus('success', 'Clean', 'Working tree clean',
                               'Connect a GitHub origin on the Repository page when you are ready to publish.')

    counts = re.match(r'^(?:Sync: )?(\d+) ahead / (\d+) behind(?:\s|$)', sync)
    if counts:
        ahead, behind = map(int, counts.groups())
        if ahead and behind:
            return WorkspaceStatus('warning', 'Attention', 'Check remote changes',
                                   'Local references show incoming and outgoing commits. Fetch before resolving any divergence.')
        if behind:
            return WorkspaceStatus('warning', 'Next step', 'Check incoming changes',
                                   'Local references show incoming commits. Fetch on the Repository page before updating.')
        if ahead:
            return WorkspaceStatus('neutral', 'Next step', 'Review outgoing commits',
                                   'Local references show commits ahead. Review push checks the live destination.')
    return WorkspaceStatus('success', 'Clean', 'Working tree clean',
                           'No local changes to commit. Review push checks GitHub before publishing.')
