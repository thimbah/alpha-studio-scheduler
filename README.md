# alpha-studio-scheduler

A minimal, public GitHub Actions scheduler that wakes the deployed Alpha Studio
service and invokes its existing protected background worker every five minutes.

This repository contains **no Alpha Studio application code**, no database
migrations, no environment files, and no credentials. It only schedules calls to
the already-deployed Alpha Studio worker, replacing the separate paid Render Cron
service.

---

## Purpose

Alpha Studio runs background work — scheduled publishing, campaigns, feeds,
account-deletion recovery, pending payments/refunds, referral-credit expiration,
cleanup, and other registered tasks — from a protected worker endpoint. When no
user is visiting the application, that worker still needs to be triggered.

This repository triggers exactly one endpoint:

```
POST /api/worker/tick?limit=5
```

The Alpha Studio application remains the single source of truth. No worker logic
is duplicated here.

---

## Architecture

```
GitHub Actions  (every 5 minutes, UTC, default branch)
      │
      ▼
GET  /api/health                 ← public, no secret; wakes a sleeping Render service
      │
      ▼
POST /api/worker/tick?limit=5    ← protected; requires the x-worker-secret header
      │
      ▼
Turso queue → existing Alpha Studio job processors
```

1. **Schedule** — `*/5 * * * *` on GitHub Actions, from the default branch.
2. **Health check** — `GET /api/health` confirms the service is awake and healthy
   (`ok === true`, `data.status === "ok"`) before any protected call. It retries
   within a bounded ~2-minute readiness window.
3. **Worker tick** — exactly one authenticated `POST /api/worker/tick?limit=5`.
4. **Application** — the existing worker claims due jobs and processes them using
   its existing leases, locks, and idempotency safeguards.

---

## Configuration

### Repository variable (not a secret)

`ALPHA_STUDIO_BASE_URL` — the HTTPS origin of the deployed Alpha Studio Web
Service:

```
https://flowcasthub.com
```

The workflow enforces:

- the scheme must be `https`;
- no credentials, path, query string, or fragment;
- the hostname must be in the trusted allowlist.

Hostname matching is **exact only** — there is no subdomain or wildcard trust,
so the worker secret can never be sent to an unrelated host that merely shares
a domain suffix. The default allowlist (when the variable is unset) contains
only the canonical production host `flowcasthub.com`. Set
`ALPHA_STUDIO_ALLOWED_HOSTNAMES` to the exact production hostname (or a
comma-separated list of exact hostnames) whenever the canonical domain is not
the target — for example when falling back to the deployed Render hostname:

```
ALPHA_STUDIO_ALLOWED_HOSTNAMES=flowcasthub.com,alpha-studio.onrender.com
```

The base URL hostname must be in this allowlist, and URL validation runs before
any request is sent.

### Repository secret

`ALPHA_STUDIO_WORKER_SECRET` — must be **identical** to the `WORKER_SECRET`
environment variable in the Alpha Studio Render Web Service.

### Add them

GitHub → **Settings** → **Secrets and variables** → **Actions**

| Name | Tab | Type |
|---|---|---|
| `ALPHA_STUDIO_BASE_URL` | Variables | repository variable |
| `ALPHA_STUDIO_ALLOWED_HOSTNAMES` | Variables | repository variable (optional) |
| `ALPHA_STUDIO_WORKER_SECRET` | Secrets | repository secret |

> The worker secret exists only in GitHub encrypted secrets and in the protected
> Render environment. It is never stored in this repository, in the workflow
> file, in commit messages, in URLs, or in logs.

### Fail closed

If either value is missing, or the URL is invalid, the workflow fails **before**
making any request. It never calls the protected endpoint without
authentication.

---

## Worker response contract

The application worker (`POST /api/worker/tick`) is the source of truth. Its
`200` response looks like:

```json
{
  "ok": true,
  "data": {
    "processed": 2,
    "outcomes": [{"jobId": 101, "status": "succeeded", "message": "..."}],
    "cleanup": {"ran": true, "rateLimits": {"deleted": 3}},
    "campaigns": [{"published": true, "error": null}],
    "feeds": [{"published": true, "error": null}],
    "deletions": [{"deleted": true}]
  }
}
```

`contract/parse_worker_response.py` (run by the workflow, tested by
`contract/run_fixtures.py`) validates that exact shape — including
`processed == len(outcomes)`, a `jobId` on every outcome, and only the
statuses the application emits (`succeeded`, `failed`, `needs_manual`,
`queued`, `processing`; `canceled` is also treated defensively as a failure).

Classification policy:

| Classification | Workflow result | Meaning |
|---|---|---|
| `success` | pass | Valid response; work completed or still in-flight (`queued`/`processing` reported separately). |
| `no_work` | pass | Valid response; nothing was due. |
| `tasks_need_attention` | **fail** | HTTP 200, but at least one operation failed / was canceled / needs manual review, a campaign or feed errored, or cleanup failed. |
| `contract_invalid` | **fail** | Malformed body, unknown outcome status, missing fields, or `processed` mismatch. Results cannot be trusted. |

The workflow never treats HTTP 200 alone as success, never prints
server-provided text (public repository), and never retries the worker POST:
the next scheduled tick recovers due work through the application's existing
leases/idempotency.

