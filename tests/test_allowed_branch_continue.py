import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.allowed_branch_continue import (
    TEST_TIMEOUT_SECONDS,
    ContinueError,
    allowed_branch,
    continue_allowed,
    git,
    main,
    safe_paths,
)

FOUNDRY = "https://github.com/NurionHoldings/ARKAON-Pattern-Foundry.git"
BRANCH = "feat/image-quality-guard"


def run(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return completed.stdout.strip()


def make_repo() -> tuple[tempfile.TemporaryDirectory, Path]:
    directory = tempfile.TemporaryDirectory()
    repo = Path(directory.name)
    run(repo, "init", "-b", BRANCH)
    note = repo / "note.txt"
    note.write_text("base\n", encoding="utf-8")
    run(repo, "add", "--", "note.txt")
    run(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "base")
    run(repo, "remote", "add", "origin", FOUNDRY)
    return directory, repo


def stub(repo: Path, body: str) -> None:
    path = repo / "tests" / "test_allowed_branch_continue.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


class AllowedBranchContinueTests(unittest.TestCase):
    def test_only_exact_development_remotes_are_allowed(self):
        self.assertEqual(allowed_branch(FOUNDRY, BRANCH), BRANCH)
        self.assertEqual(
            allowed_branch("git@github.com:NurionHoldings/ARKAON-Promotion-Engine.git", "feat/promotion-network-v4"),
            "feat/promotion-network-v4",
        )
        for remote, branch in (
            (FOUNDRY, "main"),
            (FOUNDRY + ".evil.example", BRANCH),
            ("https://github.com/NurionHoldings/topgunkorea.git", "main"),
            ("https://example.invalid/ARKAON-Pattern-Foundry.git", BRANCH),
        ):
            with self.assertRaises(ContinueError):
                allowed_branch(remote, branch)
        with self.assertRaises(ContinueError):
            main(["--test-command", "python -c print(1)", "--message", "x", "--paths", "a"])

    def test_existing_staged_work_and_prior_edits_are_preserved(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        other = repo / "other.txt"
        other.write_text("safe\n", encoding="utf-8")
        run(repo, "add", "--", "other.txt")
        run(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "other")
        other.write_text("operator other\n", encoding="utf-8")
        run(repo, "add", "--", "other.txt")
        note = repo / "note.txt"
        note.write_text("operator note\n", encoding="utf-8")
        with self.assertRaises(ContinueError):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertEqual(run(repo, "diff", "--cached", "--name-only"), "other.txt")
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "2")

    def test_failed_test_restores_the_captured_bytes_not_head(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        other = repo / "other.txt"
        other.write_text("operator other\n", encoding="utf-8")
        note = repo / "note.txt"
        note.write_text("operator note\n", encoding="utf-8")
        stub(repo, "raise SystemExit(1)\n")
        with self.assertRaisesRegex(ContinueError, "captured files"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertEqual(run(repo, "status", "--porcelain", "--", "other.txt"), "?? other.txt")
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "1")

    def test_timeout_and_outside_edit_do_not_commit(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        other = repo / "other.txt"
        other.write_text("operator other\n", encoding="utf-8")
        note = repo / "note.txt"
        note.write_text("operator note\n", encoding="utf-8")
        stub(repo, "import time\ntime.sleep(30)\n")
        import scripts.allowed_branch_continue as gate
        previous = gate.TEST_TIMEOUT_SECONDS
        gate.TEST_TIMEOUT_SECONDS = 1
        try:
            with self.assertRaisesRegex(ContinueError, "timed out"):
                continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        finally:
            gate.TEST_TIMEOUT_SECONDS = previous
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertGreaterEqual(TEST_TIMEOUT_SECONDS, 60)

        note.write_text("base\n", encoding="utf-8")
        stub(
            repo,
            "from pathlib import Path\nPath('other.txt').write_text('changed\\n', encoding='utf-8')\n",
        )
        with self.assertRaisesRegex(ContinueError, "outside"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "1")

    def test_passed_profile_commits_only_the_listed_file(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        other = repo / "other.txt"
        other.write_text("operator other\n", encoding="utf-8")
        stub(
            repo,
            "from pathlib import Path\nPath('note.txt').write_text('task result\\n', encoding='utf-8')\n",
        )
        previous = {key: os.environ.get(key) for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
        os.environ.update({
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        })
        try:
            result = continue_allowed(repo, ["note.txt"], "Record only the listed file.", push=False)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertEqual(result["state"], "COMMITTED")
        self.assertFalse(result["pushed"])
        self.assertEqual(run(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"), "note.txt")
        self.assertEqual((repo / "note.txt").read_text(encoding="utf-8"), "task result\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertNotIn("other.txt", run(repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"))

    def test_forged_origin_lock_and_unsafe_paths_stop_before_a_commit(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        run(repo, "remote", "set-url", "origin", FOUNDRY + ".evil.example")
        note = repo / "note.txt"
        note.write_text("operator note\n", encoding="utf-8")
        with self.assertRaises(ContinueError):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "1")
        run(repo, "remote", "set-url", "origin", FOUNDRY)
        run(repo, "remote", "set-url", "--push", "origin", "https://example.invalid/push.git")
        with self.assertRaisesRegex(ContinueError, "push url"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        run(repo, "remote", "set-url", "--push", "origin", FOUNDRY)
        run(repo, "config", "--local", "url.https://example.invalid/.insteadOf", "https://github.com/NurionHoldings/")
        with self.assertRaisesRegex(ContinueError, "push url"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        with self.assertRaises(ContinueError):
            safe_paths(repo, ["*.txt"])
        with self.assertRaises(ContinueError):
            safe_paths(repo, [".git/config"])
        folder = repo / "folder"
        folder.mkdir()
        with self.assertRaises(ContinueError):
            safe_paths(repo, ["folder"])
        with self.assertRaises(ContinueError):
            git(repo, ["push", "--force", "origin", BRANCH])
        lock = repo / ".git" / "arkaon-continue.lock"
        lock.write_text(f"{os.getpid()}\n", encoding="ascii")
        with self.assertRaisesRegex(ContinueError, "already running"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        lock.write_text("99999999\n", encoding="ascii")
        with self.assertRaises(ContinueError):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False)
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
