"""Platform-specific process, settings and release helpers."""
import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

VERSION = '2.6.1'
RESOURCE_ROOT = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))


def settings_path():
    # Explicit XDG override remains useful for existing users and isolated tests.
    if os.environ.get('XDG_CONFIG_HOME'):
        base = Path(os.environ['XDG_CONFIG_HOME'])
    elif os.name == 'nt':
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    else:
        base = Path.home() / '.config'
    return base / 'github-commit-gui' / 'settings.json'


def external_env(env=None):
    result = dict(os.environ if env is None else env)
    if getattr(sys, 'frozen', False) and os.name != 'nt':
        if 'LD_LIBRARY_PATH_ORIG' in result:
            result['LD_LIBRARY_PATH'] = result['LD_LIBRARY_PATH_ORIG']
        else:
            result.pop('LD_LIBRARY_PATH', None)
    if os.name == 'nt':
        result['NoDefaultCurrentDirectoryInExePath'] = '1'
    if getattr(sys, 'frozen', False):
        root = os.path.normcase(os.path.abspath(str(RESOURCE_ROOT)))
        result['PATH'] = os.pathsep.join(p for p in result.get('PATH', '').split(os.pathsep)
                                         if p and not (os.path.normcase(os.path.abspath(p)) == root or os.path.normcase(os.path.abspath(p)).startswith(root + os.sep)))
    return result


def prepare_external_processes():
    # Tk and the Python extension DLLs have been loaded by now. External tools
    # must not inherit PyInstaller's private DLL search directory on Windows.
    if os.name == 'nt':
        os.environ['NoDefaultCurrentDirectoryInExePath'] = '1'
        if getattr(sys, 'frozen', False):
            if not ctypes.windll.kernel32.SetDllDirectoryW(None):
                raise OSError('Could not reset the DLL search path.')


def process_options(streaming=False):
    if os.name == 'nt':
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {'start_new_session': True} if streaming else {}


def stop_process(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        # Kill the command tree, not other Git processes. Use the OS tool via an
        # absolute path, avoiding a taskkill.exe from the working directory.
        killer = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'taskkill.exe'
        try:
            subprocess.run([str(killer), '/PID', str(process.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5, **process_options())
        except (OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def external_command(args, env=None):
    """Resolve tools to absolute paths before a child changes directory.

    Relative PATH entries are unsafe for repository commands: after Popen
    changes cwd, an entry such as ``.`` could select an executable committed
    in the project instead of the installed Git or GitHub CLI.
    """
    if not args or os.path.isabs(args[0]):
        return args
    path = shutil.which(args[0], path=external_env(env).get('PATH'))
    if (not path or not os.path.isabs(path)
            or (os.name == 'nt' and not path.lower().endswith('.exe'))):
        raise FileNotFoundError(f'{args[0]} executable not found on an absolute PATH entry.')
    return [path, *args[1:]]


def open_url(url, new=2):
    if getattr(sys, 'frozen', False) and sys.platform == 'linux':
        opener = shutil.which('xdg-open')
        if opener:
            subprocess.Popen([opener, url], env=external_env(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            return True
    return webbrowser.open(url, new=new)


def tool_report():
    # Import at call time: the shared runner itself imports platform helpers.
    from git_backend import run, GitError, GitCancelled, check_operation
    results = {}
    for name in ('git', 'gh', 'ssh'):
        check_operation()
        path = shutil.which(name)
        if not path:
            results[name] = ('Missing', '')
            continue
        try:
            proc = run([path, '-V' if name == 'ssh' else '--version'], timeout=5,
                       env=external_env(), allowed=tuple(range(256)), max_output=65536)
            lines = (proc.stdout + proc.stderr).decode('utf-8', 'replace').splitlines()
            results[name] = (lines[0][:180] if proc.returncode == 0 and lines else 'Installed; version check failed', path)
        except GitCancelled:
            raise
        except (OSError, subprocess.TimeoutExpired, GitError):
            results[name] = ('Installed; version check failed', path)
    return results


DOWNLOADS = {'git': 'https://git-scm.com/downloads', 'gh': 'https://cli.github.com/'}


def release_repo(value):
    value = value.strip()
    value = re.sub(r'^https://github\.com/', '', value).rstrip('/')
    value = value.removesuffix('.git')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}', value) or value.split('/')[1] in ('.', '..'):
        raise ValueError('Enter a GitHub repository as owner/repository.')
    return value


def default_release_repo():
    try:
        return release_repo(json.loads((RESOURCE_ROOT / 'build_info.json').read_text(encoding='utf-8'))['repository'])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ''


def version_tuple(value):
    m = re.fullmatch(r'v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', value)
    if not m:
        raise ValueError('The release tag is not a stable version (vMAJOR.MINOR.PATCH).')
    return tuple(map(int, m.groups()))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_release(repository, current=VERSION):
    repository = release_repo(repository)
    url = f'https://api.github.com/repos/{repository}/releases/latest'
    request = urllib.request.Request(url, headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'GitHub-Commit-GUI'})
    # Public releases only. Never send GitHub credentials or follow redirects.
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=12) as response:
        data = json.loads(response.read(2_000_000))
    tag = data.get('tag_name', '')
    if data.get('draft') or data.get('prerelease'):
        raise ValueError('No stable published release found.')
    newer = version_tuple(tag) > version_tuple(current)
    return tag, newer, f'https://github.com/{repository}/releases/tag/{tag}'
