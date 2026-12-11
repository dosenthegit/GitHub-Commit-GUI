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

Search matches file paths without case sensitivity. Filters include All changes, Included, Not included, New, Modified, Deleted, Conflicts, Sensitive names, Staged and Further edits. **Hidden files only** narrows the display; hidden files are already visible by default. **Sensitive names** is a filename heuristic and remains available when content scanning is off. Content scans run during review or commit preparation when **Safety checks** is enabled.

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

## Review and safety options

**Exact review** and **Safety checks** appear together in **Workspace → Review & commit**. Both are enabled by default. They are independent and remembered across sessions; they are not duplicated on the Settings page.

| Exact review | Safety checks | Local commit workflow |
|---|---|---|
| On | On | Inspect and approve the detailed file review, acknowledge applicable safety warnings, then confirm the commit. Blocking findings stop the action. |
| On | Off | Inspect and approve the detailed file review, then confirm the commit. Content scanning is visibly disabled. |
| Off | On | Choose changes and enter a message, then use Commit locally. The app prepares the exact versions and presents applicable safety findings before final confirmation. Warnings need acknowledgement; blocking findings stop the action. |
| Off | Off | Choose changes and enter a message, then use Commit locally. The app prepares the exact versions and asks for final confirmation, with content scanning visibly disabled. |

Changing either option invalidates an existing approval and prevents an old asynchronous result from being used with the new options. The controls are locked during foreground tasks and dialogs. A nonblank message, effective author, valid paths, consistent branch/HEAD/index and preserved partial staging remain required in every mode.

**Exact review** controls manual file-version approval before a local commit. It does not remove the separate **Review push** destination and outgoing-commit confirmation. **Safety checks** controls the scanner for local file versions, new commit messages and outgoing push history. Disabled checks are identified explicitly; an empty findings list does not mean a scan passed.

## Review the exact versions

With **Exact review** enabled, **Review selected** prepares an isolated Git index and **Review staged** snapshots the existing index. The resulting immutable Git tree is the basis for the per-file diff and, when enabled, content checks.

The review has four views:

1. **Changes:** a searchable file navigator with change type, additions/deletions, file size and per-file diff. Selecting a different row does not change the review. Rapid navigation coalesces pending reads; stale results cannot replace the selected file's diff.
2. **Left out:** other changed files captured when review was prepared, plus further working edits for staged files. Intentional omissions require acknowledgement.
3. **Safety:** when checks are enabled, fixed findings with path, type and line number where available. Matched source values are omitted from findings. Blocking findings prevent approval and warnings require explicit acknowledgement. If checks are off, this view states that scanning is disabled.
4. **Summary:** branch, author, source mode, statistics and the reviewed tree identity.

A truncated preview is labelled; it does not mean the omitted content was reviewed. With Safety checks enabled, binary or limited scans produce warnings. See [Safety model](SAFETY.md).

Approve only after checking the relevant content and omissions. Approval enables the next step when a nonblank commit message and effective author are available. If you need a different author, use **GitHub account → Set repository identity…**; changing it invalidates any existing approval.

## Commit and publish

**Commit locally** reads current status before execution. With Exact review off, it prepares a compact immutable plan directly from the selected or staged versions; with Exact review on, it verifies the approved versions. Applicable safety findings are presented when checks are enabled. The final confirmation shows the branch, author, message and current remaining changes. The backend regenerates and verifies the planned tree before committing. Confirmed success clears the message and removes committed paths from inclusion. Unsuccessful or unresolved results preserve the draft; staged changes may remain and are shown on refresh.

**Review push** is independent of working-file inclusion and the Exact review option. It checks the live Git destination and presents the destination, branch, local/remote tips, outgoing commit list and net file statistics for explicit approval. With Safety checks enabled, it also scans outgoing history, including older file versions and messages, and presents the findings. With checks off, scanning is explicitly shown as disabled. A normal push sends the reviewed commit to that branch; no tags or other branches are selected implicitly.

For a versioned GitHub release, use **Repository → Tag release…** instead. It requires a clean working tree and a commit already on the GitHub branch, checks the current commit and GitHub destination, then creates and pushes only the annotated `vMAJOR.MINOR.PATCH` tag you reviewed. This tag can start the repository's release workflow; it does not push the branch. See [Build and releases](BUILD.md) for the draft-release steps.

