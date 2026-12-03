#!/usr/bin/env bash
# Offline demo: runs the whole loop against the sample project with a scripted
# coder. No API key, no network, nothing pushed. Run from the repo root after
# `pip install -e .`.
set -euo pipefail

work="$(mktemp -d)"
cp -R tests/fixtures/sample_project "$work/app"
cd "$work/app"
git init -q -b main
git config user.name "demo"
git config user.email "demo@example.com"
git add -A && git commit -qm "initial"

py="$(command -v python3)"
cat > "$work/fake.json" <<'JSON'
{"rounds": [
  {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return a + b\n"},
  {"calc.py": "def add(a, b):\n    return a + b\n\n\ndef multiply(a, b):\n    return a * b\n"}
]}
JSON
cat > "$work/agentloop.toml" <<TOML
[coder]
kind = "fake"
fake_script = "$work/fake.json"

[checks]
test_command = "$py -B check_calc.py"
log_files = ["logs/app.log"]

[pr]
staging_url = "https://staging.example.test"

[deploy]
command = "$py -c 'print(\"deploying\")'"
smoke_command = "$py -B check_calc.py"

[safety]
allowed_commands = ["git", "gh", "python*"]
TOML

cfg=(--repo . --config "$work/agentloop.toml")
agentloop run "add a multiply function" "${cfg[@]}" | tee "$work/run.txt"
run_id="$(awk '/^run:/ {print $2}' "$work/run.txt")"

echo; echo "--- deploy without approval (should be refused) ---"
agentloop deploy "$run_id" "${cfg[@]}" || true

echo; echo "--- approve, deploy, smoke ---"
agentloop approve "$run_id" --by demo "${cfg[@]}"

echo; echo "--- rollback ---"
agentloop rollback "$run_id" "${cfg[@]}"
git log --oneline
