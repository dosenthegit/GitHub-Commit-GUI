#!/usr/bin/env bash
set -euo pipefail

cert='' key='' ca=''
installer_options=()
while [[ ${1:-} == --* ]]; do
    if [[ $1 == --with-trivy ]]; then
        shift
        continue
    fi
    if [[ $# -lt 2 ]]; then echo "Missing file for $1." >&2; exit 2; fi
    case "$1" in
        --cert) cert=$2 ;;
        --key) key=$2 ;;
        --ca) ca=$2 ;;
        *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
    shift 2
done
default_server='' # PATCHPLAN_SERVER_DEFAULT
server=${1:-$default_server}
if [[ $EUID -ne 0 || $# -gt 1 || -z $server ]]; then
    echo 'Usage: sudo bash Get-PatchplanAgent.sh [--cert CERT --key KEY [--ca CA]] [https://SERVER]' >&2
    exit 2
fi
if [[ -n $cert ]]; then installer_options+=(--cert "$cert"); fi
if [[ -n $key ]]; then installer_options+=(--key "$key"); fi
if [[ -n $ca ]]; then installer_options+=(--ca "$ca"); fi

umask 077
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
if [[ -t 0 ]]; then
    read -r -s -p 'Enrollment code or Home agent token: ' token
    printf '\n'
else
    IFS= read -r token
fi
if [[ ! $token =~ ^(enroll-)?[a-f0-9]{64}$ ]]; then
    echo 'Invalid agent credential.' >&2; exit 2
fi

printf '%s' "$token" | python3 -c '
import base64
import json
from pathlib import Path
import ssl
import sys
from urllib import error, parse, request

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

origin, directory, cert, key, ca = sys.argv[1:]
url = parse.urlsplit(origin)
if url.scheme != "https" or not url.hostname or url.username is not None or url.path not in ("", "/") or url.query or url.fragment:
    sys.exit("Enter the HTTPS Patchplan origin without a path.")
try:
    context = ssl.create_default_context(cafile=ca or None)
    if cert or key:
        if not (cert and key):
            sys.exit("Supply both the device certificate and private key.")
        context.load_cert_chain(cert, key)
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=context))
    payload = json.dumps({"channel": "linux"}).encode()
    req = request.Request("https://" + url.netloc + "/api/runner/download", payload,
                          {"Authorization": "Bearer " + sys.stdin.read(), "Content-Type": "application/json"})
    with opener.open(req, timeout=30) as reply:
        raw = reply.read(2_000_001)
    if len(raw) > 2_000_000:
        sys.exit("Agent download exceeds the size limit.")
    bundle = json.loads(raw)
    if bundle["channel"] != "linux":
        sys.exit("Patchplan returned an unexpected agent channel.")
    for name in ("install.sh", "patchplan-runner.py", "patchplan_inventory.py", "patchplan-agent.service", "patchplan-agent.timer"):
        (Path(directory) / name).write_bytes(base64.b64decode(bundle["files"][name], validate=True))
except error.HTTPError as exc:
    hint = "Check the reverse proxy and Patchplan container logs for the denial reason."
    if exc.code == 401:
        hint = "Check the token or enrollment code and that it was created for the Linux channel."
    elif exc.code == 403:
        hints = {
            "proxy_not_trusted": "Check proxyPeer in Patchplan container logs and set PATCHPLAN_AGENT_TRUSTED_PROXIES.",
            "proxy_https_header_invalid": "The trusted proxy must forward X-Forwarded-Proto: https.",
            "proxy_client_ip_invalid": "The trusted proxy must forward the client IP as the final X-Forwarded-For entry.",
            "host_source_mismatch": "The client IP does not match the registered host IP or DNS address. Check clientIp in Patchplan container logs.",
            "host_address_changed": "The registered host address changed. Confirm the inventory record and retry.",
            "agent_https_required": "Configure the Patchplan agent origin as an HTTPS URL.",
        }
        try:
            reply = json.loads(exc.read(8192))
        except (OSError, ValueError):
            reply = None
        if isinstance(reply, dict):
            code = reply.get("code")
            if isinstance(code, str) and code in hints:
                hint = hints[code]
            elif reply.get("message") == "A trusted HTTPS gateway is required.":
                hint = "The Enterprise device gateway is not trusted. Check the HTTPS agent origin and gateway configuration."
    sys.exit(f"Patchplan download: HTTP {exc.code}. {hint}")
except (OSError, ValueError, KeyError) as exc:
    sys.exit(f"Agent download failed: {exc}")
' "$server" "$stage" "$cert" "$key" "$ca"
printf '%s\n' "$token" | bash "$stage/install.sh" "${installer_options[@]}" "$server"
unset token
