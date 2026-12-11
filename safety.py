"""Bounded, offline checks on the exact Git blobs proposed for publication.

This is a precautionary pattern scanner, not a proof that a file is safe. It
does not validate credentials with a provider, decrypt or unpack files, follow
symlinks, inspect files omitted by the caller, or detect every secret format.
Only the first MAX_SCAN_BYTES of each blob are inspected. Binary/non-UTF-8 data
and incomplete scans produce visible warnings; known textual token patterns
are still checked in that prefix. BOM-marked UTF-16/32 text is decoded for the
pattern checks but retains the non-UTF-8 warning.

Blocking checks cover plausible private-key material, prefixed GitHub tokens
(including the 2026 installation-token format), selected GitLab/Slack/Stripe
token formats, and GitHub's regular-Git blob-size limit. Filename and generic
credential assignments are warnings because they can be legitimate fixtures
or configuration. An example filename never suppresses a content finding.

Findings contain only a path, type, line number and fixed explanatory text.
Never include matched source text or credential values in a finding or log.
The caller supplies immutable Git object bytes and the full object size; this
module performs no filesystem operations, subprocess calls or network access.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath
import re


MAX_SCAN_BYTES = 2 * 1024 * 1024
MAX_GIT_BLOB_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class SafetyFinding:
    path: str
    severity: str
    code: str
    message: str
    line: int = 0


def sensitive_path(path):
    """Filename heuristic only; do not treat a False result as clearance."""
    parts = PurePosixPath(path).parts
    name = parts[-1].lower() if parts else ''
    lower_parts = tuple(part.lower() for part in parts)
    env_file = name == '.env' or (
        name.startswith('.env.')
        and name not in ('.env.example', '.env.sample', '.env.template')
    )
    return (
        env_file
        or name in {
            'id_rsa', 'id_ed25519', 'id_ecdsa', 'id_dsa',
            'credentials', 'credentials.json', 'secrets.json',
            'secrets.yaml', 'secrets.yml', 'application_default_credentials.json',
            '.git-credentials', '.npmrc', '.pypirc', '.netrc', '_netrc',
        }
        or name.endswith(('.pem', '.key', '.p12', '.pfx', '.kdbx'))
        or (name == 'config' and '.kube' in lower_parts[:-1])
        or (name.startswith(('service-account', 'service_account')) and name.endswith('.json'))
    )


# These patterns deliberately identify possible credentials, not valid ones.
# In particular they never decode a token's claims or attempt authentication.
_TOKEN_PATTERNS = (
    ('github-token', 'Potential GitHub credential detected. Remove it before committing.', re.compile(
        r'(?<![A-Za-z0-9_])(?:'
        r'gh[pousr]_[A-Za-z0-9]{36,255}(?![A-Za-z0-9_])'
        r'|github_pat_[A-Za-z0-9_]{40,255}(?![A-Za-z0-9_])'
        r'|ghs_[0-9]{1,32}_[A-Za-z0-9_-]{10,4096}\.[A-Za-z0-9_-]{10,4096}\.[A-Za-z0-9_-]{10,4096}'
        r'(?![A-Za-z0-9_.-]))'
    )),
    ('gitlab-token', 'Potential GitLab access token detected. Remove it before committing.', re.compile(
        r'(?<![A-Za-z0-9_-])glpat-[A-Za-z0-9_-]{20,255}(?![A-Za-z0-9_-])'
    )),
    ('slack-token', 'Potential Slack credential detected. Remove it before committing.', re.compile(
        r'(?<![A-Za-z0-9_-])xox[baprs]-[0-9]{8,}-[0-9]{8,}-[A-Za-z0-9-]{16,255}'
        r'(?![A-Za-z0-9_-])'
    )),
    ('stripe-token', 'Potential Stripe live secret key detected. Remove it before committing.', re.compile(
        r'(?<![A-Za-z0-9_])[sr]k_live_[A-Za-z0-9]{24,255}(?![A-Za-z0-9_])'
    )),
)

# Require a real or JSON-escaped newline followed by plausible key material.
# Merely documenting a BEGIN marker does not trip the blocking rule.
_PRIVATE_KEY = re.compile(
    r'-----BEGIN (?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----'
    r'(?:[ \t]*(?:\r?\n|(?:\\r)?\\n))'
    r'(?:(?:Proc-Type|DEK-Info):[^\r\n\\]*(?:\r?\n|(?:\\r)?\\n)[ \t]*){0,2}'
    r'(?:[ \t]*(?:\r?\n|(?:\\r)?\\n))*[ \t]*[A-Za-z0-9+/]{32,}'
)
_PGP_PRIVATE_KEY = re.compile(
    r'-----BEGIN PGP PRIVATE KEY BLOCK-----'
    r'(?:[ \t]*(?:\r?\n|(?:\\r)?\\n))'
    r'(?:(?:Version|Comment):[^\r\n\\]*(?:\r?\n|(?:\\r)?\\n)[ \t]*){0,3}'
    r'(?:[ \t]*(?:\r?\n|(?:\\r)?\\n))*[ \t]*[A-Za-z0-9+/]{32,}'
)

# Logs should not retain later key lines after removing only a BEGIN marker.
# An unfinished block hides the remainder of this text chunk deliberately.
_PRIVATE_KEY_BLOCK = re.compile(
    r'-----BEGIN (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----'
    r'.*?(?:-----END (?:(?:RSA |DSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY|PGP PRIVATE KEY BLOCK)-----|\Z)',
    re.DOTALL,
)


def redact_credentials(text):
    """Mask known token formats and complete private-key blocks in log text.

    Use this before any shorter prefix-only redaction so a JWT is removed as a
    whole, including its payload and signature. This function does not modify
    locally displayed review diffs. Generic assignments are not masked here:
    their values are ambiguous and their scanner findings contain no values.

    A caller processing lines separately must retain private-key-block state
    across lines; a stateless call cannot identify a lone later base64 line.
    Unknown formats, compressed data and secrets split across calls are not
    covered. Each regex makes bounded token matches or a linear block pass.
    """
    if not isinstance(text, str):
        raise TypeError('redact_credentials requires decoded text.')
    text = _PRIVATE_KEY_BLOCK.sub('[private-key material redacted]', text)
    for _, _, pattern in _TOKEN_PATTERNS:
        text = pattern.sub('[redacted]', text)
    return text

_ASSIGNMENT = re.compile(
    r'''(?m)^[ \t]*(?:export[ \t]+)?["']?(?P<key>[A-Za-z][A-Za-z0-9_.-]*)["']?[ \t]*[:=][ \t]*'''
    r'''(?:(?P<quote>["'])(?P<quoted>[^\r\n]*?)(?P=quote)|(?P<plain>[^\s#;,}\]]+))'''
)
_CREDENTIAL_KEY = re.compile(
    r'(?:password|passwd|pwd|token|secret|apikey|accesskey|privatekey)$', re.IGNORECASE
)
_PLACEHOLDERS = {
    'password', 'password123', 'changeme', 'change-me', 'change_me',
    'replace-me', 'replace_me', 'your-password', 'your_password',
    'your-token', 'your_token', 'your-api-key', 'your_api_key',
    'placeholder', 'redacted', 'not-set', 'not_set',
    'undefined', 'null', 'none', 'false', 'true', 'test-only', 'test_only',
}


def _literal_credential(value):
    value = value.strip()
    if len(value) < 8:
        return False
    lower = value.lower()
    if lower in _PLACEHOLDERS or lower.startswith((
        'your_', 'your-', 'example_', 'example-', 'sample_', 'sample-',
        'dummy_', 'dummy-', 'placeholder', 'replace_with', 'replace-with',
    )):
        return False
    if value.startswith(('$', '{{', '<', 'os.environ', 'os.getenv', 'process.env')):
        return False
    if any(char in value for char in '()[]{}<>`'):
        return False
    if len(set(lower.replace('-', '').replace('_', ''))) <= 2:
        return False
    return True


def _text_for_scan(sample):
    """Return text and whether the input cannot be reviewed as UTF-8 text."""
    if sample.startswith((b'\xff\xfe\x00\x00', b'\x00\x00\xfe\xff')):
        return sample.decode('utf-32', 'replace'), True
    if sample.startswith((b'\xff\xfe', b'\xfe\xff')):
        return sample.decode('utf-16', 'replace'), True
    try:
        text = sample.decode('utf-8-sig')
        return text, '\x00' in text
    except UnicodeDecodeError:
        return sample.decode('utf-8', 'replace'), True


def scan_blob(path, data, size=None, mode='100644'):
    """Return immutable findings, at most one per code, in a stable order.

    ``size`` must be the full Git blob size, even if ``data`` is only a prefix.
    Supply at least min(size, MAX_SCAN_BYTES) bytes for the normal scan. Less
    data is accepted but always yields an incomplete-scan warning. Symlink
    blobs contain the link target only; the scanner never follows the target.
    """
    if not isinstance(data, bytes):
        raise TypeError('scan_blob requires bytes from a Git blob.')
    if size is None:
        size = len(data)
    if not isinstance(size, int) or isinstance(size, bool) or size < len(data):
        raise ValueError('The full blob size must be an integer at least as large as the supplied data.')

    findings = []
    seen = set()

    def add(severity, code, message, line=0):
        if code not in seen:
            findings.append(SafetyFinding(path, severity, code, message, line))
            seen.add(code)

    if size > MAX_GIT_BLOB_BYTES:
        add('block', 'file-too-large',
            'This Git blob exceeds 100 MiB. Use Git LFS or release assets before publishing to GitHub.')
    elif size > 50 * 1024 * 1024:
        add('warning', 'large-file',
            'This Git blob exceeds 50 MiB. Consider Git LFS or release assets.')
    if sensitive_path(path):
        add('warning', 'sensitive-filename',
            'This filename commonly contains credentials or private data. Check its contents carefully.')
    if mode == '120000':
        add('warning', 'symlink',
            'Symbolic link: only the link target is committed. Its destination is not followed or scanned.')
    if mode not in ('100644', '100755', '120000'):
        add('warning', 'unsupported-mode',
            'This Git object has an unsupported file mode. Its contents were not scanned.')
        return tuple(findings)

    # A symlink's target string is itself published as a blob. Scan those
    # supplied bytes too, while never opening the referenced destination.
    sample = data[:MAX_SCAN_BYTES]
    if size > len(sample):
        add('warning', 'incomplete-scan',
            'Only a prefix of this blob was scanned (at most 2 MiB). Remaining content needs a separate review.')
    text, binary = _text_for_scan(sample)
    if binary:
        add('warning', 'binary-content',
            'Binary or non-UTF-8 data cannot be fully inspected as text. Encoded, packed or encrypted secrets may be missed.')

    matches = [pattern.search(text) for pattern in (_PRIVATE_KEY, _PGP_PRIVATE_KEY)]
    matches = [match for match in matches if match is not None]
    if matches:
        match = min(matches, key=lambda value: value.start())
        add('block', 'private-key',
            'Potential private-key material detected. Remove it before committing.',
            text.count('\n', 0, match.start()) + 1)
    for code, message, pattern in _TOKEN_PATTERNS:
        match = pattern.search(text)
        if match:
            add('block', code, message, text.count('\n', 0, match.start()) + 1)
    for match in _ASSIGNMENT.finditer(text):
        key = re.sub(r'[_.-]', '', match.group('key'))
        if not _CREDENTIAL_KEY.search(key):
            continue
        value = match.group('quoted') if match.group('quoted') is not None else match.group('plain')
        if _literal_credential(value):
            add('warning', 'credential-assignment',
                'A literal value is assigned to a credential-like setting. Verify that it is safe to commit.',
                text.count('\n', 0, match.start()) + 1)
            break
    return tuple(findings)
