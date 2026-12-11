# Enterprise deployment

Patchplan defaults to Enterprise mode. Run NGINX with the included site template, OAuth2 Proxy backed by your organization’s identity provider, and a private device PKI. Apply MFA and user lifecycle policies at the identity provider. The reverse proxy is the trust boundary for user identities and client certificate validation.

## Configure the gateway

1. Keep the published Patchplan port on `127.0.0.1` on the same host as NGINX. Do not expose port 8087 or attach unrelated containers to the Compose backend network.
2. Configure public TLS certificates for the console and device origins. Use a dedicated device issuing CA on the agent virtual host. Configure revocation checking if the issuing CA publishes CRLs, and remove compromised credentials in **Agent status** immediately.
3. Configure OAuth2 Proxy for OIDC and the console origin with secure cookies, a callback at `https://patchplan.example.com/oauth2/callback`, auth-request response headers enabled (`--set-xauthrequest`), reverse-proxy mode, and a correctly constrained trusted proxy IP. Verify the IdP group claim is returned in `X-Auth-Request-Groups`. Use stable group names and verify group removal, session lifetime and MFA with your IdP. Bind OAuth2 Proxy to loopback. Apply your existing IdP and OAuth2 Proxy configuration for session storage and cookie refresh.
4. Generate the backend gateway secret with `openssl rand -hex 32`. Put the same value in the gateway configuration and in Patchplan's private deployment environment. If using a secret mount, set `PATCHPLAN_GATEWAY_SECRET_FILE` to its path inside the container and give the container user read access. Never distribute this secret to agents or browser clients. Rotate by changing both sides.
5. Update `.env` in the existing Compose project. Keep the existing SQLite volume.

```dotenv
PATCHPLAN_SECURITY_MODE=enterprise
PATCHPLAN_LISTEN_IP=127.0.0.1
PATCHPLAN_PORT=8087
PATCHPLAN_ORIGIN=https://patchplan.example.com,https://patchplan-agents.example.com
PATCHPLAN_AGENT_ORIGIN=https://patchplan-agents.example.com
PATCHPLAN_GATEWAY_SECRET=<64 hexadecimal characters>
```

Validate and reload NGINX with your deployment tooling. Start Patchplan using `docker compose up -d --build workspace`. Verify that browser login, the three roles, and the device certificate flows work before moving production schedules. Keep the gateway configuration private and retain ingress logs according to your security policy. Use STARTTLS or implicit TLS for SMTP.

| IdP group | Permissions |
|---|---|
| `patchplan-viewer` | Read workspace, patch inventory, history and reports |
| `patchplan-operator` | Viewer access and job scheduling, cancellation, release and deletion |
| `patchplan-admin` | Operator access plus inventory writes, agent enrollment/revocation, reporting configuration and security audit |

The console authorizes each API request. **History → Security audit (JSON)** returns the most recent 200 recorded mutation attempts with an authenticated principal and enrollment successes. SQLite stores the events. Apply external retention/export and monitoring policies for a centrally managed audit trail. The application stores agent credential hashes; keep SQLite backups private.

## Enroll a host or rotate its certificate

1. Issue a certificate with client-auth usage for the device through your device PKI. Keep the private key local; grant access only to the OS account running the agent channel.
2. Get the SHA-256 fingerprint from the issued public certificate. For PEM use `openssl x509 -in device.pem -noout -fingerprint -sha256`. For Windows, export **only** the public certificate and use `certutil -hashfile device.cer SHA256` for a DER-encoded certificate. The Windows installer's `CertificateThumbprint` parameter instead uses the store's native 40-character lookup thumbprint.
3. In **Agent status → Manage token**, select the host and channel, enter the device's SHA-256 fingerprint and create the code. Install with that single-use code within 15 minutes. Creating another code replaces the pending code. Credentials switch only after successful enrollment. Revoke a host/channel from the same dialog to invalidate its token and pending enrollment.
4. For a server-hosted install, use the bootstrap from the credential dialog. Allow `/api/runner/download` on the device gateway, with the same client certificate and gateway header checks as enrollment. See [Download and install an agent](../README.md#download-and-install-an-agent-over-https).
5. Investigate interrupted jobs before re-enrolling. A newly enrolled channel starts with fresh inventory. Test one Linux host and each Windows channel before rollout.

Linux, with the certificate and key in a root-owned directory and private key permissions set to `0600`:

```bash
cd agents/linux
sudo bash install.sh --cert /etc/patchplan-agent/device.pem --key /etc/patchplan-agent/device.key https://patchplan-agents.example.com
```

Add `--ca /root/device-gateway-ca.pem` when the HTTPS gateway issuer is not in the host's default trust store. The installer reads the enrollment code at the prompt or on standard input for a deployment system. The Linux runner keeps its API credentials and pending results accessible to root only. Package and system inventory inspection runs as the dedicated non-login `patchplan-scan` account. The root component retains polling, APT index refresh, package installation and restart. APT and DNF can execute vendor package scripts as root. Keep package sources and local repositories under administrator control. DNF scans use the unprivileged account; repositories with root-only client credentials can produce incomplete inventory until the repository access policy is configured for that account.

Windows Update, using an elevated Windows PowerShell session, with the client certificate in `LocalMachine\My`, including a private key that SYSTEM can access:

```powershell
.\Install-Runner.ps1 -Channel windows-update -Server https://patchplan-agents.example.com -CertificateThumbprint <STORE_THUMBPRINT>
```

For WinGet in the user session, use `-Channel winget` and install the certificate in `CurrentUser\My` for that account. The agent runs with the user's limited task token. Windows Update and restarts use the existing SYSTEM task, including its Windows Update inventory. The optional WinGet SYSTEM mode is reserved for explicitly managed machine-scope installs.

## Home mode

Use [Home mode](../README.md#home-mode) for a trusted private home lab. Select it explicitly with `PATCHPLAN_SECURITY_MODE=home`. Home uses per-agent bearer tokens and a separate local administrator account for the console. Enterprise credentials bound to a device certificate cannot authenticate in Home mode. Published demo APIs are protected by the same console identity and role checks in Enterprise mode.
