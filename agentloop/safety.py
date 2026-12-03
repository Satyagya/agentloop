"""Guard rails: command allow-list, blocked git operations, branch guard, budget."""

from __future__ import annotations

import fnmatch
import os
import shlex
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .actionlog import ActionLog


class GuardError(RuntimeError):
    """A guard rail refused an action."""


class CommandNotAllowed(GuardError):
    pass


class BudgetExceeded(GuardError):
    pass


class ProtectedBranch(GuardError):
    pass


# git subcommands or flags that rewrite history or throw work away.
_BLOCKED_GIT = [
    ("push", "--force"),
    ("push", "-f"),
    ("push", "--force-with-lease"),
    ("push", "--mirror"),
    ("push", "--delete"),
    ("reset", "--hard"),
    ("rebase", None),
    ("filter-branch", None),
    ("filter-repo", None),
    ("commit", "--amend"),
    ("clean", None),
    ("merge", None),
]

# gh subcommands that would merge or close work. Merging is a human job.
_BLOCKED_GH = [("pr", "merge"), ("pr", "close"), ("repo", "delete")]


def check_command(argv: Sequence[str], allowed: Sequence[str]) -> None:
    """Raise CommandNotAllowed unless argv[0] is on the allow-list and safe."""
    if not argv:
        raise CommandNotAllowed("empty command")
    prog = os.path.basename(argv[0])
    if not any(fnmatch.fnmatch(prog, pattern) for pattern in allowed):
        raise CommandNotAllowed(f"'{prog}' is not in safety.allowed_commands")
    args = list(argv[1:])
    if prog == "git" and args:
        sub, rest = args[0], args[1:]
        for blocked_sub, blocked_flag in _BLOCKED_GIT:
            if sub == blocked_sub and (blocked_flag is None or blocked_flag in rest):
                raise CommandNotAllowed(f"git {sub} {blocked_flag or ''} is blocked".strip())
        if sub == "push" and any(a.startswith("+") for a in rest):
            raise CommandNotAllowed("force push refspec (+ref) is blocked")
    if prog == "gh" and len(args) >= 2 and (args[0], args[1]) in _BLOCKED_GH:
        raise CommandNotAllowed(f"gh {args[0]} {args[1]} is blocked: a human does that")


@dataclass
class Result:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    seconds: float

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    def tail(self, chars: int = 4000) -> str:
        text = (self.stdout + "\n" + self.stderr).strip()
        return text[-chars:]


class Runner:
    """Runs commands without a shell, after the allow-list check, and logs each one."""

    def __init__(self, allowed: Sequence[str], log: ActionLog | None = None) -> None:
        self.allowed = list(allowed)
        self.log = log

    def run(
        self,
        cmd: str | Sequence[str],
        cwd: Path,
        timeout: float | None = 600,
        check: bool = False,
        log_output: bool = True,
        env: dict[str, str] | None = None,
    ) -> Result:
        argv = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
        try:
            check_command(argv, self.allowed)
        except CommandNotAllowed as exc:
            if self.log:
                self.log.write("command_blocked", argv=argv, reason=str(exc))
            raise
        start = time.monotonic()
        try:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**os.environ, **(env or {})},
            )
            result = Result(argv, proc.returncode, proc.stdout, proc.stderr, 0.0)
        except subprocess.TimeoutExpired as exc:
            out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            result = Result(argv, 124, out, f"timed out after {timeout}s", 0.0)
        except FileNotFoundError:
            result = Result(argv, 127, "", f"command not found: {argv[0]}", 0.0)
        result.seconds = round(time.monotonic() - start, 2)
        if self.log:
            extra = {"output_tail": result.tail(1500)} if log_output else {}
            self.log.write(
                "command", argv=argv, returncode=result.returncode, seconds=result.seconds, **extra
            )
        if check and not result.ok:
            raise RuntimeError(f"command failed ({result.returncode}): {argv}\n{result.tail()}")
        return result


class Budget:
    """Wall-clock and spend limits for one run."""

    def __init__(self, max_minutes: float, max_cost_usd: float) -> None:
        self.max_seconds = max_minutes * 60
        self.max_cost_usd = max_cost_usd
        self.started = time.monotonic()
        self.cost_usd = 0.0

    def add_cost(self, usd: float) -> None:
        self.cost_usd += usd

    def check(self) -> None:
        elapsed = time.monotonic() - self.started
        if elapsed > self.max_seconds:
            raise BudgetExceeded(f"time budget used up ({elapsed:.0f}s > {self.max_seconds:.0f}s)")
        if self.cost_usd > self.max_cost_usd:
            raise BudgetExceeded(
                f"cost budget used up (${self.cost_usd:.2f} > ${self.max_cost_usd:.2f})"
            )


def assert_not_protected(branch: str, protected: Sequence[str]) -> None:
    if branch in protected:
        raise ProtectedBranch(f"refusing to commit on protected branch '{branch}'")
