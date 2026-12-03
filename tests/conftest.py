import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentloop.config import Config

FIXTURE = Path(__file__).parent / "fixtures" / "sample_project"
PY = Path(sys.executable).name

GOOD = {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return a * b\n"}
BAD = {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return a + b\n"}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the sample project as a fresh git repo on main."""
    dest = tmp_path / "sample"
    shutil.copytree(FIXTURE, dest, ignore=shutil.ignore_patterns("__pycache__", "logs"))
    git(dest, "init", "-q", "-b", "main")
    git(dest, "config", "user.name", "Test")
    git(dest, "config", "user.email", "test@example.com")
    git(dest, "config", "commit.gpgsign", "false")
    git(dest, "add", "-A")
    git(dest, "commit", "-q", "-m", "initial")
    return dest


@pytest.fixture
def cfg(tmp_path: Path) -> Config:
    marker = tmp_path / "deployed.txt"
    return Config.from_dict(
        {
            "loop": {"max_rounds": 3, "max_minutes": 5, "max_cost_usd": 1.0},
            "coder": {"kind": "fake"},
            "checks": {
                "test_command": f"{sys.executable} -B check_calc.py",
                "log_files": ["logs/app.log"],
            },
            "pr": {"dry_run": True, "staging_url": "https://staging.example.test/"},
            "deploy": {
                "command": f"{sys.executable} -c \"open(r'{marker}', 'w').write('ok')\"",
                "smoke_command": f"{sys.executable} -B check_calc.py",
            },
            "safety": {"allowed_commands": ["git", "gh", PY]},
        }
    )
