"""Git operations and immutable review snapshots; no GUI dependencies."""
import ast
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import signal
import stat
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, replace as dc_replace
from pathlib import Path, PurePosixPath
from platform_support import external_env, process_options, stop_process, external_command
from safety import (SafetyFinding, scan_blob, MAX_SCAN_BYTES, MAX_GIT_BLOB_BYTES,
                    sensitive_path as _sensitive_path, redact_credentials)

MAX_COMMAND_OUTPUT = 32 * 1024 * 1024
MAX_REVIEW_PATCH = 2 * 1024 * 1024
MAX_FILE_PATCH = 256 * 1024
MAX_REVIEW_FILES = 20000
MAX_SCAN_TOTAL = 128 * 1024 * 1024
MAX_PUSH_COMMITS = 10000
MAX_PUSH_BLOBS = 20000
RELEASE_TAG_PATTERN = re.compile(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z')

class GitError(RuntimeError):
    pass


class GitCancelled(GitError):
    """The current worker operation was stopped at a cancellable boundary."""


_operations = threading.local()


@contextmanager
def operation(cancel_event, progress=None, timeout=None):
    """Set this worker's cancellation token, progress sink and total time budget.

    Nested contexts replace, rather than inherit, all three values. In particular,
    ``operation(None, timeout=10)`` permits bounded outcome verification after a
    successful or interrupted mutation. Nothing is checked on context exit: a
    late click on Cancel must not turn a completed commit/push into a failure.
    """
    if timeout is not None and (isinstance(timeout, bool) or timeout <= 0):
        raise ValueError('Operation timeout must be a positive number or None.')
    previous = getattr(_operations, 'current', None)
    state = (cancel_event, progress, None if timeout is None else time.monotonic() + timeout)
    _operations.current = state
    try:
        yield
    finally:
        _operations.current = previous


def check_operation():
    """Check before starting work and between bounded chunks of local scanning."""
    current = getattr(_operations, 'current', None)
    if current is None:
        return
    cancel_event, _, deadline = current
    if cancel_event is not None and cancel_event.is_set():
        raise GitCancelled('Operation cancelled. Check repository status before retrying an interrupted write.')
    if deadline is not None and time.monotonic() >= deadline:
        raise GitError('Operation timed out. Check repository status before retrying an interrupted write.')


def _progress(message):
    current = getattr(_operations, 'current', None)
    if current is not None and current[1] is not None:
        # A display callback must not change the outcome of a Git operation.
        try:
            current[1](safe_output(message))
        except Exception:
            pass


def _progress_sink():
    """Capture the worker's sink before a pipe-reader thread is started."""
    current = getattr(_operations, 'current', None)
    callback = current[1] if current is not None else None
    def report(message):
        if callback is not None:
            try:
                callback(safe_output(message))
            except Exception:
                pass
    return report


def transport_env(env=None):
    """Repository-safe environment for noninteractive background Git commands.

    Explicit SSH commands/proxies and certificate locations remain supported.
    Git invocations must also pass ``-c core.askPass=`` so a configured askpass
    helper cannot open a hidden prompt. This does not disable hooks or signing.
    """
    supplied = os.environ if env is None else env
    preserved = {'GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_SSL_CAINFO', 'GIT_SSL_CAPATH'}
    result = {key: value for key, value in supplied.items()
              if not key.startswith('GIT_') or key in preserved}
    result.pop('SSH_ASKPASS', None)
    result.update(GIT_TERMINAL_PROMPT='0', SSH_ASKPASS_REQUIRE='never',
                  GCM_INTERACTIVE='Never', GH_PROMPT_DISABLED='1',
                  GIT_LITERAL_PATHSPECS='1', GIT_OPTIONAL_LOCKS='0',
                  GIT_NO_REPLACE_OBJECTS='1', LC_ALL='C')
    return result


def clean_text(data):
    return data.decode('utf-8', 'replace') if isinstance(data, bytes) else str(data)


def display_path(path):
    # A filename must not be able to hide another row or reverse its visible suffix.
    text = path.encode('utf-8', 'backslashreplace').decode('utf-8')
    return ''.join({'\n': '\\n', '\r': '\\r', '\t': '\\t'}.get(c,
                   '\\u%04x' % ord(c) if unicodedata.category(c) in ('Cc', 'Cf') else c)
                   for c in text)


def safe_output(value):
    value = redact_credentials(clean_text(value))
    value = re.sub(r'https?://[^\s/@]+@', 'https://[redacted]@', value)
    value = re.sub(r'\b(?:gh[pousr]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+)\b', '[redacted]', value)
    for key in ('GH_TOKEN', 'GITHUB_TOKEN'):
        secret = os.environ.get(key)
        if secret: value = value.replace(secret, '[redacted]')
    return value


class _WindowsJob:
    """Keep ordinary Windows child processes in a kill-on-close Job Object."""
    def __init__(self, process):
        self.handle = None
        if os.name != 'nt':
            return
        import ctypes
        from ctypes import wintypes
        class BasicLimits(ctypes.Structure):
            _fields_ = [('PerProcessUserTimeLimit', ctypes.c_longlong),
                        ('PerJobUserTimeLimit', ctypes.c_longlong), ('LimitFlags', wintypes.DWORD),
                        ('MinimumWorkingSetSize', ctypes.c_size_t), ('MaximumWorkingSetSize', ctypes.c_size_t),
                        ('ActiveProcessLimit', wintypes.DWORD), ('Affinity', ctypes.c_size_t),
                        ('PriorityClass', wintypes.DWORD), ('SchedulingClass', wintypes.DWORD)]
        class IoCounters(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in
                        ('ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
                         'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount')]
        class ExtendedLimits(ctypes.Structure):
            _fields_ = [('BasicLimitInformation', BasicLimits), ('IoInfo', IoCounters),
                        ('ProcessMemoryLimit', ctypes.c_size_t), ('JobMemoryLimit', ctypes.c_size_t),
                        ('PeakProcessMemoryUsed', ctypes.c_size_t), ('PeakJobMemoryUsed', ctypes.c_size_t)]
        kernel = ctypes.windll.kernel32
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.CreateJobObjectW(None, None)
        if handle:
            limits = ExtendedLimits()
            limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if kernel.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)) and kernel.AssignProcessToJobObject(handle, int(process._handle)):
                self.handle = handle
                self.kernel = kernel
                self.limits_type = ExtendedLimits
            else:
                kernel.CloseHandle(handle)

    def close(self, terminate=True):
        if self.handle is not None:
            if not terminate:
                import ctypes
                limits = self.limits_type()
                self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits))
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def _terminate_tree(process, job):
    job.close()
    if os.name == 'nt':
        stop_process(process)
    else:
        # The leader can have exited while a hook still holds our stdout pipe.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _pipe_chunks(pipe, stopped):
    """Poll a pipe without an indefinitely blocked reader on either desktop OS."""
    fd = pipe.fileno()
    if os.name == 'nt':
        # Windows select() accepts sockets only; PeekNamedPipe also supports
        # anonymous pipes and tells us exactly how much os.read can consume.
        import ctypes
        import msvcrt
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        peek = kernel.PeekNamedPipe
        peek.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                         ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        peek.restype = wintypes.BOOL
        handle = msvcrt.get_osfhandle(fd)
        available = wintypes.DWORD()
        while not stopped.is_set():
            if not peek(handle, None, 0, None, ctypes.byref(available), None):
                error = ctypes.get_last_error()
                if error in (109, 232):  # ERROR_BROKEN_PIPE / ERROR_NO_DATA
                    return
                raise ctypes.WinError(error)
            if not available.value:
                stopped.wait(.01)
                continue
            chunk = os.read(fd, min(65536, available.value))
            if not chunk:
                return
            yield chunk
    else:
        import select
        while not stopped.is_set():
            readable, _, _ = select.select([fd], [], [], .05)
            if not readable:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            yield chunk


def _interrupt_pipe_io(threads):
    """Release a Windows stdin writer if its reader outlived the Git process."""
    if os.name != 'nt':
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenThread.restype = wintypes.HANDLE
    kernel.CancelSynchronousIo.argtypes = [wintypes.HANDLE]
    kernel.CancelSynchronousIo.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    for worker in threads:
        if worker.is_alive() and worker.native_id is not None:
            handle = kernel.OpenThread(0x0001, False, worker.native_id)  # THREAD_TERMINATE
            if handle:
                try:
                    kernel.CancelSynchronousIo(handle)
                finally:
                    kernel.CloseHandle(handle)


