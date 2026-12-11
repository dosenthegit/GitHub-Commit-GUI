"""Pure Workspace regressions: explicit scopes, exact paths and bulk workflows."""
from dataclasses import dataclass
import unittest

from workspace import (
    CONFLICTS, FILTERS, change_selection, check_state, filtered_changes,
    grouped_rows, has_staged, has_unstaged, path_id, selection_totals,
    status_label,
)


@dataclass(frozen=True)
class Change:
    status: str
    path: str


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.changes = [
            Change(' M', 'src/main.py'),
            Change('??', 'src/new.py'),
            Change(' D', 'docs/old.md'),
            Change('M ', 'docs/readme.md'),
            Change('MM', 'src/partial.py'),
            Change('A ', '.github/workflows/check.yml'),
            Change('??', '.env'),
            Change('UU', 'conflict.txt'),
        ]

    def paths(self, result):
        return {change.path for _, change in result}

    def test_explicit_bulk_include_exclude_invert_and_toggle(self):
        current = {'src/main.py', 'docs/readme.md'}
        scope = {'src/main.py', 'src/new.py'}
        self.assertEqual(change_selection(current, scope, 'include'),
                         {'src/main.py', 'docs/readme.md', 'src/new.py'})
        self.assertEqual(change_selection(current, scope, 'exclude'), {'docs/readme.md'})
        self.assertEqual(change_selection(current, scope, 'invert'), {'docs/readme.md', 'src/new.py'})
        # A mixed group becomes fully included; toggling again removes its scope.
        included = change_selection(current, scope, 'toggle')
        self.assertEqual(included, current | scope)
        self.assertEqual(change_selection(included, scope, 'toggle'), {'docs/readme.md'})
        self.assertEqual(current, {'src/main.py', 'docs/readme.md'})
        self.assertEqual(scope, {'src/main.py', 'src/new.py'})
        self.assertIsNot(change_selection(current, (), 'include'), current)
        with self.assertRaises(ValueError):
            change_selection(current, scope, 'discard-files')

    def test_filter_changes_only_the_shown_scope(self):
        included = {'docs/readme.md', 'src/main.py'}
        shown = self.paths(filtered_changes(self.changes, included, query='src/', kind='New'))
        self.assertEqual(shown, {'src/new.py'})
        result = change_selection(included, shown, 'include')
        self.assertEqual(result, {'docs/readme.md', 'src/main.py', 'src/new.py'})
        self.assertEqual(included, {'docs/readme.md', 'src/main.py'})
        self.assertNotIn('.env', result)
        self.assertEqual(change_selection(result, shown, 'exclude'), included)

    def test_select_all_scope_remains_independent_of_active_filter(self):
        all_paths = {change.path for change in self.changes}
        shown = self.paths(filtered_changes(self.changes, (), query='docs/', kind='Deleted'))
        self.assertEqual(shown, {'docs/old.md'})
        self.assertEqual(change_selection((), all_paths, 'include'), all_paths)
        self.assertEqual(change_selection((), shown, 'include'), shown)

    def test_new_paths_do_not_expand_an_existing_folder_snapshot(self):
        original = [Change(' M', 'src/a.py'), Change('??', 'src/b.py')]
        folder = next(row for row in grouped_rows(original) if row.label == 'src/')
        included = change_selection((), folder.paths, 'include')
        updated = original + [Change('??', 'src/new-after-refresh.py')]
        new_folder = next(row for row in grouped_rows(updated) if row.label == 'src/')
        self.assertEqual(included, {'src/a.py', 'src/b.py'})
        self.assertEqual(folder.paths, frozenset(included))
        self.assertEqual(check_state(new_folder.paths, included), '◩')
        self.assertNotIn('src/new-after-refresh.py', included)
        self.assertEqual(selection_totals(updated, included, new_folder.paths)['excluded'], 1)

    def test_tristate_is_computed_from_exact_folder_scope(self):
        scope = frozenset({'one/a', 'one/b', 'one/c'})
        self.assertEqual(check_state(scope, set()), '☐')
        self.assertEqual(check_state(scope, {'elsewhere'}), '☐')
        self.assertEqual(check_state(scope, {'one/a', 'elsewhere'}), '◩')
        self.assertEqual(check_state(scope, {'one/a', 'one/b'}), '◩')
        self.assertEqual(check_state(scope, set(scope) | {'elsewhere'}), '☑')
        self.assertEqual(check_state(frozenset(), {'elsewhere'}), '☐')

    def test_folder_prefixes_and_file_directory_replacements_are_distinct(self):
        changes = [
            Change(' D', 'app'),
            Change('??', 'app/config.py'),
            Change(' M', 'application/config.py'),
            Change(' M', 'app-old/config.py'),
            Change(' M', 'app/sub/module.py'),
        ]
        rows = grouped_rows(changes)
        by_id = {row.iid: row for row in rows}
        app_folder = by_id[path_id('app', True)]
        self.assertEqual(app_folder.paths, frozenset({'app/config.py', 'app/sub/module.py'}))
        self.assertEqual(by_id[path_id('app')].paths, frozenset({'app'}))
        self.assertNotEqual(path_id('app'), path_id('app', True))
        self.assertEqual(len(by_id), len(rows))
        # Parent checks never use a textual startswith match.
        self.assertNotIn('application/config.py', app_folder.paths)
        self.assertNotIn('app-old/config.py', app_folder.paths)

    def test_filtered_root_and_folders_contain_only_shown_changes(self):
        shown = filtered_changes(self.changes, (), query='src/', kind='New')
        rows = grouped_rows([change for _, change in shown])
        self.assertEqual(rows[0].label, 'All shown changes')
        self.assertEqual(rows[0].paths, frozenset({'src/new.py'}))
        folder = next(row for row in rows if row.label == 'src/')
        self.assertEqual(folder.paths, rows[0].paths)
        selected = change_selection({'docs/readme.md'}, rows[0].paths, 'toggle')
        self.assertEqual(selected, {'docs/readme.md', 'src/new.py'})
        self.assertEqual(grouped_rows([]), ())

    def test_literal_names_do_not_collide_or_expand_as_patterns(self):
        names = ['line\nname.txt', r'line\nname.txt', 'tab\tname.txt', r'tab\tname.txt',
                 '[abc]*?.txt', ':literal', '-leading-option', 'two words.txt']
        changes = [Change('??', name) for name in names]
        rows = grouped_rows(changes, folders=False)
        self.assertEqual({row.path for row in rows}, set(names))
        self.assertEqual(len({row.iid for row in rows}), len(names))
        self.assertEqual(change_selection((), {'[abc]*?.txt'}, 'include'), {'[abc]*?.txt'})
        self.assertEqual(self.paths(filtered_changes(changes, (), query=r'line\n')), {r'line\nname.txt'})
        self.assertEqual(self.paths(filtered_changes(changes, (), query='line\nname')), {'line\nname.txt'})

    def test_identity_order_and_parent_links_survive_refresh_reordering(self):
        rows = grouped_rows(self.changes)
        reverse_rows = grouped_rows(list(reversed(self.changes)))
        self.assertEqual(rows, reverse_rows)
        seen = set()
        for row in rows:
            if row.parent:
                self.assertIn(row.parent, seen)
            seen.add(row.iid)
        before = {row.path: row.iid for row in rows if row.path}
        refreshed = grouped_rows([Change('??', '000-new.txt')] + self.changes)
        after = {row.path: row.iid for row in refreshed if row.path}
        self.assertTrue(all(after[path] == iid for path, iid in before.items()))
        flat = grouped_rows(self.changes, folders=False)
        self.assertEqual([row.path for row in flat], sorted(c.path for c in self.changes))
        self.assertEqual({row.path: row.iid for row in flat}, before)

    def test_filters_preserve_original_indexes_and_objects(self):
        result = filtered_changes(self.changes, (), query='docs/')
        self.assertEqual([index for index, _ in result], [2, 3])
        for index, change in result:
            self.assertIs(change, self.changes[index])

    def test_staged_partial_and_untracked_states_are_unambiguous(self):
        expected = {
            ' M': (False, True, 'Modified'),
            'M ': (True, False, 'Staged modified'),
            'MM': (True, True, 'Staged + edits'),
            'MD': (True, True, 'Staged + edits'),
            'A ': (True, False, 'Staged new'),
            'AD': (True, True, 'Staged + edits'),
            ' D': (False, True, 'Deleted'),
            'D ': (True, False, 'Staged deleted'),
            '??': (False, True, 'Untracked'),
        }
        for status, values in expected.items():
            with self.subTest(status=status):
                change = Change(status, 'path')
                self.assertEqual((has_staged(change), has_unstaged(change), status_label(change)), values)
        self.assertEqual(self.paths(filtered_changes(self.changes, (), kind='Staged')),
                         {'docs/readme.md', 'src/partial.py', '.github/workflows/check.yml'})
        self.assertEqual(self.paths(filtered_changes(self.changes, (), kind='Further edits')),
                         {'src/partial.py'})

    def test_conflicts_never_masquerade_as_staged_or_further_edits(self):
        changes = [Change(code, code + '.txt') for code in sorted(CONFLICTS)]
        for change in changes:
            self.assertFalse(has_staged(change))
            self.assertFalse(has_unstaged(change))
            self.assertEqual(status_label(change), 'Conflict')
        self.assertEqual(len(filtered_changes(changes, (), kind='Conflicts')), len(CONFLICTS))
        self.assertEqual(filtered_changes(changes, (), kind='Staged'), [])
        self.assertEqual(filtered_changes(changes, (), kind='Further edits'), [])

    def test_included_and_excluded_filters_do_not_modify_selection(self):
        included = {'src/main.py', '.env', 'no-longer-present'}
        original = included.copy()
        yes = self.paths(filtered_changes(self.changes, included, kind='Included'))
        no = self.paths(filtered_changes(self.changes, included, kind='Not included'))
        self.assertEqual(yes, {'src/main.py', '.env'})
        self.assertEqual(yes | no, {change.path for change in self.changes})
        self.assertFalse(yes & no)
        self.assertEqual(included, original)

    def test_hidden_and_attention_filters_include_nested_dotpaths(self):
        changes = self.changes + [Change(' M', 'docs/version.2.md')]
        self.assertEqual(self.paths(filtered_changes(changes, (), hidden=True)),
                         {'.env', '.github/workflows/check.yml'})
        attention = self.paths(filtered_changes(changes, (), kind='Needs attention', risk=lambda p: p == '.env'))
        self.assertEqual(attention, {'.env', 'conflict.txt'})
        self.assertEqual(self.paths(filtered_changes(changes, (), hidden=True, kind='Needs attention',
                                                     risk=lambda p: p == '.env')), {'.env'})
        unicode_changes = [Change('??', 'Straße/Überblick.md')]
        self.assertEqual(len(filtered_changes(unicode_changes, (), query=' STRASSE/ÜBER ')), 1)

    def test_totals_reveal_omitted_and_filtered_out_inclusions(self):
        included = {'src/main.py', 'docs/readme.md', '.env', 'gone.txt'}
        shown = self.paths(filtered_changes(self.changes, included, query='src/'))
        self.assertEqual(selection_totals(self.changes, included, shown), {
            'included': 3, 'total': 8, 'excluded': 5, 'shown': 3, 'outside_filter': 2,
        })
        self.assertEqual(selection_totals([], {'stale'}, ()), {
            'included': 0, 'total': 0, 'excluded': 0, 'shown': 0, 'outside_filter': 0,
        })
        self.assertEqual(included, {'src/main.py', 'docs/readme.md', '.env', 'gone.txt'})

    def test_empty_filter_scope_is_a_noop_for_every_bulk_action(self):
        included = {'src/main.py'}
        shown = self.paths(filtered_changes(self.changes, included, query='definitely-no-matches'))
        self.assertEqual(shown, set())
        for action in ('include', 'exclude', 'invert', 'toggle'):
            self.assertEqual(change_selection(included, shown, action), included)

    def test_large_filter_materializes_inclusion_once_and_keeps_scope_exact(self):
        changes = [Change('MM' if i % 3 == 0 else ' M', f'group-{i % 100:03d}/file-{i:05d}.txt')
                   for i in range(5000)]
        included_set = {change.path for i, change in enumerate(changes) if i % 2 == 0}

        class CountedInclusions:
            iterations = 0

            def __iter__(self):
                self.iterations += 1
                return iter(included_set)

        counted = CountedInclusions()
        result = filtered_changes(changes, counted, kind='Included')
        self.assertEqual(counted.iterations, 1)
        self.assertEqual(len(result), 2500)
        self.assertEqual(self.paths(result), included_set)
        self.assertEqual([i for i, _ in result], list(range(0, 5000, 2)))
        rows = grouped_rows(changes)
        self.assertEqual(len(rows), 5101)  # 5000 leaves, 100 folders and one shown root.
        self.assertEqual(len(rows[0].paths), 5000)
        self.assertEqual(len({row.iid for row in rows}), len(rows))
        self.assertEqual(check_state(rows[0].paths, included_set), '◩')

    def test_expensive_risk_check_runs_only_for_matching_attention_candidates(self):
        calls = []

        def risk(path):
            calls.append(path)
            return path == '.env'

        filtered_changes(self.changes, (), kind='All changes', risk=risk)
        self.assertEqual(calls, [])
        filtered_changes(self.changes, (), query='.env', kind='Needs attention', risk=risk)
        self.assertEqual(calls, ['.env'])
        self.assertIn('Not included', FILTERS)
        self.assertIn('Further edits', FILTERS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
