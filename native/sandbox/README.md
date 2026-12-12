# Windows write-restriction runner

This implements the partial WRITE_RESTRICTED/Low-integrity scheme adapted from
DeepSeek harness commit `d743267388641bc76f17c45ce8b4c231aed1d32c`.
Preserve `LICENSE.deepseek` beside redistributed binaries. It is not a complete
hostile-code container. Reads, network, desktop, devices and ambient Everyone or
logon-SID permissions remain outside this boundary. Hard links alias objects:
an existing workspace hard link can make a write visible at an outside path.

Build on Windows with `powershell -File native/sandbox/build.ps1`. GCC 14.2
MinGW-w64 accepts `-mcrtdll=msvcrt-os`; do not omit it: the installed toolchain's
default CRT would introduce API-set/UCRT imports on Win7. `objdump -p` must show
only ADVAPI32.dll, KERNEL32.dll, msvcrt.dll, subsystem version 6.1. No Node,
Docker, elevation, service or machine policy is required.

The public interface is PythonExecutor(..., sandbox_mode='workspace-write',
sandbox_temp_root=None, sandbox_runner=None). `off` is the backward-compatible
constructor default for trusted probes; the product explicitly requests
workspace-write. Supported active modes are workspace-write and read-only.
Read-only still grants one independent private temporary directory for runtime
operations; it carries no workspace SID, even after a prior writable run.
There is no unrestricted fallback. `capability()` is side-effect free and only
reports runner availability; per-directory setup and kernel enforcement are
checked on every execution and reported separately.

Directory validation reports `validate_workspace` or `validate_temp`. Win32
1307 is ERROR_INVALID_OWNER: the selected root's owner SID matches neither the
current process user SID nor the kernel-supplied TokenOwner SID. TokenOwner may
legitimately be Administrators for an ordinary domain-account launch. Only that
specific default owner is accepted, not any group the user belongs to. Writable
roots must also pass a real WRITE_DAC/READ_CONTROL access check. It is not a Python package error. Ordinary launching
does not imply ownership of an existing directory. The UI now shows the native
reason and the loop stops rather than asking the model to retry environment
failures. No ownership takeover, administrator retry or unrestricted fallback
is performed. For an older runner's `validate_paths`, the failing root remains
ambiguous and is explicitly reported as such.

The default temp root is a narrow sibling of the selected workspace,
`workspace.parent/.inner-harness-sandbox-temp`; an explicit root must not
overlap the workspace in either direction. Each call receives a fresh random
session/temp directory and unique temp SID. No system-temp/C-drive fallback
occurs. Scripts and status reports sit in the medium-integrity session directory,
outside the Low-labeled temp subdirectory. Empty temp root remains; session
contents are removed after execution. Each new session is created with a
explicit caller owner and protected caller/SYSTEM DACL, then explicitly labeled Medium before any files
are written; previously granted temp parents cannot pass old workspace
capabilities into the control directory or private temp. The private temp itself
is also created with an explicit caller owner and protected DACL, not mkdir's
implicit default group owner. Cleanup failures report residual paths.
CP37 cleanup unlinks junctions/reparse entries instead of recursively following
them. Concurrent outside mutation remains unsupported.

The selected roots must be owned by the caller or its kernel-defined default
object owner, on local fixed NTFS, below drive
root, without existing junctions or other reparse points anywhere in the tree.
Whole home, application/runtime trees, their descendants (including Lib and
site-packages) and their ancestors are refused. Ordinary sibling workspaces
remain supported. The
owner may have only Modify (common on D:). In that case, the runner uses the
owner's existing WRITE_DAC authority to add only WRITE_OWNER for that user on
that exact root, then sets the Low label. It does not change ancestors, grant
FullControl, remove denies, take ownership, or request administrator privileges.
`ownerWriteOwnerGrants` reports how many exact roots required this preparation.
`ownerPolicy`, `defaultOwnerIsUser` and `defaultOwnerRootsAccepted` explain this
decision without exposing account SIDs. Existing directory ownership is never
changed, and no privilege is enabled to obtain missing access.

Workspace changes persist: deterministic capability allow ACE, inherited
Everyone FILE_DELETE_CHILD deny on directories, inherited Low no-write-up
label, and any owner WRITE_OWNER preparation. Existing explicit ACEs and denies
are preserved. There is no automatic restoration of security snapshots because
that could overwrite concurrent legitimate ACL changes. Stable capability SIDs
avoid per-run workspace ACE growth. Exact matching ACE/label combinations skip
repropagation. A per-root named mutex serializes participating runners' ACL
read/merge/write operations. Other ACL editors and hostile filesystem races
are not covered. Moving a previously labeled tree retains its security metadata.

Native protocol v1 (internal):
`runner.exe MODE WORKSPACE PRIVATE_TEMP 1 WORK_SID TEMP_SID STATUS_PATH TIMEOUT_MS PYTHON [ARGS...]`.
The parent sends `GO\n` on stdin and keeps that pipe open. Any later data or EOF
requests cancellation. The runner creates a restricted suspended child, attaches
its sole kill-on-close Job, reads GO, resumes the child, and gives the child its
own GO pipe. Only that pipe and stdout/stderr appear in the child's explicit
handle-inheritance list. It never inherits the control pipe, status handle,
token or Job. Parent environment is a minimal explicit allowlist. The runner
uses one initially hidden console inherited by its restricted child; passing
CREATE_NO_WINDOW to the restricted child is deliberately avoided. On Win7 an
inherited parent Job is refused before ACL edits; modern Windows can nest a
compatible host Job. Job assignment failures never release generated code.

Normal exit, timeout, cancellation and parent pipe closure terminate the Job's
descendants, poll active process count, and write a structured completion report.
If the runner is force-killed, kill-on-close remains the cleanup mechanism but
the missing completion report is not claimed as verified cleanup. A crash
between CreateProcess and Job assignment can leave a suspended bootstrap;
generated code has not received GO. This is a lifecycle limitation of the Win7
API sequence, not a claim of atomic process-tree creation.

The Linux adapter invokes an installed bubblewrap with a read-only host root,
a writable workspace (unless read-only), private temp, a PID namespace,
`--die-with-parent`, and a separate session. Reads and network remain available.
No bubblewrap is bundled or downloaded at runtime. Missing/blocked bubblewrap
returns sandbox_unavailable. Exact Linux distribution qualification is pending.

Run scratch-only tests with a normal user token (Codex's own restricted tool
token may lack ACL rights): `PYTHONPATH=backend python -m unittest
backend.tests.test_sandbox -v`. `acceptance.py REPORT_PATH` also tests docx/lxml
and records OS, Python, token elevation and detailed results. It may be run with
pythonw.exe. The tests never use real user documents or production workspaces.
