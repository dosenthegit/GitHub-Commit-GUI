# Patchplan

Version 2.0.130

Self-hosted patch management for Linux and Windows. Track inventory and update offers, schedule controlled patching and restarts, and review rollout, compliance and vulnerability reports.

![Patchplan overview](docs/images/patchplan-overview.png)

![Patch management](docs/images/patchplan-patch-management.png)

## Features

- Linux patch management for APT, DNF, APK and Zypper on openSUSE Leap.
- Windows Update and WinGet as separate agent channels.
- One-time and recurring maintenance schedules, pilot groups, host delays, concurrency limits and managed reboots.
- Host inventory, agent health, automatic rollout status, reports and change history.
- Central Trivy scans of Linux OS packages. Trivy runs in Patchplan and does not need to be installed on each host.
- Docker deployment with persistent workspace data and Home or Enterprise security mode.

## Install

You need Docker Engine and the Docker Compose plugin. Set a valid IANA time zone before the first start or upgrade. Patchplan will not start if `PATCHPLAN_TIMEZONE` is missing or invalid.

```bash
git clone https://github.com/dosenthegit/patchplan.git
cd patchplan
cp .env.example .env
```

Set the time zone in `.env`:

```dotenv
PATCHPLAN_TIMEZONE=Europe/Stockholm
```

Use a zone such as `America/New_York` or `Etc/UTC` if appropriate. When upgrading from a release that used Stockholm time, set `Europe/Stockholm` to preserve existing schedule times. Review and resave schedules if you later change the time zone.

### Deploy

Choose the security mode and image in `.env`. Enterprise mode is the default and requires a trusted HTTPS gateway with SSO and workspace roles. Home mode provides local administrator sign-in.

For a published Docker Hub image:

```dotenv
PATCHPLAN_IMAGE=d0sn/patchplan:latest
```

For GitHub Container Registry, use `PATCHPLAN_IMAGE=ghcr.io/dosenthegit/patchplan:latest`. Then pull and start Patchplan:

```bash
docker compose pull --policy always workspace && \
  docker compose up -d --no-build --pull never --wait workspace
```

For a local source build, leave `PATCHPLAN_IMAGE` empty and run `docker compose up -d --build --wait workspace`.

The Compose service stores workspace data in the persistent `workspace-data` volume mounted at `/data`. Keep the same Compose project and volume when upgrading. Back up the volume before changing versions.

### Home mode

Add these settings to `.env` before starting:

```dotenv
PATCHPLAN_SECURITY_MODE=home
PATCHPLAN_HOME_USERNAME=admin
PATCHPLAN_HOME_PASSWORD='use-a-unique-password-of-at-least-12-characters'
PATCHPLAN_ORIGIN=https://patchplan.example.com
```

For a local test on the Docker host, use `PATCHPLAN_LISTEN_IP=127.0.0.1`, `PATCHPLAN_PORT=8087` and `PATCHPLAN_ORIGIN=http://localhost:8087`. Open the configured origin and sign in. Home sessions end after 12 hours, when the user signs out, or when the container restarts.

For LAN or VPN access, place an HTTPS reverse proxy in front of Patchplan, preserve the external `Host` header and keep the backend private. Existing agents can poll and report without trusted proxy configuration. Agent file downloads through the proxy require `PATCHPLAN_AGENT_TRUSTED_PROXIES` set to the immediate peer IP as seen by the Patchplan container. Forward `X-Forwarded-Proto: https` and the real agent IP at the end of `X-Forwarded-For`. These rules apply to Synology and other reverse proxies.

Enterprise enrollment uses a device certificate, a one-time enrollment code and a per-channel token. See [Enterprise security](deployment/SECURITY.md).

## Use

| Page | Purpose |
|---|---|
| Overview | Review OS distribution, update offers and scan evidence. |
| Host inventory | Add and group hosts, review automatic rollout status and manage inventory. |
| Agent status | Review contacts, channels and agent credentials. |
| Patch management | Compare installed and repository versions, inspect update offers and queue patches. |
| Scheduling | Manage patch and reboot jobs and review per-host results. |
| Vulnerabilities | Review Linux OS package findings from Trivy. |
| Reports | Generate compliance, WinGet and vulnerability reports. |
| Rollout Status | Review host checks and evidence across a rollout. |

