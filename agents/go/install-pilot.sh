#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then echo 'Run this installer as root.' >&2; exit 2; fi
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
binary=${1:-$here/build/patchplan-agent-linux-$(uname -m | sed 's/x86_64/amd64/;s/aarch64/arm64/')}
[ -x "$binary" ] || { echo "Go agent binary not found or not executable: $binary" >&2; exit 2; }
[ -s /etc/patchplan-agent/runner.json ] || { echo 'Install and enroll the existing Linux agent first so its protected runner.json is present.' >&2; exit 2; }
id patchplan-scan >/dev/null 2>&1 || { echo 'The unprivileged patchplan-scan account is required.' >&2; exit 2; }
[ ! -e /var/lib/patchplan-agent/pending.json ] || { echo 'A pending job journal exists. Resolve it with the current agent before the Go pilot.' >&2; exit 2; }

if command -v systemctl >/dev/null 2>&1; then
  if systemctl is-enabled --quiet patchplan-agent.timer 2>/dev/null || systemctl is-active --quiet patchplan-agent.service 2>/dev/null; then
    echo 'Stop and disable the existing Patchplan agent timer, then rerun this pilot installer.' >&2; exit 2
  fi
  install -d -m 0755 /usr/local/lib/patchplan-agent-go
  install -m 0755 "$binary" /usr/local/lib/patchplan-agent-go/patchplan-agent
  install -m 0644 "$here/patchplan-agent-go.service" /etc/systemd/system/
  install -m 0644 "$here/patchplan-agent-go.timer" /etc/systemd/system/
  systemctl daemon-reload
  systemctl enable --now patchplan-agent-go.timer
  echo 'Go pilot installed. Check: systemctl status patchplan-agent-go.timer'
elif command -v rc-service >/dev/null 2>&1 && command -v rc-update >/dev/null 2>&1; then
  if rc-service patchplan-agent status >/dev/null 2>&1; then
    echo 'Stop and disable the existing Patchplan agent before installing the Go pilot.' >&2; exit 2
  fi
  install -d -m 0755 /usr/local/lib/patchplan-agent-go
  install -m 0755 "$binary" /usr/local/lib/patchplan-agent-go/patchplan-agent
  install -m 0755 "$here/patchplan-agent-go.openrc" /etc/init.d/patchplan-agent-go
  rc-update add patchplan-agent-go default
  rc-service patchplan-agent-go start
  echo 'Go pilot installed. Check: rc-service patchplan-agent-go status'
else
  echo 'This pilot installer requires systemd or Alpine OpenRC.' >&2; exit 2
fi