def _execute(args, cwd=None, env=None, data=None, timeout=120,
             max_output=MAX_COMMAND_OUTPUT, truncate=False, on_line=None):
    """Bound process lifetime, output memory and inherited-pipe lifetime together.

    Git's exit code is authoritative. A background hook may inherit the pipes
    after Git exits; close our ends after a short drain without killing that
    successful hook's background work or waiting until the command timeout.
    """
    check_operation()
    env = dict(external_env(env), LC_ALL='C')
    process = subprocess.Popen(external_command(args, env), cwd=cwd, env=env,
                               stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE if on_line is None else subprocess.STDOUT,
                               bufsize=0,
                               **process_options(streaming=True))
    job = _WindowsJob(process)
    buffers = [bytearray(), bytearray()]
    truncated = [False, False]
    failures = []
    stopped = threading.Event()

    def read_pipe(pipe, number):
        pending = b''
        received = 0
        private_block = False
        long_line = False
        previous_cr = False
        begin_key = re.compile(r'-----BEGIN (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----')
        end_key = re.compile(r'-----END (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----')

        def emit(line):
            nonlocal private_block
            text = clean_text(line)
            if private_block:
                end = end_key.search(text)
                if end is None:
                    return
                private_block = False
                text = text[end.end():]
                if not text:
                    return
            begin = begin_key.search(text)
            if begin is not None and end_key.search(text, begin.end()) is None:
                private_block = True
            on_line(safe_output(text))

        try:
            for chunk in _pipe_chunks(pipe, stopped):
                received += len(chunk)
                if received > max_output:
                    truncated[number] = True
                if on_line is None:
                    remaining = max_output - len(buffers[number])
                    if remaining > 0:
                        buffers[number].extend(chunk[:remaining])
                else:
                    if long_line:
                        boundary = re.search(rb'[\r\n]', chunk)
                        if boundary is None:
                            continue
                        previous_cr = chunk[boundary.start():boundary.end()] == b'\r'
                        chunk = chunk[boundary.end():]
                        long_line = False
                    pending += chunk
                    while True:
                        boundary = re.search(rb'[\r\n]', pending)
                        if boundary is None:
                            break
                        line, separator = pending[:boundary.start()], pending[boundary.start():boundary.end()]
                        pending = pending[boundary.end():]
                        if previous_cr and separator == b'\n' and not line:
                            previous_cr = False
                            continue
                        previous_cr = separator == b'\r'
                        if len(line) > 65536:
                            if begin_key.search(clean_text(line)):
                                private_block = end_key.search(clean_text(line)) is None
                            on_line('[Long log line omitted for safe display.]')
                        else:
                            emit(line)
                    if len(pending) > 65536:
                        if begin_key.search(clean_text(pending)):
                            private_block = end_key.search(clean_text(pending)) is None
                        on_line('[Long log line omitted for safe display.]')
                        pending = b''
                        long_line = True
            if on_line is not None and pending:
                emit(pending)
        except Exception as exc:
            if not stopped.is_set():
                failures.append(exc)
        finally:
            pipe.close()

    threads = []
    for number, pipe in enumerate((process.stdout, process.stderr)):
        if pipe is not None:
            worker = threading.Thread(target=read_pipe, args=(pipe, number), daemon=True)
            worker.start()
            threads.append(worker)
    if data is not None:
        def write_input():
            try:
                fd = process.stdin.fileno()
                if os.name != 'nt':
                    import select
                    os.set_blocking(fd, False)
                remaining = memoryview(data)
                while remaining and not stopped.is_set():
                    if os.name != 'nt':
                        _, writable, _ = select.select([], [fd], [], .05)
                        if not writable:
                            continue
                    try:
                        count = os.write(fd, remaining[:65536])
                    except BlockingIOError:
                        continue
                    remaining = remaining[count:]
            except BrokenPipeError:
                pass
            except Exception as exc:
                if not stopped.is_set():
                    failures.append(exc)
            finally:
                try:
                    process.stdin.close()
                except BrokenPipeError:
                    pass
        worker = threading.Thread(target=write_input, daemon=True)
        worker.start()
        threads.append(worker)
    deadline = time.monotonic() + timeout
    error = None
    exited_at = None
    inherited_pipes_closed = False
    try:
        while process.poll() is None or any(t.is_alive() for t in threads):
            if failures:
                error = GitError('Could not read the Git command output.')
                break
            if any(truncated) and not truncate:
                error = GitError('Git command output exceeded the safety limit. Narrow the selection or inspect this repository in a terminal.')
                break
            if process.poll() is None:
                if time.monotonic() >= deadline:
                    error = GitError(f'Command timed out after {timeout} s. Process-tree termination was requested. Check Git status before retrying.')
                    break
                try:
                    check_operation()
                except GitError as exc:
                    error = exc
                    break
            else:
                if exited_at is None:
                    exited_at = time.monotonic()
                if time.monotonic() - exited_at >= .3:
                    inherited_pipes_closed = True
                    stopped.set()
                    break
            time.sleep(.01)
        if error is not None:
            _terminate_tree(process, job)
            stopped.set()
        if stopped.is_set():
            # Repeated cancellation also covers the narrow race between a
            # Windows writer testing the stop flag and entering WriteFile.
            stop_deadline = time.monotonic() + .5
            while any(t.is_alive() for t in threads) and time.monotonic() < stop_deadline:
                _interrupt_pipe_io(threads)
                for worker in threads:
                    worker.join(timeout=.02)
        if error is not None:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)
            raise error
        if failures:
            raise GitError('Could not read the Git command output.')
        result = subprocess.CompletedProcess(args, process.wait(), bytes(buffers[0]), bytes(buffers[1]))
        result.stdout_truncated, result.stderr_truncated = truncated
        result.inherited_pipes_closed = inherited_pipes_closed
        if any(truncated) and not truncate:
            raise GitError('Git command output exceeded the safety limit. Narrow the selection.')
        return result
    finally:
        stopped.set()
        if process.poll() is None:
            _terminate_tree(process, job)
        job.close(terminate=error is not None)


def run(args, cwd=None, env=None, data=None, allowed=(0,), timeout=120,
        max_output=MAX_COMMAND_OUTPUT, truncate=False):
    result = _execute(args, cwd, env, data, timeout, max_output, truncate)
    if result.returncode not in allowed:
        raise GitError(safe_output(result.stderr or result.stdout).strip() or f'Command failed ({result.returncode}).')
    return result


