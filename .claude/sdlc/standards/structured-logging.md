# Structured Logging Standard

Every change an SDLC skill makes to an application must leave that code **observable**: it emits structured, machine-parseable log events that a log pipeline (OpenTelemetry Collector, Vector, Fluent Bit, Datadog, Grafana Loki, Honeycomb, …) can index, filter, correlate and alert on without regex parsing.

This file is the single source of truth. Stages `01`, `03`, `04`, `05` and `06` apply it; they do not restate it. The deterministic part is checked by:

```
python3 -I .claude/sdlc/sdlc.py logging check <repo-path> [--base main]
```

## Rule 0: Reuse First

- If the repo already has a logger (the check's `logger` field, or a `logger`/`log` module in the code), **use it** and extend its configuration. Never add a second logging library.
- If the existing logger emits plain text, switch its output to JSON (configuration change) instead of replacing it, unless the ticket says otherwise.
- Call the logger through the project's existing wrapper/module, never by importing the library directly in feature code.

## Defaults When No Logger Exists

Bootstrapping a logger is a significant decision: record it as an **Enhanced** architectural decision (see `/03-dev-execute` §1.5).

| Stack | Default | Notes |
| --- | --- | --- |
| Node / TypeScript service | `pino` (+ `pino-http` for HTTP servers) | JSON to stdout; `pino-pretty` only as a dev-time pipe, never in production config |
| React Native | `react-native-logs` | Custom transport that serialises each entry as one JSON object |
| Browser / web client | Small wrapper module over `console` that emits one JSON object per call | Keep it in one module so it can be swapped for a remote transport |
| Python | `structlog` with `JSONRenderer` | Otherwise stdlib `logging` + a JSON formatter (`python-json-logger`) |

Create one logger module per app (e.g. `src/lib/logger.ts`, `app/logging.py`) that sets the base fields below, and export child-logger helpers from it.

## Required Fields

Every event carries:

| Field | Meaning |
| --- | --- |
| `timestamp` | ISO-8601 UTC (or epoch ms where the library standardises on it) |
| `level` | `error`, `warn`, `info`, `debug` |
| `event` | Stable, dot-separated `domain.entity.action` name, e.g. `order.payment.failed`. Past tense for things that happened. Never contains variable data |
| `msg` | Constant, human-readable sentence. Never contains variable data |
| `service` | The app/service name |
| `env` | `production`, `staging`, `development`, `test` |
| `version` | Release version or git SHA |

Inside a request, job, message or user session, also carry:

| Field | Meaning |
| --- | --- |
| `trace_id`, `span_id` | When the app uses OpenTelemetry tracing (inject from the active span) |
| `request_id` / `correlation_id` | Otherwise: generated at the inbound boundary, propagated to outbound calls (e.g. `x-request-id` header) |
| Domain identifiers | `user_id`, `tenant_id`, `order_id`, `job_id`, … whatever identifies the unit of work |

## Shape Rules

- **Data goes in fields, never in the message.** `logger.info({ event: "order.created", order_id }, "Order created")`, not `` logger.info(`Order ${id} created`) ``.
- **Bind context once.** Create a child/bound logger at the boundary (`logger.child({ request_id, user_id })`, `structlog.get_logger().bind(...)`) and pass it down, instead of repeating fields at every call.
- **Errors are objects.** Log the error under `err` (pino) / `exc_info` (Python) so type, message and stack are serialised. Add `error.type` and `error.message` fields when the library does not.
- **Durations** are numbers in `duration_ms`. **Outcomes** are an `outcome` field (`success`, `failure`, `retry`, `skipped`).
- **Field names** are `snake_case` and stable. Renaming a field or `event` is a breaking change for dashboards and alerts: call it out in the PR.
- Prefer OpenTelemetry semantic-convention names where one exists (`http.request.method`, `http.response.status_code`, `url.path`, `db.system`, `error.type`) so logs map cleanly onto the OTel log data model.

## Levels

| Level | Use for |
| --- | --- |
| `error` | The operation failed and someone may need to act; always include `err` |
| `warn` | Something unexpected was handled (fallback used, retry, degraded mode, validation rejected) |
| `info` | Business-relevant milestones and boundary events (request completed, job finished, state changed) |
| `debug` | Diagnostic detail; off by default in production |

No `info` (or higher) inside hot loops or per-item processing: log a summary event with counts instead. The level comes from configuration (`LOG_LEVEL`), never hard-coded.

## What Must Be Logged

For any new or changed behaviour:

1. **Inbound boundaries**: request/job/message/command received (`debug`) and completed (`info`), with `duration_ms` and `outcome`. Use the framework middleware (`pino-http`, etc.) where it exists.
2. **Outbound calls**: dependency name, operation, status, `duration_ms`. Failures at `warn` (will retry) or `error` (gave up).
3. **State changes and side effects**: records created/updated/deleted, payments, emails, notifications, feature-flag decisions, permission denials.
4. **Retries, fallbacks and circuit-breaker changes** at `warn`.
5. **Every caught-and-handled error.** Never swallow an exception silently: either rethrow it or log it at `warn`/`error` with `err`.
6. **Startup and shutdown** of a service/worker: `service.started` with version and non-secret configuration, and `service.stopped`.

## Never Log

- Secrets: passwords, tokens, API keys, session cookies, `Authorization` headers, private keys, connection strings with credentials.
- Payment data (full PAN, CVV) and raw personal data (email bodies, government IDs, health data, precise location). Log a stable identifier instead.
- Whole request/response bodies or whole objects of unknown shape.

Configure **redaction** in the logger itself (pino `redact` paths, a structlog processor) for the known sensitive keys, as a safety net under the rule.

## Testing

- Each key path in the change has a test asserting the `event` name and its required fields (capture the logger output: a pino destination stream, `structlog.testing.capture_logs`, a mocked transport).
- Error paths assert that the error is logged with `err`.
- Tests never assert on `msg` wording or timestamps.

## Escape Hatch

Output meant for a human at a terminal (CLI output, build/dev scripts, migrations printing progress) may use `console`/`print`. Mark each such line with a trailing comment so the check skips it:

```ts
console.log(table); // sdlc-logging: allow
```

```python
print(summary)  # sdlc-logging: allow
```

## The Check

`sdlc.py logging check` scans only the **lines this branch adds** (diff against `--base`, plus uncommitted changes), skipping test files and `sdlc-logging: allow` lines. It reports:

| Rule | Flags |
| --- | --- |
| `console-call` | `console.log/info/warn/error/debug(` in JS/TS |
| `print-call` | `print(` in Python |
| `interpolated-message` | A logger call whose message is a template literal with `${…}`, an f-string, `%`-formatting, `.format(` or `+` concatenation |
| `secret-field` | A logger call that names a key like `password`, `secret`, `token`, `authorization` or `api_key` |

Exit `0` means clean, `1` means findings (see `findings`). It cannot judge whether the *right* events exist: that is the job of the Observability plan (`/03-dev-execute`), reconciliation (`/04-reconcile-work`) and review (`/06-pr-review`).
