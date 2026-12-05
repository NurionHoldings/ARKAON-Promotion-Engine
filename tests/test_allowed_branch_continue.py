import subprocess
import tempfile
import unittest
from pathlib import Path

from scripts.allowed_branch_continue import (
    ContinueError,
    allowed_branch,
    continue_allowed,
    restore_paths,
    safe_paths,
)

FOUNDRY = "https://github.com/NurionHoldings/ARKAON-Pattern-Foundry.git"


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return completed.stdout.strip()


class AllowedBranchContinueTests(unittest.TestCase):
    def test_only_the_three_development_branches_are_allowed(self):
        self.assertEqual(allowed_branch(FOUNDRY, "feat/image-quality-guard"), "feat/image-quality-guard")
        self.assertEqual(
            allowed_branch("git@github.com:NurionHoldings/ARKAON-Document-Studio.git", "feat/design-quality-v4"),
            "feat/design-quality-v4",
        )
        for remote, branch in (
            (FOUNDRY, "main"),
            (FOUNDRY, "feat/other"),
            ("https://github.com/NurionHoldings/topgunkorea.git", "main"),
        ):
            with self.assertRaises(ContinueError):
                allowed_branch(remote, branch)

    def test_push_arguments_cannot_force_or_skip_hooks(self):
        calls = []

        def runner(command):
            calls.append(command)
            if command[1:] == ["remote", "get-url", "origin"]:
                return FOUNDRY
            if command[1:] == ["rev-parse", "--abbrev-ref", "HEAD"]:
                return "feat/image-quality-guard"
            if command[1:] == ["diff", "--cached", "--name-only"]:
                return "scripts/allowed_branch_continue.py"
            return ""

        with tempfile.TemporaryDirectory() as directory:
            result = continue_allowed(
                Path(directory),
                ["scripts/allowed_branch_continue.py"],
                ["python", "-m", "unittest"],
                "Record the allowed branch gate.",
                runner=runner,
            )
        self.assertTrue(result["pushed"])
        push = calls[-1]
        self.assertEqual(push, ["git", "push", "origin", "feat/image-quality-guard"])
        self.assertNotIn("--force", push)
        with self.assertRaises(ContinueError):
            continue_allowed(
                Path(directory),
                ["scripts/allowed_branch_continue.py"],
                ["git", "commit", "--no-verify"],
                "skip hooks",
                runner=runner,
            )

    def test_failed_test_restores_the_previous_file(self):
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init")
            target = repo / "note.txt"
            target.write_text("kept\n", encoding="utf-8")
            git(repo, "add", "--", "note.txt")
            git(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "base")
            target.write_text("broken\n", encoding="utf-8")
            completed = subprocess.run(["python", "-c", "raise SystemExit(1)"], cwd=repo)
            self.assertEqual(completed.returncode, 1)
            restore_paths(repo, [Path("note.txt")])
            self.assertEqual(target.read_text(encoding="utf-8"), "kept\n")
            with self.assertRaises(ContinueError):
                safe_paths(repo, ["../outside.txt"])


if __name__ == "__main__":
    unittest.main()
