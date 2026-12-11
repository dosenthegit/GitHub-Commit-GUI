"""GitHub account discovery. Never print, persist or return credential secrets."""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass
from platform_support import external_env, process_options, external_command, stop_process


@dataclass(frozen=True)
class Account:
    source: str = 'none'  # cli, environment, helper, ssh, none, unknown, missing
    name: str = ''
    detail: str = ''

    @property
    def verified(self):
        return bool(self.name)


def command(args, *, data=None, env=None, timeout=12):
    # Account discovery is system-wide. Never inherit a repository's local Git
    # config simply because the app was launched from that working directory.
    # A private directory plus a discovery ceiling also covers a TMPDIR located
    # inside a repository. HOME/XDG, gh config and SSH agent settings remain intact.
    child_env = {key: value for key, value in external_env(env).items()
                 if not key.startswith('GIT_')}
    child_env.pop('SSH_ASKPASS', None)
    child_env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0', SSH_ASKPASS_REQUIRE='never',
                     GCM_INTERACTIVE='Never', GH_PROMPT_DISABLED='1')
    with tempfile.TemporaryDirectory(prefix='github-commit-account-') as neutral:
        # Git tests the current directory before applying ancestor ceilings;
        # the boundary must therefore be its parent, not the current directory.
        child_env['GIT_CEILING_DIRECTORIES'] = os.path.dirname(os.path.abspath(neutral))
        proc = subprocess.Popen(external_command(args), cwd=neutral, env=child_env,
                                stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **process_options(streaming=True))
        try:
            stdout, stderr = proc.communicate(input=data, timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                stop_process(proc)
            else:
                # The leader can have exited while a helper still owns a pipe.
                # Kill the process group even when proc.poll() is no longer None.
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                # A detached helper may have escaped the process group. Never
                # keep account discovery stuck waiting for its inherited pipes.
                # On Windows communicate uses reader threads. Closing a pipe
                # they currently hold can itself block, so leave those handles
                # owned by their daemon readers until the detached child exits.
                if os.name != 'nt':
                    for pipe in (proc.stdin, proc.stdout, proc.stderr):
                        if pipe is not None:
                            pipe.close()
            # Helper output may contain credentials. Do not retain it in an
            # exception that could later be displayed or logged.
            raise subprocess.TimeoutExpired(args, timeout) from None
        return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


def gh_env():
    return dict(os.environ, GH_HOST='github.com', GH_PROMPT_DISABLED='1')


def helper_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.pop('SSH_ASKPASS', None)
    env.update(GIT_TERMINAL_PROMPT='0', SSH_ASKPASS_REQUIRE='never', GCM_INTERACTIVE='Never')
    return env


def env_token():
    return next((k for k in ('GH_TOKEN', 'GITHUB_TOKEN') if os.environ.get(k)), '')


def valid_login(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,99}(?:\[bot\])?', value) else ''


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def helper_credentials():
    # Host-level HTTPS credentials only. No prompts; do not read credential files directly.
    p = command(['git', '-c', 'credential.interactive=false', '-c', 'core.askPass=', 'credential', 'fill'],
                data=b'protocol=https\nhost=github.com\n\n', env=helper_env(), timeout=6)
    if p.returncode:
        return None
    attrs = dict(line.split(b'=', 1) for line in p.stdout.splitlines() if b'=' in line)
    if not attrs.get(b'username') or not attrs.get(b'password'):
        return None
    return attrs


def helper_account():
    attrs = helper_credentials()
    if not attrs:
        return Account('none', detail='No verifiable HTTPS authentication found.')
    try:
        request = urllib.request.Request('https://api.github.com/user', headers={
            'Authorization': 'Bearer ' + attrs[b'password'].decode('utf-8'),
            'Accept': 'application/vnd.github+json', 'User-Agent': 'GitHub-Commit-GUI'})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
            name = valid_login(json.load(response).get('login'))
    except (OSError, ValueError, UnicodeError, TypeError, AttributeError):
        return Account('unknown', detail='HTTPS credentials were found, but the account could not be verified.')
    return Account('helper', name, 'Verified via the system HTTPS credential helper.') if name else Account('unknown', detail='Could not verify the HTTPS account.')


def ssh_account():
    # GitHub's successful no-shell greeting normally exits with status 1.
    # Never add host keys, unlock keys, or change SSH configuration.
    if not shutil.which('ssh'):
        return None
    try:
        p = command(['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
                     '-o', 'ConnectTimeout=5', '-T', 'git@github.com'], timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = (p.stdout + p.stderr).decode('utf-8', 'replace')
    match = re.search(r"Hi ([A-Za-z0-9][A-Za-z0-9-]{0,99})! You've successfully authenticated", output)
    if match and p.returncode in (0, 1):
        return Account('ssh', match.group(1), 'SSH verified using an existing key. SSH has no sign-in session to terminate. GitHub CLI is required for the account repository list.')
    return None


def detect_account():
    """Use existing gh session first; then try a noninteractive HTTPS helper."""
    cli = shutil.which('gh')
    token = env_token()
    cli_problem = False
    if cli:
        try:
            p = command(['gh', 'api', '--hostname', 'github.com', 'user', '--jq', '.login'], env=gh_env())
            name = valid_login(p.stdout.decode('utf-8', 'replace').strip()) if not p.returncode else ''
            if name:
                return Account('environment' if token else 'cli', name,
                               f'Verified via {token}.' if token else 'Verified via existing GitHub CLI authentication.')
            error = p.stderr.decode('utf-8', 'replace').lower()
            cli_problem = not any(s in error for s in ('gh auth login', 'not logged', 'not authenticated', 'no authentication')) or bool(token)
        except (OSError, subprocess.TimeoutExpired):
            cli_problem = True
    try:
        helper = helper_account() if shutil.which('git') else Account()
        if helper.verified or helper.source == 'unknown':
            return helper
    except (OSError, subprocess.TimeoutExpired):
        return Account('unknown', detail='Could not check the system credential helper.')
    if token:
        return Account('unknown', detail=f'{token} is present, but the account could not be verified. Environment tokens are managed outside the app.')
    ssh = ssh_account()
    if ssh: return ssh
    if cli_problem:
        return Account('unknown', detail='GitHub CLI could not verify the account. Check network connectivity or authentication.')
    if not cli:
        return Account('missing', detail='No verified HTTPS authentication. GitHub CLI is missing.')
    return Account('none', detail='No verified GitHub CLI, HTTPS or SSH authentication found.')


def logout_account(expected):
    """Only remove the confirmed account; do not guess if the identity changes."""
    current = detect_account()
    if not expected.verified or (current.source, current.name) != (expected.source, expected.name):
        raise RuntimeError('The account changed or could not be verified. Check the account again.')
    if current.source == 'environment' or env_token():
        raise RuntimeError('Environment tokens must be removed outside the app. No token was changed.')
    if current.source == 'cli':
        # Do not expose command stderr, which could contain credential-helper output.
        p = command(['gh', 'auth', 'logout', '--hostname', 'github.com', '--user', current.name], env=gh_env(), timeout=30)
        if p.returncode:
            raise RuntimeError('GitHub CLI could not sign out the selected account. Check gh auth status in a terminal and update GitHub CLI if needed.')
    elif current.source == 'helper':
        attrs = helper_credentials()
        if not attrs:
            raise RuntimeError('HTTPS credentials are no longer available. Check the account again.')
        # Verify the exact credentials that will be rejected, not a second helper lookup.
        # The username and password are sent only to Git's credential protocol, not logged.
        request = urllib.request.Request('https://api.github.com/user', headers={
            'Authorization': 'Bearer ' + attrs[b'password'].decode('utf-8'),
            'Accept': 'application/vnd.github+json', 'User-Agent': 'GitHub-Commit-GUI'})
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
                name = valid_login(json.load(response).get('login'))
        except Exception:
            raise RuntimeError('Could not verify the HTTPS account. No sign-out was performed.') from None
        if name != current.name:
            raise RuntimeError('The HTTPS account changed. No sign-out was performed.')
        payload = b'protocol=https\nhost=github.com\nusername=' + attrs[b'username'] + b'\npassword=' + attrs[b'password'] + b'\n\n'
        p = command(['git', '-c', 'credential.interactive=false', 'credential', 'reject'], data=payload, env=helper_env(), timeout=10)
        if p.returncode:
            raise RuntimeError('Git could not clear the HTTPS credentials.')
    else:
        raise RuntimeError('This authentication method cannot be signed out by the app.')
    return detect_account()
