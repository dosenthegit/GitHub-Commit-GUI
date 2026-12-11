# GitHub Commit GUI

**Version 2.5.0 · Windows / Linux · Local desktop application**

Choose changes confidently, inspect exact file versions, create a local commit and publish a reviewed set of commits to GitHub. The interface uses the PackMount-inspired sidebar, clear workflow cards, and Dark, Light and Midnight themes. The application and documentation are in English.

[Workspace guide](docs/WORKSPACE.md) · [Safety model](docs/SAFETY.md) · [Build and release](docs/BUILD.md) · [Changelog](CHANGELOG.md)

## What's new

- **Include all** is a visible, counted action. Include filtered results, whole folders, highlighted rows or individual files without checking each row manually.
- An integrated folder tree shows empty, partial and full inclusion. Switch to a flat list when that is easier. The separate path-selection dialog is removed.
- Counts distinguish included files, omitted changes and included files outside the current filters. Newly detected files stay outside the selection until explicitly included.
- Review has a per-file diff navigator, **Left out**, **Safety** and **Summary** tabs. Existing partial staging remains exact and read-only.
- Local checks inspect the actual Git blobs for supported credential/private-key patterns, size limits and incomplete scans. Blocking findings stop commit/push; warnings require acknowledgement in the review.
- Push checks include earlier outgoing file versions and commit messages, even when the final file was subsequently deleted. System account discovery is isolated from repository-local credential configuration.

**Verification status:** the source, Git backend, safety checks, account isolation and headless Workspace controller are tested on Linux. Native GUI rendering, Windows execution and frozen installers must still pass the supplied CI and desktop checks. This environment could not start a graphical display. Existing 2.4.0 screenshots are not presented as evidence of the new interface.

## Install and start

### Linux Mint / Ubuntu / Debian: source package

The supplied source-based Debian package installs the application, icon, launcher and desktop entry. Python/Tk and Git remain system dependencies.

