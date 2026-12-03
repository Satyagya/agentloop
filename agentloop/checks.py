"""Checks run after each coding round: tests, backend log errors, browser QA."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin

from .safety import Runner


@dataclass
class CheckResult:
    name: str
    ok: bool
    details: str = ""

    def as_feedback(self) -> str:
        return f"[{self.name}]\n{self.details}".strip()


def run_command_check(
    name: str, cmd: str, runner: Runner, repo: Path, timeout: float
) -> CheckResult:
    res = runner.run(cmd, cwd=repo, timeout=timeout)
    if res.ok:
        return CheckResult(name, True)
    return CheckResult(name, False, f"`{cmd}` exited {res.returncode}\n{res.tail()}")


class LogWatcher:
    """Collects new error lines from backend log files.

    `mark()` remembers where each file ends; `collect()` reads only what was
    written after that, so errors from earlier rounds are not reported twice.
    """

    def __init__(self, repo: Path, files: list[str], patterns: list[str]) -> None:
        self.paths = [p if Path(p).is_absolute() else repo / p for p in map(Path, files)]
        self.regex = re.compile("|".join(re.escape(p) for p in patterns)) if patterns else None
        self.offsets: dict[Path, int] = {}

    def mark(self) -> None:
        self.offsets = {p: p.stat().st_size if p.exists() else 0 for p in self.paths}

    def collect(self, max_lines: int = 50) -> CheckResult:
        if not self.paths or self.regex is None:
            return CheckResult("backend-logs", True)
        hits: list[str] = []
        for path in self.paths:
            if not path.exists():
                continue
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                start = self.offsets.get(path, 0)
                if path.stat().st_size < start:  # rotated or truncated
                    start = 0
                fh.seek(start)
                for line in fh:
                    if self.regex.search(line):
                        hits.append(f"{path.name}: {line.rstrip()}")
        if not hits:
            return CheckResult("backend-logs", True)
        shown = hits[:max_lines]
        more = f"\n... and {len(hits) - len(shown)} more" if len(hits) > len(shown) else ""
        return CheckResult("backend-logs", False, "\n".join(shown) + more)


def browser_check(base_url: str, paths: list[str], name: str = "browser") -> CheckResult:
    """Open each page in headless Chromium and collect console errors and failed requests.

    Needs the optional extra: pip install 'agentloop[browser]' && playwright install chromium
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return CheckResult(
            name, False, "playwright is not installed: pip install 'agentloop[browser]'"
        )

    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()

        def on_console(msg):  # noqa: ANN001
            if msg.type == "error":
                problems.append(f"console error: {msg.text}")

        def on_response(resp):  # noqa: ANN001
            if resp.status >= 500:
                problems.append(f"HTTP {resp.status}: {resp.request.method} {resp.url}")

        page.on("console", on_console)
        page.on("pageerror", lambda exc: problems.append(f"page error: {exc}"))
        page.on(
            "requestfailed",
            lambda req: problems.append(f"request failed: {req.method} {req.url} {req.failure}"),
        )
        page.on("response", on_response)
        for path in paths:
            url = urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))
            try:
                resp = page.goto(url, wait_until="networkidle", timeout=30_000)
                if resp is not None and resp.status >= 400:
                    problems.append(f"HTTP {resp.status} on page load: {url}")
            except Exception as exc:  # noqa: BLE001 - any navigation failure is a finding
                problems.append(f"could not load {url}: {exc}")
        browser.close()

    if problems:
        return CheckResult(name, False, "\n".join(dict.fromkeys(problems)))
    return CheckResult(name, True)
