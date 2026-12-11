# GitHub Commit GUI

**Version 2.5.6 · Windows / Linux · Local desktop application**

Choose changes confidently, inspect exact file versions, create a local commit and publish a reviewed set of commits to GitHub. The interface uses the PackMount-inspired sidebar, clear workflow cards, and Dark, Light and Midnight themes. The application and documentation are in English.

[Workspace guide](docs/WORKSPACE.md) · [Safety model](docs/SAFETY.md) · [Build and release](docs/BUILD.md) · [Changelog](CHANGELOG.md)

## What's new in 2.5.6

- **Tcl/Tk cleanup:** GUI and real-Tcl test fixtures release their interpreter references on the creating thread, after their workers have stopped. This addresses the fatal `Tcl_AsyncDelete: async handler deleted by the wrong thread` crash that could surface during a later Git test.
- **Responsive shutdown:** the app tracks its Git and background-read workers and waits for their actual exit before destroying the window. Closing continues through the GUI event loop, with cancellation and repository-state recovery retained.
- **Regression coverage:** an isolated process exercises interpreter cleanup followed by garbage collection in another thread. Worker-lifecycle checks cover shutdown ordering and late callbacks.
- **Node.js 24 build actions:** the previously supplied workflow update is included, with all four GitHub Actions pinned to their verified release commits.

**Workflow file access** from 2.5.4 remains under **GitHub account**. **Enable workflow access…** requests the additional scope for a verified GitHub CLI sign-in through browser approval, then checks the result. **Connect Git HTTPS** remains a separate action. After access is granted, return to **Workspace → Review push** to publish the existing local commit. Operation progress, cancellation, responsive large lists and recovery also remain available.

**Exact review** and **Safety checks** remain independent options in **Workspace → Review & commit**, both on by default. Their preferences are remembered. Partial staging, path/branch/author consistency, final commit confirmation, explicit push confirmation and non-forced push remain in every mode.

**Verification status:** the source, Git backend, safety checks, account isolation and headless Workspace controller are tested on Linux. Native GUI rendering, Windows execution and frozen installers must still pass the supplied CI and desktop checks. A graphical display is unavailable in this environment.

## Install and start

### Linux Mint / Ubuntu / Debian: source package

The supplied source-based Debian package installs the application, icon, launcher and desktop entry. Python/Tk and Git remain system dependencies.

```bash
sudo apt install ./GitHubCommitGUI-Linux-source_2.5.6_all.deb
```

Start **GitHub Commit GUI** from the application menu, or run:

```bash
github-commit-gui
```

GitHub CLI (`gh`) is recommended for browser sign-in and the account repository list. The package recommends it through apt; if it is missing, **Settings > System dependencies** provides installation guidance. Removing the application with `sudo apt remove github-commit-gui` preserves repositories, user settings and system credentials.

### Run the complete source directory

Linux:

```bash
sudo apt update
sudo apt install git gh python3 python3-tk openssh-client
unzip github-commit-gui-2.5.6.zip
cd github-commit-gui-2.5.6
bash start.sh
```

Windows:

```powershell
winget install --id Git.Git -e
winget install --id GitHub.cli -e
```

Install Python 3.12 x64 with Tcl/Tk, extract the complete ZIP, then double-click `start.bat` or run `py -3 github_commit_gui.py`. Restart the app after installing Git/gh so it sees the updated PATH.

Keep the entire source directory together: the main script now uses `workspace_ui.py`, `workspace.py`, `git_backend.py`, `safety.py`, `account.py`, `platform_support.py` and `assets/`. Running from source requires Python 3.9+ and Git 2.29+. No third-party Python packages are required at runtime. Native OS dialogs can follow the system language.

### Native release packages

The included build workflow produces these files **after a successful native CI run**:

| Platform | Artifact | Use |
|---|---|---|
| Windows x64 | `GitHubCommitGUI-Windows-x64.exe` | Run directly |
| Windows x64 | `GitHubCommitGUI-Windows-x64-Setup.exe` | Per-user installer and uninstaller |
| Linux x86_64 | `GitHubCommitGUI-Linux-x64.AppImage` | Make executable and run |
| Debian / Ubuntu / Mint amd64 | `GitHubCommitGUI-Linux-amd64.deb` | Install with apt |