If GitHub rejects a push containing `.github/workflows/` files because the OAuth credential lacks `workflow` scope, open **GitHub account → Workflow file access**. Use **Enable workflow access…** for a verified CLI sign-in and approve the browser request. If Git uses another HTTPS helper, connect the CLI credential with **Connect Git HTTPS** separately. After verification, return to **Review push** and publish the existing commit; creating another commit is unnecessary. External tokens and SSH use their own permission model. See [workflow access help](../README.md#sign-in-and-settings).

There is no automatic commit/push, force push, destructive reset or automatic conflict resolution. A failed post-operation status refresh is distinguished from a completed operation. If clone, initialization or branch switching succeeds but the following snapshot fails, the actual repository stays open with unavailable status and a request to refresh.

## Progress, cancellation and recovery

During foreground work, the header shows the current phase, elapsed time and **Cancel operation**. The Workspace status card also shows progress. Clone/fetch/push request transfer progress from Git, and Activity log retains detailed output. Progress reporting is bounded so a verbose command does not monopolize the interface.

Read-only navigation remains available while an operation runs. File inclusion, review/check options, the commit message and repository-changing actions remain locked until the operation finishes. Review and confirmation dialogs continue processing background results; opening a dialog does not suspend their result delivery.

**Cancel operation** requests termination of the app's active subprocesses and stops subsequent work in that operation. The app checks repository state afterward. Git may have completed a commit, branch switch or remote transfer before the stop request arrived, so the resulting status is the basis for the next action. Do not assume cancellation undid a completed change.

Working files, staged versions and partial clone destinations are preserved. The app does not automatically retry, roll back, remove a lockfile or delete a clone folder. If a clone stops, inspect its destination and use **Repository → Open root folder** when it contains a usable repository. Choose another destination for a fresh clone; existing folders are never overwritten by the clone command.

A completed operation followed by a failed status read keeps its meaningful result in **Last activity** and asks for a refresh. An unresolved outcome is reported for inspection rather than described as a completed commit or push. Failed or unresolved commits preserve the message so it is available after checking the actual repository state.

## Workspace status

The card below **Publish** brings the most useful status information together without repeating the file counts, author or branch shown elsewhere.

- The state label and headline show the current operation or next useful step, such as preparing a review, entering a commit message or resolving conflicts. A progress indicator and current operation details appear during foreground work; the header keeps cancellation available on every page.
- **Sync** uses cached local tracking refs. It does not claim that GitHub has just been contacted, even when the counts are zero.
- **Last activity** retains the latest important result and its time. Approving a review, creating a local commit and completing a push are separate outcomes. Warnings and failures remain visible; detailed errors belong in **Activity log**, and blocking review findings belong in **Safety**.
- The footer shows the last successful local status check and the auto-refresh state. Background checks update this quietly without replacing the last activity.

Opening or cancelling a confirmation never counts as a completed commit/push. If an operation succeeds but the following status check fails, the successful result remains visible while the current state asks for a refresh. Activity from the previous repository is cleared when you open another project.

The card follows Dark, Light and Midnight themes. Its text wraps with the right pane, which scrolls when necessary on smaller windows. The old Workspace sync strip and bottom statusbar are replaced by this card; the other pages retain their statusbar.

## Refresh behavior

Auto-refresh performs local read-only checks every 10 seconds, pauses during foreground operations and modal dialogs, and ignores results from an old repository or selection epoch. It preserves the message, filters, row identity, scroll position and valid approvals. Unchanged lists are not rebuilt.

Startup account and dependency checks are advisory background tasks. They do not prevent opening a local repository or preparing local changes. An old account-discovery result cannot replace the outcome of a newer explicit account action.

A reviewed content/index, branch, HEAD or identity change invalidates approval. Unrelated new files can leave the approval valid, but remain visibly outside it. Changes after preparing a direct commit plan are also rejected; they are not silently included. The final confirmation reads local status again. A status-read failure disables inclusion and commit until refresh succeeds.

The synchronization row in **Workspace status** uses cached tracking refs and says so. Local auto-refresh does not make that information live. Use **Repository → Fetch origin** to update the cached refs; push/update reviews separately check the live remote.
