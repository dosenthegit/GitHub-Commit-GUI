# Build and release

GitHub Commit GUI 2.5.6. Git 2.29 or newer is required. Build separately on the target operating system. The native packages bundle Python/Tk; system Git and gh remain external so existing credentials and Git configuration remain usable.

## GitHub Actions (recommended)

1. Copy the full source directory into your GitHub repository, including `.github/workflows/build-release.yml` and other hidden files. If GitHub rejects the workflow-file push for missing OAuth scope, open **GitHub account → Workflow file access → Enable workflow access…**, approve the browser request, then return to **Review push**. The existing local commit can be retried after access is resolved. If Git needs to use the CLI credential, **Connect Git HTTPS** is a separate action. [Workflow access help](../README.md#workflow-file-access) covers external tokens and the terminal command.
2. Push to `main` or use **Actions > Build and verify desktop packages > Run workflow**. Pull requests also run the build/test pipeline. On the first run, verify the Linux and Windows jobs, then download their artifacts from the run summary. CI uses Ubuntu 22.04 and Windows Server 2022 x64 with Python 3.12. The workflows are supplied but have not yet been executed by this chat environment.
3. For a release, update `VERSION` in `platform_support.py` (and documentation) and commit. Create a tag that matches the exact version, e.g.:

   ```bash
   git tag -a v2.5.6 -m "Release 2.5.6"
   git push origin v2.5.6
   ```

4. CI runs all regression tests, builds executable packages, smoke-tests the frozen executable and packages, and checks that the tag matches `VERSION`. The release job runs only after both build jobs succeed. It validates the four-file inventory and generates `SHA256SUMS.txt`. It creates a **draft** release with the four files and hashes. Review the build log, test the actual downloads on clean target computers, then publish the draft manually. No release is created on PRs, normal pushes or manual workflow runs. The repository's Actions policies must permit the release job's `contents: write` permission.

Expected release assets:

- `GitHubCommitGUI-Windows-x64.exe`
- `GitHubCommitGUI-Windows-x64-Setup.exe`
- `GitHubCommitGUI-Linux-x64.AppImage`
- `GitHubCommitGUI-Linux-amd64.deb`
- `SHA256SUMS.txt`

Use Linux `sha256sum -c SHA256SUMS.txt` or PowerShell `Get-FileHash -Algorithm SHA256 <filename>` and compare the results with the published list. Checksums detect corruption, not publisher authenticity. The build is not code-signed. Production distribution should use trusted code signing and signing keys managed outside the repository. Before public Debian distribution, set `PACKAGE_MAINTAINER` to your actual maintainer name and email (the default uses a reserved placeholder address). Review workflow dependencies before enabling release permissions. CI uses versioned PyInstaller and appimagetool. Its Node.js 24 Actions are pinned to full release commit hashes, with readable version comments; review those pins when upgrading. External downloaded build tools also need trusted checksum verification for a hardened supply chain.

### Updating after the Windows test failures

Version 2.5.5 corrected the selective `shutil.which` mock, text-mode CRLF translation, and short/long directory-name comparisons. Version 2.5.6 additionally fixes interpreter-lifetime cleanup: an earlier Tcl test could retain a reference cycle and be collected later by a Git worker, aborting the process with `Tcl_AsyncDelete`. The test named when that abort appears is not necessarily the test that retained the interpreter. The fix is covered by an isolated-process regression; no GUI or recovery test has been disabled.

Copy the contents of the new source folder into the existing repository root, review the changed files, commit and push. A push to `main` starts a new build; on another branch, open a pull request or select that branch with **Run workflow**. Open the run for the new commit. **Re-run jobs** on the previous failed run uses the previous commit SHA, so it cannot pick up these fixes. See [GitHub's rerun documentation](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs).

## Local Windows build

Install Python 3.12 x64 with Tcl/Tk, Git, GitHub CLI and [Inno Setup 6](https://jrsoftware.org/isinfo.php). In PowerShell, from the project directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe -m unittest -v
.\.venv\Scripts\python.exe scripts/build.py --repository YOUR-OWNER/YOUR-REPO
$version = .\.venv\Scripts\python.exe -c "from platform_support import VERSION; print(VERSION)"
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DAppVersion=$version" packaging/windows.iss
```

The final files are in `dist/`. The installer uses a stable AppId, installs per user under LocalAppData, adds a Start menu entry and optional desktop shortcut, and preserves Git credentials and settings on uninstall. No system dependencies are installed silently. `--repository` is optional; the update source can be configured later in the GUI. CI installs and removes the setup package to smoke-test it. Windows is not yet locally verified.

## Local Linux build

Use Ubuntu 22.04 x86_64 or another suitable older supported glibc environment. A build on a newer Linux may not run on older releases. Install Python 3.12 with Tk (CI uses setup-python), Git and packaging dependencies. On a headless system use Xvfb.

```bash
sudo apt install git gh python3-venv python3-tk xvfb xauth libfuse2
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-build.txt
xvfb-run -a python -m unittest -v
xvfb-run -a python scripts/build.py --repository YOUR-OWNER/YOUR-REPO
```

On an interactive desktop Xvfb is optional. For Linux Native packages, download the official x86_64 AppImage tool from [appimagetool releases](https://github.com/AppImage/appimagetool/releases), verify the download, mark it executable and set its absolute path:

```bash
chmod +x /path/to/appimagetool-x86_64.AppImage
APPIMAGETOOL=/path/to/appimagetool-x86_64.AppImage bash scripts/package_linux.sh frozen
```

`dist/` contains the standalone Linux executable, `.deb` and `.AppImage`. AppImage requires FUSE or the extract-and-run mode; the embedded Python executable requires a writable executable temporary directory. In a headless build, the packaged smoke test is `xvfb-run -a ... --smoke-test`.

### Source-based Debian package (no PyInstaller)

```bash
bash scripts/package_linux.sh source
```

This produces `dist/GitHubCommitGUI-Linux-source_2.5.6_all.deb`. It has an application-menu entry, an icon, launcher and apt dependencies for Python/Tk and Git. It is an alternative to the native Debian package, not included in the four CI release assets. `gh` and SSH are recommended apt dependencies; if unavailable, install them using Settings guidance. Use `sudo apt install ./dist/GitHubCommitGUI-Linux-source_2.5.6_all.deb`, then run `github-commit-gui`.

## Verification before production use

For 2.5.6, the verification suite covers the source, headless Workspace controller, real Tcl timers and interpreter cleanup, worker shutdown, review/check options, status presentation and real local Git operations. Workflow access uses simulated account/scope and CLI results; no real OAuth grant is part of the automated checks. The Tcl crash has been reproduced without a display, so its specific cleanup regression can run locally. Native Windows execution and Tk rendering still need the supplied CI and desktop checks. The source Debian package can be built and its modules checked without a display; this is not a GUI smoke test. Both CI jobs remain required before publishing a release.


- Clean Windows 10/11 x64 and Linux Mint/Ubuntu/Debian desktop: install, launch, inspect icon and layout, clone/open a test repo, commit a hidden file, preview and push, restart, sign out, uninstall and verify settings remain.
- Check Workspace status in all three themes and a narrow right pane, including a busy operation, cancelled review, commit/push outcome and failed status refresh.
- Keep a review/confirmation dialog open while background work completes; verify that its result is delivered and the application continues repainting. Run a slow local hook and a test clone, inspect phase/elapsed/transfer progress, change pages, cancel, and check the actual repository state before retrying.
- Close while an account check, automatic refresh or file-detail read is still running. Confirm the window stays responsive while its workers stop and is destroyed only after they exit. Closing during a foreground Git operation still requires confirmation and preserves the actual repository outcome.
- Verify a completed clone/init/branch operation followed by a failed status read keeps the actual repository open with a refresh request. Confirm that cancellation preserves working files, staging and partial destinations and never reruns a mutation automatically.
- Exercise all four Exact review/Safety checks combinations, preference persistence, changed-option approval invalidation, disabled-scan labels, partial staging and separate push confirmation.
- Existing GitHub CLI, HTTPS credential helper and SSH: verify detection and expected sign-out limitations. No real GitHub credentials are used by CI. The test suite uses mocked account/API responses and a real local bare Git remote.
- On an account authorized for a disposable repository, verify the Workflow file access card for granted, missing and unknown scope metadata; browser approval and cancellation; and a workflow-file push after granting access. Confirm that granting access neither signs out nor pushes automatically, and that Connect Git HTTPS remains a separate action. Repository Actions policies are configured separately when running the build workflow.
- Verify unsigned Windows binaries with your own trusted publisher/signing process; do not treat SmartScreen or antivirus warnings as meaningless. Test both portable and installer packages.
- Use Settings to check a **published** public release. The API check intentionally ignores drafts and prereleases and does not install updates.

References: [PyInstaller](https://pyinstaller.org/en/stable/usage.html), [external process isolation](https://pyinstaller.org/en/stable/common-issues-and-pitfalls.html), [Inno Setup command line](https://jrsoftware.org/ishelp/index.php?topic=compilercmdline), [AppImage](https://github.com/AppImage/appimagetool), [GitHub Actions](https://docs.github.com/actions).
