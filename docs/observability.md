# Connection tests and local activity

Local diagnostics and live connection tests are separate actions. Diagnostics
check prerequisites without contacting a provider. A connection test sends one
bounded, fixed no-tool inference request to the exact saved route and model.
It does not sign in, retry with another provider, change Crew settings or test
all tools/hooks/session behavior. An API request may consume account credits.
There is no promise that a CLI request has a small token footprint.

In the dashboard choose **Test connection** and confirm the real request. The
server requires the owner session, same origin and CSRF token. A saved Vault
reference is resolved inside the detected Crew interpreter; its value never
returns to the dashboard or enters process arguments. Without a Vault reference,
an official CLI login or environment credential can be tested without a Crew
bootstrap. No credential is issued or imported by the test.

The CLI exposes the same operation:

```sh
crew-unified test --route codex-login/auto --confirm --json
crew-unified test --route openai-api/your-model-id --confirm --json
```

`--confirm` is required. `--home` optionally records safe metadata under a chosen
Crew home. Results contain a status, fixed error category and next action,
elapsed model-request time, timestamp and usage when reported. Provider output,
raw error bodies, prompts, credentials and request headers are never included.
A successful response proves this request worked; it does not certify the full
Crew integration or another account/model. Editing a connection invalidates its
previous test badge while retaining the historical record.

## Activity and usage

Provider construction wraps the common `generate` boundary, so actual runtime
inference and explicit tests can record metadata. Activity is local to the Crew
home at `auth-store-staging/crew-unified-dashboard/activity.json`, with the same
owner-only POSIX/Windows DACL protections as dashboard profiles. A cross-process
lock and atomic replace serialize writes. At most 200 records and 256 KiB are
retained; summaries describe retained records, not lifetime billing totals.

Records contain only route, sanitized model ID, success/error code, fixed message,
request duration, timestamp, optional connection ID and actual reported usage.
There are no prompts, model outputs, API keys, full exception messages or URLs.
`CREW_UNIFIED_ACTIVITY=0` disables automatic runtime collection. A test with an
explicit `--home` or dashboard action still records its own requested verdict.
Local record-write failure never causes an inference retry or provider switch;
connection-test results flag `activity_saved: false` when storage failed.

Input/output/total tokens remain unknown when unavailable. If both input and
output counts are reported but total is absent, their arithmetic sum is labeled
`total_tokens_derived: true`. No dollar price or cost estimate is invented.
Mixed summaries include `usage_known_requests` so missing usage is not presented
as zero consumption. Provider token accounting can differ, and these counts do
not replace the provider's bill or quota screen.

Failure categories distinguish missing authentication, organization/access denial,
quota/rate limits, unavailable models, incompatible CLI contracts, connectivity,
timeout and other provider errors. Structured provider error codes take priority;
generic advice mentioning quota is not evidence that quota was exhausted.

## Verification boundary

Tests use fake providers, synthetic Vault resolution and temporary homes. They
cover explicit consent, one-call behavior, timeout, no secret/output persistence,
retention, partial/unknown usage, runtime instrumentation, selected Vault binding,
owner-only endpoints and invalidation after connection edits. Any actual account
results belong in the separate live acceptance report.