```bash
sudo apt install ./GitHubCommitGUI-Linux-source_2.5.0_all.deb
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
unzip github-commit-gui-2.5.0.zip
cd github-commit-gui-2.5.0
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

1. **Open a project.** Use **Repository** to open a local root, choose a recent repository, clone from GitHub, or initialize a new local project. Connect a new project to an empty GitHub repository. Clone instead if the remote already has history.
2. **Choose changes.** In **Workspace**, use **Include all (N)** for every current change in the project. Or use folder checkboxes, search, filters and **Include shown** for a smaller commit. Hidden files and deletions are included in Git's change list; ignore rules remain respected.
3. **Review.** Click **Review selected**. Inspect file diffs, left-out changes and safety findings. Acknowledge applicable warnings and intentional omissions, then approve. If staging already exists, **Review staged** uses those exact versions, including partially staged files.
4. **Commit locally.** Enter a message. The app checks live local status again, shows the branch, author and remaining changes, then asks for confirmation. It revalidates the reviewed tree and identity before committing. Success keeps you in Workspace; a failure preserves the draft.
5. **Publish separately.** Click **Review push**. Check the actual GitHub destination, branch, outgoing commits and safety results. Confirm to perform a normal, non-forced push of the exact reviewed commit. No automatic push follows a local commit.

For detailed selection rules, staged-mode behavior and keyboard controls, read the [Workspace guide](docs/WORKSPACE.md).

## Navigation

| Page | Purpose |
|---|---|
| Workspace | Inclusion, read-only inspection, exact review, local commit and separately reviewed push |
| Repository | Open, clone, initialize, recent projects, origin, fetch, fast-forward update and branches |
| Commit history | Latest 100 local commits and commit details |
| GitHub account | Detect/sign in/sign out, connect Git HTTPS and set repository-specific author identity |
| Settings | Themes, automatic refresh, dependencies and update checks |
| Activity log | Operation output and actionable failures |

## Authentication and author identity

At startup the application checks existing GitHub CLI authentication, then the system HTTPS credential helper, then an existing SSH key where appropriate. Verification has time limits and uses the GitHub API or SSH greeting. A configured Git author name is never treated as proof of GitHub sign-in.

Account commands run in a private neutral directory. They cannot discover a repository-local credential helper from the application's launch directory or temporary parent directory. Normal user-level Git, gh and SSH configuration remains available. The account shown may differ from the actual identity used by a particular repository transport; GitHub enforces repository permissions.

**Sign in** uses GitHub CLI's browser/device flow. The one-time code appears in Activity log, with a browser link if needed. **Connect Git HTTPS** configures gh as Git's HTTPS helper after confirmation. The account repository browser lists up to 100 owned repositories; use a clone URL for other repositories.

**Sign out** re-verifies the same account before targeted CLI logout or HTTPS credential rejection. This can affect other Git clients using those system credentials. It does not remove SSH keys or end browser sessions. Environment tokens must be removed outside the application. Tokens are not stored in app settings; helper credentials are used temporarily in memory for verification. A fresh check reports whether another authentication method remains.

**Set repository identity…** saves the author name and email only for the open repository. Global Git identity is unchanged. The effective author appears in Workspace and the review; changing it invalidates an existing approval. A GitHub noreply email is accepted.

## Refresh and synchronization

Local auto-refresh runs every 10 seconds by default. It pauses for foreground work and modal dialogs, ignores stale results, and preserves the message, selection, filters, scroll position and valid approvals. Unchanged lists are not rebuilt. New paths are never silently selected. Missing or clean selected paths are removed with a visible notice. A branch change clears the old selection. Failure to read status disables commit/inclusion until a successful refresh.

Automatic refresh does not fetch, pull, commit, push or re-check network authentication. The timestamp in the footer refers to local status. Ahead/behind is explicitly based on cached `origin/<branch>` refs. **Fetch origin** updates those refs. **Update from origin** checks the live matching branch and requires a clean working tree, a review and a fast-forward. Divergence requires manual resolution.

Branch switches and creation require a clean working tree. A detached HEAD can be recovered through a local branch. Draft-discard confirmation protects explicit repository/branch changes. Merge/rebase conflict resolution, stash, history rewriting, branch deletion and force push are outside this application's scope.

## Security boundaries

The app checks actual reviewed Git data, preserves partial staging, refuses implicit file-selection expansion and rechecks the commit/push target before execution. High-confidence supported credential patterns and files above GitHub's regular-Git size limit are blocking findings. Sensitive filenames, binary/non-UTF-8 files, symlinks, suspicious assignments and incomplete scans require attention.

**The scanner is bounded and cannot guarantee that a repository is secret-free.** It does not decrypt/unpack archives, validate credentials with providers, inspect already-published remote history or traverse submodule repositories. Git hooks, filters and helpers remain executable parts of trusted Git configuration. A hook/concurrent writer can alter a commit; the app detects a resulting tree mismatch and warns. Review that history before publishing.

See [Safety model](docs/SAFETY.md) for precise scan limits, failure behavior, logs, submodules, timeout handling and verification limits.

## Settings and updates

Theme, recent paths, folder view, refresh preference and release source use the existing settings location:

- Linux: `$XDG_CONFIG_HOME/github-commit-gui/settings.json`, or `~/.config/github-commit-gui/settings.json`.
- Windows: `%LOCALAPPDATA%\github-commit-gui\settings.json`.
- Explicit `XDG_CONFIG_HOME` overrides either platform.

Settings use atomic replacement and mode 0600 on Linux; Windows uses the user's profile access controls. Portable executables still use the current user's normal settings and credentials.

**Settings > Application updates** checks a public GitHub repository's latest published stable release. Native builds can embed the repository name; configure it manually for source/source-package installs. The check sends no account token and offers a browser link. It never downloads or installs an update automatically. Drafts, prereleases and private release sources are excluded.

## Verification

Local run for 2.5.0: **147 discovered tests, 122 passed, 25 explicitly skipped** (24 require a graphical display and one is Windows-specific). No executed test failed. The complete source directory was also reviewed through the backend: all 32 source paths were represented, there were no blocking findings, and the real index remained untouched. Binary assets and example credential-like assignments produced the expected warnings.

Headless logic and Git integration tests:

```bash
python3 -m unittest -v test_git_backend test_git_safety test_account test_safety test_workspace test_workspace_controller test_platform
```

Native GUI tests on a Linux test display:

```bash
xvfb-run -a -s '-screen 0 1600x1000x24' python3 -m unittest -v
```

On an interactive Windows/Linux desktop, `python -m unittest -v` runs the GUI suite too. GUI tests are explicitly skipped when Linux has no DISPLAY; headless controller tests are separate and do not claim rendering coverage. CI runs all tests plus frozen executable/installer smoke tests. Real GitHub sign-in/sign-out and GitHub-hosted pushes still need account-based testing; automated network-flow tests use temporary local bare Git repositories, and account API replies are simulated.

## Troubleshooting

```bash
gh auth status --hostname github.com
gh auth login --hostname github.com --git-protocol https --web
gh auth setup-git --hostname github.com
```

For workflow-file permissions, use `gh auth refresh --hostname github.com --scopes workflow`. For SSH, verify GitHub's host fingerprint before trusting a new key. Check Activity log for failures; inspect it before sharing because paths, filenames, ordinary Git output and temporary sign-in codes can remain.

References: [Git add and ignore rules](https://git-scm.com/docs/git-add) · [Git credential helpers](https://git-scm.com/docs/gitcredentials) · [GitHub CLI logout](https://cli.github.com/manual/gh_auth_logout) · [GitHub file size limits](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github).
