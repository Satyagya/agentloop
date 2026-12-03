"""Coders: the part that actually edits code.

The loop does not care which agent writes the code. A Coder gets a task and a
repo path, edits files in place, and returns a short summary plus any cost it
knows about. The loop does the committing, so a coder never needs git rights.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .config import CoderConfig
from .safety import Runner


@dataclass
class CoderTask:
    request: str
    plan: str = ""
    round: int = 1
    failures: list[str] = field(default_factory=list)

    def prompt(self) -> str:
        parts = [
            "You are working in a git repository on a feature branch.",
            "Edit files to complete the request. Do not commit, push, or switch branches.",
            "Keep the change small and add or update tests where it makes sense.",
            f"\n## Request\n{self.request}",
        ]
        if self.plan:
            parts.append(f"\n## Plan\n{self.plan}")
        if self.failures:
            parts.append(f"\n## Round {self.round}: fix these failures from the last round")
            parts.extend(f"\n### Failure {i}\n{text}" for i, text in enumerate(self.failures, 1))
        return "\n".join(parts)


@dataclass
class CoderResult:
    summary: str
    cost_usd: float = 0.0


class Coder(Protocol):
    name: str

    def plan(self, request: str, repo: Path) -> CoderResult: ...

    def code(self, task: CoderTask, repo: Path) -> CoderResult: ...


PLAN_PROMPT = (
    "Read this repository and write a short implementation plan for the request below. "
    "List the files to change, the tests to add, and the risks. Do not edit any files.\n\n"
    "## Request\n{request}"
)


class ClaudeCodeCoder:
    """Shells out to the Claude Code CLI in print mode (`claude -p`)."""

    name = "claude"

    def __init__(self, runner: Runner, cfg: CoderConfig) -> None:
        self.runner = runner
        self.cfg = cfg

    def _call(self, prompt: str, repo: Path, tools: str) -> CoderResult:
        argv = ["claude", "-p", prompt, "--output-format", "json", "--allowedTools", tools]
        res = self.runner.run(
            [*argv, *self.cfg.extra_args], cwd=repo, timeout=self.cfg.timeout_seconds
        )
        if not res.ok:
            raise RuntimeError(f"claude exited {res.returncode}: {res.tail()}")
        try:
            data = json.loads(res.stdout)
        except json.JSONDecodeError:
            return CoderResult(summary=res.stdout.strip())
        return CoderResult(
            summary=str(data.get("result", "")).strip(),
            cost_usd=float(data.get("total_cost_usd") or 0.0),
        )

    def plan(self, request: str, repo: Path) -> CoderResult:
        return self._call(PLAN_PROMPT.format(request=request), repo, "Read,Glob,Grep")

    def code(self, task: CoderTask, repo: Path) -> CoderResult:
        return self._call(task.prompt(), repo, "Read,Glob,Grep,Edit,Write")


class CodexCoder:
    """Shells out to the Codex CLI (`codex exec`) with a workspace-write sandbox."""

    name = "codex"

    def __init__(self, runner: Runner, cfg: CoderConfig) -> None:
        self.runner = runner
        self.cfg = cfg

    def _call(self, prompt: str, repo: Path, sandbox: str) -> CoderResult:
        argv = ["codex", "exec", "--sandbox", sandbox, *self.cfg.extra_args, prompt]
        res = self.runner.run(argv, cwd=repo, timeout=self.cfg.timeout_seconds)
        if not res.ok:
            raise RuntimeError(f"codex exited {res.returncode}: {res.tail()}")
        return CoderResult(summary=res.stdout.strip()[-4000:])

    def plan(self, request: str, repo: Path) -> CoderResult:
        return self._call(PLAN_PROMPT.format(request=request), repo, "read-only")

    def code(self, task: CoderTask, repo: Path) -> CoderResult:
        return self._call(task.prompt(), repo, "workspace-write")


class FakeCoder:
    """A scripted coder for tests and offline demos.

    `rounds` is a list; item N is a mapping of relative path -> new file content
    that gets written on call N to `code()`. After the list runs out the last
    item is repeated, which is how tests model a coder that never gets it right.
    """

    name = "fake"

    def __init__(self, rounds: list[dict[str, str]], cost_per_call: float = 0.0) -> None:
        if not rounds:
            raise ValueError("FakeCoder needs at least one round")
        self.rounds = rounds
        self.cost_per_call = cost_per_call
        self.tasks: list[CoderTask] = []

    @classmethod
    def from_file(cls, path: Path) -> FakeCoder:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(rounds=data["rounds"], cost_per_call=float(data.get("cost_per_call", 0.0)))

    def plan(self, request: str, repo: Path) -> CoderResult:
        return CoderResult(summary=f"1. Change the code for: {request}\n2. Run the checks.")

    def code(self, task: CoderTask, repo: Path) -> CoderResult:
        self.tasks.append(task)
        edits = self.rounds[min(len(self.tasks), len(self.rounds)) - 1]
        for rel, content in edits.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        return CoderResult(
            summary=f"fake round {len(self.tasks)}: wrote {sorted(edits)}",
            cost_usd=self.cost_per_call,
        )


def make_coder(cfg: CoderConfig, runner: Runner, repo: Path) -> Coder:
    if cfg.kind == "claude":
        return ClaudeCodeCoder(runner, cfg)
    if cfg.kind == "codex":
        return CodexCoder(runner, cfg)
    if cfg.kind == "fake":
        if not cfg.fake_script:
            raise ValueError("coder.kind = 'fake' needs coder.fake_script")
        script = Path(cfg.fake_script)
        return FakeCoder.from_file(script if script.is_absolute() else repo / script)
    raise ValueError(f"unknown coder kind: {cfg.kind}")
