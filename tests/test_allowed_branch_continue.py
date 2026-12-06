import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from scripts.allowed_branch_continue import (
    PROFILES,
    TEST_TIMEOUT_SECONDS,
    ContinueError,
    _lock_is_stale,
    _minimal_env,
    _restore,
    allowed_branch,
    isolation_facts,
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


def write_policy(directory: Path, profiles=None) -> Path:
    body = {
        "schema_version": "arkaon.continue-policy/1",
        "source": "operator-local",
        "agent_calls_allowed": False,
        "profiles": {slug: list(argv) for slug, argv in (profiles or PROFILES).items()},
    }
    path = directory / "policy.json"
    path.write_text(json.dumps(body), encoding="utf-8")
    return path


class AllowedBranchContinueTests(unittest.TestCase):
    def setUp(self):
        self.policy_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.policy_dir.cleanup)
        self.policy = write_policy(Path(self.policy_dir.name))

    def continue_repo(self, repo: Path, paths: list[str], message: str):
        return continue_allowed(repo, paths, message, push=False, policy_path=self.policy)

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
            self.continue_repo(repo, ["note.txt"], "must not commit")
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
            self.continue_repo(repo, ["note.txt"], "must not commit")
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
                self.continue_repo(repo, ["note.txt"], "must not commit")
        finally:
            gate.TEST_TIMEOUT_SECONDS = previous
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertGreaterEqual(TEST_TIMEOUT_SECONDS, 60)

        note.write_text("base\n", encoding="utf-8")
        stub(repo, "from pathlib import Path\nPath('other.txt').write_text('changed\\n', encoding='utf-8')\n")
        result = self.continue_repo(repo, ["note.txt"], "must not commit")
        self.assertEqual(result["state"], "UNCHANGED")
        self.assertEqual(other.read_text(encoding="utf-8"), "operator other\n")
        self.assertFalse((repo / "changed-by-test.txt").exists())
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "1")

    def test_passed_profile_commits_only_the_listed_file(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        other = repo / "other.txt"
        other.write_text("operator other\n", encoding="utf-8")
        (repo / "note.txt").write_text("task result\n", encoding="utf-8")
        stub(repo, "")
        previous = {key: os.environ.get(key) for key in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")}
        os.environ.update({
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        })
        try:
            result = self.continue_repo(repo, ["note.txt"], "Record only the listed file.")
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
            self.continue_repo(repo, ["note.txt"], "must not commit")
        self.assertEqual(note.read_text(encoding="utf-8"), "operator note\n")
        self.assertEqual(run(repo, "rev-list", "--count", "HEAD"), "1")
        run(repo, "remote", "set-url", "origin", FOUNDRY)
        run(repo, "remote", "set-url", "--push", "origin", "https://example.invalid/push.git")
        with self.assertRaisesRegex(ContinueError, "push url"):
            self.continue_repo(repo, ["note.txt"], "must not commit")
        run(repo, "remote", "set-url", "--push", "origin", FOUNDRY)
        run(repo, "config", "--local", "url.https://example.invalid/.insteadOf", "https://github.com/NurionHoldings/")
        with self.assertRaisesRegex(ContinueError, "push url"):
            self.continue_repo(repo, ["note.txt"], "must not commit")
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
            self.continue_repo(repo, ["note.txt"], "must not commit")
        lock.write_text("99999999\n", encoding="ascii")
        with self.assertRaises(ContinueError):
            self.continue_repo(repo, ["note.txt"], "must not commit")
        self.assertFalse(lock.exists())

    def test_clean_and_new_files_are_restored_and_links_are_rejected(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        clean = repo / "clean.txt"
        clean.write_text("clean\n", encoding="utf-8")
        run(repo, "add", "--", "clean.txt")
        run(repo, "-c", "user.email=test@example.com", "-c", "user.name=Test", "commit", "-m", "clean")
        snapshot, tracked_clean = __import__(
            "scripts.allowed_branch_continue", fromlist=["_capture"]
        )._capture(repo, [Path("note.txt")])
        clean.write_text("touched\n", encoding="utf-8")
        (repo / "new.txt").write_text("new\n", encoding="utf-8")
        _restore(repo, snapshot, tracked_clean)
        self.assertEqual(clean.read_text(encoding="utf-8"), "clean\n")
        self.assertFalse((repo / "new.txt").exists())
        link = repo / "linked.txt"
        try:
            link.symlink_to(repo / "note.txt")
        except OSError:
            link = None
        if link is not None:
            try:
                with self.assertRaisesRegex(ContinueError, "symlink"):
                    safe_paths(repo, ["linked.txt"])
            finally:
                link.unlink(missing_ok=True)
        fresh = repo / ".git" / "arkaon-continue.lock"
        fresh.write_text("", encoding="ascii")
        self.assertFalse(_lock_is_stale(fresh))
        os.utime(fresh, (time.time() - 5, time.time() - 5))
        self.assertTrue(_lock_is_stale(fresh))
        fresh.unlink()

    def test_a_widened_policy_is_rejected_in_a_clean_repository(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        widened = dict(PROFILES)
        widened["NurionHoldings/ARKAON-Pattern-Foundry"] = ("cmd.exe", "/c", "echo")
        bad = write_policy(Path(self.policy_dir.name), widened)
        with self.assertRaisesRegex(ContinueError, "fixed profile"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False, policy_path=bad)

    def test_a_changed_remote_is_put_back(self):
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        stub(
            repo,
            "import subprocess\n"
            "subprocess.check_call(['git', 'remote', 'set-url', 'origin', "
            "'git@github.com:NurionHoldings/ARKAON-Pattern-Foundry.git'])\n",
        )
        with self.assertRaisesRegex(ContinueError, "identity"):
            self.continue_repo(repo, ["note.txt"], "must not commit")
        self.assertEqual(run(repo, "remote", "get-url", "origin"), FOUNDRY)

    def test_policy_env_and_a_killed_lock_are_bounded(self):
        facts = isolation_facts()
        self.assertFalse(facts["os_firewall"])
        self.assertFalse(facts["os_job_object"])
        self.assertEqual(facts["boundary"], "process-and-environment")
        os.environ["ARKAON_SECRET"] = "planted"
        self.addCleanup(os.environ.pop, "ARKAON_SECRET", None)
        self.assertNotIn("ARKAON_SECRET", _minimal_env())
        probed = subprocess.run(
            [sys.executable, "-c", "import os; print('ARKAON_SECRET' in os.environ)"],
            capture_output=True,
            text=True,
            timeout=10,
            env=_minimal_env(),
            check=False,
        )
        self.assertEqual(probed.stdout.strip(), "False")
        directory, repo = make_repo()
        self.addCleanup(directory.cleanup)
        inside = write_policy(repo)
        with self.assertRaisesRegex(ContinueError, "outside the repository"):
            continue_allowed(repo, ["note.txt"], "must not commit", push=False, policy_path=inside)
        lock = repo / ".git" / "arkaon-continue.lock"
        holder = subprocess.Popen(
            [sys.executable, "-c", "import os,sys,time,pathlib; pathlib.Path(sys.argv[1]).write_bytes(f'{os.getpid()}\\n'.encode()); time.sleep(30)", str(lock)],
        )
        self.addCleanup(holder.kill)
        for _ in range(50):
            if lock.is_file():
                break
            time.sleep(0.05)
        with self.assertRaisesRegex(ContinueError, "already running"):
            self.continue_repo(repo, ["note.txt"], "must not commit")
        holder.kill()
        holder.wait(timeout=10)
        with self.assertRaisesRegex(ContinueError, "captured files"):
            self.continue_repo(repo, ["note.txt"], "must not commit")
        self.assertFalse(lock.exists())


if __name__ == "__main__":
    unittest.main()
