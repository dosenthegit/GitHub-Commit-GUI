# Patchplan Go agent

The Go agent is an **experimental Linux rollout** alongside the Windows PowerShell agents. It uses the existing enrollment token and runner API. Eligible Linux hosts can migrate from the Python agent automatically when agent auto-update is enabled, or after an administrator queues an agent update. Migration is limited to the supported Linux architectures and systemd/OpenRC installations managed under `/usr/local/lib/patchplan-agent`.

## Current Linux pilot support

- Agent polling, host inventory, APT/APK/DNF/DNF5/Zypper update offers and scheduled package updates.
- Scheduled reboot, durable job journal, reservation/claim flow and result reporting.
- Central Trivy package evidence for Debian/Ubuntu, Alpine and supported RPM distributions.
- Package exceptions, host-removal acknowledgement, system information and HTTPS with optional custom CA or client certificate.
- Linux amd64 and arm64 builds, delivered by the Patchplan image and checksum-verified during Go runtime updates.
- Staged self-update for an already installed Go agent. The new executable must pass a version check and server check-in; a failed check-in restores the prior executable.
- Python-to-Go migration verifies the downloaded binary and its inventory before changing services. A temporary rollback watchdog restores Python if Go does not check in; after a valid Go poll and accepted inventory, Patchplan removes the old Python runtime and service.

Inventory and repository comparison coverage is still less complete than the production Python agent. Windows Update and WinGet remain on the existing Windows agents. Do not treat this pilot as full feature parity.

## Build

Use Go 1.27.4 or newer in the 1.27 release line, then run:

```sh
cd agents/go
./build.sh
```

The script builds for the current host architecture and prints a SHA-256 checksum. Cross-build with `GOARCH=amd64` or `GOARCH=arm64`.

## Install a manual pilot

Keep the existing Linux enrollment configuration and `patchplan-scan` account. Schedule a maintenance window, make sure no job is pending, then stop the existing Patchplan agent before installing the pilot. The pilot installer creates separate Go service/timer units and preserves legacy files for manual rollback.

```sh
sudo ./install-pilot.sh
```

Do not run both Linux agents concurrently. To roll back, stop and disable `patchplan-agent-go`, restore the legacy service/timer, and start it. Go agents use the Go binary update path; legacy Python/PowerShell runtime bundles are not applied to Go agents.

## Migration boundaries

Windows Update and interactive WinGet still use the PowerShell agents. A Go Windows agent and its migration path are not implemented. Linux hosts with unsupported architecture, service manager, HTTPS setup, or nonstandard legacy install paths remain on Python and continue reporting through the existing agent. The Go Linux runtime is still experimental; keep a maintenance window available when enabling automatic agent updates.