These native packages bundle Python/Tk and use the user's existing Git, gh and SSH. They are distinct from the supplied source-based Debian package. Targets are Windows 10/11 x64 and Linux x86_64 with glibc 2.35+ and X11/XWayland (for example Ubuntu 22.04+, Mint 21+ or Debian 12+). Native ARM and macOS packages are not provided. Windows builds are unsigned unless you configure signing separately. See [Build and release](docs/BUILD.md).

## Everyday workflow

The default workflow keeps both **Exact review** and **Safety checks** enabled.

1. **Open a project.** Use **Repository** to open a local root, choose a recent repository, clone from GitHub, or initialize a new local project. Connect a new project to an empty GitHub repository. Clone instead if the remote already has history.
2. **Choose changes.** In **Workspace**, use **Include all (N)** for every current change in the project. Or use folder checkboxes, search, filters and **Include shown** for a smaller commit. Hidden files and deletions are included in Git's change list; ignore rules remain respected.
3. **Review.** Click **Review selected**. Inspect file diffs, left-out changes and safety findings. Acknowledge applicable warnings and intentional omissions, then approve. If staging already exists, **Review staged** uses those exact versions, including partially staged files.
4. **Commit locally.** Enter a message. The app checks live local status again, shows the branch, author and remaining changes, then asks for confirmation. It revalidates the reviewed tree and identity before committing. Confirmed success keeps you in Workspace and clears the draft; an unsuccessful or unresolved result preserves it.
5. **Publish separately.** Click **Review push**. Check the actual GitHub destination, branch, outgoing commits and safety results. Confirm to perform a normal, non-forced push of the exact reviewed commit. No automatic push follows a local commit.

To skip manual file-version approval, turn off **Exact review** in Workspace. **Commit locally** then prepares the selected or staged versions, presents applicable safety findings if checks are enabled, and asks for final confirmation. Push still has its own destination/outgoing-commit approval. See all four option combinations, selection rules and keyboard controls in the [Workspace guide](docs/WORKSPACE.md).

## Monitor or stop an operation

The header displays the active phase and elapsed time; **Workspace status** shows the important result and next step. **Activity log** contains the detailed Git output. You can move between pages while an operation runs. Commands that would change repository state, file inclusion or the current draft remain disabled until it finishes.

Use **Cancel operation** to request a stop. The app stops its active subprocesses and checks the resulting repository state. A cancellation request can arrive after Git has already created a commit or changed a branch, so it is not a promise that nothing changed. Read the resulting status before retrying. Working files and staging are preserved, partial clone folders are not deleted, and the original action is never repeated automatically.

If cloning or initialization completes but the first status read fails, the new repository opens with **Refresh required**. Use **Refresh** when the reported problem is resolved. If a clone stops before completion, inspect its destination; use **Open root folder** if it is a usable repository, or select a different destination for a new clone. The application does not overwrite an existing destination.

## Navigation

| Page | Purpose |
|---|---|
| Workspace | Inclusion, read-only inspection, exact review, local commit, separately reviewed push and concise activity status |
| Repository | Open, clone, initialize, recent projects, origin, fetch, fast-forward update and branches |
| Commit history | Latest 100 local commits and commit details |
| GitHub account | Detect/sign in/sign out, check or enable workflow file access, connect Git HTTPS and set repository-specific author identity |
| Settings | Themes, automatic refresh, dependencies and update checks |
| Activity log | Operation output and actionable failures |

## Authentication and author identity

At startup the application checks existing GitHub CLI authentication, then the system HTTPS credential helper, then an existing SSH key where appropriate. These advisory checks run in the background, so local repository work can start while account discovery is pending. Verification has time limits and uses the GitHub API or SSH greeting. A configured Git author name is never treated as proof of GitHub sign-in.

Account commands run in a private neutral directory. They cannot discover a repository-local credential helper from the application's launch directory or temporary parent directory. Normal user-level Git, gh and SSH configuration remains available. The account shown may differ from the actual identity used by a particular repository transport; GitHub enforces repository permissions.

**Sign in** uses GitHub CLI's browser/device flow. The one-time code appears in Activity log, with a browser link if needed. **Connect Git HTTPS** configures gh as Git's HTTPS helper after confirmation. The account repository browser lists up to 100 owned repositories; use a clone URL for other repositories.

