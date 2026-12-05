"""Test, commit, and push only on an allowed development branch.

This does not change Cursor command approval, does not pass --force, and does not merge main.
A failing test restores the listed files instead of committing them.
"""
from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

ALLOWED = {
    "NurionHoldings/ARKAON-Pattern-Foundry": "feat/image-quality-guard",
    "NurionHoldings/ARKAON-Document-Studio": "feat/design-quality-v4",
    "NurionHoldings/ARKAON-Promotion-Engine": "feat/promotion-network-v4",
}
BLOCKED_FLAGS = ("--force", "--force-with-lease", "--no-verify", "--no-gpg-sign")


class ContinueError(RuntimeError):
    pass


def repository_slug(remote_url: str) -> str:
    text = remote_url.strip().removesuffix(".git")
    if text.startswith("git@github.com:"):
        return text.removeprefix("git@github.com:")
    marker = "github.com/"
    if marker not in text:
        raise ContinueError("origin is not an allowed GitHub repository")
    return text.split(marker, 1)[1]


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
        path = Path(raw)
        if path.is_absolute() or ".." in path.parts:
            raise ContinueError("path escapes the repository")
        resolved = (root / path).resolve()
        if root != resolved and root not in resolved.parents:
            raise ContinueError("path escapes the repository")
        checked.append(path)
    return checked


def git(repo: Path, args: list[str], runner=None) -> str:
    if any(flag in args for flag in BLOCKED_FLAGS):
        raise ContinueError("forced or hook-skipping git options are refused")
    command = ["git", *args]
    if runner is not None:
        return runner(command)
    completed = subprocess.run(command, cwd=repo, check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def _tracked(repo: Path, path: Path) -> bool:
    completed = subprocess.run(
        ["git", "ls-files", "--", str(path)],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return bool(completed.stdout.strip())


def restore_paths(repo: Path, paths: list[Path]) -> None:
    for path in paths:
        target = repo / path
        if _tracked(repo, path):
            git(repo, ["restore", "--source=HEAD", "--", str(path)])
        elif target.is_file():
            target.unlink()


def continue_allowed(
    repo: Path,
    paths: list[str],
    test_command: list[str],
    message: str,
    *,
    runner=None,
) -> dict:
    if any(flag in test_command for flag in BLOCKED_FLAGS):
        raise ContinueError("forced or hook-skipping options are refused")
    if not message.strip():
        raise ContinueError("commit message is required")
    remote = git(repo, ["remote", "get-url", "origin"], runner)
    branch = git(repo, ["rev-parse", "--abbrev-ref", "HEAD"], runner)
    allowed_branch(remote, branch)
    selected = safe_paths(repo, paths)
    if runner is None:
        completed = subprocess.run(test_command, cwd=repo)
        if completed.returncode != 0:
            restore_paths(repo, selected)
            raise ContinueError("tests failed and the listed files were restored")
    git(repo, ["add", "--", *[str(path) for path in selected]], runner)
    staged = git(repo, ["diff", "--cached", "--name-only"], runner)
    if not staged.strip():
        return {"committed": False, "pushed": False, "branch": branch}
    git(repo, ["commit", "-m", message.strip()], runner)
    git(repo, ["push", "origin", branch], runner)
    return {"committed": True, "pushed": True, "branch": branch}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Continue an allowed development branch after tests pass.")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--message", required=True)
    parser.add_argument("--paths", nargs="+", required=True)
    parser.add_argument("--test-command", required=True)
    args = parser.parse_args(argv)
    test_command = shlex.split(args.test_command, posix=False)
    if not test_command:
        raise ContinueError("a test command is required")
    result = continue_allowed(args.repo.resolve(), args.paths, test_command, args.message)
    print(result["branch"], "committed" if result["committed"] else "unchanged")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except (ContinueError, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        raise SystemExit(1)
