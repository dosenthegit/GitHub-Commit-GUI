"""Collect host details and available updates without installing packages."""
from functools import lru_cache
import ipaddress
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

MAX_UPDATES = 500
APT_ROW = re.compile(r"^(?P<id>[^ /]+)/(?P<suite>\S+) (?P<version>\S+) (?P<arch>\S+) \[upgradable from: (?P<current>[^\]]+)\]")
APT_SOURCE = re.compile(r"^\s*\d+\s+(?P<address>(?:https?|ftp|file):\S+)\s+(?P<suite>\S+)\s+\S+\s+Packages")
APT_POLICY_PACKAGE = re.compile(r"^(?P<id>[a-zA-Z0-9][a-zA-Z0-9.+:-]*):$")
APT_POLICY_VERSION = re.compile(r"^\s+(?:\*\*\*\s+)?(?P<version>\S+)\s+-?\d+(?:\s+\(.*\))?\s*$")
MAX_REPO_PACKAGES = 2500
RPM_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+~-]*$")
RPM_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+~^:%-]*[-.][A-Za-z0-9_.+~^:%-]+$")


def execute(args, timeout=30):
    try:
        process = subprocess.run(
            args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            env={**os.environ, "LC_ALL": "C", "DEBIAN_FRONTEND": "noninteractive"}
        )
        return process.returncode, process.stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def os_release():
    try:
        fields = {}
        for line in Path("/etc/os-release").read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key] = value.strip().strip('"').strip("'")
        return fields
    except OSError:
        return {}


def origin_only(address):
    try:
        url = urlsplit(address)
        if url.scheme not in {"http", "https", "ftp"} or not url.hostname:
            return ""
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        return f"{url.scheme}://{host}" + (f":{url.port}" if url.port else "")
    except ValueError:
        return ""


def system_data():
    release = os_release()
    info = platform.uname()
    disk = shutil.disk_usage("/")
    model, boot, ram = "", 0, 0
    try:
        data = Path("/proc/cpuinfo").read_text(errors="replace")
        match = re.search(r"^(?:model name|Hardware)\s*:\s*(.+)", data, re.M)
        model = match.group(1).strip() if match else ""
        boot = int((time.time() - float(Path("/proc/uptime").read_text().split()[0])) * 1000)
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (OSError, ValueError, IndexError):
        pass
    ips = []
    code, addresses = execute(["ip", "-j", "address", "show", "up"], 8)
    if code == 0:
        try:
            for interface in json.loads(addresses):
                for record in interface.get("addr_info", []):
                    address = ipaddress.ip_address(record.get("local", ""))
                    if not (address.is_loopback or address.is_link_local):
                        ips.append(str(address))
        except (ValueError, TypeError):
            pass
    return {
        "hostname": socket.gethostname(), "os": release.get("PRETTY_NAME", info.system),
        "version": release.get("VERSION_ID", ""), "kernel": info.release, "arch": info.machine,
        "cpu": model, "cores": os.cpu_count() or 0, "ram": ram, "boot": boot, "ips": ips[:30],
        "diskName": "/", "diskTotal": disk.total, "diskFree": disk.free
    }


def apt_updates(output):
    rows = []
    for line in output.splitlines():
        match = APT_ROW.match(line)
        if not match:
            continue
        row = match.groupdict()
        security = any(suite.endswith("-security") or suite == "security" for suite in row["suite"].split(","))
        rows.append({
            "id": row["id"], "arch": row["arch"], "name": f'{row["id"]} ({row["arch"]})', "current": row["current"],
            "candidate": row["version"], "source": row["suite"], "security": security
        })
    return rows


def apt_repos(output):
    seen = set()
    for line in output.splitlines():
        match = APT_SOURCE.match(line)
        if not match:
            continue
        address = origin_only(match["address"])
        suite = match["suite"]
        name = address or "Local package source"
        if (name, suite) not in seen:
            seen.add((name, suite))
            yield {"kind": "APT", "name": name, "address": address, "suite": suite, "status": "Active in index"}


def apt_installed(output):
    installed = {}
    for line in output.splitlines():
        state, sep, remainder = line.partition("\t")
        name, separator, version = remainder.partition("\t")
        if sep and separator and len(state) > 1 and state[1] == "i" and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+:-]*", name):
            installed[name] = version
    return installed


