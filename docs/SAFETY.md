# Safety model and limits

GitHub Commit GUI 2.5.0 is a local review/commit client with conservative checks. It is not a security sandbox, a complete secret scanner or a replacement for server-side repository controls.

## Exact selection and approval

Selection contains literal changed Git paths. Whole-project and folder choices are snapshots; new paths are never silently added. Ignore rules are respected and `git add --force` is not used. If a file-to-directory replacement would make Git include additional paths, review fails until all affected paths are explicitly selected.

Working-file review uses an isolated index and does not replace existing staging. Staged review copies the exact staged tree, including partial staging. Approval is tied to repository, branch, HEAD, paths, tree and author. The final commit regenerates the proposed tree and checks it against the approved tree before creating a commit. Content, index, branch or identity changes require another review.

Unresolved conflicts, ongoing merge/rebase/bisect/cherry-pick work and changed submodule/gitlink entries are handled outside this GUI. Configuration such as `diff.ignoreSubmodules=all` cannot hide staged gitlinks from review. Git replacement refs cannot substitute a clean-looking object for the content being inspected.

## Local content checks

The scanner reads exact Git object bytes, not a possibly newer or older working copy. A staged secret is still detected if the working file was already cleaned. A dirty working copy is not silently added to a staged commit.

| Finding | Behavior |
|---|---|
| Supported GitHub, GitLab, Slack or Stripe credential patterns | Block commit/push |
| Plausible PEM/OpenSSH/PGP private-key material | Block commit/push |
| Regular Git blob larger than 100 MiB | Block commit/push; use Git LFS or release assets outside this app |
| Sensitive filename or suspicious literal credential assignment | Warning requiring review acknowledgement |
| Blob above 50 MiB | Size warning |
| Binary/non-UTF-8 data, symlink, unsupported mode or incomplete scan | Warning describing the limit |
| Combined diff truncated | Explicit preview marker and warning |

Recognized formats are heuristics, not provider validation. Example filenames never suppress actual supported content findings. Plain documentation of a private-key header is not sufficient for a blocking key finding; plausible key material is required. Generic assignments are warnings because fixtures and examples can be legitimate.

Symlinks commit a target string. The scanner checks that string, never opens the destination, and retains a symlink warning. Archives, encrypted data and arbitrary encodings are not unpacked or decrypted. A binary file may contain unsupported or encoded secrets the scanner cannot detect.

New commit messages are checked for blocking patterns before real-index staging. Non-blocking warnings for a newly entered local message are not separately presented at this stage; they are included in the outgoing-history review before push. Messages are sent to Git through standard input rather than command-line arguments. Before push, the application checks outgoing commit messages as well as file versions. The commit-message preview remains the text the user entered; ordinary local diff views can also display sensitive content. Findings do not copy matched source values into their explanations.

### Bounds

| Resource | Current bound |
|---|---|
| Text inspected per blob/message | First 2 MiB; file reviews and outgoing-history reviews show a warning for larger/incomplete content |
| Total outgoing blob/message scan budget | 128 MiB of inspected content |
| Selected changed files in one review | 20,000 |
| Outgoing file/path versions | 20,000 |
| Outgoing commits | 10,000 |
| Per-file diff / untracked preview | 256 KiB, with explicit truncation notice |
| Combined review diff | 2 MiB, with explicit truncation notice |
| Ordinary captured command output | 32 MiB per captured stream; excess output fails unless that preview explicitly permits labelled truncation |

These limits prevent unbounded scans or UI output. Exceeding a total scan/history budget stops the action with a clear error; it never silently approves an incomplete whole-history check. A per-file prefix limit is different: its visible warning requires additional review. Split unusually large changes or use a dedicated external scanner where needed. There is no GUI button to bypass a blocking finding.

GitHub documents a warning above 50 MiB and a regular-Git block above 100 MiB: [About large files](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github). LFS payloads are outside the ordinary Git blob scanner; a small LFS pointer does not mean the referenced large file was content-scanned by this app.

