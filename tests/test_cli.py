import json
import sys

from conftest import BAD, GOOD, PY, git

from agentloop.cli import main


def write_config(repo, tmp_path):
    script = tmp_path / "fake.json"
    script.write_text(json.dumps({"rounds": [BAD, GOOD]}))
    marker = tmp_path / "deployed.txt"
    cfg = tmp_path / "agentloop.toml"
    cfg.write_text(
        f"""
[loop]
max_rounds = 3

[coder]
kind = "fake"
fake_script = '{script}'

[checks]
test_command = '{sys.executable} -B check_calc.py'

[deploy]
command = '''{sys.executable} -c "open(r'{marker}', 'w').write('ok')"'''

[safety]
allowed_commands = ["git", "gh", "{PY}"]
"""
    )
    return cfg, marker


def test_cli_end_to_end(repo, tmp_path, capsys):
    cfg, marker = write_config(repo, tmp_path)
    common = ["--repo", str(repo), "--config", str(cfg)]

    assert main(["run", "add a multiply function", *common]) == 0
    out = capsys.readouterr().out
    run_id = out.split("run:")[1].split()[0]
    assert "awaiting_approval" in out

    assert main(["deploy", run_id, *common]) == 1  # blocked: not approved
    assert "approve" in capsys.readouterr().err
    assert not marker.exists()

    assert main(["approve", run_id, "--by", "reviewer", *common]) == 0
    assert marker.exists()

    assert main(["rollback", run_id, *common]) == 0
    assert "multiply" not in (repo / "calc.py").read_text()
    assert git(repo, "log", "-1", "--format=%s").startswith("Revert")
