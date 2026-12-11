#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec python3 github_commit_gui.py "$@"
