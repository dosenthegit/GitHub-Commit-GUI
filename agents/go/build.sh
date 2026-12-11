#!/bin/sh
set -eu

case "$(uname -m)" in
  x86_64) arch=amd64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "Unsupported build host architecture: $(uname -m)" >&2; exit 2 ;;
esac

cd "$(dirname "$0")"
patchplan_version=$(sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' ../../package.json)
[ -n "$patchplan_version" ] || { echo 'Could not read the Patchplan version from package.json.' >&2; exit 2; }
go test ./...
mkdir -p build
CGO_ENABLED=0 GOOS=linux GOARCH="$arch" go build -trimpath -ldflags="-s -w -X main.version=$patchplan_version" -o "build/patchplan-agent-linux-$arch" .
sha256sum "build/patchplan-agent-linux-$arch"
