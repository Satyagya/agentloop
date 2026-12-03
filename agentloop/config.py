"""Configuration, loaded from a TOML file (default: agentloop.toml in the repo)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

DEFAULT_ALLOWED = ["git", "gh", "claude", "codex", "pytest", "python", "python3", "npm", "make"]


@dataclass
class LoopConfig:
    max_rounds: int = 5
    max_minutes: float = 60.0
    max_cost_usd: float = 10.0
    base_branch: str = "main"
    protected_branches: list[str] = field(default_factory=lambda: ["main", "master"])
    branch_prefix: str = "agentloop/"


@dataclass
class CoderConfig:
    kind: str = "claude"  # claude | codex | fake
    extra_args: list[str] = field(default_factory=list)
    timeout_seconds: int = 1800
    fake_script: str = ""  # JSON file for the fake coder (demos and tests)


@dataclass
class ChecksConfig:
    test_command: str = ""
    staging_deploy_command: str = ""
    log_files: list[str] = field(default_factory=list)
    error_patterns: list[str] = field(default_factory=lambda: ["ERROR", "Traceback", "panic:"])
    browser_url: str = ""
    browser_paths: list[str] = field(default_factory=lambda: ["/"])
    timeout_seconds: int = 900


@dataclass
class PRConfig:
    dry_run: bool = True
    remote: str = "origin"
    staging_url: str = ""


@dataclass
class DeployConfig:
    command: str = ""
    smoke_command: str = ""
    smoke_url: str = ""
    smoke_paths: list[str] = field(default_factory=lambda: ["/"])
    timeout_seconds: int = 1800


@dataclass
class SafetyConfig:
    allowed_commands: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED))


@dataclass
class Config:
    loop: LoopConfig = field(default_factory=LoopConfig)
    coder: CoderConfig = field(default_factory=CoderConfig)
    checks: ChecksConfig = field(default_factory=ChecksConfig)
    pr: PRConfig = field(default_factory=PRConfig)
    deploy: DeployConfig = field(default_factory=DeployConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Config:
        cfg = cls()
        for section in fields(cls):
            raw = data.get(section.name, {})
            target = getattr(cfg, section.name)
            known = {f.name for f in fields(target)}
            unknown = set(raw) - known
            if unknown:
                raise ValueError(f"unknown keys in [{section.name}]: {sorted(unknown)}")
            for key, value in raw.items():
                setattr(target, key, value)
        return cfg

    @classmethod
    def load(cls, path: Path | None) -> Config:
        if path is None or not path.exists():
            return cls()
        with path.open("rb") as fh:
            return cls.from_dict(tomllib.load(fh))
