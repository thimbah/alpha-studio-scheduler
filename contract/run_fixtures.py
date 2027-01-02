#!/usr/bin/env python3
"""Run the worker-response parser against every fixture.

Expected classification per fixture:
  success               -> result=success,              exit 0
  no_work               -> result=no_work,              exit 0
  failed/canceled/manual/campaign_error/cleanup_failed
                        -> result=tasks_need_attention, exit 1
  malformed/unknown_status/processed_mismatch/missing_job_id
                        -> result=contract_invalid,     exit 2

Also asserts that no server-provided text (the SECRET_SENTINEL strings
embedded in fixtures) ever reaches stdout/stderr — the parser output is
safe to print in a public repository workflow log.

Also audits the workflow itself: every `steps.worker.outputs.*` binding
must match a key the contract parser (or the worker step's own shell)
actually emits, so summary fields can never silently decay to `n/a`.
"""

import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARSER = HERE / "parse_worker_response.py"
FIXTURES = HERE / "fixtures"
WORKFLOW = HERE.parent / ".github" / "workflows" / "alpha-studio-worker.yml"
SENTINEL = "SECRET_SENTINEL_DO_NOT_PRINT"

# Keys emitted by the worker step's own shell, not by the contract parser.
SHELL_EMITTED_OUTPUTS = {"target_host", "worker_http_status", "started_at", "finished_at"}


def parser_output_keys():
    import parse_worker_response as parser

    return set(parser.ZERO_COUNTS) | {"contract_result", "result", "cleanup_state"}


def stale_workflow_outputs(path=WORKFLOW):
    """Return `steps.worker.outputs.<key>` references that the contract
    parser never emits (shell-emitted keys are allowed). Guards against
    summary/env bindings drifting from the parser's real output keys,
    which silently renders fields as `n/a` in the run summary."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ["<workflow file missing>"]
    referenced = set(re.findall(r"steps\.worker\.outputs\.([A-Za-z_]+)", text))
    return sorted(referenced - parser_output_keys() - SHELL_EMITTED_OUTPUTS)

EXPECTED = {
    "success.json": ("success", 0),
    "no_work.json": ("no_work", 0),
    "failed.json": ("tasks_need_attention", 1),
    "canceled.json": ("tasks_need_attention", 1),
    "manual.json": ("tasks_need_attention", 1),
    "campaign_error.json": ("tasks_need_attention", 1),
    "cleanup_failed.json": ("tasks_need_attention", 1),
    "malformed.json": ("contract_invalid", 2),
    "unknown_status.json": ("contract_invalid", 2),
    "processed_mismatch.json": ("contract_invalid", 2),
    "missing_job_id.json": ("contract_invalid", 2),
}

# Spot checks on parsed counts for the success fixture.
EXPECTED_COUNTS = {
    "success.json": {
        "contract_result": "valid",
        "outcome_succeeded": "1",
        "outcome_queued": "1",
        "outcome_failed": "0",
        "feeds_published": "1",
        "cleanup_state": "ran",
        "cleanup_deleted": "3",
    },
    "no_work.json": {
        "contract_result": "valid",
        "outcome_total": "0",
        "cleanup_state": "not_due",
        "cleanup_deleted": "0",
    },
    "failed.json": {
        "outcome_succeeded": "1",
        "outcome_failed": "1",
        "cleanup_state": "none",
    },
    "manual.json": {"outcome_needs_manual": "1"},
    "canceled.json": {"outcome_canceled": "1"},
    "campaign_error.json": {"campaigns_errors": "1"},
    "cleanup_failed.json": {"cleanup_state": "failed"},
    "unknown_status.json": {"contract_result": "invalid"},
}


def parse_kv(text):
    out = {}
    for line in text.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip()
    return out


def main():
    failures = []
    for name, (expected_result, expected_exit) in sorted(EXPECTED.items()):
        path = FIXTURES / name
        if not path.exists():
            failures.append(f"{name}: fixture missing")
            continue
        proc = subprocess.run(
            [sys.executable, str(PARSER), str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        combined = proc.stdout + proc.stderr
        values = parse_kv(proc.stdout)
        problems = []
        if proc.returncode != expected_exit:
            problems.append(f"exit {proc.returncode} != {expected_exit}")
        if values.get("result") != expected_result:
            problems.append(f"result {values.get('result')!r} != {expected_result!r}")
        for key, expected_value in EXPECTED_COUNTS.get(name, {}).items():
            if values.get(key) != expected_value:
                problems.append(f"{key}={values.get(key)!r} != {expected_value!r}")
        if SENTINEL in combined:
            problems.append("sentinel leaked into parser output")
        if problems:
            failures.append(f"{name}: " + "; ".join(problems))
        else:
            print(f"PASS {name} -> {expected_result} (exit {expected_exit})")

    stale = stale_workflow_outputs()
    if stale:
        failures.append(
            "workflow binds steps.worker.outputs to unknown keys: " + ", ".join(stale)
        )
    else:
        print(
            "PASS workflow outputs -> every steps.worker.outputs.* binding "
            "matches parser/shell keys"
        )

    if failures:
        print("\nFAILURES:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(f"\nAll {len(EXPECTED)} fixtures classify correctly; no sensitive text leaked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
