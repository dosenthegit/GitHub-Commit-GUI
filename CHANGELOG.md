# Changelog

## 2.5.0 — Complete selection and safer review

- Added visible Include all, Include shown and scoped selection menu actions. Integrated root/folder tri-state inclusion and flat view replace the secondary path-selection dialog. Ctrl/Shift highlights; Space includes/excludes; Enter/double-click inspects without altering selection.
- Added explicit included/omitted/outside-filter counts, Clear filters, ordinary-language staged status and notices for newly detected or disappearing selected paths. Mass selections are fixed snapshots; refresh never includes new paths automatically.
- Added per-file immutable diff navigation, left-out context, local Safety results and Summary. Warnings and intentional omissions must be acknowledged; blocking findings cannot be approved. Bounded previews disclose truncation.
- Added bounded secret-pattern and size checks on exact Git blobs and commit messages. Push checks cover older outgoing versions and messages, including deleted-at-tip secrets. Scan budget failures stop the action. Existing partial staging and Git ignore behavior remain protected.
- Bound approved reviews to the effective author and recheck live status immediately before commit confirmation. Added repository-only identity editing. Status failures temporarily disable inclusion and commit.
- Isolated system credential discovery/logout from repository-local configuration. Improved process-tree timeout handling, bounded output, log redaction and escaped filename display. Explicit diff options resist config-based omission; replacement refs cannot hide scanned history.
- Separated Git backend, Workspace controller and scanner modules for maintainability. Retained native build pipeline and source Debian packaging, including all new runtime modules.
- Expanded Git, account, scanner, bulk-selection and headless controller coverage. Real native GUI tests are supplied for CI but could not execute in the current display-less environment. Removed outdated screenshot references from current documentation.

## 2.4.0 — Workspace refinement

- Replaced redundant repository card and large metrics with a compact sync strip and inline change counts; expanded the file list.
- Organized Workspace as Changes, Review & commit, and Publish. Removed the duplicate approved-file list and redundant whole-root button (root still available through Choose paths; Select visible covers the unfiltered list).
- Made the active commit source explicit: staged mode shows actual staged paths, disables working-file selection and preserves the previous working selection. The Selected filter and count follow the active source.
- Commit requires both a valid approval and a nonblank message. No-op selection preserves approval. Review opens on the diff; the current next action is highlighted.
- Commit/push remain on Workspace on success; commit errors keep the draft. Foreground operations temporarily lock the editor; auto-refresh does not. Warnings remain visible and operations are logged.
- Retained desktop packaging, authentication, three themes and existing Git safety controls. Updated screenshots and added three GUI regression tests.

## 2.3.0 — Desktop distribution

- Windows x64 and Linux x86_64 packaging recipes, native PyInstaller executable, Windows per-user Inno Setup installer, Linux AppImage and Debian package. Optional source-based Debian package for system Python.
- Native app icon, Windows launcher, Linux desktop entry and user-profile settings. Existing Linux settings preserved.
- Windows-compatible process launch, timeouts, subprocess path resolution and non-interactive credential discovery; bundled-library isolation for external Git and gh.
- Settings: dependency checks at startup and on demand, official install guidance, configurable public release source and explicit update check. No automatic download, installation or Git operation.
- GitHub Actions tests and builds on both platforms, smoke tests, SHA256 checksums, draft releases only after successful builds and a matching version tag.
- Existing Git review, account, autorefresh, history and themes preserved. Windows-specific and frozen-package validation remains pending CI; Linux source regression and source package smoke tests performed locally.

## 2.2.0 — Workflow and safe automatic refresh

- English application UI, dialogs, status messages, account messages and documentation. Git subprocess output requested in English.
- Read-only local auto-refresh every 10 seconds; background worker, modal and busy guards, stale-result rejection, preserved selection, draft and valid approvals. Persisted opt-out in Settings.
- Reordered workspace: review, approved selection, commit message, local commit and separately reviewed push.
- One context-sensitive review button for selected files or existing staged changes. Conditional Unstage all beside review. Partial staging is preserved and reviewed exactly.
- Push preview uses live remote tip, destination, exact local commit, outgoing count, up to 100 subjects and net file statistics. Non-forced push only; stale target blocks execution.
- Explicit fast-forward-only update with incoming preview; dirty and diverged branches blocked. Refresh tracking refs after successful remote actions, report refresh failures separately.
- Prevent implicit path expansion on file/directory changes. Check author identity before staging. Preserve drafts on failure and prompt before explicit repository/branch changes.
- Better index/worktree status display, conflict labels, risk color, action availability and recovery from detached HEAD. Remote and branch controls grouped separately.
- Time limits for Git commands, token/URL credential redaction in logs, continued automatic account discovery and confirmed targeted sign-out.
- 45 automated tests and refreshed real GUI screenshots.

## 2.1.0

- Dedicated workspace, repository, history, account, settings and log pages; removed duplicate navigation and diff display.
- Existing GitHub CLI, HTTPS and SSH authentication discovery and confirmed targeted sign-out.
- 35 regression tests.

## 2.0.0

- PackMount-inspired sidebar and panel layout, Dark/Light/Midnight themes, recent repositories, GitHub repository browser, branch management, history, filters, activity log and sensitive filename warning.

## 1.0.0

- Initial local Git review/commit/push GUI with root, folder and individual file selection, hidden files and isolated preview.
