"""The feature loop: plan, code, check, repeat, open a PR, wait for a human.

run      plan -> (code -> commit -> checks) x N -> PR -> awaiting_approval
approve  a human says yes; recorded in the action log
deploy   only after approve: deploy hook -> smoke checks -> fix PR if smoke fails
rollback git revert every commit the run made (new commits, no history rewrite)
"""

from __future__ import annotations

import json
import os
import secrets
import shlex
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .actionlog import ActionLog
from .checks import CheckResult, LogWatcher, browser_check, run_command_check
from .coders import Coder, CoderTask, make_coder
from .config import Config
from .git import Git
from .safety import Budget, BudgetExceeded, GuardError, Runner, check_command


class ApprovalRequired(GuardError):
    """Deploy was called for a run that no human has approved."""


# Run statuses
RUNNING = "running"
GAVE_UP = "gave_up"
BUDGET_EXCEEDED = "budget_exceeded"
AWAITING_APPROVAL = "awaiting_approval"
APPROVED = "approved"
DEPLOY_FAILED = "deploy_failed"
DEPLOYED = "deployed"
FIX_PROPOSED = "fix_proposed"
ROLLED_BACK = "rolled_back"


@dataclass
class RunState:
    run_id: str
    request: str
    branch: str
    base_branch: str
    base_sha: str
    status: str = RUNNING
    rounds: int = 0
    cost_usd: float = 0.0
    pr_url: str = ""
    staging_url: str = ""
    approved_by: str = ""
    approved_at: str = ""
    fix_branch: str = ""
    fix_pr_url: str = ""
    note: str = ""

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> RunState:
        return cls(**json.loads(path.read_text(encoding="utf-8")))


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_run_id() -> str:
    return datetime.now(UTC).strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


