#!/bin/sh
set -eu

state=/var/lib/patchplan-agent
pending="$state/go-migration.pending"
healthy="$state/go-migration.healthy"

if [ ! -f "$pending" ]; then
    systemctl disable --now patchplan-agent-go-rollback.timer >/dev/null 2>&1 || true
    exit 0
fi

if [ -f "$healthy" ]; then
    systemctl disable --now patchplan-agent-go-rollback.timer >/dev/null 2>&1 || true
    rm -f -- "$pending" "$healthy"
    exit 0
fi

systemctl disable --now patchplan-agent-go.timer >/dev/null 2>&1 || true
systemctl stop patchplan-agent-go.service >/dev/null 2>&1 || true
systemctl enable --now patchplan-agent.timer
rm -f -- "$pending"
systemctl disable --now patchplan-agent-go-rollback.timer >/dev/null 2>&1 || true