A host is **Verified** when agents report, patch inventory is complete and current, and no pending patch, restart or unresolved run needs attention. Patchplan fills in the reported OS version when available. A required reboot remains visible until a later report confirms a newer boot.

CSV host imports use `hostname,os,site,environment,group`. **Show sample data** opens demo hosts, patch offers and sample reports. Email delivery and schedule changes require the live workspace.

## Agents

Add the host in **Host inventory**, then open **Agent status → Manage token** and select its channel. Use the bootstrap command shown in the credential dialog. Enterprise installations also need the matching device certificate. Set `PATCHPLAN_AGENT_ORIGIN` when agents use a different HTTPS origin from the console.

| Channel | Requirements |
|---|---|
| Linux | Root installation, systemd or Alpine OpenRC, `flock`, Python 3.8+ for installation and legacy migration, and APT, DNF, APK or Zypper on openSUSE Leap. With HTTPS, enabled automatic updates or a queued agent update can migrate supported Python installs to the Go runtime. See the [Go agent notes](agents/go/README.md). |
| Windows Update | Elevated 64-bit Windows PowerShell 5.1. The scheduled task runs as SYSTEM and follows the host update policy, including WSUS. |
| WinGet | Install for the intended user. The user task runs while that account is signed in. Machine-wide mode requires PowerShell 7 and Microsoft.WinGet.Client installed for all users. |

For Home mode, register a host with its actual client IP, or a hostname/FQDN that resolves to that IP inside the Patchplan container. The signed Linux bootstrap link expires after 15 minutes. If curl or wget reports HTTP 401, use **Refresh Linux command** and copy the full command, including its download ticket.

For a Home-mode Linux installation:

```bash
cd agents/linux
sudo bash install.sh https://patchplan.example.com
```

For Windows, download the channel-specific `Get-PatchplanAgent.ps1` from **Agent status → Install agent** and run it on the registered host. This bootstrap retrieves the rendered Windows runtime from your Patchplan server; do not install or update a Windows host by running the placeholder `Runner.ps1` or `Install-Runner.ps1` directly from the source archive.

For Windows Update:

```powershell
.\Get-PatchplanAgent.ps1 -Channel windows-update
```

Use `-Channel winget` for the WinGet agent and its separate token. Use `--allow-http` on Linux or `-AllowHttp` on Windows only for a direct HTTP agent test. Agent file downloads through Patchplan require HTTPS.

In **Agent status**, **Update agent** queues a newer agent version for one channel, **Migrate to Go** queues a runtime migration for an eligible Python agent, and **Update all agents** queues every eligible registered channel. Automatic runtime updates are disabled by default. To enable them, set `PATCHPLAN_AGENT_AUTO_UPDATE=true` on the server and recreate the container. Updates wait until the channel can poll without active maintenance or an unreported result. They preserve registration and agent configuration. Supported Linux Python installs can migrate to Go through this flow; a watchdog restores Python if Go does not check in. Windows Update and WinGet remain PowerShell agents. See the [Go agent notes](agents/go/README.md) for supported hosts and current limitations.

Agents older than 2.0.29 need a one-time local update. On Linux, run `sudo bash install.sh --update`. To update Windows without changing its registration, download a fresh channel-specific `Get-PatchplanAgent.ps1` from **Agent status → Install agent** and run `Get-PatchplanAgent.ps1 -Channel windows-update -Update` in elevated PowerShell. For per-user WinGet, use `-Channel winget -Update` as the installed Windows user. Add `-WinGetSystem` for a system-wide WinGet installation. The updater retrieves the rendered runtime from Patchplan and refuses to replace files while the agent is running.

## Operations

### Vulnerability scans

The Patchplan image includes Trivy and runs it centrally as an unprivileged user. Linux agents send installed OS package evidence and do not need a Trivy executable. Update Linux agents to 2.0.42 or later. In **Vulnerabilities**, choose **Scan now** or schedule recurring scans.