def github_url(value):
    # No embedded credentials, query strings, arbitrary hosts or remote helpers.
    value = value.strip()
    if re.fullmatch(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/?', value):
        return value.rstrip('/')
    if re.fullmatch(r'ssh://git@github\.com(?::22)?/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
        return value
    if re.fullmatch(r'git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
        return value
    raise GitError('Enter a GitHub URL: https://github.com/owner/repo.git or git@github.com:owner/repo.git.')


def git_remote_url(value):
    """Allow network Git transports without embedded credentials or helpers."""
    value = value.strip()
    host = r'(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])'
    port = r'(?::[0-9]{1,5})?'
    user = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
    path = r'[A-Za-z0-9_~./%+-]+'
    if value.startswith('https://'):
        value = value.rstrip('/')
    if any(re.fullmatch(pattern, value) for pattern in (
        rf'https://{host}{port}/{path}',
        rf'ssh://(?:{user}@)?{host}{port}/{path}',
        rf'{user}@{host}:{path}',
    )) and not value.endswith('/'):
        return value
    raise GitError('Enter an HTTPS or SSH Git URL without embedded passwords or tokens.')


def is_github_remote(value):
    try:
        github_url(value)
    except GitError:
        return False
    return True


def github_repo_name(url):
    url = github_url(url)
    return re.split(r'github\.com(?::22)?[/:]', url, maxsplit=1)[1].removesuffix('.git')


@dataclass(frozen=True)
class Change:
    status: str
    path: str


@dataclass(frozen=True)
class ReviewFile:
    path: str
    status: str
    additions: object
    deletions: object
    binary: bool
    size: int
    mode: str
    patch: str = ''


@dataclass(frozen=True)
class Review:
    root: str
    head: str
    branch: str
    paths: tuple
    tree: str
    summary: str
    patch: str
    mode: str = 'selected'
    stamp: tuple = ()
    files: tuple = ()
    findings: tuple = ()
    patch_truncated: bool = False
    author: tuple = ()
    safety_checked: bool = True
    details_prepared: bool = True


@dataclass(frozen=True)
class RemoteReview:
    branch: str
    url: str
    head: str
    remote: str
    count: int
    commits: str
    files: str = ''
    findings: tuple = ()
    safety_checked: bool = True


@dataclass(frozen=True)
class ReleaseTagReview:
    tag: str
    message: str
    branch: str
    url: str
    head: str
    local_tag_oid: str = ''


def change_kind(change):
    if change.status in ('DD','AU','UD','UA','DU','AA','UU'): return 'Conflict'
    if change.status == '??': return 'New'
    if 'D' in change.status: return 'Deleted'
    if 'A' in change.status: return 'New'
    return 'Modified'


def sensitive_path(path):
    return _sensitive_path(path)


def _raw_records(data):
    """Read --raw -z --no-renames without interpreting a path as text syntax."""
    tokens = data.split(b'\0')
    records = []
    i = 0
    while i < len(tokens):
        check_operation()
        header = tokens[i].lstrip(b'\n')
        i += 1
        if not header:
            continue
        match = re.fullmatch(rb':([0-7]{6}) ([0-7]{6}) ([0-9a-f]{40,64}) ([0-9a-f]{40,64}) ([AMDTUXB])', header)
        if match is None or i >= len(tokens) or not tokens[i]:
            raise GitError('Could not parse the exact Git change list safely.')
        path = os.fsdecode(tokens[i])
        i += 1
        old_mode, mode, old_oid, oid, status = (x.decode('ascii') for x in match.groups())
        records.append((path, old_mode, mode, old_oid, oid, status))
    return records


def _block_findings(findings, action):
    blocked = [f for f in findings if f.severity == 'block']
    if blocked:
        lines = [f'{display_path(f.path) or "Repository"}: {f.message}' for f in blocked[:20]]
        if len(blocked) > 20:
            lines.append(f'... and {len(blocked) - 20} more blocking findings.')
        raise GitError(f'{action} blocked by the safety check.\n\n' + '\n'.join(lines))


def _bool_option(value, name):
    # Only an explicit Boolean opt-out may disable a check. Strings, null and
    # integers from a malformed caller must not silently become policy choices.
    if type(value) is not bool:
        raise GitError(f'{name} must be True or False.')
    return value



class Repository:
    def __init__(self, path):
        if not shutil.which('git'):
            raise GitError('Git is not installed.')
        version = clean_text(run(['git', '--version']).stdout).strip()
        match = re.match(r'git version (\d+)\.(\d+)', version)
        if not match or tuple(map(int, match.groups())) < (2, 29):
            raise GitError('Git 2.29 or newer is required. Update Git using Settings > System dependencies, then restart the app.')
        self.env = transport_env()
        self.root = os.path.abspath(path)
        self.root = os.fsdecode(self.git('rev-parse', '--show-toplevel').stdout.rstrip(b'\r\n'))
        self.commit_mismatch_head = ''

    def git(self, *args, index=None, data=None, allowed=(0,), timeout=120,
            max_output=MAX_COMMAND_OUTPUT, truncate=False):
        env = self.env.copy()
        if index is not None:
            env['GIT_INDEX_FILE'] = str(index)
        return run(['git', '--no-pager', '-c', 'color.ui=false', '-c', 'core.askPass=', *args], self.root, env, data,
                   allowed, timeout, max_output, truncate)

    def head(self):
        result = self.git('rev-parse', '--verify', 'HEAD', allowed=(0, 128))
        return clean_text(result.stdout).strip() if result.returncode == 0 else ''

    def branch(self):
        result = self.git('symbolic-ref', '--quiet', 'HEAD', allowed=(0, 1))
        if result.returncode:
            raise GitError('Detached HEAD. Switch to a branch before continuing.')
        ref = clean_text(result.stdout).strip()
        if not ref.startswith('refs/heads/'):
            raise GitError('HEAD does not point to a local branch.')
        return ref[len('refs/heads/'):]

    def ensure_ready(self, require_branch=True):
        if require_branch: self.branch()
        # All these operation markers belong to the private Git directory,
        # including in linked worktrees. Resolve it once, not once per marker.
        git_dir = os.fsdecode(self.git('rev-parse', '--absolute-git-dir').stdout.rstrip(b'\r\n'))
        for marker in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG'):
            check_operation()
            if os.path.exists(os.path.join(git_dir, marker)):
                raise GitError('A merge, rebase, bisect or other Git operation is in progress. Complete it first.')
        if self.git('ls-files', '-u', '-z').stdout:
            raise GitError('There are unresolved merge conflicts.')

    def changes(self):
        raw = self.git('status', '--porcelain=v1', '-z', '--untracked-files=all', '--no-renames', '--ignore-submodules=none').stdout
        return [Change(os.fsdecode(x[:2]), os.fsdecode(x[3:])) for x in raw.split(b'\0') if x]

    def staged(self):
        return self.git('diff', '--ignore-submodules=none', '--cached', '--quiet', '--no-ext-diff', '--no-textconv', allowed=(0, 1)).returncode == 1

    def ensure_clean_index(self):
        if self.staged():
            raise GitError('There are staged changes. Review and commit them separately, or unstage them first.')

    def info(self):
        try:
            branch = self.branch()
        except GitCancelled:
            raise
        except GitError:
            check_operation()
            branch = '(detached HEAD)'
        remote = self.git('remote', 'get-url', '--push', '--all', 'origin', allowed=(0, 2, 128))
        remote = clean_text(remote.stdout).strip() if remote.returncode == 0 else ''
        try:
            remote = git_remote_url(remote) if remote else '(no origin configured)'
        except GitError:
            remote = '(origin is not a supported Git URL; hidden)'
        return branch, remote, self.changes(), self.staged(), self.sync_status()

    def add_paths(self, paths, index=None):
        payload = b'\0'.join(os.fsencode(p) for p in paths) + b'\0'
        self.git('add', '-A', '--pathspec-from-file=-', '--pathspec-file-nul', index=index, data=payload)

    def check_gitlinks(self, index):
        raw = self.git('diff', '--ignore-submodules=none', '--cached', '--raw', '-z', '--no-renames', '--no-ext-diff', '--no-textconv', index=index).stdout
        for record in raw.split(b'\0')[::2]:
            if record.startswith(b':') and b'160000' in record.split(b' ')[:2]:
                raise GitError('The selection includes a changed submodule or nested Git repository. Handle it separately.')
            if record.startswith(b':160000 '):
                raise GitError('The selection includes a changed submodule. Handle it separately.')

    def review_stamp(self, paths, mode):
        # Cheap, read-only change detector; the final commit always verifies the exact tree.
        if mode == 'staged':
            raw = self.git('diff','--ignore-submodules=none','--cached','--raw','-z','--no-renames','--no-abbrev','--no-ext-diff','--no-textconv').stdout
            return (raw,)
        stamps = []
        for path in sorted(paths):
            check_operation()
            try:
                st = os.lstat(os.path.join(self.root, path))
                stamps.append((path, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino))
            except FileNotFoundError:
                stamps.append((path, None))
        return tuple(stamps)

    def snapshot(self, review=None):
        info = self.info()
        head = self.head()
        author = self.effective_author()
        valid = True
        if review:
            try:
                self.ensure_ready()
                valid = (review.head == head and review.branch == info[0]
                         and (review.mode == 'staged' or not info[3])
                         and (not review.author or review.author == author)
                         and review.stamp == self.review_stamp(review.paths,review.mode))
            except GitCancelled:
                raise
            except (GitError,OSError):
                check_operation()
                valid = False
        return info,head,author,valid

    def effective_author(self):
        result = self.git('var', 'GIT_AUTHOR_IDENT', allowed=(0, 128))
        if result.returncode == 0:
            match = re.fullmatch(r'(.*) <([^<>]*)> -?\d+ [+-]\d{4}', clean_text(result.stdout).strip(), re.DOTALL)
            if match:
                return match.group(1), match.group(2)
        return tuple(clean_text(self.git('config', '--get', key, allowed=(0, 1)).stdout).strip()
                     for key in ('user.name', 'user.email'))

    def index_paths(self, index=None):
        raw = self.git('diff', '--ignore-submodules=none', '--cached', '--name-only', '-z', '--no-renames', '--no-ext-diff', '--no-textconv', index=index).stdout
        return tuple(os.fsdecode(x) for x in raw.split(b'\0') if x)

    def empty_tree(self):
        return clean_text(self.git('hash-object', '-w', '-t', 'tree', '--stdin', data=b'').stdout).strip()

    def blob_sizes(self, oids):
        oids = sorted(set(oid for oid in oids if oid.strip('0')))
        if not oids:
            return {}
        payload = ('\n'.join(oids) + '\n').encode('ascii')
        output = self.git('cat-file', '--batch-check=%(objectname) %(objecttype) %(objectsize)', data=payload).stdout
        sizes = {}
        for line in output.splitlines():
            check_operation()
            parts = line.split()
            if len(parts) != 3 or parts[1] != b'blob' or not parts[2].isdigit():
                raise GitError('A reviewed Git blob is missing or could not be verified.')
            sizes[parts[0].decode('ascii')] = int(parts[2])
        if set(sizes) != set(oids):
            raise GitError('Git did not return every requested blob. No action was performed.')
        return sizes

    def scan_records(self, records, outgoing=False, budget=None):
        """Scan exact post-change blobs; paths in older outgoing commits are included."""
        check_operation()
        _progress('Checking files for sensitive content...')
        references = {}
        findings = []
        for path, old_mode, mode, old_oid, oid, status in records:
            check_operation()
            if not oid.strip('0') or status == 'D':
                continue
            if mode not in ('100644', '100755', '120000'):
                findings.extend(scan_blob(path, b'', size=0, mode=mode))
                continue
            references.setdefault(oid, set()).add((path, mode))
        if sum(len(refs) for refs in references.values()) > MAX_PUSH_BLOBS:
            raise GitError(f'Safety scan stopped: more than {MAX_PUSH_BLOBS:,} file versions. No commit or push was performed. Split the changes or inspect the history with a dedicated scanner.')
        sizes = self.blob_sizes(references)
        scan_cost = sum(min(sizes[oid], MAX_SCAN_BYTES) * len(refs)
                        for oid, refs in references.items() if sizes[oid] <= MAX_GIT_BLOB_BYTES)
        if scan_cost > (MAX_SCAN_TOTAL if budget is None else budget):
            raise GitError('Safety scan stopped: the file-version scan budget (128 MiB) was exceeded. No commit or push was performed. Split the changes or inspect the history with a dedicated scanner.')

        def inspect(oid, data):
            for path, mode in sorted(references[oid]):
                check_operation()
                for finding in scan_blob(path, data, size=sizes[oid], mode=mode):
                    if outgoing:
                        finding = dc_replace(finding, message=f'Outgoing blob {oid[:12]}: {finding.message}')
                    findings.append(finding)

        batch, budget = [], 0
        def flush():
            nonlocal batch, budget
            if not batch:
                return
            payload = ('\n'.join(batch) + '\n').encode('ascii')
            output = self.git('cat-file', '--batch', data=payload).stdout
            offset = 0
            for oid in batch:
                check_operation()
                end = output.find(b'\n', offset)
                expected = f'{oid} blob {sizes[oid]}'.encode('ascii')
                if end < 0 or output[offset:end] != expected:
                    raise GitError('Could not read the exact Git blob for the safety scan.')
                start, stop = end + 1, end + 1 + sizes[oid]
                if stop >= len(output) or output[stop:stop + 1] != b'\n':
                    raise GitError('Incomplete Git blob in safety scan.')
                inspect(oid, output[start:stop])
                offset = stop + 1
            if offset != len(output):
                raise GitError('Unexpected data after the Git safety scan.')
            batch, budget = [], 0

        for oid in sorted(references):
            check_operation()
            size = sizes[oid]
            if size > MAX_GIT_BLOB_BYTES:
                flush()
                inspect(oid, b'')
            elif size > MAX_SCAN_BYTES:
                flush()
                content = self.git('cat-file', 'blob', oid, max_output=MAX_SCAN_BYTES, truncate=True).stdout
                inspect(oid, content)
            else:
                if budget + size > 8 * 1024 * 1024:
                    flush()
                batch.append(oid)
                budget += size
        flush()
        check_operation()
        # A file version can appear in more than one parent diff of a merge.
        return tuple(dict.fromkeys(findings)), sizes

    def diff_text(self, *args, limit=MAX_FILE_PATCH, index=None):
        result = self.git('-c', f'core.bigFileThreshold={MAX_SCAN_BYTES}', 'diff',
                          '--ignore-submodules=none', '--no-ext-diff', '--no-textconv', '--no-renames', '--full-index',
                          *args, index=index, max_output=limit, truncate=True)
        text = clean_text(result.stdout)
        if result.stdout_truncated:
            text += f'\n\n[Preview truncated at {limit // 1024:,} KiB. This is not the complete diff; inspect the full change outside this preview before approval.]\n'
        return text, result.stdout_truncated

    def review_file_patch(self, review, path):
        if review.root != self.root or path not in review.paths:
            raise GitError('This file is not part of the reviewed snapshot.')
        file = next((f for f in review.files if f.path == path), None)
        if file is not None and file.size > MAX_GIT_BLOB_BYTES:
            return 'Diff not rendered: this blob exceeds the 100 MiB GitHub limit. Remove it from the commit or use Git LFS outside this app.'
        text, truncated = self.diff_text(review.head or self.empty_tree(), review.tree, '--', path)
        return text or 'No textual diff. The review may contain a mode-only or binary change.'

    def inspect_file(self, path):
        """Read a bounded current-file preview without staging or following a symlink."""
        change = next((c for c in self.changes() if c.path == path), None)
        if change is None:
            raise GitError('This change is no longer available. Refresh Workspace.')
        before = self.review_stamp((path,), 'selected')
        if change.status == '??':
            data, kind, size = self.read_untracked(path)
            if kind == 'symlink':
                result = 'UNTRACKED SYMBOLIC LINK\n\nTarget: ' + display_path(os.fsdecode(data)) + '\n\nThe target was not opened.'
            elif kind == 'directory':
                result = 'UNTRACKED DIRECTORY / NESTED REPOSITORY\n\nHandle nested repositories separately. They are not expanded or committed implicitly.'
            elif b'\0' in data:
                result = f'UNTRACKED BINARY FILE\n\nSize: {size:,} bytes. Binary contents are not displayed.'
            else:
                result = f'UNTRACKED FILE · {size:,} bytes\n\n' + clean_text(data)
                if size > len(data):
                    result += f'\n\n[Preview truncated at {len(data) // 1024:,} KiB. Review the complete file separately.]'
        else:
            staged, _ = self.diff_text('--cached', '--', path)
            working, _ = self.diff_text('--', path)
            result = ('STAGED / INDEX VERSION\n' + ('─' * 40) + '\n' + (staged or 'No staged diff.\n')
                      + '\nWORKING TREE CHANGES\n' + ('─' * 40) + '\n' + (working or 'No unstaged diff.\n'))
        if before != self.review_stamp((path,), 'selected') or change not in self.changes():
            raise GitError('The file changed while the preview was being read. Open the preview again.')
        return result

    def read_untracked(self, path):
        parts = PurePosixPath(path).parts
        if not parts or PurePosixPath(path).is_absolute() or any(p in ('.', '..', '.git') for p in parts):
            raise GitError('Invalid file path for preview.')
        parent_fd = None
        try:
            if os.name != 'nt' and hasattr(os, 'O_NOFOLLOW'):
                parent_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                for part in parts[:-1]:
                    next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                    os.close(parent_fd)
                    parent_fd = next_fd
                before = os.stat(parts[-1], dir_fd=parent_fd, follow_symlinks=False)
                if stat.S_ISLNK(before.st_mode):
                    return os.fsencode(os.readlink(parts[-1], dir_fd=parent_fd)), 'symlink', before.st_size
                if stat.S_ISDIR(before.st_mode):
                    return b'', 'directory', 0
                if not stat.S_ISREG(before.st_mode):
                    raise GitError('Only regular files and symbolic links can be previewed.')
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=parent_fd)
            else:
                target = Path(self.root).joinpath(*parts)
                before = target.lstat()
                if stat.S_ISLNK(before.st_mode):
                    return os.fsencode(os.readlink(target)), 'symlink', before.st_size
                if not stat.S_ISREG(before.st_mode):
                    return b'', 'directory', 0
                resolved = target.resolve(strict=True)
                try:
                    resolved.relative_to(Path(self.root).resolve())
                except ValueError:
                    raise GitError('The file points outside the repository. Preview stopped.') from None
                fd = os.open(target, os.O_RDONLY | getattr(os, 'O_BINARY', 0))
            with os.fdopen(fd, 'rb') as handle:
                opened = os.fstat(handle.fileno())
                if (before.st_dev, before.st_ino, before.st_mode) != (opened.st_dev, opened.st_ino, opened.st_mode):
                    raise GitError('The file changed while it was being opened.')
                data = handle.read(MAX_FILE_PATCH)
                after = os.fstat(handle.fileno())
                if (opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise GitError('The file changed while it was being read.')
                return data, 'file', opened.st_size
        except OSError as exc:
            raise GitError('Could not safely preview the file. Refresh Workspace and try again.') from exc
        finally:
            if parent_fd is not None:
                os.close(parent_fd)

    def index_review(self, head, branch, paths, index=None, mode='selected', *, safety_checks=True, details=True, include_patch=True):
        _bool_option(safety_checks, 'Safety checks')
        _bool_option(details, 'Review details')
        _bool_option(include_patch, 'Combined review patch')
        self.check_gitlinks(index)
        actual = self.index_paths(index)
        if not actual: raise GitError('No changes to commit in this selection.')
        if set(actual) != set(paths):
            raise GitError('Git included paths outside the selection (for example, a file replaced by a directory). Select all affected paths and review again.')
        if len(actual) > MAX_REVIEW_FILES:
            raise GitError(f'This selection exceeds the {MAX_REVIEW_FILES:,}-file review limit. Split it into smaller commits.')
        tree = clean_text(self.git('write-tree', index=index).stdout).strip()
        base = head or self.empty_tree()
        records = _raw_records(self.git('diff', '--ignore-submodules=none', '--raw', '-z', '--no-renames', '--no-abbrev',
                                       '--no-ext-diff', '--no-textconv', base, tree).stdout)
        if {record[0] for record in records} != set(actual):
            raise GitError('The reviewed tree does not match the selected paths. Review again.')
        if safety_checks:
            findings, sizes = self.scan_records(records)
        else:
            findings, sizes = (), {}
        if not details:
            return Review(self.root, head, branch, actual, tree,
                          f'{len(actual)} file(s) prepared for commit.', '', mode,
                          findings=findings, author=self.effective_author(),
                          safety_checked=safety_checks, details_prepared=False)
        if not safety_checks:
            # Size metadata belongs to the optional detailed preview. It is not
            # a content scan or an oversized-file blocker when checks are off.
            sizes = self.blob_sizes(record[4] for record in records if record[5] != 'D')
        stats = {}
        raw_stats = self.git('-c', f'core.bigFileThreshold={MAX_SCAN_BYTES}', 'diff', '--ignore-submodules=none', '--numstat', '-z',
                             '--no-renames', '--no-ext-diff', '--no-textconv', base, tree).stdout
        for entry in raw_stats.split(b'\0'):
            check_operation()
            if entry:
                added, deleted, name = entry.split(b'\t', 2)
                stats[os.fsdecode(name)] = (None if added == b'-' else int(added), None if deleted == b'-' else int(deleted))
        files = []
        for path, old_mode, new_mode, old_oid, oid, status in records:
            check_operation()
            additions, deletions = stats.get(path, (0, 0))
            files.append(ReviewFile(path, status, additions, deletions, additions is None or deletions is None,
                                    sizes.get(oid, 0), new_mode if status != 'D' else old_mode))
            if safety_checks and (additions is None or deletions is None):
                findings += (SafetyFinding(path, 'warning', 'binary-diff', 'Git renders this change as binary or too large for a text diff. Inspect the file contents separately.'),)
        summary_result = self.git('diff', '--ignore-submodules=none', '--stat', '--summary', '--no-renames', '--no-ext-diff', '--no-textconv', base, tree,
                                  max_output=MAX_FILE_PATCH, truncate=True)
        summary = clean_text(summary_result.stdout)
        if summary_result.stdout_truncated:
            summary += '\n[Summary truncated. Use the complete reviewed file list.]\n'
        if not include_patch:
            # The GUI uses the exact file list and lazy per-file diffs. Avoid
            # rendering a second, combined diff that it never displays.
            patch, truncated = '', False
        elif any(f.size > MAX_GIT_BLOB_BYTES for f in files):
            patch, truncated = 'Combined diff not rendered: a selected blob exceeds the preview size limit. Inspect individual files or an external diff.', True
        else:
            patch, truncated = self.diff_text(base, tree, limit=MAX_REVIEW_PATCH)
        if safety_checks and truncated:
            findings += (SafetyFinding('', 'warning', 'diff-truncated', 'The combined diff is incomplete. Inspect individual files or a full external diff before approving.'),)
        return Review(self.root, head, branch, actual, tree, summary, patch, mode,
                      files=tuple(files), findings=findings, patch_truncated=truncated,
                      author=self.effective_author(), safety_checked=safety_checks,
                      details_prepared=True)

    def preview_staged(self, *, safety_checks=True, details=True, include_patch=True):
        _bool_option(safety_checks, 'Safety checks')
        _bool_option(details, 'Review details')
        _bool_option(include_patch, 'Combined review patch')
        _progress('Preparing the exact staged changes...')
        self.ensure_ready()
        head, branch = self.head(), self.branch()
        # Copy the exact staged tree to an isolated index; never stage worktree content.
        paths = self.index_paths()
        stamp=self.review_stamp(paths,'staged')
        if not paths: raise GitError('There are no staged changes.')
        tree = clean_text(self.git('write-tree').stdout).strip()
        with tempfile.TemporaryDirectory(prefix='git-staged-review-') as tmp:
            index = Path(tmp) / 'index'
            self.git('read-tree', tree, index=index)
            review = self.index_review(head, branch, paths, index, 'staged',
                                       safety_checks=safety_checks, details=details, include_patch=include_patch)
        if self.head() != head or self.branch() != branch or clean_text(self.git('write-tree').stdout).strip() != tree or self.review_stamp(paths,'staged')!=stamp:
            raise GitError('Index or branch changed during review. Try again.')
        return dc_replace(review, stamp=stamp)

    def preview(self, paths, *, safety_checks=True, details=True, include_patch=True):
        _bool_option(safety_checks, 'Safety checks')
        _bool_option(details, 'Review details')
        _bool_option(include_patch, 'Combined review patch')
        _progress('Preparing the exact selected changes...')
        self.ensure_ready()
        self.ensure_clean_index()
        paths = tuple(dict.fromkeys(paths))
        if not paths:
            raise GitError('Select at least one changed file.')
        current = {c.path for c in self.changes()}
        if not set(paths) <= current:
            raise GitError('The change list has changed. Refresh and select again.')
        head, branch = self.head(), self.branch()
        stamp=self.review_stamp(paths,'selected')
        with tempfile.TemporaryDirectory(prefix='git-review-') as tmp:
            index = Path(tmp) / 'index'
            self.git('read-tree', head or '--empty', index=index)
            self.add_paths(paths, index)
            review = self.index_review(head, branch, paths, index,
                                       safety_checks=safety_checks, details=details, include_patch=include_patch)
        if self.head() != head or self.branch() != branch or self.review_stamp(paths,'selected')!=stamp:
            raise GitError('HEAD, branch or files changed during review. Try again.')
        return dc_replace(review, stamp=stamp)

    def unstage(self):
        self.ensure_ready()
        # Only the index is reset, never the working tree.
        self.git('read-tree', self.head() or '--empty')

    def commit(self, review, message):
        check_operation()
        _progress('Verifying the approved changes before committing...')
        safety_checks = _bool_option(review.safety_checked, 'Safety checks')
        if not message.strip():
            raise GitError('A commit message is required.')
        if '\x00' in message:
            raise GitError('A commit message cannot contain a NUL character.')
        try:
            message_bytes = message.encode('utf-8')
        except UnicodeEncodeError:
            raise GitError('A commit message must contain valid Unicode text.') from None
        if safety_checks:
            _block_findings(scan_blob('Commit message', message_bytes), 'Commit')
        if review.root != self.root:
            raise GitError('The review belongs to a different repository.')
        self.ensure_ready()
        if self.head() != review.head or self.branch() != review.branch:
            raise GitError('HEAD or branch has changed. Review again.')
        if review.author and review.author != self.effective_author():
            raise GitError('Git author identity changed after review. Review again before committing.')
        # Check identity before modifying the real index.
        self.git('var', 'GIT_AUTHOR_IDENT'); self.git('var', 'GIT_COMMITTER_IDENT')
        if review.mode == 'staged':
            fresh = self.preview_staged(safety_checks=safety_checks, details=False)
        elif review.mode == 'selected':
            self.ensure_clean_index()
            fresh = self.preview(review.paths, safety_checks=safety_checks, details=False)
        else:
            raise GitError('Unknown review mode.')
        if fresh.tree != review.tree or set(fresh.paths) != set(review.paths):
            raise GitError('Files or the index changed since review. No commit was made. Review again.')
        if review.author and fresh.author != review.author:
            raise GitError('Git author identity changed during verification. Review again.')
        if safety_checks:
            _block_findings(fresh.findings, 'Commit')
        if review.mode == 'selected':
            self.ensure_clean_index()
            self.add_paths(review.paths)
        actual = clean_text(self.git('write-tree').stdout).strip()
        if actual != review.tree or self.head() != review.head or self.branch() != review.branch or (review.author and self.effective_author() != review.author):
            raise GitError('Index or branch changed while staging. No commit was made. Staged changes were left intact for safety.')
        _progress('Creating the local commit; configured hooks and signing may run...')
        try:
            # Keep the draft out of process arguments and avoid Windows argv limits.
            result = self.git('commit', '--file=-', data=message_bytes)
        except GitError as exc:
            # A post-commit hook can still be running after Git has written HEAD.
            # Killing/losing that process does not undo the already-created commit.
            # Ignore a late cancellation only for this bounded, read-only check.
            try:
                with operation(None, timeout=10):
                    head, matches = self._commit_outcome(review)
                    if matches:
                        matches = self._interrupted_commit_identity(head, review.author or fresh.author, message_bytes)
            except (GitError, OSError):
                raise type(exc)(f'{exc}\n\nThe commit outcome could not be verified. Inspect Commit history and Workspace before retrying. Working files have not been reverted.') from exc
            if not head or head == review.head:
                raise type(exc)(f'{exc}\n\nNo new commit is visible on the current branch. Staged changes may remain; working files have not been reverted.') from exc
            if not matches:
                self.commit_mismatch_head = head
                raise type(exc)(f'{exc}\n\nHEAD changed to {head[:12]}, but this could not be confirmed as the approved commit. Inspect Commit history and the current branch before retrying or pushing. Your draft should be kept.') from exc
            output = (f'WARNING: Git reporting was interrupted: {safe_output(exc)}\n\n'
                      f'A new local commit is present: {head[:12]}. Check Commit history before attempting another commit.')
            output += '\nIts tree, parent, branch, author and message match the approved review.'
            return output
        output = safe_output(result.stdout + result.stderr)
        if getattr(result, 'inherited_pipes_closed', False):
            output += '\nGit completed. Late output from a background hook was closed after Git exited.'
        try:
            with operation(None, timeout=10):
                head, matches = self._commit_outcome(review)
        except (GitError, OSError) as exc:
            return output + '\nWARNING: Git completed the commit, but its final state could not be verified: ' + safe_output(exc) + '\nInspect Commit history before retrying or pushing.'
        if not matches:
            self.commit_mismatch_head = head
            output += '\nWARNING: A Git hook or concurrent Git process changed the commit contents or history. The commit already exists locally and was not reverted. Inspect git show HEAD before pushing.'
        return output

    def _commit_outcome(self, review):
        """Read current HEAD without inferring that every new commit is ours."""
        head = self.head()
        if not head or head == review.head:
            return head, False
        committed_tree = clean_text(self.git('rev-parse', head + '^{tree}').stdout).strip()
        parents = clean_text(self.git('rev-list', '--parents', '-n', '1', head).stdout).split()
        try:
            branch = self.branch()
        except GitError:
            branch = ''
        matches = (committed_tree == review.tree
                   and parents[1:] == ([review.head] if review.head else [])
                   and branch == review.branch)
        return head, matches

    def _interrupted_commit_identity(self, head, author, message):
        # A concurrent Git client might have created a different commit while
        # ours was interrupted. Only confirm completion when the user's message
        # and reviewed author also match. Git stripspace models normal whitespace
        # cleanup without assuming that a hook's rewritten message is ours.
        raw = self.git('log', '--no-show-signature', '-1', '--format=%an%x00%ae%x00%B', head).stdout
        parts = raw.split(b'\0', 2)
        if len(parts) != 3 or tuple(clean_text(part) for part in parts[:2]) != tuple(author):
            return False
        actual = self.git('stripspace', data=parts[2]).stdout
        expected = self.git('stripspace', data=message).stdout
        return actual == expected

    def history(self, limit=100):
        if not self.head(): return []
        raw = self.git('log', '--no-show-signature', '-n', str(limit), '--format=%H%x00%h%x00%an%x00%cs%x00%s%x00', '-z').stdout
        # Format is five NUL-separated fields; author and subject may be empty.
        fields = raw.split(b'\0'); result = []
        i = 0
        while i + 4 < len(fields):
            if not fields[i]:
                i += 1; continue
            result.append(tuple(clean_text(x) for x in fields[i:i+5])); i += 5
        return result

    def commit_details(self, oid):
        if not re.fullmatch(r'[0-9a-f]{40,64}', oid): raise GitError('Invalid commit ID.')
        return clean_text(self.git('show', '--stat', '--no-ext-diff', '--no-textconv', '--format=fuller', oid).stdout)

    def branches(self):
        return [ref[len('refs/heads/'):] for ref in clean_text(self.git('for-each-ref', '--format=%(refname)', 'refs/heads/').stdout).splitlines()
                if ref.startswith('refs/heads/')]

    def require_clean_worktree(self, require_branch=True):
        self.ensure_ready(require_branch)
        if self.changes() or self.staged(): raise GitError('The working tree must be clean. Commit or resolve changes first.')

    def switch_branch(self, branch, create=False, *, refresh=True):
        self.require_clean_worktree(require_branch=False)
        if create:
            if not branch or branch.startswith('-') or branch.startswith('@'): raise GitError('Invalid branch name.')
            self.git('check-ref-format', '--branch', branch)
            self.git('-c','submodule.recurse=false','switch','--no-overwrite-ignore','-c',branch)
        else:
            if branch not in self.branches() or branch.startswith('-'): raise GitError('Select an existing local branch.')
            self.git('-c','submodule.recurse=false','switch','--no-overwrite-ignore','--',branch)
        if refresh:
            with operation(None, timeout=10):
                return self.info()

    def sync_status(self):
        if not self.head(): return 'No commits yet'
        if self.git('remote','get-url','origin',allowed=(0,2,128)).returncode: return 'No origin configured'
        try: branch = self.branch()
        except GitError:
            check_operation()
            return 'Detached HEAD'
        remote_ref = f'refs/remotes/origin/{branch}'
        if self.git('show-ref','--verify','--quiet',remote_ref,allowed=(0,1)).returncode:
            return f'origin/{branch}: not fetched / new branch'
        result = self.git('rev-list','--left-right','--count',f'HEAD...{remote_ref}',allowed=(0,128))
        if result.returncode: return 'Could not read remote status'
        counts = clean_text(result.stdout).split()
        return f'{counts[0]} ahead / {counts[1]} behind • origin/{branch} (local refs)'

    def remote_url(self, push=False):
        args = ['remote','get-url'] + (['--push'] if push else []) + ['--all','origin']
        result = self.git(*args, allowed=(0,2,128))
        urls = clean_text(result.stdout).splitlines()
        if result.returncode or len(urls) != 1:
            raise GitError('Origin must have exactly one '+('push-' if push else 'fetch-')+'URL. Configure or check origin under Repository.')
        return git_remote_url(urls[0])

    def fetch(self, on_line, *, refresh=True):
        url = self.remote_url()
        _progress('Fetching remote branch status...')
        stream(['git','-c','core.askPass=','fetch','--progress','--no-recurse-submodules','--no-tags','--no-prune-tags','--prune','--refmap=',
                '--',url,'+refs/heads/*:refs/remotes/origin/*'],on_line,self.root,self.env)
        if refresh:
            with operation(None, timeout=10):
                if self.remote_url() != url:
                    on_line('WARNING: Origin changed during fetch. The fetched objects are safe; recheck origin before using remote branch status.')
                return self.info()

    def remote_tip(self, url, branch):
        _progress('Checking the remote branch...')
        ref = f'refs/heads/{branch}'
        result = self.git('ls-remote','--refs','--exit-code','--',url,ref,allowed=(0,2))
        if result.returncode == 2: return ''
        lines = result.stdout.splitlines()
        if len(lines) != 1: raise GitError('Could not uniquely identify the remote branch.')
        oid, name = lines[0].split(b'\t',1)
        if os.fsdecode(name) != ref or not re.fullmatch(rb'[0-9a-f]{40,64}',oid):
            raise GitError('Invalid response from remote.')
        return clean_text(oid)

    def fetch_tip(self, url, branch):
        tip = self.remote_tip(url,branch)
        if tip and self.git('cat-file','-e',tip+'^{commit}',allowed=(0,1,128)).returncode:
            _progress('Fetching objects needed to verify the remote branch...')
            stream(['git','-c','core.askPass=','fetch','--progress','--no-tags','--no-prune','--no-write-fetch-head',
                    '--no-recurse-submodules','--refmap=','--',url,f'refs/heads/{branch}'],
                   _progress_sink(),self.root,self.env)
        if tip and self.git('cat-file','-e',tip+'^{commit}',allowed=(0,1,128)).returncode:
            raise GitError('Remote changed during verification. Try again.')
        return tip

    def ancestor(self, old, new):
        return self.git('merge-base','--is-ancestor',old,new,allowed=(0,1)).returncode == 0

    def range_summary(self, head, base):
        rev = f'{base}..{head}' if base else head
        count = int(self.git('rev-list','--count',rev).stdout.strip())
        lines = clean_text(self.git('log','--no-show-signature','-n','100','--format=%h  %s',rev).stdout)
        if count > 100: lines += f'\n… {count-100} additional commits.'
        return count,lines

    def range_files(self,head,base):
        if not base:
            base=self.empty_tree()
        result=self.git('-c', f'core.bigFileThreshold={MAX_SCAN_BYTES}', 'diff','--ignore-submodules=none','--stat','--summary','--no-ext-diff','--no-textconv',base,head,
                        max_output=MAX_FILE_PATCH, truncate=True)
        text=clean_text(result.stdout)
        if result.stdout_truncated: text += '\n[Net file summary truncated; inspect the full outgoing history separately.]\n'
        return text

    def outgoing_findings(self, head, base):
        _progress('Checking outgoing commits for sensitive content...')
        if clean_text(self.git('rev-parse', '--is-shallow-repository').stdout).strip() == 'true':
            raise GitError('Push safety check needs complete local history. This is a shallow repository; fetch the full history outside this app, then review the push again.')
        graft_path = os.fsdecode(self.git('rev-parse', '--git-path', 'info/grafts').stdout.rstrip(b'\r\n'))
        graft_path = os.path.join(self.root, graft_path)
        if os.path.isfile(graft_path) and os.path.getsize(graft_path):
            raise GitError('Push safety check cannot verify legacy grafted history. Resolve info/grafts outside this app before publishing.')
        revision = f'{base}..{head}' if base else head
        count = int(self.git('rev-list', '--count', revision).stdout.strip())
        if count > MAX_PUSH_COMMITS:
            raise GitError(f'Push safety scan stopped: {count:,} outgoing commits exceed the {MAX_PUSH_COMMITS:,}-commit limit. No push was performed. Inspect and scan this history with a dedicated tool.')
        if not count:
            return ()
        message_output = self.git('log', '--no-show-signature', '-z', '--format=%H%x00%B', revision).stdout
        fields = message_output.split(b'\0')
        if not fields or fields[-1] or len(fields[:-1]) % 2:
            raise GitError('Outgoing commit messages could not be inspected safely. Push stopped.')
        messages = []
        message_cost = 0
        for offset in range(0, len(fields) - 1, 2):
            check_operation()
            oid, body = fields[offset:offset + 2]
            if not re.fullmatch(rb'[0-9a-f]{40,64}', oid):
                raise GitError('Outgoing commit messages could not be inspected safely. Push stopped.')
            message_cost += min(len(body), MAX_SCAN_BYTES)
            messages.extend(scan_blob('Commit message ' + oid[:12].decode('ascii'), body, size=len(body)))
        if message_cost > MAX_SCAN_TOTAL:
            raise GitError('Outgoing message safety scan exceeded the 128 MiB budget. No push was performed.')
        raw = self.git('-c', 'log.diffMerges=separate', 'log', '--no-show-signature', '--raw', '--no-abbrev', '-z', '--format=', '--root', '-m',
                       '--ignore-submodules=none', '--no-renames', '--no-ext-diff', '--no-textconv', revision).stdout
        records = _raw_records(raw)
        findings, _ = self.scan_records(records, outgoing=True, budget=MAX_SCAN_TOTAL - message_cost)
        findings = tuple(messages) + findings
        if self.commit_mismatch_head and self.ancestor(self.commit_mismatch_head, head) and (not base or not self.ancestor(self.commit_mismatch_head, base)):
            findings += (SafetyFinding('', 'warning', 'commit-changed-after-review', 'A local hook or concurrent process changed a commit after approval. Inspect the complete outgoing commits before publishing.'),)
        return findings

    def push_target(self, *, safety_checks=True):
        _bool_option(safety_checks, 'Safety checks')
        self.ensure_ready()
        head, branch = self.head(), self.branch()
        if not head: raise GitError('There are no commits to push.')
        url = self.remote_url(push=True)
        remote = self.fetch_tip(url,branch)
        if remote and not self.ancestor(remote,head):
            raise GitError('Remote contains commits missing locally. Update from origin if fast-forward is possible. Diverged branches require manual resolution.')
        count,commits = self.range_summary(head,remote)
        findings = self.outgoing_findings(head, remote) if count and safety_checks else ()
        if self.head() != head or self.branch() != branch or self.remote_url(push=True) != url:
            raise GitError('Repository changed during verification. Try again.')
        return RemoteReview(branch,url,head,remote,count,commits,self.range_files(head,remote),findings,
                            safety_checked=safety_checks)

    @staticmethod
    def validate_release_tag(tag):
        if not isinstance(tag, str) or not RELEASE_TAG_PATTERN.fullmatch(tag):
            raise GitError('Enter a stable release tag in vMAJOR.MINOR.PATCH format, for example v1.2.3.')
        return tag

    def _remote_tag_oid(self, url, tag):
        ref = f'refs/tags/{tag}'
        result = self.git('ls-remote', '--refs', '--exit-code', '--', url, ref, allowed=(0, 2), timeout=30)
        if result.returncode == 2:
            return ''
        lines = clean_text(result.stdout).splitlines()
        if not lines:
            return ''
        if len(lines) != 1:
            raise GitError('GitHub returned an ambiguous result for this release tag.')
        fields = lines[0].split('\t', 1)
        if len(fields) != 2 or fields[1] != ref or not re.fullmatch(r'[0-9a-f]{40,64}', fields[0]):
            raise GitError('GitHub returned an invalid result for this release tag.')
        return fields[0]

    def _require_published_release_commit(self, url, branch, head):
        remote = self.fetch_tip(url, branch)
        if not remote or not self.ancestor(head, remote):
            raise GitError('Publish this commit with Workspace → Review push before tagging the release.')

    def suggested_release_tag(self, head=None):
        head = head or self.head()
        if not head:
            raise GitError('Create a commit before tagging a release.')
        workflow = self.git('show', head + ':.github/workflows/build-release.yml', allowed=(0, 128))
        if workflow.returncode or b'platform_support import VERSION' not in workflow.stdout:
            return ''
        source = self.git('show', head + ':platform_support.py', max_output=256 * 1024).stdout
        try:
            assignments = [node.value for node in ast.parse(source).body
                           if isinstance(node, ast.Assign)
                           and any(isinstance(target, ast.Name) and target.id == 'VERSION'
                                   for target in node.targets)]
            version = ast.literal_eval(assignments[-1])
            if not isinstance(version, str):
                raise ValueError
            return self.validate_release_tag('v' + version)
        except (IndexError, ValueError, SyntaxError, GitError):
            raise GitError('Set a stable VERSION string in the committed platform_support.py.') from None

    def release_workflow_enabled(self, head=None):
        """Return whether the committed GitHub workflow can publish draft releases."""
        head = head or self.head()
        if not head:
            return False
        workflow = self.git('show', head + ':.github/workflows/build-release.yml', allowed=(0, 128))
        if workflow.returncode:
            return False
        text = clean_text(workflow.stdout)
        return bool(
            re.search(r"(?m)^\s*tags:\s*\[[^\]]*v\*", text)
            and 'platform_support import VERSION' in text
            and 'gh release create' in text
            and '--draft' in text
        )

    @staticmethod
    def _release_version(tag):
        Repository.validate_release_tag(tag)
        return tuple(int(part) for part in tag[1:].split('.'))

    def release_overview(self):
        """Read the committed release workflow and stable remote tags."""
        head = self.head()
        url = self.release_url()
        enabled = self.release_workflow_enabled(head)
        current = self.suggested_release_tag(head) if enabled else ''
        tags_url, tags = self.release_tag_history()
        if tags_url != url:
            raise GitError('GitHub destination changed while reading release information.')
        remote_tags = [tag for tag, (_, _, remote, _, _) in tags if remote]
        remote_tags.sort(key=self._release_version)
        previous = remote_tags[-1] if remote_tags else ''
        latest_version = self._release_version(previous) if previous else (0, 0, 0)
        current_version = self._release_version(current) if current else (0, 0, 0)
        base = max(latest_version, current_version)
        proposed = f'v{base[0]}.{base[1]}.{base[2] + 1}'
        return {'url': url, 'enabled': enabled, 'current': current,
                'previous': previous, 'proposed': proposed, 'head': head}

    def prepare_release_files(self, tag, notes):
        """Update this app's release metadata without staging or committing it."""
        tag = self.validate_release_tag(tag)
        notes = notes.strip()
        if not notes:
            raise GitError('Add release notes before preparing the release.')
        self.require_clean_worktree()
        head = self.head()
        if not head or not self.release_workflow_enabled(head):
            raise GitError('This commit does not contain a compatible GitHub draft-release workflow.')
        overview = self.release_overview()
        if overview['head'] != head:
            raise GitError('The current commit changed while reading release information.')
        current_tag = self.suggested_release_tag(head)
        current_version = self._release_version(current_tag)
        tag_version = self._release_version(tag)
        if tag_version <= current_version:
            raise GitError(f'Choose a tag newer than the committed version {current_tag}.')
        if overview['previous'] and tag_version <= self._release_version(overview['previous']):
            raise GitError(f'Choose a tag newer than the latest existing stable tag {overview["previous"]}.')
        old_version = current_tag[1:]
        new_version = tag[1:]
        updates = {}

        def read(rel):
            path = Path(self.root) / rel
            parent = path.parent
            while parent != Path(self.root) and parent != parent.parent:
                if parent.is_symlink():
                    raise GitError(f'Required release directory is unsafe: {rel}')
                parent = parent.parent
            if path.is_symlink() or not path.is_file():
                raise GitError(f'Required release file is missing or unsafe: {rel}')
            tracked = self.git('ls-files', '--error-unmatch', '--', rel, allowed=(0, 1))
            if tracked.returncode:
                raise GitError(f'Required release file is not tracked by Git: {rel}')
            value = path.read_text(encoding='utf-8')
            updates[rel] = value
            return value

        source = read('platform_support.py')
        if not re.search(rf"(?m)^VERSION\s*=\s*(['\"]){re.escape(old_version)}\1\s*$", source):
            raise GitError('The committed VERSION assignment could not be updated safely.')
        updates['platform_support.py'] = re.sub(
            rf"(?m)^(VERSION\s*=\s*['\"]){re.escape(old_version)}(['\"]\s*)$",
            rf'\g<1>{new_version}\g<2>', source, count=1)

        installer = read('packaging/windows.iss')
        if old_version not in installer:
            raise GitError('The Windows installer version could not be updated safely.')
        updates['packaging/windows.iss'] = installer.replace(old_version, new_version, 1)

        for rel in ('README.md', 'docs/BUILD.md', 'docs/SAFETY.md'):
            content = read(rel)
            if old_version not in content:
                raise GitError(f'The documented version could not be updated safely in {rel}.')
            updates[rel] = content.replace(old_version, new_version)

        changelog = read('CHANGELOG.md')
        if re.search(rf'(?m)^##\s+v?{re.escape(new_version)}(?:\s|$)', changelog):
            raise GitError(f'CHANGELOG.md already contains a section for {new_version}.')
        lines = [line.strip() for line in notes.splitlines() if line.strip()]
        formatted_notes = '\n'.join(line if line.startswith(('-', '*')) else '- ' + line for line in lines)
        updates['CHANGELOG.md'] = f'# Changelog\n\n## {new_version} — Release notes\n\n{formatted_notes}\n\n' + changelog.removeprefix('# Changelog\n').lstrip()

        # Prepare every new value first; then replace files atomically one at a time.
        root = Path(self.root)
        originals = {rel: (root / rel).read_bytes() for rel in updates}
        original_modes = {rel: stat.S_IMODE((root / rel).stat().st_mode) for rel in updates}
        temps = {}
        try:
            for rel, content in updates.items():
                path = root / rel
                fd, temp_name = tempfile.mkstemp(prefix='.release-', dir=path.parent)
                temps[rel] = temp_name
                with os.fdopen(fd, 'w', encoding='utf-8', newline='') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(temp_name, original_modes[rel])
            replaced = []
            try:
                for rel, temp_name in temps.items():
                    os.replace(temp_name, root / rel)
                    replaced.append(rel)
            except OSError:
                for rel in replaced:
                    path = root / rel
                    fd, restore_name = tempfile.mkstemp(prefix='.release-rollback-', dir=path.parent)
                    with os.fdopen(fd, 'wb') as stream:
                        stream.write(originals[rel])
                        stream.flush()
                        os.fsync(stream.fileno())
                    os.chmod(restore_name, original_modes[rel])
                    os.replace(restore_name, path)
                raise
        except OSError as exc:
            raise GitError(f'Release files were not fully updated: {exc}') from None
        finally:
            for temp_name in temps.values():
                try:
                    os.unlink(temp_name)
                except FileNotFoundError:
                    pass
        return tuple(updates)

    def release_url(self):
        return github_url(self.remote_url(push=True))

    def release_tag_history(self):
        url = self.release_url()
        local = self.git('for-each-ref', '--format=%(refname)%09%(objectname)%09%(*objectname)%09%(creatordate:short)',
                         'refs/tags').stdout
        remote = self.git('ls-remote', '--tags', '--', url).stdout
        tags = {}
        for line in clean_text(remote).splitlines():
            oid, ref = line.split('\t', 1)
            tag = ref.removeprefix('refs/tags/').removesuffix('^{}')
            if RELEASE_TAG_PATTERN.fullmatch(tag):
                row = tags.setdefault(tag, ['', '', '', '', ''])
                row[3 if ref.endswith('^{}') else 2] = oid
        for line in clean_text(local).splitlines():
            ref, oid, peeled, date = line.split('\t')
            tag = ref.removeprefix('refs/tags/')
            if RELEASE_TAG_PATTERN.fullmatch(tag):
                tags.setdefault(tag, ['', '', '', '', ''])[:2] = [oid, peeled or oid]
                tags[tag][4] = date
        ordered = sorted(tags.items(), key=lambda item: tuple(
            (len(part), part) for part in item[0][1:].split('.')), reverse=True)
        if self.release_url() != url:
            raise GitError('GitHub destination changed while loading release history. Refresh and try again.')
        return url, ordered

    def release_tag_target(self, tag, *, require_existing=False):
        """Prepare a release tag for the current clean commit and GitHub origin."""
        tag = self.validate_release_tag(tag)
        self.require_clean_worktree()
        head, branch = self.head(), self.branch()
        if not head:
            raise GitError('Create a local commit before tagging a release.')
        url = self.release_url()
        suggestion = self.suggested_release_tag(head)
        if suggestion and tag != suggestion:
            raise GitError(f'The committed version requires tag {suggestion}.')
        self._require_published_release_commit(url, branch, head)
        ref = f'refs/tags/{tag}'
        local = self.git('rev-parse', '--verify', ref, allowed=(0, 128))
        local_oid = clean_text(local.stdout).strip() if local.returncode == 0 else ''
        if require_existing and not local_oid:
            raise GitError(f'No local tag {tag} to retry.')
        if local_oid:
            tag_type = clean_text(self.git('cat-file', '-t', local_oid).stdout).strip()
            peeled = clean_text(self.git('rev-parse', '--verify', local_oid + '^{}').stdout).strip()
            if tag_type != 'tag' or peeled != head:
                raise GitError(f'Local tag {tag} already exists and does not identify this annotated release commit.')
        remote_oid = self._remote_tag_oid(url, tag)
        if remote_oid:
            raise GitError(f'Remote tag {tag} already exists. Release tags are never overwritten.')
        _, known_tags = self.release_tag_history()
        previous = next((name for name, (_, _, remote_tag, _, _) in known_tags if remote_tag), '')
        if previous and self._release_version(tag) <= self._release_version(previous):
            raise GitError(f'Release tag {tag} must be newer than the latest existing stable tag {previous}.')
        if (self.head(), self.branch(), self.release_url()) != (head, branch, url):
            raise GitError('Branch, commit or GitHub destination changed during release-tag review. Try again.')
        return ReleaseTagReview(tag, f'Release {tag}', branch, url, head, local_oid)

    def publish_release_tag(self, expected, on_line):
        """Create an annotated tag if needed, then publish only that tag."""
        self.validate_release_tag(expected.tag)
        self.require_clean_worktree()
        if (self.branch(), self.release_url(), self.head()) != (expected.branch, expected.url, expected.head):
            raise GitError('Branch, commit or GitHub destination changed. Review the release tag again.')

        self._require_published_release_commit(expected.url, expected.branch, expected.head)
        if self._remote_tag_oid(expected.url, expected.tag):
            raise GitError(f'Remote tag {expected.tag} already exists. Release tags are never overwritten.')
        ref = f'refs/tags/{expected.tag}'
        local = self.git('rev-parse', '--verify', ref, allowed=(0, 128))
        local_oid = clean_text(local.stdout).strip() if local.returncode == 0 else ''
        if expected.local_tag_oid:
            if local_oid != expected.local_tag_oid:
                raise GitError('The local release tag changed after review. Review it again.')
        elif local_oid:
            raise GitError(f'Local tag {expected.tag} appeared after review. Review it again.')
        else:
            self.git('tag', '--annotate', '--message', expected.message, expected.tag, expected.head)
            local_oid = clean_text(self.git('rev-parse', '--verify', ref).stdout).strip()

        tag_type = clean_text(self.git('cat-file', '-t', local_oid).stdout).strip()
        peeled = clean_text(self.git('rev-parse', '--verify', local_oid + '^{}').stdout).strip()
        if tag_type != 'tag' or peeled != expected.head:
            raise GitError('The annotated tag no longer identifies the reviewed commit. Nothing was pushed.')
        if self._remote_tag_oid(expected.url, expected.tag):
            raise GitError(f'Remote tag {expected.tag} appeared after review. It was not overwritten; the local tag remains.')
        if (self.branch(), self.release_url(), self.head()) != (expected.branch, expected.url, expected.head):
            raise GitError('Branch, commit or GitHub destination changed. The local tag remains; review again.')

        failure = None
        try:
            _progress(f'Publishing release tag {expected.tag}...')
            stream(['git', '-c', 'core.askPass=', 'push', '--progress', '--no-follow-tags', '--recurse-submodules=no', '--',
                    expected.url, f'{local_oid}:{ref}'], on_line, self.root, self.env)
        except GitError as exc:
            failure = exc
        try:
            with operation(None, timeout=15):
                remote_oid = self._remote_tag_oid(expected.url, expected.tag)
        except (GitError, OSError) as exc:
            if failure is not None:
                raise type(failure)(f'{failure}\nThe release tag may have reached GitHub. Check the tag before retrying.') from failure
            return f'Tag push was sent, but GitHub could not confirm it: {safe_output(exc)}. Check the tag before retrying.'
        if remote_oid == local_oid:
            message = f'Release tag {expected.tag} was published to GitHub. Check GitHub Actions for the release build.'
            if failure is not None:
                return message + f' Git reported an interrupted push, but GitHub confirms the tag exists. ({safe_output(failure)})'
            return message
        if failure is not None:
            raise type(failure)(f'{failure}\nThe tag remains local; GitHub does not report the reviewed tag. Check the repository before retrying.') from failure
        return f'Git reported success, but GitHub did not confirm tag {expected.tag}. The local tag remains; check the repository before retrying.'

    def push(self, expected, on_line):
        safety_checks = _bool_option(expected.safety_checked, 'Safety checks')
        self.ensure_ready()
        if (self.branch(),self.remote_url(push=True),self.head()) != (expected.branch,expected.url,expected.head) or self.remote_tip(expected.url,expected.branch) != expected.remote:
            raise GitError('Branch, commit, origin or remote changed. Review the push again.')
        if not expected.count: return 'Nothing to push.'
        if expected.remote and not self.ancestor(expected.remote, expected.head):
            raise GitError('Remote history is not an ancestor of the reviewed commit. Push stopped.')
        if safety_checks:
            _block_findings(self.outgoing_findings(expected.head, expected.remote), 'Push')
        if (self.branch(), self.remote_url(push=True), self.head()) != (expected.branch, expected.url, expected.head) or self.remote_tip(expected.url, expected.branch) != expected.remote:
            raise GitError('Repository or remote changed during verification. Review the push again.')
        # Explicit URL and exact reviewed object. Normal non-forced push; never send tags.
        _progress('Publishing the reviewed commits...')
        stream(['git','-c','color.ui=false','-c','core.askPass=','push','--progress','--no-follow-tags','--recurse-submodules=no',expected.url,
                f'{expected.head}:refs/heads/{expected.branch}'],on_line,self.root,self.env)
        return self.after_remote_action(expected.url,on_line)

    def after_remote_action(self, url, on_line):
        # Do not report a successful push/update as failed merely because status refresh failed.
        try:
            if self.remote_url() == url:
                self.fetch(on_line)
                return ''
            return 'Fetch and push URLs differ. Remote status was not refreshed automatically.'
        except (GitError,OSError) as exc:
            return 'Operation succeeded, but remote status could not be refreshed: '+str(exc)

    def update_target(self):
        self.require_clean_worktree()
        head,branch = self.head(),self.branch()
        if not head: raise GitError('No local commit. Clone an existing GitHub repository instead.')
        url = self.remote_url()
        remote = self.fetch_tip(url,branch)
        if not remote: raise GitError('No matching branch on origin.')
        if not self.ancestor(head,remote):
            raise GitError('The local branch cannot be fast-forwarded. No files changed. Resolve divergence manually, or push if you are ahead.')
        count,commits = self.range_summary(remote,head)
        return RemoteReview(branch,url,head,remote,count,commits,self.range_files(remote,head))

    def update(self, expected, on_line):
        self.require_clean_worktree()
        if (self.branch(),self.remote_url(),self.head()) != (expected.branch,expected.url,expected.head) or self.remote_tip(expected.url,expected.branch) != expected.remote:
            raise GitError('Branch, HEAD, origin or remote changed. Review the update again.')
        if not self.ancestor(expected.head,expected.remote): raise GitError('Fast-forward is not possible.')
        self.git('-c','submodule.recurse=false','merge','--ff-only','--no-overwrite-ignore','--no-edit',expected.remote)
        return self.after_remote_action(expected.url,on_line)


def stream(args, on_line, cwd=None, env=None, timeout=180):
    result = _execute(args, cwd=cwd, env=env, timeout=timeout, on_line=on_line)
    if result.returncode:
        raise GitError(f'Command failed (code {result.returncode}). See the log.')
    if getattr(result, 'inherited_pipes_closed', False):
        on_line('Git completed. Late output from a background process was closed after Git exited.')


