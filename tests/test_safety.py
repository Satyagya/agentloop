import pytest

from agentloop.actionlog import ActionLog
from agentloop.safety import (
    Budget,
    BudgetExceeded,
    CommandNotAllowed,
    ProtectedBranch,
    Runner,
    assert_not_protected,
    check_command,
)

ALLOWED = ["git", "gh", "pytest", "python*"]


@pytest.mark.parametrize(
    "argv",
    [
        ["pytest", "-q"],
        ["python3.11", "-m", "pytest"],
        ["/usr/bin/git", "status"],
        ["git", "push", "-u", "origin", "agentloop/x"],
        ["git", "revert", "--no-edit", "abc123"],
        ["gh", "pr", "create", "--title", "t"],
    ],
)
def test_allowed_commands(argv):
    check_command(argv, ALLOWED)


@pytest.mark.parametrize(
    "argv",
    [
        ["rm", "-rf", "/"],
        ["bash", "-c", "pytest"],
        ["curl", "https://example.com"],
        ["git", "push", "--force", "origin", "main"],
        ["git", "push", "-f"],
        ["git", "push", "origin", "+main"],
        ["git", "reset", "--hard", "HEAD~3"],
        ["git", "rebase", "-i", "main"],
        ["git", "commit", "--amend"],
        ["git", "merge", "agentloop/x"],
        ["gh", "pr", "merge", "12"],
        [],
    ],
)
def test_blocked_commands(argv):
    with pytest.raises(CommandNotAllowed):
        check_command(argv, ALLOWED)


def test_runner_logs_blocked_command(tmp_path):
    log = ActionLog(tmp_path / "a.jsonl", "r1")
    with pytest.raises(CommandNotAllowed):
        Runner(ALLOWED, log).run("rm -rf build", cwd=tmp_path)
    assert log.read()[0]["event"] == "command_blocked"


def test_runner_runs_and_logs(tmp_path):
    log = ActionLog(tmp_path / "a.jsonl", "r1")
    res = Runner(ALLOWED, log).run(["git", "--version"], cwd=tmp_path)
    assert res.ok
    entry = log.read()[0]
    assert entry["event"] == "command" and entry["returncode"] == 0 and entry["seq"] == 1


def test_protected_branch_guard():
    with pytest.raises(ProtectedBranch):
        assert_not_protected("main", ["main", "master"])
    assert_not_protected("agentloop/123", ["main", "master"])


def test_budget_cost_limit():
    b = Budget(max_minutes=10, max_cost_usd=1.0)
    b.add_cost(0.6)
    b.check()
    b.add_cost(0.6)
    with pytest.raises(BudgetExceeded):
        b.check()


def test_budget_time_limit():
    b = Budget(max_minutes=0, max_cost_usd=1.0)
    with pytest.raises(BudgetExceeded):
        b.check()
