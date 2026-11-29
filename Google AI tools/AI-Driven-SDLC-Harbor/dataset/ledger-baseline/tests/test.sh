#!/bin/bash
set -u
mkdir -p /logs/verifier
python3 - <<'PY'
import json, subprocess, sys, xml.etree.ElementTree as ET
from pathlib import Path

junit_path = Path("/logs/verifier/junit.xml")
r = subprocess.run(
    [
        sys.executable, "-m", "pytest", "/tests/test_state.py",
        "-v", "--tb=short", f"--junitxml={junit_path}",
    ],
    capture_output=True, text=True,
)
print(r.stdout)
if r.stderr:
    print(r.stderr, file=sys.stderr)

checks = {}
if junit_path.exists():
    tree = ET.parse(junit_path)
    for tc in tree.findall(".//testcase"):
        name = tc.attrib["name"]
        failed = (
            tc.find("failure") is not None
            or tc.find("error") is not None
            or tc.find("skipped") is not None
        )
        checks[name] = 0 if failed else 1

total = 10
passed = sum(checks.values())
core_passed = sum(v for k, v in checks.items() if k.startswith("test_core_"))
contract_passed = sum(v for k, v in checks.items() if k.startswith("test_contract_"))
reward = round(passed / total, 4)

Path("/logs/verifier/reward.txt").write_text(f"{reward}\n")
Path("/logs/verifier/checks.json").write_text(json.dumps({
    "passed": passed,
    "total": total,
    "core_passed": core_passed,
    "core_total": 4,
    "contract_passed": contract_passed,
    "contract_total": 6,
    "reward": reward,
    "checks": checks,
}, indent=2) + "\n")
print(f"REWARD={reward} ({passed}/{total}: core={core_passed}/4, contract={contract_passed}/6)")
PY
