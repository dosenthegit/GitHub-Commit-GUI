# Build and releases

This project includes a GitHub Actions workflow that tests the app and builds Windows and Linux packages. A version tag starts the same checks and, after both platform builds pass, creates a draft GitHub Release.

## Set up the workflow

Copy the complete project into a GitHub repository, including the hidden `.github/workflows/build-release.yml` file. Push to `main` or open a pull request to run the build and test jobs. **Actions → Build and verify desktop packages → Run workflow** is useful for a manual build; it does not create a release.

The release job needs the repository's Actions policy to allow the workflow's `contents: write` permission. It runs only for a pushed version tag, and only after the Linux and Windows jobs succeed.

## Create and publish a release

1. Update `VERSION` in `platform_support.py` and add user-facing notes to `CHANGELOG.md`. Keep the version consistent in the README and installer default in `packaging/windows.iss`.
2. Commit and push the changes. Make sure the project is clean and the commit you want to release is checked out.
3. In the app, open **Repository → Tag release…**. Confirm the matching stable tag, such as `v2.6.0`, review the destination and commit, then confirm.
4. Open the tag's workflow run in GitHub Actions. After its Windows and Linux builds pass, review the draft and its files. The workflow prepends the matching version section from `CHANGELOG.md` to the generated GitHub notes. Publish the draft when ready.

The tag must match `VERSION` exactly, in `vMAJOR.MINOR.PATCH` form. The app creates an annotated tag and pushes only that tag. It requires a clean working tree and will not replace an existing local or remote tag. A failed push may leave the tag local. Open **Tag release…** with the same version to retry if the local tag still points to the release commit.

The workflow builds these release files:

- `GitHubCommitGUI-Windows-x64.exe`
- `GitHubCommitGUI-Windows-x64-Setup.exe`
- `GitHubCommitGUI-Linux-x64.AppImage`
- `GitHubCommitGUI-Linux-amd64.deb`
- `SHA256SUMS.txt`

The release is created as a **draft**. Check the build log and downloads before publishing. `SHA256SUMS.txt` can be checked with `sha256sum -c SHA256SUMS.txt` on Linux or `Get-FileHash -Algorithm SHA256 <filename>` in PowerShell. Checksums detect file corruption; they do not prove who published a file.

### If no draft appears

- Confirm the tag starts with `v` and exactly matches `VERSION` in the tagged commit.
- Check that the tag push started a workflow run. A normal push or manual **Run workflow** does not create a release.
- Check that both platform jobs succeeded and that Actions permits `contents: write` for the release job.
- Open the release job log for the specific failure. The app's activity log shows whether GitHub confirmed the tag push.

## Build packages locally

Native packages should be built on the platform they target. Python/Tk is bundled; users still need Git. GitHub CLI (`gh`) is optional.

### Windows x64

Install Python 3.12 with Tcl/Tk, Git, and [Inno Setup 6](https://jrsoftware.org/isinfo.php), then run in PowerShell from the project directory:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv\Scripts\python.exe scripts/build.py --repository YOUR-OWNER/YOUR-REPO
$version = .\.venv\Scripts\python.exe -c "from platform_support import VERSION; print(VERSION)"
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" "/DAppVersion=$version" packaging/windows.iss
```

The files are written to `dist/`. The setup package installs for the current user. The Windows builds are unsigned unless you configure code signing.

### Linux x86_64

Use Ubuntu 22.04 or a compatible system with glibc 2.35 or later. A headless build needs Xvfb.

```bash
sudo apt install git python3-venv python3-tk xvfb xauth libfuse2
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-build.txt
xvfb-run -a python scripts/build.py --repository YOUR-OWNER/YOUR-REPO
```

To build the AppImage and Debian package, download and verify the official x86_64 `appimagetool`, then run:

```bash
APPIMAGETOOL=/path/to/appimagetool-x86_64.AppImage bash scripts/package_linux.sh frozen
```

To build the source-based Debian package without PyInstaller:

```bash
bash scripts/package_linux.sh source
```

This creates `dist/GitHubCommitGUI-Linux-source_2.6.0_all.deb`. It uses system Python/Tk and Git and is not one of the four files attached to the automated draft release.

For project-specific constraints and checks, see [Safety and privacy](SAFETY.md) and [Workspace](WORKSPACE.md).