class AgentLoop:
    def __init__(self, repo: Path, cfg: Config, coder: Coder | None = None) -> None:
        self.repo = repo.resolve()
        self.cfg = cfg
        self._coder = coder
        # Runs live inside .git so they are never committed by `git add -A`.
        git_dir = Git(self.repo, Runner(cfg.safety.allowed_commands)).git_dir()
        self.runs_root = git_dir / "agentloop" / "runs"

    # ----- plumbing -------------------------------------------------------

    def _ctx(self, run_id: str) -> tuple[Path, ActionLog, Runner, Git]:
        run_dir = self.runs_root / run_id
        log = ActionLog(run_dir / "actions.jsonl", run_id)
        runner = Runner(self.cfg.safety.allowed_commands, log)
        return run_dir, log, runner, Git(self.repo, runner)

    def load(self, run_id: str) -> RunState:
        path = self.runs_root / run_id / "state.json"
        if not path.exists():
            raise FileNotFoundError(f"no run with id {run_id}")
        return RunState.load(path)

    def list_runs(self) -> list[RunState]:
        if not self.runs_root.exists():
            return []
        paths = sorted(self.runs_root.glob("*/state.json"))
        return [RunState.load(p) for p in paths]

    def preflight(self) -> None:
        """Fail before touching the repo if any configured command is not allowed."""
        c, d = self.cfg.checks, self.cfg.deploy
        commands = [c.test_command, c.staging_deploy_command, d.command, d.smoke_command]
        if self.cfg.coder.kind in ("claude", "codex"):
            commands.append(self.cfg.coder.kind)
        for cmd in filter(None, commands):
            check_command(shlex.split(cmd), self.cfg.safety.allowed_commands)

    def _coder_for(self, runner: Runner) -> Coder:
        return self._coder or make_coder(self.cfg.coder, runner, self.repo)

    # ----- run ------------------------------------------------------------

    def run(self, request: str) -> RunState:
        run_id = new_run_id()
        run_dir, log, runner, git = self._ctx(run_id)
        loop_cfg = self.cfg.loop

        self.preflight()
        if not git.is_clean():
            raise GuardError("working tree has uncommitted changes; commit or stash them first")
        branch = f"{loop_cfg.branch_prefix}{run_id}"
        state = RunState(
            run_id=run_id,
            request=request,
            branch=branch,
            base_branch=loop_cfg.base_branch,
            base_sha=git.head(),
            staging_url=self.cfg.pr.staging_url,
        )
        git.create_branch(branch)
        log.write("run_started", request=request, branch=branch, base_sha=state.base_sha)
        state_path = run_dir / "state.json"
        state.save(state_path)

        coder = self._coder_for(runner)
        budget = Budget(loop_cfg.max_minutes, loop_cfg.max_cost_usd)
        try:
            plan = coder.plan(request, self.repo)
            budget.add_cost(plan.cost_usd)
            (run_dir / "plan.md").write_text(plan.summary + "\n", encoding="utf-8")
            log.write("plan", coder=coder.name, cost_usd=plan.cost_usd, plan=plan.summary)

            failures: list[str] = []
            passed = False
            for rnd in range(1, loop_cfg.max_rounds + 1):
                budget.check()
                task = CoderTask(request=request, plan=plan.summary, round=rnd, failures=failures)
                result = coder.code(task, self.repo)
                budget.add_cost(result.cost_usd)
                log.write(
                    "code",
                    round=rnd,
                    coder=coder.name,
                    cost_usd=result.cost_usd,
                    summary=result.summary[-2000:],
                )
                self._commit(git, log, f"agentloop: round {rnd} for run {run_id}", rnd, "loop")

                checks = self.run_checks(runner, staging=True)
                failures = [c.as_feedback() for c in checks if not c.ok]
                state.rounds = rnd
                log.write("checks", round=rnd, ok=not failures, results=[asdict(c) for c in checks])
                if not failures:
                    passed = True
                    break

            if not passed:
                state.status = GAVE_UP
                state.note = f"checks still failing after {loop_cfg.max_rounds} rounds"
                log.write("gave_up", rounds=state.rounds, last_failures=failures)
                return state

            state.pr_url = self._open_pr(
                git,
                runner,
                log,
                branch,
                title=f"agentloop: {request[:60]}",
                body=self._pr_body(state, plan.summary),
            )
            state.status = AWAITING_APPROVAL
            log.write("awaiting_approval", pr_url=state.pr_url, staging_url=state.staging_url)
            return state
        except BudgetExceeded as exc:
            state.status = BUDGET_EXCEEDED
            state.note = str(exc)
            log.write("budget_exceeded", reason=str(exc))
            return state
        finally:
            state.cost_usd = round(budget.cost_usd, 4)
            state.save(state_path)

    def _commit(self, git: Git, log: ActionLog, message: str, rnd: int, phase: str) -> None:
        committed = git.commit_all(message, self.cfg.loop.protected_branches)
        if committed is None:
            log.write("no_changes", round=rnd, phase=phase)
            return
        sha, files = committed
        log.write(
            "commit", sha=sha, files=files, round=rnd, phase=phase, branch=git.current_branch()
        )

    def run_checks(self, runner: Runner, staging: bool) -> list[CheckResult]:
        c = self.cfg.checks
        results: list[CheckResult] = []
        if staging and c.staging_deploy_command:
            res = run_command_check(
                "staging-deploy", c.staging_deploy_command, runner, self.repo, c.timeout_seconds
            )
            results.append(res)
            if not res.ok:
                return results
        watcher = LogWatcher(self.repo, c.log_files, c.error_patterns)
        watcher.mark()
        if c.test_command:
            results.append(
                run_command_check("tests", c.test_command, runner, self.repo, c.timeout_seconds)
            )
        if staging and c.browser_url:
            results.append(browser_check(c.browser_url, c.browser_paths, name="staging-browser"))
        results.append(watcher.collect())
        return results

    def _pr_body(self, state: RunState, plan: str) -> str:
        lines = [
            f"Opened by agentloop run `{state.run_id}`.",
            "",
            f"**Request:** {state.request}",
            f"**Rounds until checks passed:** {state.rounds}",
        ]
        if state.staging_url:
            lines.append(f"**Staging:** {state.staging_url}")
        lines += [
            "",
            "## Plan",
            plan,
            "",
            "Nothing deploys until a human runs `agentloop approve " + state.run_id + "`.",
        ]
        return "\n".join(lines)

    def _open_pr(
        self, git: Git, runner: Runner, log: ActionLog, branch: str, title: str, body: str
    ) -> str:
        argv = [
            "gh",
            "pr",
            "create",
            "--base",
            self.cfg.loop.base_branch,
            "--head",
            branch,
            "--title",
            title,
            "--body",
            body,
        ]
        if self.cfg.pr.dry_run:
            log.write("pr_dry_run", argv=argv)
            return f"(dry run) would open PR from {branch}"
        git.push_branch(self.cfg.pr.remote, branch)
        res = runner.run(argv, cwd=self.repo, check=True)
        url = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
        log.write("pr_opened", url=url, branch=branch)
        return url

    # ----- approval gate --------------------------------------------------

    def approve(self, run_id: str, approver: str | None = None) -> RunState:
        run_dir, log, _, _ = self._ctx(run_id)
        state = self.load(run_id)
        if state.status != AWAITING_APPROVAL:
            raise GuardError(f"run {run_id} is '{state.status}', not awaiting approval")
        state.approved_by = approver or os.environ.get("USER", "unknown")
        state.approved_at = _now()
        state.status = APPROVED
        log.write("approved", by=state.approved_by)
        state.save(run_dir / "state.json")
        return state

    def deploy(self, run_id: str) -> RunState:
        run_dir, log, runner, git = self._ctx(run_id)
        state = self.load(run_id)
        if state.status != APPROVED or not state.approved_by:
            log.write("deploy_blocked", status=state.status)
            raise ApprovalRequired(
                f"run {run_id} is '{state.status}'. Run `agentloop approve {run_id}` first."
            )
        d = self.cfg.deploy
        if not d.command:
            raise GuardError("deploy.command is not set")
        log.write("deploy_started", command=d.command, approved_by=state.approved_by)
        res = runner.run(d.command, cwd=self.repo, timeout=d.timeout_seconds)
        if not res.ok:
            state.status = DEPLOY_FAILED
            state.note = res.tail(500)
            state.save(run_dir / "state.json")
            return state

        smoke = self._smoke(runner)
        failures = [c.as_feedback() for c in smoke if not c.ok]
        log.write("smoke", ok=not failures, results=[asdict(c) for c in smoke])
        if not failures:
            state.status = DEPLOYED
            state.save(run_dir / "state.json")
            return state

        # Smoke failed: propose a fix as a new PR. Never merge it.
        state.fix_branch = f"{self.cfg.loop.branch_prefix}{run_id}-fix"
        git.create_branch(state.fix_branch)
        coder = self._coder_for(runner)
        task = CoderTask(
            request=f"Production smoke check failed after deploying: {state.request}",
            round=1,
            failures=failures,
        )
        result = coder.code(task, self.repo)
        log.write("code", round=1, phase="fix", coder=coder.name, summary=result.summary[-2000:])
        self._commit(git, log, f"agentloop: smoke fix for run {run_id}", 1, "fix")
        state.fix_pr_url = self._open_pr(
            git,
            runner,
            log,
            state.fix_branch,
            title=f"agentloop fix: {state.request[:55]}",
            body="Smoke checks failed after deploy:\n\n" + "\n\n".join(failures),
        )
        state.status = FIX_PROPOSED
        log.write("fix_proposed", pr_url=state.fix_pr_url)
        state.save(run_dir / "state.json")
        return state

    def _smoke(self, runner: Runner) -> list[CheckResult]:
        d = self.cfg.deploy
        results: list[CheckResult] = []
        if d.smoke_command:
            results.append(
                run_command_check("smoke", d.smoke_command, runner, self.repo, d.timeout_seconds)
            )
        if d.smoke_url:
            results.append(browser_check(d.smoke_url, d.smoke_paths, name="prod-browser"))
        return results

    # ----- rollback -------------------------------------------------------

    def rollback(self, run_id: str) -> tuple[list[str], list[str]]:
        """Revert this run's commits on the current branch, newest first.

        Returns (revert_shas, skipped_shas). Commits not reachable from HEAD
        (for example after a squash merge) are skipped and reported.
        """
        run_dir, log, _, git = self._ctx(run_id)
        state = self.load(run_id)
        if not git.is_clean():
            raise GuardError("working tree has uncommitted changes; commit or stash them first")
        commits = log.commits()
        reachable = [c for c in commits if git.is_ancestor(c)]
        skipped = [c for c in commits if c not in reachable]
        if not reachable:
            raise GuardError(
                f"none of run {run_id}'s commits are on '{git.current_branch()}'. "
                "Switch to the branch that has them."
            )
        reverts: list[str] = []
        for sha in reversed(reachable):
            try:
                new_sha = git.revert(sha)
            except RuntimeError:
                git.runner.run(["git", "revert", "--abort"], cwd=self.repo)
                log.write("rollback_failed", sha=sha)
                raise
            reverts.append(new_sha)
            log.write("revert", reverted=sha, sha=new_sha, branch=git.current_branch())
        state.status = ROLLED_BACK
        state.note = f"reverted {len(reverts)} commit(s); skipped {len(skipped)}"
        state.save(run_dir / "state.json")
        return reverts, skipped
