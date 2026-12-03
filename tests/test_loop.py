import sys

import pytest
from conftest import BAD, GOOD, git

from agentloop.actionlog import ActionLog
from agentloop.coders import FakeCoder
from agentloop.config import Config
from agentloop.loop import (
    AWAITING_APPROVAL,
    BUDGET_EXCEEDED,
    DEPLOYED,
    FIX_PROPOSED,
    GAVE_UP,
    ROLLED_BACK,
    AgentLoop,
    ApprovalRequired,
)
from agentloop.safety import GuardError


def events(loop, state):
    return ActionLog(loop.runs_root / state.run_id / "actions.jsonl", state.run_id).read()


def test_fix_loop_converges(repo, cfg):
    coder = FakeCoder([BAD, GOOD])
    loop = AgentLoop(repo, cfg, coder=coder)
    state = loop.run("add a multiply function")

    assert state.status == AWAITING_APPROVAL
    assert state.rounds == 2
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == state.branch
    # Round 2 got round 1's failures from both the test command and the backend log.
    feedback = "\n".join(coder.tasks[1].failures)
    assert "multiply(3, 4) should be 12" in feedback
    assert "[backend-logs]" in feedback
    log = events(loop, state)
    assert [e["event"] for e in log].count("commit") == 2
    assert any(e["event"] == "pr_dry_run" for e in log)
    assert state.pr_url.startswith("(dry run)")


def test_gives_up_after_max_rounds(repo, cfg):
    coder = FakeCoder([BAD])
    state = AgentLoop(repo, cfg, coder=coder).run("add a multiply function")

    assert state.status == GAVE_UP
    assert state.rounds == cfg.loop.max_rounds == 3
    assert len(coder.tasks) == 3
    assert state.pr_url == ""


def test_budget_stops_the_run(repo, cfg):
    cfg.loop.max_cost_usd = 0.5
    coder = FakeCoder([BAD], cost_per_call=0.3)
    state = AgentLoop(repo, cfg, coder=coder).run("add a multiply function")

    assert state.status == BUDGET_EXCEEDED
    assert len(coder.tasks) == 2  # third round never starts
    assert "cost budget" in state.note


def test_approval_gate_blocks_deploy(repo, cfg, tmp_path):
    loop = AgentLoop(repo, cfg, coder=FakeCoder([GOOD]))
    state = loop.run("add a multiply function")

    with pytest.raises(ApprovalRequired):
        loop.deploy(state.run_id)
    assert not (tmp_path / "deployed.txt").exists()
    assert any(e["event"] == "deploy_blocked" for e in events(loop, state))

    loop.approve(state.run_id, approver="reviewer")
    state = loop.deploy(state.run_id)
    assert state.status == DEPLOYED
    assert (tmp_path / "deployed.txt").read_text() == "ok"


def test_cannot_approve_a_failed_run(repo, cfg):
    loop = AgentLoop(repo, cfg, coder=FakeCoder([BAD]))
    state = loop.run("add a multiply function")
    with pytest.raises(GuardError):
        loop.approve(state.run_id)


def test_failed_smoke_proposes_fix_pr_without_merging(repo, cfg):
    # Checks pass on the branch, but the smoke check fails after deploy.
    cfg.deploy.smoke_command = (
        f"{sys.executable} -c \"import sys; sys.exit('smoke: /health returned 500')\""
    )
    coder = FakeCoder([GOOD])
    loop = AgentLoop(repo, cfg, coder=coder)
    state = loop.run("add a multiply function")
    loop.approve(state.run_id, approver="reviewer")
    state = loop.deploy(state.run_id)

    assert state.status == FIX_PROPOSED
    assert state.fix_pr_url.startswith("(dry run)")
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == state.fix_branch
    assert "smoke: /health returned 500" in "\n".join(coder.tasks[-1].failures)
    names = [e["event"] for e in events(loop, state)]
    assert "fix_proposed" in names
    assert not any("merge" in " ".join(e.get("argv", [])) for e in events(loop, state))


def test_rollback_reverts_run_commits(repo, cfg):
    original = (repo / "calc.py").read_text()
    loop = AgentLoop(repo, cfg, coder=FakeCoder([BAD, GOOD]))
    state = loop.run("add a multiply function")
    run_commits = ActionLog(loop.runs_root / state.run_id / "actions.jsonl", state.run_id).commits()
    assert (repo / "calc.py").read_text() != original

    reverts, skipped = loop.rollback(state.run_id)

    assert len(reverts) == 2 and skipped == []
    assert (repo / "calc.py").read_text() == original
    # History is kept: the run's commits are still there, followed by the reverts.
    history = git(repo, "log", "--format=%H").splitlines()
    assert all(sha in history for sha in run_commits)
    assert history[:2] == list(reversed(reverts))
    assert loop.load(state.run_id).status == ROLLED_BACK


def test_refuses_dirty_tree(repo, cfg):
    (repo / "calc.py").write_text("# local edit\n")
    with pytest.raises(GuardError):
        AgentLoop(repo, cfg, coder=FakeCoder([GOOD])).run("anything")


def test_disallowed_test_command_fails_closed(repo, cfg):
    cfg.checks.test_command = "bash -c 'rm -rf /'"
    coder = FakeCoder([GOOD])
    with pytest.raises(GuardError):
        AgentLoop(repo, cfg, coder=coder).run("add a multiply function")
    assert coder.tasks == []  # refused before any code was written
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_config_rejects_unknown_keys():
    with pytest.raises(ValueError):
        Config.from_dict({"loop": {"max_round": 3}})
