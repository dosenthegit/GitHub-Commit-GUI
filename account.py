"""GitHub account discovery. Never print, persist or return credential secrets."""
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from typing import Optional, Tuple
from platform_support import external_env, process_options, external_command, stop_process
from git_backend import check_operation, operation, stream, GitError, GitCancelled


MAX_ACCOUNT_BODY = 1024 * 1024
MAX_ACCOUNT_HEADERS = 64 * 1024
MAX_SCOPE_HEADER = 4096


@dataclass(frozen=True)
class Account:
    source: str = 'none'  # cli, environment, helper, ssh, none, unknown, missing
    name: str = ''
    detail: str = ''
    # None means the server did not provide a usable OAuth scope header.
    # An empty tuple means that the header explicitly listed no OAuth scopes.
    scopes: Optional[Tuple[str, ...]] = None

    @property
    def verified(self):
        return bool(self.name)


    @property
    def workflow_access(self):
        if not isinstance(self.scopes, tuple):
            return None
        return 'workflow' in self.scopes


def _account_env(env=None):
    child_env = {key: value for key, value in external_env(env).items()
                 if not key.startswith('GIT_')}
    for key in ('SSH_ASKPASS', 'GH_DEBUG', 'DEBUG', 'GH_FORCE_TTY'):
        child_env.pop(key, None)
    child_env.update(LC_ALL='C', GIT_TERMINAL_PROMPT='0', SSH_ASKPASS_REQUIRE='never',
                     GCM_INTERACTIVE='Never', GH_PROMPT_DISABLED='1', NO_COLOR='1', CLICOLOR='0')
    return child_env


