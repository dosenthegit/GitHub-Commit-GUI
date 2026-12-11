"""Reject local deployment files, symlinks and submodules from the tracked tree."""

from pathlib import Path
import subprocess
import sys


def git(*args, input_data=None):
    return subprocess.run(
        ["git", *args], input=input_data, stdout=subprocess.PIPE, check=False
    )


def main():
    root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"]).decode().strip())
    if Path.cwd() != root:
        sys.exit("Run this check from the repository root.")
    entries = git("ls-files", "--stage", "-z")
    if entries.returncode:
        return entries.returncode

    paths, special = [], []
    for entry in entries.stdout.split(b"\0"):
        if not entry:
            continue
        metadata, path = entry.split(b"\t", 1)
        paths.append(path)
        if metadata.split()[0] not in {b"100644", b"100755"}:
            special.append(path)

    if not paths:
        sys.exit("No files are staged or tracked.")
    ignored = git("check-ignore", "--no-index", "--stdin", "-z", input_data=b"\0".join(paths) + b"\0")
    if ignored.returncode not in {0, 1}:
        return ignored.returncode
    blocked = sorted((set(ignored.stdout.split(b"\0")) - {b""}).union(special))
    for path in blocked:
        print(f"Blocked tracked path: {path.decode(errors='backslashreplace')!r}", file=sys.stderr)
    if blocked:
        return 1
    print(f"Checked {len(paths)} tracked paths.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
