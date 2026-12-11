#!/usr/bin/env bash
set -euo pipefail

local_update=false
allow_http=false
cert='' key='' ca=''
while [[ ${1:-} == --* ]]; do
    case "$1" in
      --with-trivy|--without-trivy) shift ;; # Legacy options; scanner runs on the server.
      --update) local_update=true; shift ;;
      --allow-http) allow_http=true; shift ;;
      --cert|--key|--ca)
        if [[ $# -lt 2 ]]; then echo "Missing file for $1." >&2; exit 2; fi
        case "$1" in --cert) cert=$2 ;; --key) key=$2 ;; --ca) ca=$2 ;; esac
        shift 2 ;;
      *) echo "Unknown option: $1" >&2; exit 2 ;;
    esac
done
if [[ $EUID -ne 0 ]] || { ! $local_update && [[ $# -ne 1 ]]; } || { $local_update && [[ $# -ne 0 ]]; }; then
    echo 'Usage: sudo bash install.sh [--cert CERT --key KEY [--ca CA]] [--allow-http] SERVER_URL | sudo bash install.sh --update' >&2
    exit 2
fi
init=systemd
if command -v apk >/dev/null && command -v rc-service >/dev/null && command -v rc-update >/dev/null; then
    init=openrc
elif ! command -v systemctl >/dev/null; then
    echo 'systemd or Alpine OpenRC is required.' >&2
    exit 2
fi
if ! command -v python3 >/dev/null || ! command -v flock >/dev/null ||
   ! command -v useradd >/dev/null || ! command -v userdel >/dev/null || ! command -v getent >/dev/null; then
    echo 'Python 3, flock, getent and shadow user management tools are required.' >&2
    exit 2
fi

if [[ $init == systemd ]] && { systemctl is-enabled --quiet patchmon-rollout.timer 2>/dev/null ||
   systemctl is-active --quiet patchmon-rollout.timer 2>/dev/null; }; then
    echo 'After running jobs finish, disable the legacy patchmon-rollout.timer before continuing.' >&2
    exit 1
fi

agent_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
install -d -m 0700 /etc/patchplan-agent /var/lib/patchplan-agent
install -d -m 0755 /usr/local/lib/patchplan-agent
exec 9>/var/lib/patchplan-agent/lock
flock -n 9 || { echo 'The agent is running. Try again after it finishes.' >&2; exit 1; }

if $local_update; then
    [[ -s /etc/patchplan-agent/runner.json && ! -e /var/lib/patchplan-agent/pending.json ]] ||
        { echo 'An existing installation with no pending maintenance is required.' >&2; exit 1; }
    temp=$(mktemp -d /usr/local/lib/patchplan-agent/.update-XXXXXX)
    trap 'rm -rf -- "$temp"' EXIT
    install -m 0644 "$agent_dir/patchplan_inventory.py" "$temp/patchplan_inventory.py"
    install -m 0755 "$agent_dir/patchplan-runner.py" "$temp/runner.py"
    mv -- "$temp/patchplan_inventory.py" "$temp/runner.py" /usr/local/lib/patchplan-agent/
    exit 0
fi

if [[ -t 0 ]]; then
    read -r -s -p 'Enrollment code or Home agent token: ' token
    printf '\n'
else
    IFS= read -r token
fi
if [[ ! $token =~ ^(enroll-)?[a-f0-9]{64}$ ]]; then
    echo 'Invalid agent token.' >&2
    exit 2
fi

if ! getent passwd patchplan-scan >/dev/null; then
    scan_shell=/usr/sbin/nologin
    if [[ ! -x $scan_shell ]]; then scan_shell=/bin/false; fi
    useradd --system --user-group --no-create-home --shell "$scan_shell" patchplan-scan
    touch /var/lib/patchplan-agent/owns-scan-account
fi
config=$(mktemp /etc/patchplan-agent/runner.json.XXXXXX)
trap 'rm -f -- "$config"' EXIT
printf '%s' "$token" | python3 -c '
import json, pathlib, runpy, sys, os, re
os.umask(0o077)
runner = runpy.run_path(sys.argv[1])
allow_http = sys.argv[3] == "true"
token = sys.stdin.read()
try:
    url = runner["validate_server_url"](sys.argv[2], allow_http)
    config = {"url": url, "token": token, "allowHttp": allow_http, "init": sys.argv[7]}
    if token.startswith("enroll-"):
        if not url.startswith("https://") or not all(sys.argv[4:6]):
            raise ValueError("Enrollment requires HTTPS, a device certificate and its private key.")
        for path, key in zip(sys.argv[4:7], ("clientCert", "clientKey", "caFile")):
            if path:
                p = pathlib.Path(path).resolve(strict=True)
                if any(parent.stat().st_uid != 0 or parent.stat().st_mode & 0o022 for parent in p.parents):
                    raise ValueError("TLS files must be in directories writable only by root.")
                if not p.is_file() or p.stat().st_uid != 0 or p.stat().st_mode & 0o022 or (key == "clientKey" and p.stat().st_mode & 0o077):
                    raise ValueError("TLS files must be owned by root, and the private key must be owner-only.")
                config[key] = str(p)
        credentials = runner["api"](config, "enroll", {"channel":"linux"})
        if credentials.get("channel") != "linux" or not re.fullmatch(r"[a-f0-9]{64}", credentials.get("token","")):
            raise ValueError("Enrollment returned incompatible credentials.")
        config["token"] = credentials["token"]
    json.dump(config, sys.stdout)
except (ValueError, OSError) as exc:
    sys.exit(str(exc))
' "$agent_dir/patchplan-runner.py" "$1" "$allow_http" "$cert" "$key" "$ca" "$init" > "$config"
unset token

install -m 0644 "$agent_dir/patchplan_inventory.py" /usr/local/lib/patchplan-agent/
install -m 0755 "$agent_dir/patchplan-runner.py" /usr/local/lib/patchplan-agent/runner.py
if [[ $init == openrc ]]; then
    init_file=$(mktemp /etc/init.d/.patchplan-agent.XXXXXX)
    cat > "$init_file" <<'OPENRC'
#!/sbin/openrc-run
description="Patchplan agent poller"
command="/usr/bin/python3"
command_args="/usr/local/lib/patchplan-agent/runner.py --openrc"
command_background="yes"
pidfile="/run/patchplan-agent.pid"
output_log="/var/log/patchplan-agent.log"
error_log="/var/log/patchplan-agent.log"
umask="0077"

depend() {
    need net
}
OPENRC
    chmod 0755 "$init_file"
    mv -- "$init_file" /etc/init.d/patchplan-agent
    mv -- "$config" /etc/patchplan-agent/runner.json
    rc-update add patchplan-agent default
    rc-service patchplan-agent start 9>&-
else
    install -m 0644 "$agent_dir/patchplan-agent.service" /etc/systemd/system/
    install -m 0644 "$agent_dir/patchplan-agent.timer" /etc/systemd/system/
    mv -- "$config" /etc/patchplan-agent/runner.json
    systemctl daemon-reload
    systemctl enable --now patchplan-agent.timer
fi
