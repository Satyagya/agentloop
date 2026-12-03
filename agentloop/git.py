"""Small git helpers. Every call goes through the guarded Runner."""

from __future__ import annotations

from pathlib import Path

from .safety import Runner, assert_not_protected


class Git:
    def __init__(self, repo: Path, runner: Runner) -> None:
        self.repo = repo
        self.runner = runner

    def _git(self, *args: str, check: bool = True) -> str:
        res = self.runner.run(["git", *args], cwd=self.repo, check=check, log_output=False)
        return res.stdout.strip()

    def git_dir(self) -> Path:
        return Path(self._git("rev-parse", "--absolute-git-dir"))

    def current_branch(self) -> str:
        return self._git("rev-parse", "--abbrev-ref", "HEAD")

    def head(self) -> str:
        return self._git("rev-parse", "HEAD")

    def is_clean(self) -> bool:
        return self._git("status", "--porcelain") == ""

    def create_branch(self, name: str, start: str = "HEAD") -> None:
        self._git("switch", "-c", name, start)

    def switch(self, name: str) -> None:
        self._git("switch", name)

    def commit_all(self, message: str, protected: list[str]) -> tuple[str, list[str]] | None:
        """Stage everything and commit. Returns (sha, files) or None if nothing changed."""
        assert_not_protected(self.current_branch(), protected)
        self._git("add", "-A")
        files = [f for f in self._git("diff", "--cached", "--name-only").splitlines() if f]
        if not files:
            return None
        self._git("commit", "-q", "-m", message)
        return self.head(), files

    def is_ancestor(self, sha: str, of: str = "HEAD") -> bool:
        res = self.runner.run(
            ["git", "merge-base", "--is-ancestor", sha, of], cwd=self.repo, log_output=False
        )
        return res.ok

    def revert(self, sha: str) -> str:
        self._git("revert", "--no-edit", sha)
        return self.head()

    def push_branch(self, remote: str, branch: str) -> None:
        self._git("push", "-u", remote, branch)
