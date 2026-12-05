"""Commit and push only a listed set of files on an allowed development branch.

The test command is a fixed profile for that repository. Callers cannot supply one.
Failure restores the bytes captured at the start. It does not restore from HEAD.
Files outside the list, and anything already staged, stop the run before a commit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ALLOWED = {
    "NurionHoldings/ARKAON-Pattern-Foundry": "feat/image-quality-guard",
    "NurionHoldings/ARKAON-Document-Studio": "feat/design-quality-v4",
    "NurionHoldings/ARKAON-Promotion-Engine": "feat/promotion-network-v4",
}
EXACT_REMOTES = {
    "NurionHoldings/ARKAON-Pattern-Foundry": frozenset({
        "https://github.com/NurionHoldings/ARKAON-Pattern-Foundry.git",
        "git@github.com:NurionHoldings/ARKAON-Pattern-Foundry.git",
    }),
    "NurionHoldings/ARKAON-Document-Studio": frozenset({
        "https://github.com/NurionHoldings/ARKAON-Document-Studio.git",
        "git@github.com:NurionHoldings/ARKAON-Document-Studio.git",
    }),
    "NurionHoldings/ARKAON-Promotion-Engine": frozenset({
        "https://github.com/NurionHoldings/ARKAON-Promotion-Engine.git",
        "git@github.com:NurionHoldings/ARKAON-Promotion-Engine.git",
    }),
}
PROFILES = {
    "NurionHoldings/ARKAON-Pattern-Foundry": (
        sys.executable, "-m", "unittest", "tests.test_allowed_branch_continue",
    ),
    "NurionHoldings/ARKAON-Document-Studio": (
        "node", "tests/discount-rule.spec.js",
    ),
    "NurionHoldings/ARKAON-Promotion-Engine": (
        sys.executable, "-m", "pytest", "tests/test_network.py::test_a_venue_cannot_be_marked_postable", "-q",
    ),
}
BLOCKED_FLAGS = ("--force", "--force-with-lease", "--no-verify", "--no-gpg-sign")
TEST_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 20
INCIDENT = "continue-command-can-capture-unrelated-work"


class ContinueError(RuntimeError):
    pass


def repository_slug(remote_url: str) -> str:
    for slug, urls in EXACT_REMOTES.items():
        if remote_url in urls:
            return slug
    raise ContinueError("origin is not an allowed GitHub repository")


def allowed_branch(remote_url: str, branch: str) -> str:
    if branch in {"", "HEAD", "main", "master"}:
        raise ContinueError("this branch cannot be continued automatically")
    expected = ALLOWED.get(repository_slug(remote_url))
    if expected != branch:
        raise ContinueError("repository or branch is outside the allowed set")
    return expected


def safe_paths(repo: Path, paths: list[str]) -> list[Path]:
    if not paths:
        raise ContinueError("at least one file is required")
    checked = []
    root = repo.resolve()
    for raw in paths:
        if any(char in raw for char in "*?[]"):
            raise ContinueError("a glob is not a file path")
        path = Path(raw)
        if path.is_absolute() or ".." in path.parts or ".git" in path.parts:
            raise ContinueError("path escapes the repository")
        current = root
        for part in path.parts:
            current = current / part
            if current.is_symlink():
                raise ContinueError("a symlink component is not allowed")
        if current.is_dir():
            raise ContinueError("only a regular file can be continued")
        resolved = current.resolve()
        if resolved != root and root not in resolved.parents:
            raise ContinueError("path escapes the repository")
        checked.append(path)
    return checked


def git(repo: Path, args: list[str], *, timeout: int = GIT_TIMEOUT_SECONDS) -> str:
    if any(flag in args for flag in BLOCKED_FLAGS):
        raise ContinueError("forced or hook-skipping git options are refused")
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=repo,
            check=True,
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as error:
        raise ContinueError("git command timed out") from error
    return completed.stdout.decode("utf-8", errors="surrogateescape").strip()


def _split_z(text: str) -> list[str]:
    return [part for part in text.split("\0") if part]


def _staged(repo: Path) -> list[str]:
    raw = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    return _split_z(raw.stdout.decode("utf-8", errors="surrogateescape"))


def _status_paths(repo: Path) -> list[str]:
    raw = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    text = raw.stdout.decode("utf-8", errors="surrogateescape")
    names = []
    parts = text.split("\0")
    index = 0
    while index < len(parts):
        part = parts[index]
        if not part:
            index += 1
            continue
        if len(part) < 4:
            raise ContinueError("git status is not understood")
        code = part[:2]
        if "R" in code or "C" in code:
            raise ContinueError("renames must be committed by hand")
        names.append(part[3:])
        index += 1
    return names


def _files_from(repo: Path, name: str) -> dict[str, bytes | None]:
    target = repo / name
    if target.is_symlink():
        raise ContinueError("a symlink is outside the task")
    if target.is_dir():
        found = {}
        for child in target.rglob("*"):
            if child.is_symlink():
                raise ContinueError("a symlink is outside the task")
            if child.is_file():
                found[child.relative_to(repo).as_posix()] = child.read_bytes()
        return found
    relative = name.replace("\\", "/").rstrip("/")
    return {relative: target.read_bytes() if target.is_file() else None}


def _tracked_files(repo: Path) -> set[str]:
    raw = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repo,
        check=True,
        capture_output=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    return {name.replace("\\", "/") for name in _split_z(raw.stdout.decode("utf-8", errors="surrogateescape"))}


def _capture(repo: Path, selected: list[Path]) -> tuple[dict[str, bytes | None], set[str]]:
    snapshot: dict[str, bytes | None] = {}
    dirty: set[str] = set()
    for path in selected:
        found = _files_from(repo, path.as_posix())
        snapshot.update(found)
        dirty.update(found)
    for name in _status_paths(repo):
        found = _files_from(repo, name)
        snapshot.update(found)
        dirty.update(found)
    clean = {name for name in _tracked_files(repo) if name not in dirty}
    return snapshot, clean


def _restore(repo: Path, snapshot: dict[str, bytes | None], clean: set[str]) -> None:
    present: set[str] = set()
    for name in _status_paths(repo):
        present.update(_files_from(repo, name))
    for name in sorted(present):
        if name in snapshot:
            continue
        target = repo / name
        if target.is_symlink():
            raise ContinueError("a symlink appeared during the run")
        if name in clean:
            git(repo, ["restore", "--source=HEAD", "--", name])
        elif target.is_file():
            target.unlink()
    for name, data in snapshot.items():
        target = repo / name
        if target.is_symlink():
            raise ContinueError("a symlink appeared during the run")
        if data is None:
            if target.is_file():
                target.unlink()
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _outside_changed(repo: Path, outside: dict[str, bytes | None], outside_hash: dict[str, str | None], selected: set[str]) -> bool:
    current: dict[str, bytes | None] = {}
    for name in list(outside) + _status_paths(repo):
        current.update(_files_from(repo, name))
    comparable = {name: data for name, data in current.items() if name not in selected}
    if set(comparable) != set(outside):
        return True
    return _hashes(comparable) != outside_hash


def _hashes(snapshot: dict[str, bytes | None]) -> dict[str, str | None]:
    return {name: None if data is None else hashlib.sha256(data).hexdigest() for name, data in snapshot.items()}


def _rewritten(repo: Path) -> bool:
    completed = subprocess.run(
        ["git", "config", "--local", "--get-regexp", r"^url\."],
        cwd=repo,
        check=False,
        capture_output=True,
        timeout=GIT_TIMEOUT_SECONDS,
    )
    return completed.returncode == 0 and bool(completed.stdout.strip())


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    code = wintypes.DWORD()
    ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel.CloseHandle(handle)
    return bool(ok) and code.value == 259


def _git_dir(repo: Path) -> Path:
    located = Path(git(repo, ["rev-parse", "--git-path", "."]))
    if not located.is_absolute():
        located = repo / located
    return located


def _lock_is_stale(lock: Path) -> bool:
    try:
        text = lock.read_text(encoding="ascii")
        age = time.time() - lock.stat().st_mtime
    except OSError:
        return False
    token = text.replace("\r\n", "\n").strip()
    if not token:
        return age > 2
    try:
        pid = int(token)
    except ValueError:
        return age > 2
    return not _pid_alive(pid)


def _discard_stale_lock(lock: Path) -> None:
    """Delete the lock object that was read as stale. A replacement file is kept."""
    if os.name != "nt":
        if _lock_is_stale(lock):
            lock.unlink(missing_ok=True)
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    handle = kernel.CreateFileW(str(lock), 0x80010000, 7, None, 3, 0, None)
    invalid = ctypes.c_void_p(-1).value
    if not handle or handle == invalid:
        return
    try:
        kernel.SetFilePointer(handle, 0, None, 0)
        buffer = ctypes.create_string_buffer(256)
        read = wintypes.DWORD()
        kernel.ReadFile(handle, buffer, 256, ctypes.byref(read), None)
        text = buffer.raw[: read.value].decode("ascii", errors="replace").replace("\r\n", "\n").strip()
        written = wintypes.FILETIME() if hasattr(wintypes, "FILETIME") else None
        age = 0.0
        class FILETIME(ctypes.Structure):
            _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]
        created, accessed, stamp = FILETIME(), FILETIME(), FILETIME()
        if kernel.GetFileTime(handle, ctypes.byref(created), ctypes.byref(accessed), ctypes.byref(stamp)):
            ticks = (stamp.high << 32) + stamp.low
            age = time.time() - (ticks / 10_000_000 - 11644473600)
        if text:
            try:
                stale = not _pid_alive(int(text))
            except ValueError:
                stale = age > 2
        else:
            stale = age > 2
        if not stale:
            return
        class FILE_DISPOSITION_INFO(ctypes.Structure):
            _fields_ = [("delete_file", wintypes.BOOLEAN)]
        info = FILE_DISPOSITION_INFO(True)
        kernel.SetFileInformationByHandle(handle, 4, ctypes.byref(info), ctypes.sizeof(info))
    finally:
        kernel.CloseHandle(handle)


def _acquire(repo: Path):
    lock = _git_dir(repo) / "arkaon-continue.lock"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    token = f"{os.getpid()}\n".encode("ascii")
    for _ in range(2):
        try:
            descriptor = os.open(str(lock), flags)
            os.write(descriptor, token)
            return lock, descriptor, token
        except FileExistsError:
            if not _lock_is_stale(lock):
                raise ContinueError("another continue is already running") from None
            _discard_stale_lock(lock)
    raise ContinueError("another continue is already running")


def _release(lock: Path, descriptor: int, token: bytes) -> None:
    os.close(descriptor)
    try:
        current = lock.read_bytes()
    except OSError:
        return
    if current.replace(b"\r\n", b"\n") == token:
        lock.unlink(missing_ok=True)


def _restore_identity(repo: Path, initial: tuple[str, str, str]) -> None:
    git(repo, ["remote", "set-url", "origin", initial[0]])
    git(repo, ["remote", "set-url", "--push", "origin", initial[1]])


def _identity(repo: Path) -> tuple[str, str, str]:
    fetch = git(repo, ["remote", "get-url", "origin"])
    push = git(repo, ["remote", "get-url", "--push", "origin"])
    branch = git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if fetch != push or _rewritten(repo):
        raise ContinueError("push url is not the allowed remote")
    allowed_branch(fetch, branch)
    return fetch, push, branch


def isolation_facts() -> dict[str, object]:
    """State the boundary that was actually built. A proxy is not an OS sandbox."""
    return {
        "separate_process": True,
        "minimal_environment": True,
        "closed_port_proxy": True,
        "detached_worktree": True,
        "os_job_object": False,
        "os_restricted_token": False,
        "os_firewall": False,
        "boundary": "process-and-environment",
    }


def _policy_outside(repo: Path, policy_path: Path | None) -> Path:
    path = (policy_path or policy_path_default()).resolve()
    root = repo.resolve()
    if path == root or root in path.parents:
        raise ContinueError("continue policy must stay outside the repository")
    return path


def policy_path_default() -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir())
    return root / "ARKAON" / "continue-policy" / "policy.json"


def load_profile(slug: str, policy_path: Path | None = None) -> tuple[str, ...]:
    """The command is accepted only when the external policy and the code allowlist match."""
    expected = PROFILES[slug]
    path = policy_path or policy_path_default()
    if not path.is_file():
        raise ContinueError("trusted continue policy is missing")
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema_version") != "arkaon.continue-policy/1" or document.get("source") != "operator-local":
        raise ContinueError("continue policy is not trusted")
    if document.get("agent_calls_allowed") is not False:
        raise ContinueError("continue policy cannot enable agent calls")
    listed = tuple(str(item) for item in (document.get("profiles") or {}).get(slug) or [])
    if listed != expected:
        raise ContinueError("continue policy does not match the fixed profile")
    return expected


def _minimal_env() -> dict[str, str]:
    kept = (
        "PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "TEMP", "TMP",
        "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)",
    )
    env = {key: os.environ[key] for key in kept if os.environ.get(key)}
    env.update({
        "PYTHONDONTWRITEBYTECODE": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
        "HTTP_PROXY": "http://127.0.0.1:9",
        "HTTPS_PROXY": "http://127.0.0.1:9",
    })
    return env


def _run_isolated(repo: Path, profile: tuple[str, ...], overlay: dict[str, bytes | None]) -> subprocess.CompletedProcess[bytes]:
    work = Path(tempfile.mkdtemp(prefix="arkaon-continue-"))
    git(repo, ["worktree", "add", "--detach", str(work), "HEAD"])
    try:
        for name, data in overlay.items():
            if data is None:
                continue
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                raise ContinueError("a symlink is outside the task")
            target.write_bytes(data)
        return subprocess.run(
            list(profile),
            cwd=work,
            capture_output=True,
            timeout=TEST_TIMEOUT_SECONDS,
            env=_minimal_env(),
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
        git(repo, ["worktree", "prune"])


def continue_allowed(repo: Path, paths: list[str], message: str, *, push: bool = True, policy_path: Path | None = None) -> dict:
    """Run the fixed test profile, then commit and push only the listed files."""
    if not message.strip():
        raise ContinueError("commit message is required")
    if INCIDENT and any(item == "--test-command" for item in paths):
        raise ContinueError("an external test command is not allowed")
    repo = repo.resolve()
    lock = None
    snapshot = None
    clean: set[str] = set()
    initial: tuple[str, str, str] | None = None
    start = ""
    committed = False
    try:
        lock = _acquire(repo)
        initial = _identity(repo)
        remote, _push_url, branch = initial
        selected = safe_paths(repo, paths)
        if _staged(repo):
            raise ContinueError("staged files are already present")
        start = git(repo, ["rev-parse", "HEAD"])
        snapshot, clean = _capture(repo, selected)
        selected_names = {path.as_posix() for path in selected}
        outside = {name: data for name, data in snapshot.items() if name not in selected_names}
        outside_hash = _hashes(outside)
        profile = load_profile(repository_slug(remote), _policy_outside(repo, policy_path))
        try:
            completed = _run_isolated(repo, profile, snapshot)
        except subprocess.TimeoutExpired as error:
            _restore(repo, snapshot, clean)
            raise ContinueError("tests timed out and the captured files were restored") from error
        if _identity(repo) != initial or git(repo, ["rev-parse", "HEAD"]) != start:
            if git(repo, ["rev-parse", "HEAD"]) != start:
                git(repo, ["reset", "--mixed", start])
            _restore_identity(repo, initial)
            _restore(repo, snapshot, clean)
            raise ContinueError("tests changed the captured repository identity")
        if _outside_changed(repo, outside, outside_hash, selected_names):
            _restore(repo, snapshot, clean)
            raise ContinueError("tests changed files outside the task")
        if completed.returncode != 0:
            _restore(repo, snapshot, clean)
            raise ContinueError("tests failed and the captured files were restored")
        if _identity(repo) != initial or git(repo, ["rev-parse", "HEAD"]) != start:
            _restore(repo, snapshot, clean)
            raise ContinueError("repository identity changed before commit")
        git(repo, ["add", "--", *[path.as_posix() for path in selected]])
        cached = {name.replace("\\", "/") for name in _staged(repo)}
        allowed_names = {path.as_posix() for path in selected}
        if not cached:
            return {"state": "UNCHANGED", "committed": False, "pushed": False, "branch": branch}
        if not cached <= allowed_names:
            git(repo, ["restore", "--staged", "."])
            raise ContinueError("commit scope expanded")
        git(repo, ["commit", "-m", message.strip(), "--", *sorted(cached)])
        committed = True
        committed_names = {
            name.replace("\\", "/")
            for name in git(repo, ["diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "HEAD"]).splitlines()
            if name
        }
        if not committed_names or not committed_names <= allowed_names:
            git(repo, ["reset", "--mixed", start])
            _restore(repo, snapshot, clean)
            committed = False
            raise ContinueError("commit scope expanded")
        if _identity(repo) != initial:
            raise ContinueError("repository identity changed before push")
        if git(repo, ["rev-parse", "HEAD^"]) != start:
            raise ContinueError("commit parent is not the captured HEAD")
        if not push:
            return {"state": "COMMITTED", "committed": True, "pushed": False, "branch": branch}
        try:
            git(repo, ["push", "origin", branch])
        except (ContinueError, subprocess.CalledProcessError) as error:
            return {"state": "PUSH_FAILED", "committed": True, "pushed": False, "branch": branch, "detail": str(error)}
        return {"state": "PUSHED", "committed": True, "pushed": True, "branch": branch}
    except Exception:
        if initial is not None:
            try:
                _restore_identity(repo, initial)
            except (ContinueError, subprocess.CalledProcessError):
                pass
        if snapshot is not None and not committed:
            try:
                if start and git(repo, ["rev-parse", "HEAD"]) != start:
                    git(repo, ["reset", "--mixed", start])
                git(repo, ["restore", "--staged", "."])
            except (ContinueError, subprocess.CalledProcessError):
                pass
            _restore(repo, snapshot, clean)
        raise
    finally:
        if lock is not None:
            _release(*lock)


def main(argv: list[str]) -> int:
    if any(item == "--test-command" or item.startswith("--test-command=") for item in argv):
        raise ContinueError("an external test command is not allowed")
    parser = argparse.ArgumentParser(description="Continue an allowed development branch after its fixed tests pass.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--message", required=True)
    parser.add_argument("--paths", nargs="+", required=True)
    args = parser.parse_args(argv)
    result = continue_allowed(args.repo, args.paths, args.message)
    print(result["branch"], result["state"])
    return 0 if result["state"] != "PUSH_FAILED" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ContinueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)