## Outgoing history and remote actions

Push review queries the actual destination branch and pins the exact local commit. It scans every outgoing commit's introduced file versions and commit message, including earlier secrets removed by a later commit, side-branch history and merge-resolution-only changes. Configured suppression of merge diffs cannot hide those versions.

The scan concerns history reachable from the reviewed local commit but not the destination tip. It does not audit already-published remote history or unrelated branches. Creating a new remote branch may require scanning all reachable local history. Shallow or grafted history cannot be fully verified and blocks push until resolved outside the application.

The branch, local commit, destination and remote tip are rechecked before execution. Push uses an explicit commit-to-branch refspec and a normal non-forced push. It does not implicitly include tags. A concurrent remote change can still make Git reject the push; there is no force fallback. Update is separately reviewed and fast-forward only.

Deleting a secret in the current version does not erase it from older commits. If credentials have been exposed, rotate/revoke them through the provider and inspect the affected history. This tool does not rewrite published history automatically.

## Hooks, filters and concurrent writers

Git hooks, clean/smudge filters, signing programs and credential helpers can execute local code. Open trusted repositories and use trusted Git configuration. This application does not sandbox those components, skip security hooks, or prevent another Git client from modifying the repository simultaneously.

A hook or concurrent writer can change the tree after final staging. The app checks the tree of the resulting commit and warns if it differs from approval. That local commit already exists; it is not silently reverted. During the same repository session the push review also carries a mismatch warning, and outgoing content is scanned again. Inspect the complete commit before publishing. Interactive signing/credential workflows may need a terminal.

## Authentication and subprocesses

System account discovery/logout runs in a private neutral working directory with repository discovery capped above it. Repository-local helper configuration and inherited Git repository/config overrides cannot alter that system-level check. User-level Git/gh/SSH configuration remains available. HTTPS credentials are verified against the GitHub API without following redirects; SSH discovery is noninteractive and does not accept new host keys automatically.

The app does not persist authentication secrets. Verified CLI logout is targeted to the account; HTTPS rejection re-verifies the credential before removal. Other clients using those system credentials can be affected. Environment tokens, SSH keys and browser sessions have different lifetimes and are not deleted by the app.

Backend Git commands use bounded execution and output. Account verification commands use timeouts and process-tree termination. On POSIX, timeouts terminate the ordinary subprocess group even if its parent has already exited. Windows uses a Job Object for backend subprocesses plus the platform process-tree fallback; Windows behavior still needs native verification. These mechanisms are not a sandbox against deliberately escaping or separately detached processes.

## Logs and settings

The in-memory log masks supported token formats, URL credentials and recognized private-key blocks. This is a best-effort display precaution. Unknown secrets, personal paths, commit subjects, hook output and temporary device sign-in codes can remain. Review logs before sharing them.

Settings contain appearance, recent paths, view/refresh preferences and the public release source. Linux writes them atomically with mode 0600; Windows uses current-user profile access controls. Sign-in secrets remain managed by gh/Git/SSH rather than settings.

## Verification boundaries for this source release

The final local suite discovered 147 tests: 122 passed, 24 native GUI cases were skipped without DISPLAY, and one Windows-only platform test was skipped. No executed test failed. This result is evidence for the exercised logic and local Git operations, not a native desktop certification.

Automated Linux tests use real temporary repositories, partial staging and local bare remotes, plus simulated account/API responses. They cover selection completeness, literal filenames, refresh guards, safety-block enforcement, history coverage, configuration suppression, timeout descendants and account isolation. Headless controller tests exercise real UI methods without constructing Tk; they do not prove widget rendering or geometry.

The native GUI suite and package smoke tests are supplied in the Windows/Linux CI pipeline. They could not execute in this environment because no graphical display was available and its permission rules rejected starting one. No Windows native build, live GitHub login/logout or GitHub-hosted push is claimed as tested here. Run the CI jobs and desktop checks in [BUILD.md](BUILD.md) before publishing a release.
