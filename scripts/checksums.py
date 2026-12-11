"""Generate and validate the expected release file inventory and SHA256 hashes."""
import hashlib
import sys
from pathlib import Path

EXPECTED = {'GitHubCommitGUI-Windows-x64.exe', 'GitHubCommitGUI-Windows-x64-Setup.exe',
            'GitHubCommitGUI-Linux-x64.AppImage', 'GitHubCommitGUI-Linux-amd64.deb'}


def main():
    folder = Path(sys.argv[1])
    actual = {p.name for p in folder.iterdir() if p.is_file()} - {'SHA256SUMS.txt'}
    if actual != EXPECTED:
        raise SystemExit(f'Unexpected release inventory: missing={EXPECTED-actual}, extra={actual-EXPECTED}')
    lines = []
    for name in sorted(EXPECTED):
        h = hashlib.sha256()
        with (folder / name).open('rb') as f:
            for block in iter(lambda: f.read(1024*1024), b''):
                h.update(block)
        lines.append(f'{h.hexdigest()}  {name}')
    (folder/'SHA256SUMS.txt').write_text('\n'.join(lines)+'\n', encoding='ascii', newline='\n')


if __name__ == '__main__':
    main()
