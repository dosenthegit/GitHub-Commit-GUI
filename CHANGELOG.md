# Changelog

## 2.6.1 — Guided release preparation — 2026-12-12

- Detect whether the committed GitHub Actions workflow supports version-tag draft releases and show the latest stable remote tag.
- Prepare a release by editing the tag and notes in the app. Update the version source, Windows installer, user-facing version references and changelog together; changes remain local for review and commit.
- Keep tag publication as a separate step after the updated branch commit is pushed, so the workflow builds the tagged source and creates a draft only after checks pass.
- Add regression coverage for workflow detection, version updates, changelog notes and rejection of older tags.

## 2.6.0 — Release tracking and private Git servers

- Suggest the version tag from the committed source and stop tags that would fail the included workflow version check.
- Browse local and GitHub release tags, retry a local tag and inspect Actions build status with links to the run and release.
- Add the matching changelog section to GitHub release drafts.
- Clone, fetch and push over HTTPS or SSH to your own Git server.

## 2.5.9 — Release tag checks

- Require the release commit to be on the GitHub branch before sending its tag.
- Disable submodule pushes during release tagging and distinguish retrying an existing local tag in the confirmation.

## 2.5.8 — Release tags and clearer release guidance — 2026-12-11

- Added **Repository → Tag release…** to review and publish an annotated stable version tag for the current clean commit. Only the exact tag is pushed; existing local or GitHub tags are never overwritten.
- After GitHub confirms the tag, the app explains that the build workflow will prepare a draft release after its checks pass.
- Simplified the README around installation, the everyday commit workflow and publishing a release. Expanded the build guide with app-based tagging and draft-release steps.

## 2.5.7 — Absolute external tool lookup — 2026-12-11

- Resolved Git and GitHub CLI to absolute executable paths before changing the child process working directory. Relative `PATH` entries can no longer select a same-named executable from a repository or temporary directory.
- Kept the existing Windows `.exe` requirement and now reject unresolved or relative tool paths on every supported platform.

## 2.5.6 — Tcl lifecycle and safe shutdown — 2026-12-11

- Fixed GUI/Tcl test teardown retaining interpreter reference cycles that could later be collected by a background Git thread. Timers, callbacks and interpreter references are released on the creating thread after owned workers stop.
- Added an isolated-process regression for the fatal `Tcl_AsyncDelete` cleanup failure and worker-lifecycle checks. Existing clone/init/branch recovery and native GUI tests remain enabled.
- Tracked foreground Git, automatic refresh and advisory/detail-read workers. Window destruction now waits asynchronously for actual worker exit; receiving a completion event alone is not treated as proof that the thread has exited.
- Integrated the Node.js 24 workflow update: checkout 7.0.1, setup-python 7.1.0, upload-artifact 7.0.2 and download-artifact 8.0.2, each pinned to its release commit. Python 3.12, native package tests and draft-release gates remain configured.

## 2.5.5 — Windows test portability — 2026-12-11

- Fixed the account-isolation test's selective Git discovery mock to forward optional arguments, including the explicit `path` used by Windows executable resolution. The real credential-isolation check still runs.
- Wrote progress-test output through binary stdout so Windows text newline translation cannot turn the intended CRLF into CRCRLF. Added a real-pipe regression for split CRLF, intentional blank lines and final unterminated output; the production stream parser remains unchanged.
- Compared recovered repository directories using filesystem identity, allowing Windows 8.3 aliases and long paths to identify the same directory. Exercised alternate path spelling in the initialization recovery test while retaining all clone/init/branch outcome assertions.
- Updated version metadata and build guidance. The complete CI regression gate remains required; no test is disabled or newly skipped. The corrected Windows build and installer still need their native CI run.

## 2.5.4 — Workflow file access — 2026-12-11

- Added one **Workflow file access** card on GitHub account with detected permission status. Confirmed access, confirmed missing scope and unknown scope metadata remain distinct; a saved preference cannot claim GitHub permission.
- Added **Enable workflow access…** for a verified GitHub CLI sign-in. It requests the additional `workflow` scope through browser approval, then rechecks the credential rather than assuming permission was granted.
- Kept **Connect Git HTTPS** separate for repositories that use another credential helper. Existing local commits can be published by returning to **Review push** after access is resolved; granting permission never creates a commit or pushes automatically.
- Documented external token handling and the distinction between workflow-file write permission and repository Actions settings. Retained review/safety options, non-forced push, process cancellation and recovery behavior.

## 2.5.3 — Responsive operations and recovery — 2026-12-11

- Fixed native Tcl file choosers and message boxes terminating background result polling. Bounded event and log processing and isolated UI callback failures so a dialog or verbose command cannot stop the main result loop.
- Added **Cancel operation**, current phase and elapsed time during foreground work. Read-only navigation remains available while selection, the message editor and repository-changing actions stay locked.
- Made startup account/dependency discovery advisory background work and rejected stale discovery results after newer explicit actions.
- Chunked large Workspace/review lists, preserved inclusion and live highlights across superseded renders, cancelled outdated per-file reads, and avoided generating an unused combined review patch. Reduced repeated readiness subprocesses while retaining linked-worktree checks.
- Requested clone/fetch/push progress and handled carriage-return progress updates. Added operation cancellation and bounded recovery without retrying mutations or rolling back working files, staging or partial clone folders.
- Bounded late output from background hooks after Git exits, and checked commit outcomes after interrupted reporting so an already-created commit is not blindly described as failed.
- Separated completed clone/init/branch outcomes from failed follow-up status snapshots. The actual repository opens with unavailable status and a refresh request when only that status read fails.
- Suppressed inherited/configured credential prompts for repository transport while retaining stored credentials and explicit SSH/CA configuration. Required hooks, filters and signing are not silently disabled.
- Added local workflow-recovery and prompt-suppression regressions alongside responsiveness and subprocess lifecycle coverage. Native GUI, Windows and installer checks still require the supplied CI and a desktop environment.

## 2.5.2 — Independent review and safety options

- Added **Exact review** and **Safety checks** in Workspace → Review & commit. Both default to on, are remembered across sessions and can be changed independently.
- With Exact review off, Commit locally prepares the chosen/staged versions directly and retains the final commit confirmation. Safety findings are still presented and enforced when Safety checks is on.
- Safety checks can be disabled for local content, commit-message and outgoing-history scans. Disabled scans are clearly labelled; no-findings wording cannot imply that a skipped scan passed.
- Changing either option clears the existing approval and rejects stale results. Options are locked during active tasks and dialogs. Explicit push review, partial staging and Git consistency guards remain in all four combinations.

## 2.5.1 — Workspace status

- Added a compact Workspace status card below Publish, with theme-aware state labels, a current operation or next-step message, and progress during foreground tasks.
- Collected synchronization information, the last important activity and the last successful local check in the card. Remote counts remain explicitly based on cached local refs; auto-refresh makes no extra network requests.
- Retained meaningful results across routine refreshes. Preparation and cancellation cannot appear as a completed commit/push; warnings and post-operation refresh failures remain distinct from successful operations.
- Removed the duplicate Workspace sync strip and footer. Other pages keep their statusbar; file selection, staged reviews, commit/push confirmation and safety checks retain their behavior.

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
