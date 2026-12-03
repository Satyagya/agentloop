"""The sample project's test command. Exits non-zero on failure.

It also writes to logs/app.log the way a backend would, so the loop's
log watcher has something to read.
"""

import pathlib
import sys

import calc

log = pathlib.Path("logs/app.log")
log.parent.mkdir(exist_ok=True)

failures = []
if calc.add(2, 3) != 5:
    failures.append("add(2, 3) should be 5")
if not hasattr(calc, "multiply"):
    failures.append("calc.multiply is missing")
elif calc.multiply(3, 4) != 12:
    failures.append(f"multiply(3, 4) should be 12, got {calc.multiply(3, 4)}")

with log.open("a") as fh:
    for f in failures:
        fh.write(f"ERROR {f}\n")
    if not failures:
        fh.write("INFO all good\n")

print("\n".join(failures) or "ok")
sys.exit(1 if failures else 0)
