# Changelog

All notable changes to `silentcheck` are documented here. The format is loosely
based on [Keep a Changelog](https://keepachangelog.com/), and the project aims to
follow [Semantic Versioning](https://semver.org/).

## [0.1.0] — 2026-06-04

First public release. The whole v1 is the free, MIT-licensed core — it stands on
its own.

### Added
- `Guard` — wrap an agent's LLM/tool calls and run a battery of silent-failure
  detectors on each step's outcome. Three call forms: `guard.run(...)`, the
  `@guard.step(...)` decorator, and the `with guard.check(...)` context manager.
- Five core detectors, each independently unit-tested (positive **and** negative
  cases):
  - `false_green` — success claimed, no verifiable artifact.
  - `status_truth` — HTTP 2xx / `ok=True` but a semantic check fails ("200-but-wrong").
  - `stale_read` — a read whose timestamp is older than a freshness budget.
  - `dead_sink` — the step posts to a host that is definitely unreachable
    (NXDOMAIN / connection refused).
  - `swallowed_error` — an exception was caught and suppressed under a green result.
- Structured `Finding` records (`detector`, `severity`, `step`, `evidence`, `ts`)
  and a `JsonlSink` that appends one JSON object per line and can `summary()` the
  file.
- Soft-fail guarantee: a buggy detector or sink can never crash your agent — the
  only new exception you can ever see is the intentional `GuardFinding`.
- Stdlib-only core with zero runtime dependencies; fully type-annotated
  (ships `py.typed`).
- `examples/dogfood.py` — a runnable end-to-end battery (broken cases + their
  clean counterparts) that writes findings to JSONL.

[0.1.0]: https://github.com/miloantaeus/silentcheck/releases/tag/v0.1.0