**Sign out** re-verifies the same account before targeted CLI logout or HTTPS credential rejection. This can affect other Git clients using those system credentials. It does not remove SSH keys or end browser sessions. Environment tokens must be removed outside the application. Tokens are not stored in app settings; helper credentials are used temporarily in memory for verification. A fresh check reports whether another authentication method remains.

**Set repository identity…** saves the author name and email only for the open repository. Global Git identity is unchanged. The effective author appears in Workspace and the review; changing it invalidates an existing approval. A GitHub noreply email is accepted.

### Workflow file access

GitHub can reject an HTTPS push that adds or changes `.github/workflows/` files when its OAuth credential lacks the `workflow` scope. The local commit still exists. GitHub defines this scope for adding and updating workflow files; it does not grant repository access that the account otherwise lacks. See [GitHub's OAuth scope documentation](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps).

1. Open **GitHub account** and check the **Workflow file access** card.
2. With a verified GitHub CLI sign-in, choose **Enable workflow access…** and approve the additional access in GitHub's browser flow. The one-time code and browser guidance appear in Activity log when needed.
3. Wait for the account check to confirm the new permission. If Git uses another HTTPS helper, use **Connect Git HTTPS** separately and confirm that change.
4. Return to **Workspace → Review push**, check the destination and outgoing commits, and confirm the push again. **No new commit is needed.**

The card distinguishes confirmed permission, confirmed missing scope and unknown permission. Unknown can mean that the credential does not expose OAuth scope metadata, the account uses SSH, or verification failed. An unknown result is not proof that access is missing. **Enabled** describes the checked credential, not a guarantee that every repository or another Git helper will accept the push.

The enable action uses GitHub CLI's stored sign-in. Environment tokens, fine-grained personal access tokens and credentials managed by another helper may need changes in their own provider settings. A fine-grained token uses repository permissions: select the intended repository and the required **Contents: read and write** and **Workflows: read and write** access for workflow-file changes. These are distinct from the classic OAuth `workflow` scope. See [GitHub's token permission reference](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens).

Workflow file access grants permission to publish workflow files. Enabling or running GitHub Actions for a repository is a separate repository setting; this account action does not change it.

## Refresh and synchronization

Local auto-refresh runs every 10 seconds by default. It pauses for foreground work and modal dialogs, ignores stale results, and preserves the message, selection, filters, scroll position and valid approvals. Unchanged lists are not rebuilt. New paths are never silently selected. Missing or clean selected paths are removed with a visible notice. A branch change clears the old selection. Failure to read status disables commit/inclusion until a successful refresh.

Automatic refresh does not fetch, pull, commit, push or re-check network authentication. The check time in **Workspace status** refers to local status. Ahead/behind is explicitly based on cached `origin/<branch>` refs. **Fetch origin** updates those refs. **Update from origin** checks the live matching branch and requires a clean working tree, a review and a fast-forward. Divergence requires manual resolution.

Branch switches and creation require a clean working tree. A detached HEAD can be recovered through a local branch. Draft-discard confirmation protects explicit repository/branch changes. Merge/rebase conflict resolution, stash, history rewriting, branch deletion and force push are outside this application's scope.

## Security boundaries

In every mode, the app preserves partial staging, refuses implicit file-selection expansion and rechecks the exact commit/push target before execution. With **Safety checks** enabled, supported credential patterns and files above GitHub's regular-Git size limit are blocking findings; sensitive filenames, binary/non-UTF-8 files, symlinks, suspicious assignments and incomplete scans require attention. Turning checks off skips those scanner findings for local commits, commit messages and outgoing history. Disabled checks are labelled explicitly and never presented as a passed scan.

**The scanner is bounded and cannot guarantee that a repository is secret-free.** It does not decrypt/unpack archives, validate credentials with providers, inspect already-published remote history or traverse submodule repositories. Git hooks, filters and helpers remain executable parts of trusted Git configuration. A hook/concurrent writer can alter a commit; the app detects a resulting tree mismatch and warns. Review that history before publishing.

See [Safety model](docs/SAFETY.md) for precise scan limits, failure behavior, logs, submodules, timeout handling and verification limits.

## Settings and updates

