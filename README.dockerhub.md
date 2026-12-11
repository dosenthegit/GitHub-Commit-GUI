# Patchplan

Self-hosted patch management for Linux and Windows with scheduled maintenance, vulnerability scans and PDF reports.

Get the [Compose and configuration files on GitHub](https://github.com/dosenthegit/patchplan).

## Deploy

### Required time zone for new installations and upgrades

**Set `PATCHPLAN_TIMEZONE` before starting or recreating the container. Patchplan fails to start if the setting is missing or invalid.**

With Docker Compose, copy `.env.example` to a private `.env` next to `compose.yaml` for a new installation, or add the variable to your existing `.env` before upgrading. With Docker run or Synology Container Manager, set it in the container environment.

```dotenv
PATCHPLAN_TIMEZONE=Europe/Stockholm
```

Choose an IANA time zone such as `America/New_York` or `Etc/UTC` for your workspace. If you are upgrading from a version that used Stockholm time, set `Europe/Stockholm` to preserve the existing scheduling behavior. If you change the time zone, review and resave existing maintenance and report schedules.

Choose a security mode before deployment.

| Mode | Console access | Agent authentication |
| --- | --- | --- |
| [Enterprise](https://github.com/dosenthegit/patchplan/blob/main/deployment/SECURITY.md) | Trusted HTTPS gateway with SSO and workspace roles | Device certificate, one-time enrollment code and per-channel token |
| [Home](#home-mode) | Local administrator sign-in | Per-host, per-channel token |

Enterprise is the default. Keep the published backend port private. The Compose service runs as a non-root user with a read-only root filesystem and stores its data in the `workspace-data` volume mounted at `/data`.

### Deploy a published image

Set `PATCHPLAN_IMAGE` in `.env` to `d0sn/patchplan:latest` for Docker Hub or `ghcr.io/dosenthegit/patchplan:latest` for GitHub Container Registry. Authenticate to a private registry with a pull-only credential on the Docker host. Then run:

```bash
docker compose pull --policy always workspace &&
  docker compose up -d --no-build --pull never --wait workspace
```

For a local source build, leave `PATCHPLAN_IMAGE` empty and run `docker compose up -d --build --wait workspace`.

When updating, keep the same Compose project, private settings and data volume. Back up the volume before upgrading. Use `docker compose logs --tail=100 workspace` to check startup. A build tag or image digest can pin a deployment. Check database compatibility and use the matching backup before rolling back across schema changes.

### Home mode

For a loopback test on the Docker host, use these settings in `.env`:

```dotenv
PATCHPLAN_SECURITY_MODE=home
PATCHPLAN_HOME_USERNAME=admin
PATCHPLAN_HOME_PASSWORD='<your unique password of at least 12 characters>'
PATCHPLAN_LISTEN_IP=127.0.0.1
PATCHPLAN_PORT=8087
PATCHPLAN_ORIGIN=http://localhost:8087
```

Open `http://localhost:8087` and sign in. To read the password from a mounted file instead, set `PATCHPLAN_HOME_PASSWORD_FILE` to its path inside the container. Console sessions end after 12 hours, on sign-out or on container restart. If login is unconfigured, console access stays closed while registered agents and background jobs continue.

For LAN or VPN use, place an HTTPS reverse proxy in front of the service and set `PATCHPLAN_ORIGIN` to the browser's exact HTTPS origin. Preserve the external Host header and keep the backend private. For Synology Container Manager, use the same Compose project settings and preserve its data volume. Use `PATCHPLAN_HOME_ALLOW_HTTP=true` only for an intentional plaintext console test on an isolated LAN. Agent-side HTTP test options are separate.

#### Home mode behind an HTTPS reverse proxy

| Use | Required settings |
| --- | --- |
| Open and sign in to the web console | Set `PATCHPLAN_ORIGIN` to the exact external HTTPS origin. Preserve the external `Host` header and keep the backend private. |
| Poll and report from an already installed agent | Configure the agent with the correct server origin and its own credential. Ordinary polling and reporting do not require `PATCHPLAN_AGENT_TRUSTED_PROXIES`. |
| Download agent files from Patchplan | Set `PATCHPLAN_AGENT_TRUSTED_PROXIES` and forward the HTTPS protocol and client address as described below. |

These rules are the same for Synology and other reverse proxies. Set `PATCHPLAN_AGENT_TRUSTED_PROXIES` to the IP of the immediate peer as seen by the Patchplan container. Depending on the Docker network, this can be the proxy container IP or a Docker bridge gateway. For multiple trusted peers, use a comma-separated list of individual IP addresses.

The proxy must set `X-Forwarded-Proto` to `https` and put the actual agent IP at the end of `X-Forwarded-For`. If a download is denied, check the container log for `Patchplan agent download denied`. The `proxyPeer` field identifies the direct peer and `clientIp` identifies the forwarded agent address when available.


