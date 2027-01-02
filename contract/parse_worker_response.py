#!/usr/bin/env python3
"""Parse and classify an Alpha Studio worker-tick response.

Input: the JSON body of POST /api/worker/tick (already known to have
HTTP 200 from the calling workflow step). This script is the single
source of truth for the response contract shared with the application:

    {"ok": true, "data": {
        "processed": <int, equals len(outcomes)>,
        "outcomes": [{"jobId": ..., "status": "...", ...}, ...],
        "cleanup": null | {"ran": bool, ..., "rateLimits": {"deleted": int},
                            "error"?: "cleanup_failed"},
        "campaigns": [{"published": bool, "error": str|null, ...}, ...],
        "feeds":     [{"published": bool, "error": str|null, ...}, ...],
        "deletions": [{"deleted": bool, ...}, ...],
        ...
    }}

Supported outcome statuses are exactly those emitted by the application
(`runWorkerTick`): succeeded, failed, needs_manual, queued, processing.
`canceled` is treated defensively as a failure-class outcome even though
the current route does not emit it.

Classification policy:
  - contract_invalid (exit 2): malformed JSON, ok != true, missing/invalid
    data.outcomes, an outcome without jobId/status, an unknown status,
    processed != len(outcomes), or a wrong campaigns/feeds/deletions shape.
  - tasks_need_attention (exit 1): any failed/canceled/needs_manual
    outcome, any campaign/feed error, or a cleanup failure. HTTP 200 is
    NEVER treated as success when individual operations failed.
  - no_work (exit 0): zero outcomes and zero campaigns/feeds/deletions.
  - success (exit 0): otherwise. queued/processing outcomes are in-flight
    work reported in the counts, not failures. Pending deletions are a
    staged, multi-tick state by design and are reported, not failed.

Output: sanitized `key=value` lines on stdout (counts/classification only).
No server-provided text, identifiers, messages or payloads are printed,
so the output is safe for a public repository workflow log.

Exit codes: 0 = success/no_work, 1 = tasks_need_attention, 2 = contract_invalid.
"""

import json
import sys

ALLOWED_STATUSES = {
    "succeeded",
    "failed",
    "canceled",  # defensive: current route never emits it
    "needs_manual",
    "queued",
    "processing",
}

ZERO_COUNTS = {
    "processed": 0,
    "outcome_total": 0,
    "outcome_succeeded": 0,
    "outcome_failed": 0,
    "outcome_canceled": 0,
    "outcome_needs_manual": 0,
    "outcome_queued": 0,
    "outcome_processing": 0,
    "campaigns_total": 0,
    "campaigns_published": 0,
    "campaigns_errors": 0,
    "feeds_total": 0,
    "feeds_published": 0,
    "feeds_errors": 0,
    "deletions_total": 0,
    "deletions_done": 0,
    "deletions_pending": 0,
    "cleanup_deleted": "not reported",
}


def emit(result, contract_result, counts, extra=None):
    values = dict(ZERO_COUNTS)
    values.update(counts)
    lines = [
        f"contract_result={contract_result}",
        f"result={result}",
    ]
    for key in sorted(values):
        lines.append(f"{key}={values[key]}")
    for key, value in (extra or {}).items():
        lines.append(f"{key}={value}")
    sys.stdout.write("\n".join(lines) + "\n")


def invalid(reason):
    # reason is a fixed internal code — never echo response content.
    sys.stderr.write(f"contract_invalid: {reason}\n")
    emit("contract_invalid", "invalid", {}, {"cleanup_state": "unknown"})
    return 2


def is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def count_errors(items):
    return sum(1 for it in items if isinstance(it, dict) and it.get("error") not in (None, ""))


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("usage: parse_worker_response.py <response.json>\n")
        return 2
    try:
        with open(argv[1], "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except Exception:
        return invalid("unparsable_json")

    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return invalid("ok_not_true")
    data = payload.get("data")
    if not isinstance(data, dict):
        return invalid("missing_data")

    outcomes = data.get("outcomes")
    if not isinstance(outcomes, list):
        return invalid("missing_outcomes_array")

    processed = data.get("processed")
    if not is_int(processed) or processed != len(outcomes):
        return invalid("processed_mismatch")

    counts = {"processed": processed, "outcome_total": len(outcomes)}
    for item in outcomes:
        if not isinstance(item, dict):
            return invalid("outcome_not_object")
        job_id = item.get("jobId")
        if job_id is None or (isinstance(job_id, str) and not job_id.strip()):
            return invalid("outcome_missing_job_id")
        status = item.get("status")
        if status not in ALLOWED_STATUSES:
            return invalid("unknown_outcome_status")
        counts[f"outcome_{status}"] = counts.get(f"outcome_{status}", 0) + 1

    arrays = {}
    for name in ("campaigns", "feeds", "deletions"):
        value = data.get(name)
        if value is None:
            value = []
        if not isinstance(value, list) or any(not isinstance(x, dict) for x in value):
            return invalid(f"{name}_shape")
        arrays[name] = value

    campaigns = arrays["campaigns"]
    feeds = arrays["feeds"]
    deletions = arrays["deletions"]

    counts["campaigns_total"] = len(campaigns)
    counts["campaigns_published"] = sum(1 for c in campaigns if c.get("published") is True)
    counts["campaigns_errors"] = count_errors(campaigns)
    counts["feeds_total"] = len(feeds)
    counts["feeds_published"] = sum(1 for f in feeds if f.get("published") is True)
    counts["feeds_errors"] = count_errors(feeds)
    counts["deletions_total"] = len(deletions)
    counts["deletions_done"] = sum(1 for d in deletions if d.get("deleted") is True)
    counts["deletions_pending"] = len(deletions) - counts["deletions_done"]

    cleanup = data.get("cleanup")
    cleanup_state = "none"
    cleanup_failed = False
    if cleanup is None:
        cleanup_state = "none"
    elif isinstance(cleanup, dict):
        if cleanup.get("error"):
            cleanup_state = "failed"
            cleanup_failed = True
        elif cleanup.get("ran") is True:
            cleanup_state = "ran"
        else:
            cleanup_state = "not_due"
        rate_limits = cleanup.get("rateLimits")
        if isinstance(rate_limits, dict) and is_int(rate_limits.get("deleted")):
            counts["cleanup_deleted"] = rate_limits["deleted"]
    else:
        return invalid("cleanup_shape")

    needs_attention = (
        counts.get("outcome_failed", 0) > 0
        or counts.get("outcome_canceled", 0) > 0
        or counts.get("outcome_needs_manual", 0) > 0
        or counts["campaigns_errors"] > 0
        or counts["feeds_errors"] > 0
        or cleanup_failed
    )

    if needs_attention:
        emit("tasks_need_attention", "valid", counts, {"cleanup_state": cleanup_state})
        return 1

    no_work = (
        len(outcomes) == 0
        and len(campaigns) == 0
        and len(feeds) == 0
        and len(deletions) == 0
    )
    emit("no_work" if no_work else "success", "valid", counts, {"cleanup_state": cleanup_state})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