Run the contract fixtures locally (no network, no secrets):

```
python3 contract/run_fixtures.py
```

The same command also audits the workflow: every `steps.worker.outputs.*`
binding must match a key the parser (or the worker step's shell) actually
emits, so summary fields can never silently decay to `n/a`.

---

## Manual testing

### Run it by hand

GitHub → **Actions** → **Alpha Studio Worker Scheduler** → **Run workflow** →
**Run workflow**.

### Read the logs

Open the run → the `Schedule Alpha Studio worker tick` job. Each step prints a
sanitized message, and the final `Execution summary` step prints one line with:
run ID, UTC timestamps, health result, worker HTTP status, duration, processed
task count, and reported failures. The same line is added to the run summary.

### Identify problems

| Log message | Meaning |
|---|---|
| `ALPHA_STUDIO_BASE_URL is not configured` | Repository variable missing. |
| `... is not in the trusted allowlist` | Custom domain not added to `ALPHA_STUDIO_ALLOWED_HOSTNAMES`. |
| `URL scheme must be https` | Base URL is not HTTPS. |
| `did not become healthy within the readiness window` | Render service down or still waking. |
| `Worker returned HTTP 401` | `ALPHA_STUDIO_WORKER_SECRET` does not match Render's `WORKER_SECRET`. |
| `Worker returned HTTP 503` / `5xx` | Application or dependency outage. |
| `Worker response did not report ok=true` | Unexpected response shape. |
| `Worker response failed contract validation` | Response shape/statuses do not match the contract in `contract/` (see classification above). |
| `individual operations need attention` | Worker ran, but some operations failed / need manual review / cleanup failed (see summary counts). |
| `Worker POST outcome is uncertain` | Timeout/connection failure. Not retried; the next scheduled run recovers due work. |

### Rotate `WORKER_SECRET`

1. Generate a new secret value.
2. Set `WORKER_SECRET` in the Alpha Studio Render Web Service and redeploy.
3. Update `ALPHA_STUDIO_WORKER_SECRET` in this repository's Actions secrets.
4. Run the workflow manually and confirm HTTP `200` with `ok: true`.

### Re-enable a disabled schedule

GitHub may automatically disable scheduled workflows on public repositories after
long inactivity. If the schedule stops:

GitHub → **Actions** → **Alpha Studio Worker Scheduler** → **⋯** → **Enable
workflow**.

### Schedule reliability

GitHub runs `schedule` events on a best-effort basis and throttles ticks that
land on the busy round-minute slots (`:00`, `:05`, …). Instead of a single
`*/5` line, this workflow declares three independent 15-minute lines staggered
by 5 minutes (`3-59/15`, `8-59/15`, `13-59/15`), which union to the same steady
every-five-minutes cadence (`3, 8, 13, 18, …`) while staying in low-traffic
minute slots and adding triple redundancy against dropped events. Missed or
delayed ticks never lose work: the worker is due-based and idempotent, so the
next successful tick recovers it.

---

## Security

- `permissions: contents: read` — no write access.
- Triggers are limited to `schedule` and `workflow_dispatch`. No `pull_request`,
  `pull_request_target`, `issue_comment`, or other untrusted events.
- A single pinned third-party action (`actions/checkout@v7`) checks out the
  contract parser; all logic runs on preinstalled runner tools
  (`bash`, `curl`, `jq`, `python3`).
- No shell tracing, no header dumps, no raw responses, no secret output.
- Concurrency group `alpha-studio-worker-production` with
  `cancel-in-progress: false` prevents overlapping scheduler jobs.
- A timed-out worker POST is **never blindly retried**; the next scheduled run
  recovers due work through the application's existing leases and idempotency.
- Data integrity is protected by Alpha Studio's existing Turso leases, resource
  locks, job claiming, and deletion safeguards — not by this scheduler.

Maintainers should also restrict repository write access to trusted people and
enable branch protection on the default branch.

---

## Operational limitations

- GitHub scheduled workflows use **UTC** and run from the **default branch**.
- GitHub scheduling is **best-effort**: events can be delayed by minutes or
  occasionally dropped. `*/5 * * * *` is not a per-second SLA.
- Render Free instances may cold-start; the health check retries within a bounded
  ~2-minute window before failing.
- The worker call uses a bounded timeout below the route's declared
  `maxDuration = 300`.
- A missed invocation does not lose work: the next successful tick picks up all
  still-due eligible jobs.
- A successful tick is **not** the same as every post being published. Individual
  jobs can fail for application-level reasons (invalid account credentials,
  provider rate limits, permissions). Those remain subject to Alpha Studio's
  existing retry and failure policies.
- Keep this repository maintained; GitHub may disable schedules on inactive public
  repositories.

---

## Repository contents

```
.github/workflows/alpha-studio-worker.yml   # the scheduler
contract/parse_worker_response.py            # response-contract parser (single source)
contract/run_fixtures.py                     # fixture tests + workflow output audit
contract/fixtures/*.json                     # response fixtures (success/no-work/failures/invalid)
docs/external-trigger.md                     # optional: strict-cadence external dispatcher guide
README.md                                    # this file
.gitignore                                   # local ignore rules
```