Theme, recent paths, folder view, refresh preference, the two Workspace review/check options and release source use the existing settings location:

- Linux: `$XDG_CONFIG_HOME/github-commit-gui/settings.json`, or `~/.config/github-commit-gui/settings.json`.
- Windows: `%LOCALAPPDATA%\github-commit-gui\settings.json`.
- Explicit `XDG_CONFIG_HOME` overrides either platform.

Settings use atomic replacement and mode 0600 on Linux; Windows uses the user's profile access controls. Portable executables still use the current user's normal settings and credentials.

**Settings > Application updates** checks a public GitHub repository's latest published stable release. Native builds can embed the repository name; configure it manually for source/source-package installs. The check sends no account token and offers a browser link. It never downloads or installs an update automatically. Drafts, prereleases and private release sources are excluded.

## Verification

The supplied suite covers real local Git operations, selection and staging, bounded safety checks, optional-check behavior, account isolation, platform helpers and headless Workspace behavior. Recovery tests distinguish completed clone/init/branch operations from a later failed snapshot. Status tests cover state priorities and avoid treating cached remote references as live GitHub verification.

Headless logic and Git integration tests:

```bash
python3 -m unittest -v test_git_backend test_git_safety test_backend_runtime test_optional_checks_backend test_account test_workflow_permissions test_workflow_account_ui test_safety test_workspace test_workspace_status test_workspace_controller test_responsiveness test_workflow_recovery test_platform
```

Native GUI tests on a Linux test display:

```bash
xvfb-run -a -s '-screen 0 1600x1000x24' python3 -m unittest -v
```

On an interactive Windows/Linux desktop, `python -m unittest -v` runs the GUI suite too. GUI tests are explicitly skipped when Linux has no DISPLAY; headless controller tests are separate and do not claim rendering coverage. CI runs all tests plus frozen executable/installer smoke tests. Real GitHub sign-in/sign-out and GitHub-hosted pushes still need account-based testing; automated network-flow tests use temporary local bare Git repositories, and account API replies are simulated.

## Troubleshooting

### Push rejected because the OAuth App lacks workflow scope

Use **GitHub account → Workflow file access → Enable workflow access…**. You can also add the scope immediately from a terminal with an existing GitHub CLI sign-in:

```bash
gh auth refresh --hostname github.com --scopes workflow
```

Complete the browser approval, then check the account and reported scopes:

```bash
gh auth status --hostname github.com
```

The status command hides the token by default. Keep the token hidden; no token value is needed to diagnose this permission. If the correct CLI account now has workflow access but Git still uses a different HTTPS credential, use **Connect Git HTTPS** in the app, or deliberately configure that connection with `gh auth setup-git --hostname github.com`. Then use **Review push** again for the existing commit. Signing out, recreating the commit and enabling repository Actions are unnecessary for this scope correction.

These commands operate on the active stored GitHub CLI account. An environment-provided token or externally managed fine-grained token must be updated through its own configuration. Official references: [gh auth refresh](https://cli.github.com/manual/gh_auth_refresh), [gh auth status](https://cli.github.com/manual/gh_auth_status), and [authenticating Git over HTTPS](https://docs.github.com/en/github-cli/github-cli/authenticating-with-github-cli#authenticating-git-over-https).

### Other operation or authentication problems

For a slow operation, check the phase and elapsed time in the header, then **Activity log**. Clone/fetch/push progress can pause while the server or an external Git component is working. Use **Cancel operation** if needed, wait for the recovery status, and inspect any reported commit or destination before retrying. Do not remove Git lockfiles or partial clone folders while a Git process is still active.

If Git cannot authenticate without prompting, use **GitHub account → Sign in** or complete the required SSH/credential/signing setup outside the app, then try again. Required hooks and signing are not silently disabled to make a command finish.

```bash
gh auth status --hostname github.com
gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git --hostname github.com
```

For SSH, verify GitHub's host fingerprint before trusting a new key. Check Activity log for failures; inspect it before sharing because paths, filenames, ordinary Git output and temporary sign-in codes can remain.

References: [Git add and ignore rules](https://git-scm.com/docs/git-add) · [Git credential helpers](https://git-scm.com/docs/gitcredentials) · [GitHub CLI logout](https://cli.github.com/manual/gh_auth_logout) · [GitHub file size limits](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github).