def command(args, *, data=None, env=None, timeout=12):
    # Account discovery is system-wide. Never inherit a repository's local Git
    # config simply because the app was launched from that working directory.
    # A private directory plus a discovery ceiling also covers a TMPDIR located
    # inside a repository. HOME/XDG, gh config and SSH agent settings remain intact.
    check_operation()
    child_env = _account_env(env)
    with tempfile.TemporaryDirectory(prefix='github-commit-account-') as neutral:
        # Git tests the current directory before applying ancestor ceilings;
        # the boundary must therefore be its parent, not the current directory.
        child_env['GIT_CEILING_DIRECTORIES'] = os.path.dirname(os.path.abspath(neutral))
        proc = subprocess.Popen(external_command(args, child_env), cwd=neutral, env=child_env,
                                stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **process_options(streaming=True))
        try:
            deadline = time.monotonic() + timeout
            first = True
            while True:
                check_operation()
                remaining = deadline - time.monotonic()
                if remaining <= 0: raise subprocess.TimeoutExpired(args, timeout)
                try:
                    stdout, stderr = proc.communicate(input=data if first else None, timeout=min(.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    first = False
        except (subprocess.TimeoutExpired, GitError) as error:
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
            if isinstance(error, GitCancelled):
                raise GitCancelled('Account operation cancelled. Use Check account to verify the resulting account state.') from None
            if isinstance(error, GitError):
                raise GitError('Account operation timed out. Use Check account to verify the resulting account state.') from None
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


def _oauth_scopes(values):
    """Parse the actual token scopes; never use accepted scopes or substrings."""
    # Duplicate headers are ambiguous, even if a permissive HTTP parser would
    # combine them. Unknown is safer than incorrectly announcing permission.
    if not isinstance(values, (tuple, list)) or len(values) != 1:
        return None
    value = values[0]
    if not isinstance(value, str) or len(value) > MAX_SCOPE_HEADER:
        return None
    if any(ord(character) < 32 and character != '\t' for character in value):
        return None
    value = value.strip(' \t')
    if not value:
        return ()
    parts = [part.strip(' \t') for part in value.split(',')]
    if len(parts) > 128 or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9:_-]{0,127}', part) for part in parts):
        return None
    return tuple(sorted(set(parts)))


def _json_login(body):
    if not isinstance(body, bytes) or len(body) > MAX_ACCOUNT_BODY:
        return ''
    try:
        value = json.loads(body)
        return valid_login(value.get('login')) if isinstance(value, dict) else ''
    except (ValueError, UnicodeError, RecursionError):
        return ''


def _cli_user_response(raw):
    """Read a bounded `gh api --include user` response without exposing it."""
    if not isinstance(raw, bytes) or len(raw) > MAX_ACCOUNT_BODY + MAX_ACCOUNT_HEADERS:
        return '', None
    # Usually gh emits only the final response. Accommodate informational HTTP
    # headers, while never carrying an earlier response's scopes into the final.
    for _ in range(4):
        boundary = re.search(rb'\r?\n\r?\n', raw[:MAX_ACCOUNT_HEADERS + 4])
        if boundary is None or boundary.start() > MAX_ACCOUNT_HEADERS:
            return '', None
        header, body = raw[:boundary.start()], raw[boundary.end():]
        lines = header.replace(b'\r\n', b'\n').split(b'\n')
        status = re.fullmatch(rb'HTTP/\d(?:\.\d)?[ \t]+([1-5]\d\d)(?:[ \t]+[\x20-\x7e]*)?', lines[0], re.IGNORECASE)
        if status is None:
            return '', None
        code = int(status.group(1))
        if 100 <= code < 200:
            raw = body
            continue
        if code != 200:
            return '', None
        values = []
        malformed = False
        for line in lines[1:]:
            # Obsolete folded or malformed headers must not become a positive
            # scope assertion. Valid JSON can still verify the account name.
            field = re.fullmatch(rb'([!#$%&\x27*+.^_`|~0-9A-Za-z-]+):[ \t]*([\x20-\x7e\t]*)', line)
            if field is None:
                malformed = True
                continue
            if field.group(1).lower() == b'x-oauth-scopes':
                values.append(field.group(2).decode('ascii'))
        return _json_login(body), None if malformed else _oauth_scopes(values)
    return '', None


def _https_user_response(response):
    body = response.read(MAX_ACCOUNT_BODY + 1)
    name = _json_login(body)
    try:
        values = response.headers.get_all('X-OAuth-Scopes')
    except (AttributeError, TypeError):
        values = None
    return name, _oauth_scopes(values)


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
    check_operation()
    attrs = helper_credentials()
    if not attrs:
        return Account('none', detail='No verifiable HTTPS authentication found.')
    check_operation()
    try:
        request = urllib.request.Request('https://api.github.com/user', headers={
            'Authorization': 'Bearer ' + attrs[b'password'].decode('utf-8'),
            'Accept': 'application/vnd.github+json', 'User-Agent': 'GitHub-Commit-GUI'})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
            name, scopes = _https_user_response(response)
    except (OSError, ValueError, UnicodeError, TypeError, AttributeError):
        return Account('unknown', detail='HTTPS credentials were found, but the account could not be verified.')
    check_operation()
    return Account('helper', name, 'Verified via the system HTTPS credential helper.', scopes) if name else Account('unknown', detail='Could not verify the HTTPS account.')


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
    check_operation()
    cli = shutil.which('gh')
    token = env_token()
    cli_problem = False
    if cli:
        try:
            p = command(['gh', 'api', '--hostname', 'github.com', '--include', 'user'], env=gh_env())
            name, scopes = _cli_user_response(p.stdout) if not p.returncode else ('', None)
            if env_token() != token:
                return Account('unknown', detail='Environment authentication changed during verification. Use Check account again.')
            if name:
                return Account('environment' if token else 'cli', name,
                               f'Verified via {token}.' if token else 'Verified via existing GitHub CLI authentication.', scopes)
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


def refresh_workflow_access(expected, on_line):
    """Request workflow scope for the verified active CLI account only.

    Return ``(account, warning)``. An empty warning confirms that this same CLI
    account now reports the exact workflow scope. Denial or uncertain verification
    never signs out or changes Git's helper configuration. Cancellation propagates
    so the caller can keep its existing account and recheck status separately.
    """
    check_operation()
    if env_token():
        raise GitError('An environment token is active. Manage its permissions outside the app; stored GitHub CLI credentials were not changed.')
    if not expected.verified or expected.source != 'cli' or not valid_login(expected.name):
        raise GitError('Workflow permission can be requested here only for a verified GitHub CLI account. Use Check account first.')
    if not shutil.which('gh'):
        raise GitError('GitHub CLI is not installed. Install it and use Check account first.')
    current = detect_account()
    if env_token() or (current.source, current.name) != ('cli', expected.name):
        raise GitError('The active account changed or could not be verified. No permission request was started. Use Check account again.')
    if current.workflow_access is True:
        return current, ''
    check_operation()
    child_env = _account_env(gh_env())
    if any(child_env.get(key) for key in ('GH_TOKEN', 'GITHUB_TOKEN')) or env_token():
        raise GitError('An environment token became active. Manage its permissions outside the app; no permission request was started.')
    failed = False
    try:
        with tempfile.TemporaryDirectory(prefix='github-commit-permissions-') as neutral:
            child_env['GIT_CEILING_DIRECTORIES'] = os.path.dirname(os.path.abspath(neutral))
            # gh refresh supports noninteractive device authorization when the
            # hostname is supplied: it prints the code/URL and polls. Keeping
            # terminal prompts off also skips gh's optional Git-helper setup.
            stream(['gh', 'auth', 'refresh', '--hostname', 'github.com', '--scopes', 'workflow'],
                   on_line, cwd=neutral, env=child_env, timeout=300)
    except GitCancelled:
        raise GitCancelled('Workflow permission request cancelled. Use Check account to verify the resulting account permissions.') from None
    except (GitError, OSError, subprocess.TimeoutExpired):
        # Do not echo raw command exceptions or credential-related stderr.
        # A nonzero exit can still follow successful credential persistence;
        # check the actual account instead of assuming success or sign-out.
        failed = True

    try:
        with operation(None, timeout=30):
            updated = detect_account()
    except (GitError, OSError, subprocess.TimeoutExpired):
        updated = Account('unknown')
    if env_token() or updated.source == 'environment':
        if updated.source != 'environment':
            updated = Account('environment', detail='An environment token is now active; its account and permissions need verification.')
        return updated, 'An environment token is now active. Workflow access for the original GitHub CLI account was not confirmed. Manage the environment token outside the app.'
    if updated.verified and (updated.source, updated.name) != ('cli', expected.name):
        return updated, 'The active account or authentication method changed. Workflow access for the original GitHub CLI account was not confirmed. Check the account before pushing.'
    if not updated.verified:
        remembered = replace(current, scopes=None,
                             detail='Last verified GitHub CLI account. Current permissions could not be checked; use Check account.')
        return remembered, 'The permission request could not be verified. Your last verified account is still shown; use Check account before retrying the push.'
    if updated.workflow_access is not True:
        if failed:
            return updated, 'Workflow permission was not confirmed. Authorization may have been denied, cancelled, or could not finish. You remain signed in; check the account and try again when ready.'
        if updated.workflow_access is None:
            return updated, 'GitHub CLI completed authorization, but GitHub did not report usable OAuth scopes. Workflow access is unknown; inspect the token permissions before retrying the push.'
        return updated, 'GitHub CLI completed authorization, but the workflow scope is still missing. You remain signed in; check the permission granted in GitHub before retrying the push.'
    if current.scopes is not None and not set(current.scopes).issubset(updated.scopes):
        return updated, 'The workflow scope is present, but previously reported OAuth scopes changed. Review the GitHub CLI permissions before continuing.'
    if failed:
        return updated, 'GitHub now confirms the workflow scope, but the authorization command did not finish normally. Use Check account before retrying the push.'
    return updated, ''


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
            check_operation()
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
                name, _ = _https_user_response(response)
            check_operation()
        except GitCancelled:
            raise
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
