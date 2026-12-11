#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
version=$(python3 -c 'from platform_support import VERSION; print(VERSION)')
mode=${1:-frozen}
mkdir -p dist
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
stage="$work/deb"
mkdir -p "$stage/DEBIAN" "$stage/usr/bin" "$stage/usr/share/applications" "$stage/usr/share/icons/hicolor/256x256/apps" "$stage/usr/share/doc/github-commit-gui"
install -m 644 packaging/github-commit-gui.desktop "$stage/usr/share/applications/"
install -m 644 assets/icon.png "$stage/usr/share/icons/hicolor/256x256/apps/github-commit-gui.png"
install -m 644 README.md CHANGELOG.md "$stage/usr/share/doc/github-commit-gui/"
cp -a docs "$stage/usr/share/doc/github-commit-gui/docs"
if [[ "$mode" == source ]]; then
    arch=all
    depends='git (>= 1:2.29), python3 (>= 3.9), python3-tk'
    target="dist/GitHubCommitGUI-Linux-source_${version}_all.deb"
    mkdir -p "$stage/usr/share/github-commit-gui/assets"
    install -m 644 github_commit_gui.py workspace_ui.py workspace.py git_backend.py safety.py account.py platform_support.py "$stage/usr/share/github-commit-gui/"
    install -m 644 assets/icon.png "$stage/usr/share/github-commit-gui/assets/"
    cat > "$stage/usr/bin/github-commit-gui" <<'LAUNCH'
#!/bin/sh
exec /usr/bin/python3 /usr/share/github-commit-gui/github_commit_gui.py "$@"
LAUNCH
    chmod 755 "$stage/usr/bin/github-commit-gui"
elif [[ "$mode" == frozen ]]; then
    [[ $(uname -m) == x86_64 ]]
    arch=amd64
    depends='git (>= 1:2.29), libc6 (>= 2.35), libx11-6, libxext6, libxft2, libxrender1, libfontconfig1, libxss1, zlib1g, libglib2.0-0'
    target="dist/GitHubCommitGUI-Linux-amd64.deb"
    install -m 755 dist/GitHubCommitGUI-Linux-x64 "$stage/usr/bin/github-commit-gui"
else
    echo 'Usage: package_linux.sh [frozen|source]' >&2; exit 2
fi
cat > "$stage/DEBIAN/control" <<CONTROL
Package: github-commit-gui
Version: $version
Architecture: $arch
Maintainer: ${PACKAGE_MAINTAINER:-GitHub Commit GUI project <maintainer@example.invalid>}
Section: devel
Priority: optional
Depends: $depends
Recommends: gh, openssh-client, ca-certificates
Description: Local desktop client for reviewing and committing Git changes
 Review selected files, commit locally, and publish reviewed commits to GitHub.
CONTROL
chmod 755 "$stage/DEBIAN"
dpkg-deb --root-owner-group --build "$stage" "$target"
if [[ "$mode" == source ]]; then exit 0; fi
# Use an explicitly supplied official appimagetool; never execute an unverified URL silently.
tool=${APPIMAGETOOL:-}
if [[ ! -x "$tool" ]]; then echo 'Set APPIMAGETOOL to an executable official x86_64 appimagetool.' >&2; exit 1; fi
appdir="$work/GitHubCommitGUI.AppDir"
mkdir -p "$appdir/usr/bin"
install -m 755 dist/GitHubCommitGUI-Linux-x64 "$appdir/usr/bin/github-commit-gui"
install -m 644 assets/icon.png "$appdir/github-commit-gui.png"
install -m 644 packaging/github-commit-gui.desktop "$appdir/github-commit-gui.desktop"
ln -s github-commit-gui.png "$appdir/.DirIcon"
cat > "$appdir/AppRun" <<'RUN'
#!/bin/sh
HERE=$(dirname "$(readlink -f "$0")")
exec "$HERE/usr/bin/github-commit-gui" "$@"
RUN
chmod 755 "$appdir/AppRun"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$tool" --no-appstream "$appdir" "dist/GitHubCommitGUI-Linux-x64.AppImage"
chmod 755 dist/GitHubCommitGUI-Linux-x64.AppImage
