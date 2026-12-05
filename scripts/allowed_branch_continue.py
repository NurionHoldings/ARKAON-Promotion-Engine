"""Commit and push only a listed set of files on an allowed development branch.

The test command is a fixed profile for that repository. Callers cannot supply one.
Failure restores the bytes captured at the start. It does not restore from HEAD.
Files outside the list, and anything already staged, stop the run before a commit.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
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
        resolved = (root / path).resolve()
        if resolved != root and root not in resolved.parents:
            raise ContinueError("path escapes the repository")
        if resolved.is_symlink() or resolved.is_dir():
            raise ContinueError("only a regular file can be continued")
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


def _capture(repo: Path, selected: list[Path]) -> dict[str, bytes | None]:
    snapshot: dict[str, bytes | None] = {}
    for path in selected:
        snapshot.update(_files_from(repo, path.as_posix()))
    for name in _status_paths(repo):
        snapshot.update(_files_from(repo, name))
    return snapshot


def _restore(repo: Path, snapshot: dict[str, bytes | None]) -> None:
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
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True


def _git_dir(repo: Path) -> Path:
    located = Path(git(repo, ["rev-parse", "--git-path", "."]))
    if not located.is_absolute():
        located = repo / located
    return located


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
            try:
                owner = int(lock.read_text(encoding="ascii").strip() or "0")
            except (OSError, ValueError):
                owner = 0
            if _pid_alive(owner):
                raise ContinueError("another continue is already running") from None
            try:
                lock.unlink()
            except OSError:
                raise ContinueError("continue lock cannot be recovered") from None
    raise ContinueError("another continue is already running")


def _release(lock: Path, descriptor: int, token: bytes) -> None:
    os.close(descriptor)
    try:
        current = lock.read_bytes()
    except OSError:
        return
    if current.replace(b"\r\n", b"\n") == token:
        lock.unlink(missing_ok=True)


def _identity(repo: Path) -> tuple[str, str]:
    fetch = git(repo, ["remote", "get-url", "origin"])
    push = git(repo, ["remote", "get-url", "--push", "origin"])
    branch = git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    if fetch != push or _rewritten(repo):
        raise ContinueError("push url is not the allowed remote")
    allowed_branch(fetch, branch)
    return fetch, branch


def continue_allowed(repo: Path, paths: list[str], message: str, *, push: bool = True) -> dict:
    """Run the fixed test profile, then commit and push only the listed files."""
    if not message.strip():
        raise ContinueError("commit message is required")
    if INCIDENT and any(item == "--test-command" for item in paths):
        raise ContinueError("an external test command is not allowed")
    repo = repo.resolve()
    lock = None
    snapshot = None
    start = ""
    committed = False
    try:
        lock = _acquire(repo)
        remote, branch = _identity(repo)
        selected = safe_paths(repo, paths)
        if _staged(repo):
            raise ContinueError("staged files are already present")
        start = git(repo, ["rev-parse", "HEAD"])
        snapshot = _capture(repo, selected)
        selected_names = {path.as_posix() for path in selected}
        outside = {name: data for name, data in snapshot.items() if name not in selected_names}
        outside_hash = _hashes(outside)
        profile = PROFILES[repository_slug(remote)]
        try:
            env = os.environ.copy()
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            completed = subprocess.run(
                list(profile),
                cwd=repo,
                capture_output=True,
                timeout=TEST_TIMEOUT_SECONDS,
                env=env,
            )
        except subprocess.TimeoutExpired as error:
            _restore(repo, snapshot)
            raise ContinueError("tests timed out and the captured files were restored") from error
        if git(repo, ["rev-parse", "HEAD"]) != start:
            git(repo, ["reset", "--mixed", start])
            _restore(repo, snapshot)
            raise ContinueError("tests changed HEAD and the captured files were restored")
        if _outside_changed(repo, outside, outside_hash, selected_names):
            _restore(repo, snapshot)
            raise ContinueError("tests changed files outside the task")
        if completed.returncode != 0:
            _restore(repo, snapshot)
            raise ContinueError("tests failed and the captured files were restored")
        remote, branch = _identity(repo)
        if git(repo, ["rev-parse", "HEAD"]) != start:
            _restore(repo, snapshot)
            raise ContinueError("HEAD changed before commit")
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
            _restore(repo, snapshot)
            committed = False
            raise ContinueError("commit scope expanded")
        remote, branch = _identity(repo)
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
        if snapshot is not None and not committed:
            try:
                if start and git(repo, ["rev-parse", "HEAD"]) != start:
                    git(repo, ["reset", "--mixed", start])
                git(repo, ["restore", "--staged", "."])
            except (ContinueError, subprocess.CalledProcessError):
                pass
            _restore(repo, snapshot)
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
