# Safety model and limits

External Git and GitHub CLI commands are resolved to absolute executable paths before their working directory is changed. Relative `PATH` entries are rejected so a repository-local executable cannot replace the installed tool during a command. **Tag release** also checks that the working tree is clean, the local annotated tag identifies the reviewed commit, and the remote tag does not already exist. It pushes only the reviewed tag and never overwrites an existing tag.

GitHub Commit GUI 2.6.2 is a local review/commit client with conservative checks. It is not a security sandbox, a complete secret scanner or a replacement for server-side repository controls.

## Optional review and scanning

**Workspace → Review & commit** provides independent **Exact review** and **Safety checks** options. Both default to on and their choices are remembered across sessions. Changing either option invalidates an existing approval; active operations and dialogs lock the controls. The [Workspace guide](WORKSPACE.md#review-and-safety-options) describes all four combinations.

Exact review requires manual approval of the detailed file-version review before a local commit. With it off, **Commit locally** prepares a compact immutable plan from the selected or staged versions and retains final commit confirmation. Safety findings are still presented and enforced if Safety checks is on.

Safety checks controls the local content, credential, private-key and file-size scanner, including new commit messages and outgoing push history. With it off, those scans and their warnings/blocks are skipped. The interface states that checks are disabled and does not report a skipped scan as passed. The separate push destination/outgoing-commit confirmation remains in every mode.

Path containment and literal selection, partial staging, branch/HEAD/index/author consistency, conflict guards, the non-forced push policy and destination revalidation remain active in every mode. These correctness checks are separate from optional content scanning.

## Exact selection and approval

Selection contains literal changed Git paths. Whole-project and folder choices are snapshots; new paths are never silently added. Ignore rules are respected and `git add --force` is not used. If a file-to-directory replacement would make Git include additional paths, review fails until all affected paths are explicitly selected.

Working-file preparation uses an isolated index and does not replace existing staging. Staged preparation copies the exact staged tree, including partial staging. An approved review or direct commit plan is tied to repository, branch, HEAD, paths, tree, author and check mode. The final commit regenerates the proposed tree and compares it with that plan before creating a commit. Content, index, branch or identity changes require a fresh plan and, when Exact review is enabled, another approval.

Unresolved conflicts, ongoing merge/rebase/bisect/cherry-pick work and changed submodule/gitlink entries are handled outside this GUI. Configuration such as `diff.ignoreSubmodules=all` cannot hide staged gitlinks from review. Git replacement refs cannot substitute a clean-looking object for the content being inspected.

## Local content checks

This section describes behavior with **Safety checks enabled**. The scanner reads exact Git object bytes, not a possibly newer or older working copy. A staged secret is still detected if the working file was already cleaned. A dirty working copy is not silently added to a staged commit, regardless of the scanning option.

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

With Safety checks enabled, new commit messages are scanned before final commit confirmation. Blocking findings stop the commit and warnings require acknowledgement in the Safety dialog. The backend checks blocking patterns again before real-index staging. With checks disabled, these scans are skipped. Messages are sent to Git through standard input rather than command-line arguments. The enabled push scan checks outgoing commit messages as well as file versions. The commit-message preview remains the text the user entered; ordinary local diff views can also display sensitive content. Findings do not copy matched source values into their explanations.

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

These limits prevent unbounded scans or UI output. With Safety checks enabled, exceeding a total scan/history budget stops the action with a clear error; an incomplete whole-history check is never silently approved. A per-file prefix limit is different: its visible warning requires acknowledgement. Blocking findings cannot be individually approved while checks are on. Disabling Safety checks skips scanner-specific work and enforcement; path/plan, command-output and preview limits remain.

GitHub documents a warning above 50 MiB and a regular-Git block above 100 MiB: [About large files](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github). Turning off local checks does not change GitHub's server-side limits. LFS payloads are outside the ordinary Git blob scanner; a small LFS pointer does not mean the referenced large file was content-scanned by this app.

## Outgoing history and remote actions

Push review always queries the actual destination branch, pins the exact local commit and requires explicit approval. With Safety checks enabled, it scans every outgoing commit's introduced file versions and commit message, including earlier secrets removed by a later commit, side-branch history and merge-resolution-only changes. Configured suppression of merge diffs cannot hide those scanned versions.

The enabled scan concerns history reachable from the reviewed local commit but not the destination tip. It does not audit already-published remote history or unrelated branches. Creating a new remote branch may require scanning all reachable local history. Shallow or grafted history cannot be fully scanned and blocks the checked push until resolved outside the application. When Safety checks is off, no outgoing-content scan is claimed.

The branch, local commit, destination and remote tip are rechecked before execution. Push uses an explicit commit-to-branch refspec and a normal non-forced push. It does not implicitly include tags. A concurrent remote change can still make Git reject the push; there is no force fallback. Update is separately reviewed and fast-forward only.

Deleting a secret in the current version does not erase it from older commits. If credentials have been exposed, rotate/revoke them through the provider and inspect the affected history. This tool does not rewrite published history automatically.

## Hooks, filters and concurrent writers

Git hooks, clean/smudge filters, signing programs and credential helpers can execute local code. Open trusted repositories and use trusted Git configuration. This application does not sandbox those components, skip security hooks, or prevent another Git client from modifying the repository simultaneously.

A hook or concurrent writer can change the tree after final staging. The app checks the tree of the resulting commit and warns if it differs from the prepared plan, including when Exact review is off. That local commit already exists; it is not silently reverted. With Safety checks enabled, the subsequent push review also carries a known mismatch warning for that repository session and scans outgoing content again. Inspect the complete commit before publishing. Interactive signing/credential workflows may need a terminal.

A background hook can keep stdout/stderr open after Git exits. The app allows a short output drain, then closes its pipe readers and uses Git's exit result; it does not wait for the full command timeout or kill successful background work merely to collect late output. Some late hook output can consequently be absent from Activity log. If Git itself is interrupted, the commit outcome is checked separately before reporting completion.

## Authentication and subprocesses

System account discovery/logout runs in a private neutral working directory with repository discovery capped above it. Repository-local helper configuration and inherited Git repository/config overrides cannot alter that system-level check. User-level Git/gh/SSH configuration remains available. HTTPS credentials are verified against the GitHub API without following redirects; SSH discovery is noninteractive and does not accept new host keys automatically.

The app does not persist authentication secrets. Verified CLI logout is targeted to the account; HTTPS rejection re-verifies the credential before removal. Other clients using those system credentials can be affected. Environment tokens, SSH keys and browser sessions have different lifetimes and are not deleted by the app.

### Workflow file permission

**GitHub account → Workflow file access** reports permission information for the checked credential. It uses granted scope metadata when available; missing metadata and failed verification remain unknown. Scope detection must not confuse granted scopes with the scopes an API endpoint accepts. GitHub documents the distinction between `X-OAuth-Scopes` and `X-Accepted-OAuth-Scopes` in its [OAuth scope reference](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps).

**Enable workflow access…** is an explicit account action for a verified GitHub CLI sign-in. It requests the additional `workflow` scope using `gh auth refresh --hostname github.com --scopes workflow`, waits for browser approval, then verifies the result. The application does not treat the command starting, the browser opening or an unverified response as proof of permission. Cancelling leaves the result to be checked; authorization may already have completed on GitHub.

The credential change is managed by GitHub CLI and can affect other tools using that CLI credential. The app does not require sign-out, reset other scopes, change repository Actions policies or publish commits as part of this action. **Connect Git HTTPS** remains a separate confirmed configuration change. A different repository helper or SSH transport can use a different credential, so a granted CLI scope does not prove that the repository's next push will be authorized.

Environment-provided tokens and externally managed credentials are not rewritten. Fine-grained tokens use repository permissions rather than the classic OAuth scope; their owner must check repository selection and Contents/Workflows write permissions outside the app. Repository access, organization policies and branch rules still apply. See [fine-grained token permissions](https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens) and [gh auth refresh](https://cli.github.com/manual/gh_auth_refresh).

Backend Git commands use bounded execution and output. Account verification commands use timeouts and process-tree termination. On POSIX, timeouts terminate the ordinary subprocess group even if its parent has already exited. Windows uses a Job Object for backend subprocesses plus the platform process-tree fallback; Windows behavior still needs native verification. These mechanisms are not a sandbox against deliberately escaping or separately detached processes.

### Stopping operations and checking the outcome

**Cancel operation** requests a stop for the current foreground operation. Running Git commands and their ordinary subprocess trees receive termination requests, and later mutating steps are not automatically started. Cancellation, timeout or lost output can happen after Git has already changed a ref, created a commit or completed a transfer. The app checks available repository state and distinguishes a confirmed result from a failed status read or an unresolved outcome. It never interprets a stop request as proof that no change occurred. Read-only recovery is bounded separately so it can still establish a result after a cancellation request.

Recovery preserves working files, staged changes and partial clone destinations. The application does not roll back a commit, rerun a mutation, delete a clone folder or remove a lockfile automatically. A clone/init/branch operation that completed before its first snapshot failed remains accessible through the actual repository path, with status unavailable until refresh succeeds. Read the resulting status before retrying or publishing.

Hooks, signing programs and filters keep their normal Git requirements. The app does not disable them to resolve a wait. Repository transport commands disable Git askpass and request noninteractive behavior from standard credential helpers. Use the account page or external credential/SSH setup when credentials need user interaction. Existing stored credentials and explicit SSH/CA configuration remain available. A custom helper or signing program can still run local code and wait; cancellation and time limits bound the app's wait rather than sandboxing that program.

## Logs and settings

The in-memory log masks supported token formats, URL credentials and recognized private-key blocks, independently of the Safety checks option. This is a best-effort display precaution. Unknown secrets, personal paths, commit subjects, hook output and temporary device sign-in codes can remain. Review logs before sharing them.

Settings contain appearance, recent paths, view/refresh preferences, Exact review/Safety checks preferences and the public release source. Missing review/check preferences default to on. Linux writes settings atomically with mode 0600; Windows uses current-user profile access controls. Sign-in secrets remain managed by gh/Git/SSH rather than settings.

## Verification boundaries for this source release

Headless tests cover controller behavior and temporary Git operations. Native Tk cases are skipped when no graphical display is available, and platform-specific tests require their target platform. Passing headless tests does not establish native desktop rendering or installer behavior; report these verification categories separately.

Automated Linux tests use real temporary repositories, partial staging and local bare remotes, plus simulated account/API responses. They cover selection completeness, literal filenames, refresh guards, optional-scan behavior, safety-block enforcement, history coverage, configuration suppression, timeout descendants and account isolation. Workflow-recovery tests preserve completed local clone/init/branch results when a subsequent status read fails; prompt tests use local fake helpers without authenticating. Headless controller tests exercise real UI methods without constructing Tk; they do not prove widget rendering or geometry.

Workflow permission checks and browser-grant outcomes are tested with simulated scope/API/CLI responses. No live OAuth permission grant, token change or GitHub-hosted workflow-file push is performed by these tests.

The native GUI suite and package smoke tests are supplied in the Windows/Linux CI pipeline. They could not execute in this environment because no graphical display was available and its permission rules rejected starting one. No Windows native build, live GitHub login/logout or GitHub-hosted push is claimed as tested here. Run the CI jobs and desktop checks in [BUILD.md](BUILD.md) before publishing a release.
