"""Command line: agentloop run | status | approve | deploy | rollback | log."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .actionlog import ActionLog
from .config import Config
from .loop import AWAITING_APPROVAL, BUDGET_EXCEEDED, DEPLOYED, GAVE_UP, AgentLoop
from .safety import GuardError

EXIT_CODES = {AWAITING_APPROVAL: 0, DEPLOYED: 0, GAVE_UP: 2, BUDGET_EXCEEDED: 3}


def _loop(args: argparse.Namespace) -> AgentLoop:
    repo = Path(args.repo).resolve()
    cfg_path = Path(args.config) if args.config else repo / "agentloop.toml"
    return AgentLoop(repo, Config.load(cfg_path))


def cmd_run(args: argparse.Namespace) -> int:
    state = _loop(args).run(args.request)
    print(f"run:     {state.run_id}")
    print(f"status:  {state.status}  (rounds: {state.rounds}, cost: ${state.cost_usd:.2f})")
    print(f"branch:  {state.branch}")
    if state.note:
        print(f"note:    {state.note}")
    if state.status == AWAITING_APPROVAL:
        print(f"PR:      {state.pr_url}")
        print(f"staging: {state.staging_url or '(not set)'}")
        print(f"\nReview it, then: agentloop approve {state.run_id} --repo {args.repo}")
    return EXIT_CODES.get(state.status, 1)


def cmd_status(args: argparse.Namespace) -> int:
    loop = _loop(args)
    states = [loop.load(args.run_id)] if args.run_id else loop.list_runs()
    for s in states:
        print(f"{s.run_id}  {s.status:<18} rounds={s.rounds}  {s.request[:60]}")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    loop = _loop(args)
    state = loop.approve(args.run_id, approver=args.by)
    print(f"approved by {state.approved_by} at {state.approved_at}")
    if args.no_deploy:
        print(f"deploy later with: agentloop deploy {args.run_id}")
        return 0
    return cmd_deploy(args, loop)


def cmd_deploy(args: argparse.Namespace, loop: AgentLoop | None = None) -> int:
    state = (loop or _loop(args)).deploy(args.run_id)
    print(f"status: {state.status}")
    if state.fix_pr_url:
        print(f"smoke checks failed; fix PR (not merged): {state.fix_pr_url}")
    if state.note:
        print(state.note)
    return EXIT_CODES.get(state.status, 1)


def cmd_rollback(args: argparse.Namespace) -> int:
    reverts, skipped = _loop(args).rollback(args.run_id)
    for sha in reverts:
        print(f"revert commit {sha[:12]}")
    for sha in skipped:
        print(f"skipped {sha[:12]} (not on this branch)")
    print("Rollback commits are local. Review them, then push and redeploy as usual.")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    loop = _loop(args)
    log = ActionLog(loop.runs_root / args.run_id / "actions.jsonl", args.run_id)
    for event in log.read():
        print(json.dumps(event))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentloop", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, func, help_: str, run_id: bool = True) -> argparse.ArgumentParser:  # noqa: ANN001
        sp = sub.add_parser(name, help=help_)
        if run_id:
            sp.add_argument("run_id")
        sp.add_argument("--repo", default=".", help="path to the git repo (default: .)")
        sp.add_argument("--config", help="config file (default: <repo>/agentloop.toml)")
        sp.set_defaults(func=func)
        return sp

    run = add("run", cmd_run, "plan, code and check a feature, then open a PR", run_id=False)
    run.add_argument("request", help="the feature request, in plain words")
    st = add("status", cmd_status, "show one run or all runs", run_id=False)
    st.add_argument("run_id", nargs="?")
    ap = add("approve", cmd_approve, "human approval; then deploy and smoke check")
    ap.add_argument("--by", help="name to record as the approver (default: $USER)")
    ap.add_argument("--no-deploy", action="store_true", help="record approval only")
    add("deploy", cmd_deploy, "deploy an approved run")
    add("rollback", cmd_rollback, "git revert every commit a run made")
    add("log", cmd_log, "print a run's action log")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (GuardError, FileNotFoundError, ValueError) as exc:
        print(f"agentloop: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
