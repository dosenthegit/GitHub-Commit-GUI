#!/usr/bin/env python3
"""Build native x64 executable on the target OS; never cross-compile."""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from platform_support import VERSION, release_repo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', default=os.environ.get('GITHUB_REPOSITORY', ''), help='Public release source owner/repository (optional)')
    args = parser.parse_args()
    if platform.machine().lower() not in ('amd64', 'x86_64') or sys.maxsize <= 2**32 or sys.platform not in ('win32','linux'):
        parser.error('Build requires 64-bit x86 Windows or Linux.')
    repository = release_repo(args.repository) if args.repository else ''
    out = ROOT / 'dist'
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        info = Path(temp) / 'build_info.json'
        info.write_text(json.dumps({'version': VERSION, 'repository': repository}), encoding='utf-8')
        cmd = [sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
               '--name', 'GitHubCommitGUI', '--distpath', str(out), '--workpath', str(ROOT/'build'),
               '--specpath', str(ROOT/'build'), '--add-data', f'{ROOT / "assets"}:assets',
               '--add-data', f'{info}:.']
        if sys.platform == 'win32':
            cmd += ['--icon', str(ROOT/'assets/icon.ico')]
        cmd += [str(ROOT/'github_commit_gui.py')]
        subprocess.run(cmd, check=True, cwd=ROOT)
    filename = 'GitHubCommitGUI.exe' if sys.platform == 'win32' else 'GitHubCommitGUI'
    artifact = out / ('GitHubCommitGUI-Windows-x64.exe' if sys.platform == 'win32' else 'GitHubCommitGUI-Linux-x64')
    shutil.copy2(out / filename, artifact)
    # Smoke-test bundled Tk, dependencies, and external Git, not account/network.
    with tempfile.TemporaryDirectory() as config:
        env = dict(os.environ, XDG_CONFIG_HOME=config)
        subprocess.run([str(artifact), '--smoke-test'], check=True, timeout=60, env=env)
    print(artifact)


if __name__ == '__main__':
    main()
