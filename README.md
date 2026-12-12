# GitHub Commit GUI

**Version 2.6.1 · Windows and Linux · Local desktop app**

Select and review the exact files you want to commit, keep commits local until you approve a push, and create GitHub release tags from the Repository page. The interface is in English and includes Dark, Light and Midnight themes.

[Workspace guide](docs/WORKSPACE.md) · [Build and releases](docs/BUILD.md) · [Safety and privacy](docs/SAFETY.md) · [Changelog](CHANGELOG.md)

## Get started

### Requirements

- Windows 10/11 x64 or Linux x86_64 with glibc 2.35 or later.
- Git 2.29 or later.
- Python 3.9 or later with Tk when running from source.
- GitHub CLI (`gh`) is optional, but enables GitHub sign-in and repository browsing. SSH can be used if it is already configured.

### Install a release

Download the package for your computer from the project's GitHub Releases page:

| File | Use |
|---|---|
| `GitHubCommitGUI-Windows-x64-Setup.exe` | Install on Windows; adds a Start menu shortcut |
| `GitHubCommitGUI-Windows-x64.exe` | Portable Windows app |
| `GitHubCommitGUI-Linux-x64.AppImage` | Portable Linux app |
| `GitHubCommitGUI-Linux-amd64.deb` | Install on Debian, Ubuntu or Linux Mint |

If you built the optional source-based Debian package, install it with:

```bash
sudo apt install ./GitHubCommitGUI-Linux-source_2.6.1_all.deb
```

### Run from source

Keep the complete extracted folder together. On Linux Mint, Ubuntu or Debian:

```bash
sudo apt install git gh python3 python3-tk
unzip github-commit-gui-2.6.1.zip
cd github-commit-gui-2.6.1
bash start.sh
```

On Windows, install Git and optionally GitHub CLI, install Python with Tcl/Tk, extract the ZIP, then start `start.bat`.

## Everyday workflow

1. **Open a project** from **Repository**, or use **Clone by URL** with a GitHub or private Git server HTTPS/SSH URL.
2. **Choose and review files** in **Workspace**. Existing partially staged changes are preserved.
3. **Commit locally** after checking the author, message and selected changes.
4. **Publish separately** with **Review push**. Check the GitHub repository, branch and outgoing commits before confirming.

The app does not push automatically after a commit. For the available review and safety options, see the [Workspace guide](docs/WORKSPACE.md).

## Create a GitHub release

The Repository page checks the current commit for a compatible GitHub Actions workflow and loads existing stable version tags. If the workflow creates draft releases from version tags, **Prepare new release…** lets you edit the next tag and enter release notes. The app updates the version in `platform_support.py`, the Windows installer, user-facing version references and `CHANGELOG.md`.

1. Open **Repository → Prepare new release…**. Check the latest stable tag, edit the suggested new tag if needed, and enter notes users will find useful.
2. Review the generated file changes, commit them in **Workspace**, and push the branch to GitHub.
3. Return to **Repository → Publish release tag…**. Confirm the tag and commit. The app pushes only that annotated tag.
4. GitHub Actions runs the Linux and Windows checks and builds. When they pass, it creates a draft release with the matching changelog notes. Review the draft and publish it on GitHub.

The tag must be a stable `vMAJOR.MINOR.PATCH` version and newer than the existing stable tag. The app does not replace existing tags. Preparing a release only edits local files; it never commits or pushes them for you. The release controls appear only for a GitHub remote whose committed `.github/workflows/build-release.yml` contains the expected version check and draft-release step. A normal branch push or **Run workflow** does not create a release. See [Build and releases](docs/BUILD.md) for setup and troubleshooting.

Use **Repository → Release history…** to see stable tags, retry a local tag on the current commit, or check a build. Build status and draft links use the signed-in GitHub CLI account.

## Private Git servers

Use **Clone by URL** or **Connect origin** with a repository URL such as `https://git.example.org/team/project.git` or `ssh://git@git.example.org:2222/team/project.git`. Git uses your configured credential helper or SSH keys. Configure and verify access in Git before opening the repository in the app. The release controls are available for github.com repositories.

## Sign-in and settings

The app checks existing GitHub CLI, HTTPS-helper and SSH authentication. It does not store access tokens. **GitHub account** includes sign-in, sign-out, workflow-file access and repository-specific author identity. **Settings** includes themes, automatic local refresh, dependencies and published-release checks.

If GitHub rejects a push that changes workflow files, use **GitHub account → Workflow file access** and follow the on-screen steps. This is separate from permission to publish a release.

## More help

- [Workspace: selecting, reviewing, committing and publishing](docs/WORKSPACE.md)
- [Build, release tags, GitHub Actions and packages](docs/BUILD.md)
- [Safety checks and their limits](docs/SAFETY.md)
- [Recent changes](CHANGELOG.md)