If an agent or network interruption leaves a scan queued, an operator can retry it or cancel it from the host's scan card. Retrying replaces any expired scan lease and keeps the previous report visible until a new result arrives. Cancelling invalidates the request so a late result is discarded.

Supported package families are Debian, Ubuntu, Alpine, RHEL, Rocky Linux, AlmaLinux and openSUSE Leap. Coverage depends on the OS release and Trivy's database. Reports distinguish the running kernel, other installed kernels and kernel build/support packages when inventory allows. Containers share their host kernel, so scan the container host separately to assess kernel vulnerabilities.

**Unique CVEs** counts each CVE once per host. **Package findings** counts each advisory, package and installed version combination once, so different affected packages or versions remain visible. Both counts are available in the web interface and PDF reports. Run a new scan after upgrading to 2.0.98 to get the revised counts. Existing reports retain their original results.

Allow outbound HTTPS access from the Patchplan container to Trivy's vulnerability database registries. Trivy downloads current databases during scans and caches them under `/data/trivy` on the persistent data volume. Database updates do not require a new Patchplan image. Partial evidence, unsupported OS releases and scan failures are reported in the interface.

#### Package inventory

Search the latest reported Linux packages and Windows software by package, publisher, host or version. Filter by operating system, distribution, site, environment, host group, host, scope, version status or reported security update. **Show hosts** opens matching installations across hosts. Linux package rows come from the patch inventory and include installed versions, reported candidates and repository differences.

#### Windows application inventory

Open **Package inventory**, select a host and choose **Refresh application inventory**. The Windows Update agent reads machine-wide applications from both uninstall registry views. Select **Show hosts** beside an application to see the reporting hosts, installed versions and inventory timestamps. Results reflect the latest available inventory for each host. CVE assessment is available for Linux hosts.

If a Windows or Linux Go agent repeatedly fails to resume a journaled job, an administrator can queue a runtime update. The recovery update requires HTTPS and an idle host with no job in the server's running state. It preserves any unknown job and its local journal for verification. A Windows candidate also runs an inventory probe before installation, and its previous runner is retained until polling succeeds.

If outbound HTTPS is intercepted by a TLS proxy, mount its public root CA as a read-only PEM file and set `PATCHPLAN_TRIVY_CA_FILE` to the path inside the container. TLS verification remains enabled.

```yaml
services:
  workspace:
    environment:
      PATCHPLAN_TRIVY_CA_FILE: /run/patchplan-ca/proxy-ca.pem
    volumes:
      - ./proxy-ca.pem:/run/patchplan-ca/proxy-ca.pem:ro
```

On Alpine, install bootstrap prerequisites as root with `apk add bash python3 util-linux shadow musl-utils ca-certificates`. The agent uses an OpenRC service. On openSUSE Leap it uses a systemd timer. Alpine and Leap package offers do not include security advisory classification. Tumbleweed and transactional openSUSE editions use a different update workflow.

### Scheduling and rollouts

Schedules support one-time or recurring patching and restarts, with start windows, concurrency limits and host delays. For a staged rollout, select pilot hosts. Production hosts wait for successful pilot results and a later complete inventory on the same channel. A reported reboot requires newer boot evidence. If a job result is unconfirmed, Patchplan marks the host **Verification pending**, automatically requests a fresh inventory and keeps new maintenance blocked. The run result shows whether that scan is queued, incomplete or complete, including its time and reported update count. A complete inventory is evidence of package state, but it does not prove that an installer process or restart has stopped. Review the host, confirm it is idle and has no pending restart, then use **Release after verification** in **Run history → View host results**. Run history retains the executed target list.

**Install all updates on this host** queues eligible reported offers for the selected host. Windows Update and WinGet are separate channels and should be reviewed separately. The agent receives an inventory scan request on its next eligible poll. Patch and restart jobs can start only when their prerequisites are met and the start window is still open. Recurring jobs can start during the current open window after a server interruption. Expired windows never start maintenance.

