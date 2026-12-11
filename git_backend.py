"""Git operations and immutable review snapshots; no GUI dependencies."""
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

class GitError(RuntimeError):
    pass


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


def _execute(args, cwd=None, env=None, data=None, timeout=120,
             max_output=MAX_COMMAND_OUTPUT, truncate=False, on_line=None):
    """Bound process lifetime, output memory and inherited-pipe lifetime together."""
    env = dict(external_env(env), LC_ALL='C')
    process = subprocess.Popen(external_command(args), cwd=cwd, env=env,
                               stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE if on_line is None else subprocess.STDOUT,
                               **process_options(streaming=True))
    job = _WindowsJob(process)
    buffers = [bytearray(), bytearray()]
    truncated = [False, False]
    failures = []

    def read_pipe(pipe, number):
        pending = b''
        received = 0
        private_block = False
        long_line = False
        begin_key = re.compile(r'-----BEGIN (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----')
        end_key = re.compile(r'-----END (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----')

        def emit(line):
            nonlocal private_block
            text = clean_text(line.rstrip(b'\r'))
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
            while True:
                chunk = os.read(pipe.fileno(), 65536)
                if not chunk:
                    break
                received += len(chunk)
                if received > max_output:
                    truncated[number] = True
                if on_line is None:
                    remaining = max_output - len(buffers[number])
                    if remaining > 0:
                        buffers[number].extend(chunk[:remaining])
                else:
                    if long_line:
                        boundary = chunk.find(b'\n')
                        if boundary < 0:
                            continue
                        chunk = chunk[boundary + 1:]
                        long_line = False
                    pending += chunk
                    while b'\n' in pending:
                        end = pending.find(b'\n')
                        line, pending = pending[:end], pending[end + 1:]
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
                process.stdin.write(data)
            except BrokenPipeError:
                pass
            except Exception as exc:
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
    try:
        while process.poll() is None or any(t.is_alive() for t in threads):
            if failures:
                error = GitError('Could not read the Git command output.')
                break
            if any(truncated) and not truncate:
                error = GitError('Git command output exceeded the safety limit. Narrow the selection or inspect this repository in a terminal.')
                break
            if time.monotonic() >= deadline:
                error = GitError(f'Command timed out after {timeout} s. Process-tree termination was requested. Check Git status before retrying.')
                break
            time.sleep(.005)
        if error is not None:
            _terminate_tree(process, job)
            for worker in threads:
                worker.join(timeout=.25)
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
        if any(truncated) and not truncate:
            raise GitError('Git command output exceeded the safety limit. Narrow the selection.')
        return result
    finally:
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
    if re.fullmatch(r'git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', value):
        return value
    raise GitError('Enter a GitHub URL: https://github.com/owner/repo.git or git@github.com:owner/repo.git.')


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



