# Workspace guide

Workspace follows one sequence: **Choose changes → Review & commit → Publish**. Repository setup and remote/branch maintenance remain on the Repository page.

## Choose exactly what to commit

| Control | Scope and effect |
|---|---|
| **Include all (N)** | Every currently detected change in the entire repository, independent of filters. Includes hidden files and deletions. |
| **Include shown** | Adds the files matching the current search and filters. Existing inclusion outside those filters is preserved. |
| Root/folder checkbox | Toggles all currently shown descendants. A partial box means some of those descendants are included. |
| File checkbox | Includes/excludes that exact literal Git path. |
| **Selection → Include/Exclude highlighted rows** | Applies to Ctrl/Shift-highlighted files and folder descendants, without counting overlapping groups twice. |
| **Selection → Exclude shown / Invert shown** | Changes only the filtered scope; other included files remain unchanged. |
| **Clear all** | Clears the working-file inclusion set across the whole repository. It does not unstage Git's index. |
| **Folder view** | Switches between hierarchical grouping and a flat path list. Inclusion and highlighted file identity are preserved. |
| **Clear filters** | Resets search, change filter and Hidden files only. It does not change inclusion. |

**A folder checkbox follows the current filters.** Its root label is *All shown changes*. Use **Include all (N)** whenever you mean the whole project, including changes hidden by filters.

Search matches file paths without case sensitivity. Filters include All changes, Included, Not included, New, Modified, Deleted, Conflicts, Sensitive names, Staged and Further edits. **Hidden files only** narrows the display; hidden files are already visible by default. **Sensitive names** is a filename heuristic. Content checks happen when preparing the review.

Only Git's actual changes are offered. Unchanged files, ignored untracked files and `.git/` metadata are not commit candidates. Already tracked files remain tracked even if an ignore rule is added later. Filenames are passed literally, including spaces, wildcard characters and leading dashes. Newlines and control characters are escaped for display while internal row identities retain the original path.

### Keyboard and inspection

- **Ctrl/Shift + click:** highlight one or more rows.
- **Ctrl+A** with the file tree focused: highlight the shown rows.
- **Space:** include highlighted paths, or exclude them if all are already included.
- **Enter** or double-click a file: open a read-only inspection.
- A checkbox changes inclusion. Highlighting or inspecting a file does not stage it.

Inspection separates **STAGED / INDEX VERSION** from **WORKING TREE CHANGES**. New files get a bounded preview. Binary data, oversized previews and symlink targets are labelled explicitly. A changed file detected during reading causes the inspector to stop and request a new read.

## Read the counts

A typical footer can show:

> 128 included · 4 not included · 132 total changes  
> 31 shown · 97 included outside these filters.

This means the filtered list shows only part of the commit. The 97 included files remain included and appear in the exact review. Clearing the filters makes them visible again.

After a bulk selection, newly discovered paths remain outside the selection. A notice explains how many new changes are not included. **Include all** again is an explicit decision to add those changes; the previous folder choice never becomes a rule that automatically includes later files.

If selected paths become clean or disappear, refresh removes them from inclusion and shows a notice. A no-op selection action preserves an existing approval. A changed inclusion set clears approval.

## Staged mode and partial staging

When Git already has staged changes, the table switches from **Include** to **Index**. Checked rows reflect the existing index and are read-only. Working-file bulk controls are disabled; the earlier working-file selection is retained separately.

A row labelled **Staged + edits** contains staged data and additional working changes. **Review staged** commits the staged version only. The further working edits are shown as outside the commit in the review. The Included filter follows the current commit source.

**Unstage all…** is explicit and confirmed. It resets the index to HEAD (or empty for a new repository), without reverting working files. It does remove earlier partial-staging choices. The application never invokes it automatically to simplify selection.

## Review the exact versions

**Review selected** prepares an isolated Git index. **Review staged** snapshots the existing index. The resulting immutable Git tree is the basis for both content checks and the per-file diff.

The review has four views:

1. **Changes:** a searchable file navigator with change type, additions/deletions, file size and per-file diff. Selecting a different row does not change the review. Rapid navigation coalesces pending reads; stale results cannot replace the selected file's diff.
2. **Left out:** other changed files captured when review was prepared, plus further working edits for staged files. Intentional omissions require acknowledgement.
3. **Safety:** fixed findings with path, type and line number where available. Matched source values are omitted from findings. Blocking findings prevent approval. Warnings require explicit acknowledgement.
4. **Summary:** branch, author, source mode, statistics and the reviewed tree identity.

A truncated preview is labelled; it does not mean the omitted content was reviewed. Binary or limited scans are warnings. See [Safety model](SAFETY.md).

Approve only after checking the relevant content and omissions. Approval enables the next step when a nonblank commit message and effective author are available. If you need a different author, use **GitHub account → Set repository identity…**; changing it requires a new review.

## Commit and publish

**Commit locally** first reads status again. Its final confirmation shows the branch, author, message and current remaining changes. The backend then regenerates and checks the exact tree before committing. A successful local commit clears the message and removes committed paths from inclusion. Failures preserve the draft; staged changes may remain and are shown on refresh.

**Review push** is independent of working-file inclusion. It checks the live GitHub target and all outgoing commits, including older file versions and messages. The dialog shows the destination, branch, local/remote tips, commit list, net file statistics and safety findings. A normal push sends the reviewed commit to that branch; no tags or other branches are selected implicitly.

There is no automatic commit/push, force push, destructive reset or automatic conflict resolution. A failed post-operation status refresh is distinguished from a successful push/update.

## Refresh behavior

Auto-refresh performs local read-only checks every 10 seconds, pauses during foreground operations and modal dialogs, and ignores results from an old repository or selection epoch. It preserves the message, filters, row identity, scroll position and valid approvals. Unchanged lists are not rebuilt.

A reviewed content/index, branch, HEAD or identity change invalidates approval. Unrelated new files can leave the approval valid, but remain visibly outside it. The final confirmation reads local status again. A status-read failure disables inclusion and commit until refresh succeeds.

The remote synchronization strip uses cached tracking refs and says so. Local auto-refresh does not make that information live. Use **Repository → Fetch origin** to update the cached refs; push/update reviews separately check the live remote.