### Reports and email

Under **Administration → Reports**, create and download PDF reports or configure delivery by email. Report types include compliance, WinGet and Linux vulnerability findings. Depending on the report type, filters include operating system, distribution, site, environment and host group. Scheduled delivery uses the workspace time zone.

Example SMTP settings:

```dotenv
PATCHPLAN_SMTP_HOST=smtp.example.com
PATCHPLAN_SMTP_PORT=587
PATCHPLAN_SMTP_MODE=starttls
PATCHPLAN_SMTP_FROM=patchplan@example.com
PATCHPLAN_SMTP_USER=patchplan@example.com
PATCHPLAN_SMTP_PASSWORD_FILE=/run/secrets/patchplan-smtp-password
```

Mount the password file read-only or set `PATCHPLAN_SMTP_PASSWORD` in private deployment configuration. For an unauthenticated relay, leave both credential fields empty. Use `starttls` or `tls` for encrypted delivery. Enterprise mode requires encryption. Check **Delivery history** for acceptance, partial rejection, failure or an unconfirmed outcome.

### Inventory and rescans

**Patch management → Hosts and installed packages** shows installed versions and repository comparisons. From a host card, **Queue inventory scan** requests fresh package inventory for selected registered channels; **View reported patches** opens offers for one channel. The request runs when each agent next contacts Patchplan and does not install updates or restart the host. Use **Reload reports** to read the latest saved data.

Operators and administrators can choose **Queue inventory scan** for a registered channel, including a channel that has not submitted its first inventory yet. Reports older than 12 hours, or superseded by maintenance on that host and channel, require a new scan before their offers can be queued. Offline hosts receive the request when they next poll. A failed scan is reported separately from the last successful inventory, so old package data is never presented as current. A scan that does not confirm its start or return a result within 30 minutes is marked failed. Either condition releases the queued request and allows an operator to retry; agents automatically retry failed scans after one hour. Selecting **Queue inventory scan** again replaces the existing request. Agents running 2.0.96 or later confirm each scan with an attempt ID, so a late result cannot complete a newer request. Earlier agents still use the legacy scan protocol. Agents otherwise rescan every six hours. If APT reports stale indexes, repository comparisons remain unverified until a successful refresh.

### Troubleshooting

- Open a host card and use **Latest installation**, **Latest reboot** or **Agent logs** to review results. When the agent reports package manager output, it is visible under **Latest installation** and in the matching entry in **Run history**.
- Check **Last contact** in **Agent status**. On Linux with systemd, run `sudo journalctl -u patchplan-agent-go.service -n 40` for Go or `sudo journalctl -u patchplan-agent.service -n 40` for Python. For Windows Update, inspect the **Patchplan Agent - Windows Update** task and `%ProgramFiles%\\PatchplanAgent - Windows Update\\runner.log`.
- If a Home-mode agent download is denied, check the container log for `Patchplan agent download denied`. Confirm that `proxyPeer`, `clientIp` and the host record match the proxy and agent network path.
- For an uncertain maintenance result, open **Scheduling → Run history → View host results**. Patchplan requests a fresh inventory automatically. Wait for a complete scan, then verify that the host is idle and has no pending restart before using **Release after verification**. Partial or failed inventory is not enough to release the host.
- To remove an agent and host, choose **Delete host** on the host card. For a disconnected host stuck in removal, an administrator can use **Force removal**. Patchplan revokes credentials, removes schedule targets and preserves run history. Remaining agent files or tasks may need local cleanup.

Live overview, agent status, host status, patch inventory and scheduling refresh in the background every 30 seconds. Refresh pauses in a hidden tab or while editing, using a dialog or reviewing expanded run details.

## License

Patchplan source and documentation are available under the [MIT License](LICENSE). Third-party components retain their own licenses. The Docker image includes Trivy under Apache 2.0, with its license and notice in `licenses/trivy/`.

[Security](deployment/SECURITY.md) · [Docker Hub](https://hub.docker.com/r/d0sn/patchplan) · [GitHub](https://github.com/dosenthegit/patchplan)
