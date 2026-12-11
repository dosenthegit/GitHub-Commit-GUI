#!/bin/sh
set -eu

state=/var/lib/patchplan-agent
pending="$state/go-migration.pending"
healthy="$state/go-migration.healthy"

while [ -f "$pending" ]; do
    if [ -f "$healthy" ]; then
        rc-update del patchplan-agent-go-rollback default >/dev/null 2>&1 || true
        rm -f -- "$pending" "$healthy"
        exit 0
    fi
    now=$(date +%s)
    started=$(cat "$pending" 2>/dev/null || printf '0')
    case "$started" in *[!0-9]*|'') started=0 ;; esac
    if [ "$started" -eq 0 ] || [ $((now-started)) -ge 600 ]; then
        rc-service patchplan-agent-go stop >/dev/null 2>&1 || true
        rc-update del patchplan-agent-go default >/dev/null 2>&1 || true
        rc-update add patchplan-agent default
        rc-service patchplan-agent start >/dev/null 2>&1 || true
        rm -f -- "$pending"
        rc-update del patchplan-agent-go-rollback default >/dev/null 2>&1 || true
        exit 0
    fi
    sleep 30
done

rc-update del patchplan-agent-go-rollback default >/dev/null 2>&1 || true
