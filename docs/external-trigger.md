# Optional: external trigger for a strict five-minute cadence

The repository's own `schedule` triggers are best-effort: GitHub may delay or
drop ticks, and it auto-disables schedules on public repositories after 60
days without a commit. The staggered cron lines in the workflow mitigate this;
the **Actions → ⋯ → Enable workflow** button recovers an auto-disabled schedule
in one click.

For deployments that need a hard five-minute cadence regardless, this guide
describes an **optional** external layer. The external service is only a
"button presser": it never talks to the Alpha Studio worker, never sees any
application secret, and all validation and classification logic stays inside
this repository.

## Option A — cron service + fine-grained PAT

1. Create a fine-grained personal access token
   (Settings → Developer settings → Personal access tokens → Fine-grained):
   - Repository access: **only** `thimbah/alpha-studio-scheduler`;
   - Repository permissions: **Actions → Read and write** — nothing else;
   - Short expiry (30–90 days) and rotate it on schedule.
2. In a cron service (for example cron-job.org), every 5 minutes:

   ```
   POST https://api.github.com/repos/thimbah/alpha-studio-scheduler/actions/workflows/alpha-studio-worker.yml/dispatches
   Authorization: Bearer <token>
   Accept: application/vnd.github+json
   X-GitHub-Api-Version: 2022-11-28

   {"ref": "main"}
   ```

3. Rules: the token lives only in the cron service's secret store — never in
   this repository, never in chat or logs. Revoke it immediately if leaked.
   `workflow_dispatch` keeps working even when the schedule is auto-disabled.

Troubleshooting: HTTP `401` = bad token; `403` = missing Actions permission;
`404` = the token's repository access does not include this repository.

## Option B — hardened: keep the token out of the cron service

Store the token in a tiny proxy (for example a free Cloudflare Worker) as an
encrypted secret and point the cron service at a random proxy URL. The cron
service then holds a revocable URL instead of a credential, and the proxy
signs the GitHub call.

## Option C — gold standard: GitHub App

A private GitHub App installed only on this repository, with Actions: write,
mints installation tokens that auto-expire after at most one hour — no
long-lived secret exists anywhere outside GitHub. Requires a small signing
endpoint (the Option B proxy can host it). Recommended once the setup grows.

## What an external trigger does not change

It bypasses schedule throttling and the 60-day schedule auto-disable, but the
workflow still validates every worker response against the contract, never
prints server-provided text, and never retries the POST — the application's
own leases and idempotency recover due work.