@lru_cache(maxsize=16384)
def deb_compare(left, relation, right):
    try:
        process = subprocess.run(
            ["dpkg", "--compare-versions", left, relation, right], timeout=3,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        return process.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def apt_package_origins(output, repos, upgrades):
    repo_index = {
        (repo["address"], repo["suite"]): index for index, repo in enumerate(repos)
        if repo["address"]
    }
    upgradable = {(row["id"], row["arch"], row["candidate"]) for row in upgrades}
    rows = []
    package = None
    version = ""
    for line in output.splitlines():
        header = APT_POLICY_PACKAGE.match(line)
        if header:
            package = {"name": header["id"], "installed": "", "candidate": "", "installedRepos": [], "updateRepos": [], "latest": "", "latestSource": ""}
            rows.append(package)
            version = ""
        elif package is not None:
            v = APT_POLICY_VERSION.match(line)
            source = APT_SOURCE.match(line)
            stripped = line.strip()
            if stripped.startswith("Installed: "):
                ver = stripped.split(None, 1)[1]
                package["installed"] = "" if ver == "(none)" else ver
            elif stripped.startswith("Candidate: "):
                ver = stripped.split(None, 1)[1]
                package["candidate"] = "" if ver == "(none)" else ver
            elif v:
                version = v["version"]
            elif source and version:
                address = origin_only(source["address"])
                if not package["latest"] or deb_compare(version, "gt", package["latest"]):
                    package["latest"] = version
                    package["latestSource"] = (address + " · " if address else "") + source["suite"]
                index = repo_index.get((address, source["suite"]))
                if index is None:
                    continue
                if package["installed"] == version and index not in package["installedRepos"]:
                    package["installedRepos"].append(index)
                name, _, package_arch = package["name"].partition(":")
                repo_arch = line.split()[-2]
                matches_update = (name, package_arch or repo_arch, version) in upgradable or (
                    not package_arch and (name, "all", version) in upgradable
                )
                if package["candidate"] == version and matches_update and index not in package["updateRepos"]:
                    package["updateRepos"].append(index)
    return rows


def scan_apt_packages(repos, upgrades, fresh):
    exit_code, output = execute(["dpkg-query", "-W", "-f=${db:Status-Abbrev}\t${binary:Package}\t${Version}\n"])
    if exit_code:
        return {"state": "error", "total": 0, "rows": []}
    installed = apt_installed(output)
    names = {name.split(":")[0] for name in installed}
    extra = {row["id"] for row in upgrades if row["id"] not in names}
    priority = {row["id"] for row in upgrades}
    requested = sorted(set(installed) | extra, key=lambda name: (name.split(":")[0] not in priority, name))
    selected = requested[:MAX_REPO_PACKAGES]
    if not selected:
        return {"state": "ok" if fresh else "partial", "total": 0, "rows": []}
    code, policy = execute(["apt-cache", "policy", *selected], 35)
    rows = apt_package_origins(policy, repos, upgrades) if code == 0 else []
    by_name = {row["name"]: row for row in rows}
    missed = 0
    for name in selected:
        # APT can omit the native architecture suffix in the output.
        if name in by_name:
            continue
        base = name.split(":")[0]
        if base != name and base in by_name and by_name[base]["installed"] == installed.get(name):
            continue
        missed += 1
        if name in installed:
            rows.append({"name": name, "installed": installed[name], "latest": "", "candidate": "",
                         "installedRepos": [], "updateRepos": []})
    for row in rows:
        row["comparison"] = "unknown"
        if fresh and row.get("latest") and row["installed"]:
            row["comparison"] = "current" if row["installed"] == row["latest"] or deb_compare(row["installed"], "eq", row["latest"]) else "different"
    partial = len(requested) > len(selected) or missed or not fresh or code != 0
    return {"state": "partial" if partial else "ok", "total": len(requested), "rows": rows}


def refresh_apt():
    refreshed, _ = execute(["apt-get", "-o", "APT::Update::Error-Mode=any", "-o", "Acquire::Retries=0",
                            "-o", "Acquire::http::Timeout=15", "-o", "Acquire::https::Timeout=15", "update"], 75)
    return refreshed == 0


def scan_apt(fresh):
    refreshed = not fresh
    code, result = execute(["apt", "list", "--upgradable"])
    repo_code, policy = execute(["apt-cache", "policy"])
    rows = apt_updates(result) if code == 0 else []
    repos = list(apt_repos(policy)) if repo_code == 0 else []
    packages = scan_apt_packages(repos[:100], rows, refreshed == 0 and repo_code == 0 and code == 0)
    unparsed = any("[upgradable from:" in line and not APT_ROW.match(line) for line in result.splitlines())
    note = []
    if refreshed != 0:
        note.append("APT could not refresh all indexes. Results may use stale index data.")
    if unparsed:
        note.append("Some APT output could not be parsed.")
    if code != 0:
        note.append("APT could not list available updates.")
    if repo_code != 0:
        note.append("APT could not read package sources.")
    return rows, repos, ("error" if code else "partial" if refreshed or unparsed else "ok"), (
        "error" if repo_code else "partial" if refreshed else "ok"
    ), note, packages


def rpm_installed():
    code, output = execute(["rpm", "-qa", "--qf", "%{NAME}.%{ARCH}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n"])
    rows = {}
    if code == 0:
        for line in output.splitlines():
            name, sep, version = line.partition("\t")
            if sep:
                rows.setdefault(name, []).append(version[2:] if version.startswith("0:") else version)
    return rows, code == 0


def dnf_updates(output):
    for line in output.splitlines():
        parts = line.split()
        if len(parts) == 4 and RPM_NAME.fullmatch(parts[0]) and RPM_NAME.fullmatch(parts[1]) and RPM_VERSION.fullmatch(parts[2]):
            name, arch, version, repo = parts
            yield f"{name}.{arch}", version, repo
        if len(parts) == 3 and "." in parts[0] and RPM_NAME.fullmatch(parts[0]) and RPM_VERSION.fullmatch(parts[1]):
            yield tuple(parts)


def dnf_repos(output):
    for line in output.splitlines():
        parts = re.split(r"\s{2,}", line.strip())
        if len(parts) >= 2 and RPM_NAME.fullmatch(parts[0]):
            status = "Configured"
            name = parts[1]
            if parts[-1] in ("enabled", "disabled"):
                status = "Enabled" if parts[-1] == "enabled" else "Disabled"
            elif re.search(r"\s+(?:enabled|disabled)$", name):
                name, state = name.rsplit(None, 1)
                status = "Enabled" if state == "enabled" else "Disabled"
            yield {"kind": "DNF", "name": name, "suite": parts[0], "status": status}


def dnf_package_versions(base, installed, fresh):
    selected = sorted(installed)[:MAX_REPO_PACKAGES]
    repo_versions, notes = {}, []
    if selected and fresh:
        code, output = execute(base + [
            "repoquery", "--available", "--latest-limit=1", "--queryformat",
            "%{name}.%{arch}\t%{evr}", *selected
        ], 35)
        if code == 0:
            for line in output.splitlines():
                name, sep, version = line.partition("\t")
                if sep and name in installed and version:
                    version = version[2:] if version.startswith("0:") else version
                    repo_versions.setdefault(name, set()).add(version)
        else:
            notes.append("DNF could not look up the latest package versions.")
            fresh = False
    rows = []
    for name in selected:
        variants = repo_versions.get(name, set())
        latest = next(iter(variants)) if len(variants) == 1 else ""
        for current in installed[name]:
            comparison = ("current" if current == latest else "different") if latest and fresh else "unknown"
            rows.append({"name": name, "installed": current, "latest": latest, "comparison": comparison})
    total = sum(len(versions) for versions in installed.values())
    state = "partial" if not fresh or total > MAX_REPO_PACKAGES else "ok"
    return {"state": state, "total": total, "rows": rows[:MAX_REPO_PACKAGES]}, notes


def scan_dnf():
    dnf5 = shutil.which("dnf5")
    binary = dnf5 or "dnf"
    check = "check-upgrade" if dnf5 else "check-update"
    base = [binary, "-q", "--setopt=timeout=15", "--setopt=retries=1"]
    code, output = execute(base + ["--refresh", check], 75)
    installed, installed_ok = rpm_installed()
    repo_code, repo_output = execute(base + (["repo", "list", "--all"] if dnf5 else ["repolist", "--all"]))
    marked = set()
    security_code = None
    if code in (0, 100):
        security_code, security_output = execute(base + [check, "--security"])
        if security_code in (0, 100):
            marked = {(name, version) for name, version, _ in dnf_updates(security_output)}
    rows = [
        {"id": pkg, "name": pkg, "current": ", ".join(sorted(installed.get(pkg, []))),
         "candidate": version, "source": repo, "security": (pkg, version) in marked}
        for pkg, version, repo in dnf_updates(output)
    ] if code in (0, 100) else []
    repos = list(dnf_repos(repo_output)) if repo_code == 0 else []
    notes = []
    if code not in (0, 100):
        notes.append("DNF could not check for available updates.")
    if code == 100 and not rows:
        notes.append("DNF found updates that could not be parsed.")
    if security_code not in (0, 100, None):
        notes.append("DNF could not identify security updates.")
    if repo_code != 0:
        notes.append("DNF could not list package sources.")
    package_versions, lookup_notes = dnf_package_versions(base, installed, code in (0, 100))
    notes.extend(lookup_notes)
    if not installed_ok:
        package_versions["state"] = "error"
        notes.append("Could not read installed RPM packages.")
    return rows, repos, ("error" if code not in (0, 100) else "partial" if code == 100 and not rows else "ok"), (
        "ok" if repo_code == 0 else "error"
    ), notes, package_versions


def package_manager():
    distro = os_release().get("ID")
    if distro == "alpine":
        return shutil.which("apk")
    if distro == "opensuse-leap":
        return shutil.which("zypper")
    if distro in {"opensuse-tumbleweed", "opensuse-microos", "opensuse-aeon", "opensuse-kalpa"}:
        return None
    return next((path for binary in ("apt-get", "dnf5", "dnf") if (path := shutil.which(binary))), None)


def apk_installed():
    rows = {}
    content = Path("/lib/apk/db/installed").read_text()
    for entry in re.split(r"\n\s*\n", content):
        fields = dict(line.split(":", 1) for line in entry.splitlines() if ":" in line)
        if fields.get("P") and fields.get("V"):
            rows[fields["P"]] = fields["V"]
    return rows


def apk_versions(output, installed):
    versions = {}
    skipped = False
    for line in output.splitlines():
        if not line.strip() or line.lstrip().startswith("Installed:"):
            continue
        match = re.fullmatch(r"\s*(\S+)\s+([<=>?])\s+(\S+)(?:\s+.*)?", line)
        if not match:
            skipped = True
            continue
        identifier, relation, latest = match.groups()
        version_match = re.fullmatch(r"(.+)-([0-9][^-]*(?:-r\d+)?)", identifier)
        if not version_match or installed.get(version_match[1]) != version_match[2]:
            skipped = True
            continue
        package = version_match[1]
        versions[package] = (relation, latest)
    return versions, skipped


def scan_apk(manager, fresh):
    installed = apk_installed()
    code, output = execute([manager, "--no-network", "version", "-v"], 75)
    versions, skipped = apk_versions(output, installed)
    notes = []
    if not fresh:
        notes.append("APK could not refresh all repository indexes.")
    if skipped:
        notes.append("APK returned package versions that could not be read.")
    repos = []
    repo_state = "ok"
    try:
        for line in Path("/etc/apk/repositories").read_text().splitlines():
            fields = line.split("#", 1)[0].split()
            if fields and (address := origin_only(fields[-1])):
                repos.append({"name": fields[0] if fields[0].startswith("@") else address,
                              "address": address, "kind": "APK", "status": "Configured"})
    except (OSError, ValueError):
        repo_state = "error"
        notes.append("APK repository configuration could not be read.")
    updates, packages = [], []
    for name, current in installed.items():
        relation, latest = versions.get(name, ("?", ""))
        known = fresh and code == 0 and relation in ("=", "<")
        comparison = ("current" if relation == "=" else "different") if known else "unknown"
        packages.append({"id": name, "name": name, "installed": current,
                         "latest": latest if known else "", "comparison": comparison})
        if fresh and code == 0 and relation == "<":
            updates.append({"id": name, "name": name, "current": current, "candidate": latest})
    state = "error" if code else "partial" if skipped or not fresh else "ok"
    return updates, repos, state, repo_state, notes, {"state": state, "total": len(packages), "rows": packages}


def zypper_xml(manager, command):
    code, output = execute([manager, "--non-interactive", "--no-refresh", "--xmlout", *command], 75)
    if code not in (0, 100, 101):
        return None
    try:
        return ET.fromstring(output)
    except ET.ParseError:
        return None


def scan_zypper(manager, fresh):
    installed, installed_ok = rpm_installed()
    available = zypper_xml(manager, ["list-updates"])
    sources = zypper_xml(manager, ["repos", "--uri"])
    updates, repos, notes = [], [], []
    candidates = {}
    if available is not None and available.find(".//update-status") is None and available.tag != "update-status":
        available = None
    if available is not None:
        for item in available.findall(".//update-list/update"):
            name, latest, arch = (item.get(key, "") for key in ("name", "edition", "arch"))
            if not name or not latest:
                fresh = False
                continue
            key = f"{name}.{arch}"
            current = item.get("edition-old") or ", ".join(installed.get(key, []))
            source = item.find("source")
            repo = source.get("alias", "") if source is not None else ""
            updates.append({"id": name, "name": key, "current": current, "candidate": latest, "source": repo})
            candidates[key] = (latest, repo)
    if sources is not None:
        for item in sources.findall(".//repo"):
            address = origin_only(item.findtext("url", ""))
            repos.append({"name": item.get("alias", ""), "kind": "Zypper", "address": address,
                          "status": "Enabled" if item.get("enabled") == "1" else "Disabled"})
    if available is None or not fresh:
        notes.append("Zypper could not verify a complete, current list of updates.")
    if sources is None:
        notes.append("Zypper repositories could not be read.")
    if not installed_ok:
        notes.append("The installed RPM database could not be read.")
    rows = []
    for name, versions in installed.items():
        latest, repo = candidates.get(name, ("", ""))
        for current in versions:
            rows.append({"id": name, "name": name, "installed": current, "latest": latest if fresh else "",
                         "latestSource": repo, "comparison": "different" if latest and fresh and latest != current else "unknown"})
    state = "error" if available is None else "partial" if not fresh else "ok"
    return updates if fresh else [], repos, state, "ok" if sources is not None else "error", notes, {
        "state": state if installed_ok else "error", "total": len(rows), "rows": rows}


def scan(apt_fresh=False):
    system = system_data()
    repo_packages, installed_packages = None, None
    manager = package_manager()
    binary = Path(manager).name if manager else ""
    if binary == "apt-get":
        updates, repos, update_state, repo_state, notes, repo_packages = scan_apt(apt_fresh)
    elif binary in ("dnf", "dnf5"):
        updates, repos, update_state, repo_state, notes, installed_packages = scan_dnf()
    elif binary in ("apk", "zypper"):
        try:
            scanner = scan_apk if binary == "apk" else scan_zypper
            updates, repos, update_state, repo_state, notes, installed_packages = scanner(manager, apt_fresh)
        except OSError:
            updates, repos, update_state, repo_state, notes = [], [], "error", "error", ["Could not read the installed package database."]
    else:
        updates, repos, update_state, repo_state, notes = [], [], "unsupported", "unsupported", [
            "This Linux distribution or package manager is unsupported."]
    updates.sort(key=lambda row: (not row.get("security"), row["id"].lower()))
    snapshot = {
        "system": system, "updates": updates[:MAX_UPDATES], "total": len(updates),
        "repos": repos[:100], "updateState": update_state, "repoState": repo_state,
        "truncated": len(updates) > MAX_UPDATES or len(repos) > 100, "notes": notes, "packageComparison": True
    }
    if repo_packages is not None:
        snapshot["repoPackages"] = repo_packages
    if installed_packages is not None:
        snapshot["installedPackages"] = installed_packages
    package_section = repo_packages if repo_packages is not None else installed_packages
    if package_section is not None:
        package_section["rows"].sort(key=lambda row: (row.get("comparison") != "different", row["name"]))
        while len(package_section["rows"]) > 1 and len(json.dumps(snapshot)) > 900000:
            package_section["rows"] = package_section["rows"][:len(package_section["rows"])*3//4]
            package_section["state"] = "partial"
    return snapshot

if __name__ == "__main__":
    import sys
    print(json.dumps(scan(len(sys.argv) > 1 and sys.argv[1] == "fresh")))
