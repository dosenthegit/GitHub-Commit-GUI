"""Pure Workspace selection and grouping rules, shared by the GUI and tests.

Inclusion is always a snapshot of literal Git paths, never a persistent glob or
directory rule. A filter affects the shown scope only. It cannot change which
paths are included, or narrow the explicit whole-repository action.
"""
import hashlib
import os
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
