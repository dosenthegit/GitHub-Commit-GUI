# GitHub Commit GUI

**Version 2.6.0 · Windows and Linux · Local desktop app**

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
sudo apt install ./GitHubCommitGUI-Linux-source_2.6.0_all.deb
```

### Run from source

Keep the complete extracted folder together. On Linux Mint, Ubuntu or Debian:

```bash
sudo apt install git gh python3 python3-tk
unzip github-commit-gui-2.6.0.zip
cd github-commit-gui-2.6.0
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

The included GitHub Actions workflow creates a **draft release** after a version tag is pushed and all build checks pass.

1. Update `VERSION` in `platform_support.py` and update the release notes in `CHANGELOG.md`.
2. Commit and push those changes. Make sure the working tree is clean.
3. Open **Repository → Tag release…**. Review the suggested tag from the committed version, such as `v2.6.0`, review the GitHub destination and commit, then confirm.
4. In GitHub, follow the workflow run. When both platform builds pass, review the draft and publish it when ready. The workflow adds the matching section from `CHANGELOG.md`.

The tag must match the version in `platform_support.py`. The app creates an annotated tag and pushes only that tag; it does not push a branch or overwrite an existing tag. A regular push to `main` or **Run workflow** builds and tests the project but does not create a release. For setup and troubleshooting, see [Build and releases](docs/BUILD.md).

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