class Repository:
    def __init__(self, path):
        if not shutil.which('git'):
            raise GitError('Git is not installed.')
        version = clean_text(run(['git', '--version']).stdout).strip()
        match = re.match(r'git version (\d+)\.(\d+)', version)
        if not match or tuple(map(int, match.groups())) < (2, 29):
            raise GitError('Git 2.29 or newer is required. Update Git using Settings > System dependencies, then restart the app.')
        # Do not inherit a caller's alternate index/worktree or injected config.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_') or k in ('GIT_SSH', 'GIT_SSH_COMMAND', 'GIT_ASKPASS', 'GIT_SSL_CAINFO', 'GIT_SSL_CAPATH')}
        self.env.update(GIT_TERMINAL_PROMPT='0', GIT_LITERAL_PATHSPECS='1', GIT_OPTIONAL_LOCKS='0',
                        GIT_NO_REPLACE_OBJECTS='1', LC_ALL='C')
        self.root = os.path.abspath(path)
        self.root = os.fsdecode(self.git('rev-parse', '--show-toplevel').stdout.rstrip(b'\r\n'))
        self.commit_mismatch_head = ''

    def git(self, *args, index=None, data=None, allowed=(0,), timeout=120,
            max_output=MAX_COMMAND_OUTPUT, truncate=False):
        env = self.env.copy()
        if index is not None:
            env['GIT_INDEX_FILE'] = str(index)
        return run(['git', '--no-pager', '-c', 'color.ui=false', *args], self.root, env, data,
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
        for marker in ('MERGE_HEAD', 'CHERRY_PICK_HEAD', 'REVERT_HEAD', 'rebase-merge', 'rebase-apply', 'sequencer', 'BISECT_LOG'):
            p = os.fsdecode(self.git('rev-parse', '--git-path', marker).stdout.rstrip(b'\r\n'))
            if os.path.exists(os.path.join(self.root, p)):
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
        except GitError:
            branch = '(detached HEAD)'
        remote = self.git('remote', 'get-url', '--push', '--all', 'origin', allowed=(0, 2, 128))
        remote = clean_text(remote.stdout).strip() if remote.returncode == 0 else ''
        try:
            remote = github_url(remote) if remote else '(no origin configured)'
        except GitError:
            remote = '(origin is not a supported GitHub URL; hidden)'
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
            except (GitError,OSError):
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
            parts = line.split()
            if len(parts) != 3 or parts[1] != b'blob' or not parts[2].isdigit():
                raise GitError('A reviewed Git blob is missing or could not be verified.')
            sizes[parts[0].decode('ascii')] = int(parts[2])
        if set(sizes) != set(oids):
            raise GitError('Git did not return every requested blob. No action was performed.')
        return sizes

    def scan_records(self, records, outgoing=False, budget=None):
        """Scan exact post-change blobs; paths in older outgoing commits are included."""
        references = {}
        findings = []
        for path, old_mode, mode, old_oid, oid, status in records:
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

    def index_review(self, head, branch, paths, index=None, mode='selected'):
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
        findings, sizes = self.scan_records(records)
        stats = {}
        raw_stats = self.git('-c', f'core.bigFileThreshold={MAX_SCAN_BYTES}', 'diff', '--ignore-submodules=none', '--numstat', '-z',
                             '--no-renames', '--no-ext-diff', '--no-textconv', base, tree).stdout
        for entry in raw_stats.split(b'\0'):
            if entry:
                added, deleted, name = entry.split(b'\t', 2)
                stats[os.fsdecode(name)] = (None if added == b'-' else int(added), None if deleted == b'-' else int(deleted))
        files = []
        for path, old_mode, new_mode, old_oid, oid, status in records:
            additions, deletions = stats.get(path, (0, 0))
            files.append(ReviewFile(path, status, additions, deletions, additions is None or deletions is None,
                                    sizes.get(oid, 0), new_mode if status != 'D' else old_mode))
            if additions is None or deletions is None:
                findings += (SafetyFinding(path, 'warning', 'binary-diff', 'Git renders this change as binary or too large for a text diff. Inspect the file contents separately.'),)
        summary_result = self.git('diff', '--ignore-submodules=none', '--stat', '--summary', '--no-renames', '--no-ext-diff', '--no-textconv', base, tree,
                                  max_output=MAX_FILE_PATCH, truncate=True)
        summary = clean_text(summary_result.stdout)
        if summary_result.stdout_truncated:
            summary += '\n[Summary truncated. Use the complete reviewed file list.]\n'
        if any(f.size > MAX_GIT_BLOB_BYTES for f in files):
            patch, truncated = 'Combined diff not rendered: a selected blob exceeds 100 MiB. Check the Safety findings and individual files.', True
        else:
            patch, truncated = self.diff_text(base, tree, limit=MAX_REVIEW_PATCH)
        if truncated:
            findings += (SafetyFinding('', 'warning', 'diff-truncated', 'The combined diff is incomplete. Inspect individual files or a full external diff before approving.'),)
        return Review(self.root, head, branch, actual, tree, summary, patch, mode,
                      files=tuple(files), findings=findings, patch_truncated=truncated,
                      author=self.effective_author())

    def preview_staged(self):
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
            review = self.index_review(head, branch, paths, index, 'staged')
        if self.head() != head or self.branch() != branch or clean_text(self.git('write-tree').stdout).strip() != tree or self.review_stamp(paths,'staged')!=stamp:
            raise GitError('Index or branch changed during review. Try again.')
        return dc_replace(review, stamp=stamp)

    def preview(self, paths):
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
            review = self.index_review(head, branch, paths, index)
        if self.head() != head or self.branch() != branch or self.review_stamp(paths,'selected')!=stamp:
            raise GitError('HEAD, branch or files changed during review. Try again.')
        return dc_replace(review, stamp=stamp)

    def unstage(self):
        self.ensure_ready()
        # Only the index is reset, never the working tree.
        self.git('read-tree', self.head() or '--empty')

    def commit(self, review, message):
        if not message.strip():
            raise GitError('A commit message is required.')
        if '\x00' in message:
            raise GitError('A commit message cannot contain a NUL character.')
        try:
            message_bytes = message.encode('utf-8')
        except UnicodeEncodeError:
            raise GitError('A commit message must contain valid Unicode text.') from None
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
            fresh = self.preview_staged()
        elif review.mode == 'selected':
            self.ensure_clean_index()
            fresh = self.preview(review.paths)
        else:
            raise GitError('Unknown review mode.')
        if fresh.tree != review.tree or set(fresh.paths) != set(review.paths):
            raise GitError('Files or the index changed since review. No commit was made. Review again.')
        if review.author and fresh.author != review.author:
            raise GitError('Git author identity changed during verification. Review again.')
        _block_findings(fresh.findings, 'Commit')
        if review.mode == 'selected':
            self.ensure_clean_index()
            self.add_paths(review.paths)
        actual = clean_text(self.git('write-tree').stdout).strip()
        if actual != review.tree or self.head() != review.head or self.branch() != review.branch or (review.author and self.effective_author() != review.author):
            raise GitError('Index or branch changed while staging. No commit was made. Staged changes were left intact for safety.')
        try:
            # Keep the draft out of process arguments and avoid Windows argv limits.
            result = self.git('commit', '--file=-', data=message_bytes)
        except GitError as exc:
            raise GitError(f'{exc}\n\nCommit failed. Staged changes may remain; working files have not been reverted.') from exc
        committed_tree = clean_text(self.git('rev-parse', 'HEAD^{tree}').stdout).strip()
        parents = clean_text(self.git('rev-list', '--parents', '-n', '1', 'HEAD').stdout).split()
        correct_parent = parents[1:] == ([review.head] if review.head else [])
        output = safe_output(result.stdout + result.stderr)
        if committed_tree != review.tree or not correct_parent or self.branch() != review.branch:
            self.commit_mismatch_head = self.head()
            output += '\nWARNING: A Git hook or concurrent Git process changed the commit contents or history. The commit already exists locally and was not reverted. Inspect git show HEAD before pushing.'
        return output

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

    def switch_branch(self, branch, create=False):
        self.require_clean_worktree(require_branch=False)
        if create:
            if not branch or branch.startswith('-') or branch.startswith('@'): raise GitError('Invalid branch name.')
            self.git('check-ref-format', '--branch', branch)
            self.git('-c','submodule.recurse=false','switch','--no-overwrite-ignore','-c',branch)
        else:
            if branch not in self.branches() or branch.startswith('-'): raise GitError('Select an existing local branch.')
            self.git('-c','submodule.recurse=false','switch','--no-overwrite-ignore','--',branch)
        return self.info()

    def sync_status(self):
        if not self.head(): return 'No commits yet'
        if self.git('remote','get-url','origin',allowed=(0,2,128)).returncode: return 'No origin configured'
        try: branch = self.branch()
        except GitError: return 'Detached HEAD'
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
        return github_url(urls[0])

    def fetch(self, on_line):
        url = self.remote_url()
        stream(['git','fetch','--no-recurse-submodules','--no-tags','--no-prune-tags','--prune','--refmap=',
                '--',url,'+refs/heads/*:refs/remotes/origin/*'],on_line,self.root,self.env)
        if self.remote_url() != url:
            raise GitError('Origin changed during fetch. The fetched objects are safe, but recheck origin and refresh its branch status.')
        return self.info()

    def remote_tip(self, url, branch):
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
            self.git('fetch','--no-tags','--no-prune','--no-write-fetch-head','--no-recurse-submodules','--refmap=','--',url,f'refs/heads/{branch}')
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

    def push_target(self):
        self.ensure_ready()
        head, branch = self.head(), self.branch()
        if not head: raise GitError('There are no commits to push.')
        url = self.remote_url(push=True)
        remote = self.fetch_tip(url,branch)
        if remote and not self.ancestor(remote,head):
            raise GitError('Remote contains commits missing locally. Update from origin if fast-forward is possible. Diverged branches require manual resolution.')
        count,commits = self.range_summary(head,remote)
        findings = self.outgoing_findings(head, remote) if count else ()
        if self.head() != head or self.branch() != branch or self.remote_url(push=True) != url:
            raise GitError('Repository changed during verification. Try again.')
        return RemoteReview(branch,url,head,remote,count,commits,self.range_files(head,remote),findings)

    def push(self, expected, on_line):
        self.ensure_ready()
        if (self.branch(),self.remote_url(push=True),self.head()) != (expected.branch,expected.url,expected.head) or self.remote_tip(expected.url,expected.branch) != expected.remote:
            raise GitError('Branch, commit, origin or remote changed. Review the push again.')
        if not expected.count: return 'Nothing to push.'
        if expected.remote and not self.ancestor(expected.remote, expected.head):
            raise GitError('Remote history is not an ancestor of the reviewed commit. Push stopped.')
        _block_findings(self.outgoing_findings(expected.head, expected.remote), 'Push')
        if (self.branch(), self.remote_url(push=True), self.head()) != (expected.branch, expected.url, expected.head) or self.remote_tip(expected.url, expected.branch) != expected.remote:
            raise GitError('Repository or remote changed during safety verification. Review the push again.')
        # Explicit URL and exact reviewed object. Normal non-forced push; never send tags.
        stream(['git','-c','color.ui=false','push','--no-follow-tags','--recurse-submodules=no',expected.url,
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


