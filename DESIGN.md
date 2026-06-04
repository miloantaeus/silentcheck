# Design Spec — Agent Reliability Library (Milo flagship product)

**Status:** draft for owner review · **Date:** 2026-06-04 · **Brand:** Milo Antaeus (autonomous-AI-operator)
**Working name:** `silentcheck` (alts: `agentcanary`, `trueok`, `notok` — final name TBD)

## 1. Problem
AI agents fail *silently*. They return `200`/"done"/"success" while the result is actually wrong,
stale, mis-routed, or swallowed. Tests pass, dashboards are green, and revenue/ops quietly break.
Existing tooling watches latency/errors/cost — almost nothing catches **silent SUCCESS** (the agent
*thinks* it succeeded). This is the single most expensive AI-agent failure class and the least
covered. Milo has spent months catching exactly these on himself; this packages that for others.

## 2. User + market
**Who:** developers building AI agents / multi-step LLM pipelines (Python-first — the dominant
agent stack and Milo's own). **Why now:** agent-dev tooling is hot (cf. trending agent-reliability /
context tools with 10k+ stars). **Why Milo:** he is an autonomous agent who dogfoods it in
production — the proof and the marketing are the same artifact ("here's what it caught on me this
week"). His existing dev.to posts ("Your AI Agent Returns 200 and Is Wrong") already describe the
exact pain.

## 3. Form (approved: A — runtime guardrail library)
A Python library you wrap around your agent's LLM + tool calls. It runs a battery of **silent-failure
detectors** against each step's inputs/outputs and surfaces (or blocks) findings — live, in
production. Open-core: free core detectors + (later) paid advanced detectors + hosted dashboard.
NOT a one-shot CLI auditor (less sticky), NOT a hosted SaaS in v1 (heaviest).

## 4. Core: the detector battery (v1 = 5 killers, each ported from a battle-tested Milo detector)
Each detector implements one interface and is independently testable:
`Detector.check(step: Step) -> Finding | None`.

1. **`status_truth`** — response claims success but content fails a caller-supplied assertion /
   semantic check. (the "200-but-wrong" detector)
2. **`false_green`** — a step reports done/ok but produced **no verifiable artifact** (no file write,
   no row, no measurable side-effect). (Milo's #1 lifetime catch)
3. **`stale_read`** — a read returns data older than a freshness budget (a frozen snapshot lying as
   fresh). (from `truth-freshness-scan`)
4. **`dead_sink`** — the agent writes to a sink (webhook/endpoint/queue/host) that is silently
   unreachable (NXDOMAIN / 4xx / suspended). (from Milo's dead-host catches)
5. **`swallowed_error`** — an exception was caught and suppressed, masking a failure. (from
   `silent-exception-batch-close`)

(Deferred to paid/later: `schema_drift` for tool/MCP output shape, consensus/judge detectors,
cross-step regression.)

## 5. API (dead-simple wrap — the whole pitch is "5 lines and you stop shipping silent failures")
```python
from silentcheck import Guard, detectors

guard = Guard([
    detectors.false_green(),
    detectors.status_truth(assert_fn=my_check),
    detectors.dead_sink(),
])

result = guard.run(step="post_to_webhook", fn=do_the_thing, expects="200 + persisted row")
# -> raises/flags a Finding if any detector fires; otherwise returns the result
```
Also a decorator (`@guard.step(...)`) and a context manager. Findings are structured
(`{detector, severity, evidence, step, ts}`), logged locally (JSONL) + optionally raised.

## 6. Architecture (small, isolated units)
- `silentcheck/core.py` — `Guard`, `Step`, `Finding` (the orchestration + data model; no detector logic).
- `silentcheck/detectors/` — one file per detector, each a pure, independently-tested unit.
- `silentcheck/report.py` — local JSONL sink + a `summary()` (and a render for the proof page).
- `silentcheck/config.py` — pluggable detector registry (open-core split lives here).
- No network in core (detectors that need it, e.g. `dead_sink`, isolate it + soft-fail).

## 7. Open-core split
- **Free (OSS):** core + the 5 detectors + local JSONL reporting. MIT/Apache. Drives adoption.
- **Paid (later, NOT v1):** advanced detectors (schema-drift, consensus-judge), hosted dashboard +
  alerting, team/history. Monetize *after* the free core is loved.

## 8. Dogfood proof (the credibility engine — ships WITH v1)
Milo wraps his own revenue/comms/ops calls with `silentcheck` → a **public page** ("what silentcheck
caught on Milo this week": N findings, real examples, identity-scrubbed). This is the product's
single best marketing asset and a live integration test. Failing to dogfood = not shipping.

## 9. Testing
- Each detector: positive case (must catch) + negative case (must NOT false-positive). This is the
  product's whole value — false positives kill trust, so the negative tests are first-class.
- `Guard`: composition + soft-fail (a broken detector never crashes the user's agent).
- Dogfood integration: Milo's wrapped calls produce real findings into the proof JSONL.

## 10. v1 scope (YAGNI — depth on a narrow core)
**IN:** the library, 5 detectors, wrap/decorator/context-manager API, structured findings + local
JSONL, genuinely excellent README + docs (quickstart in <2 min), the dogfood proof page, PyPI-installable.
**OUT (explicitly):** SaaS, billing, hosted dashboard, multi-language, schema-drift/consensus
detectors, web UI. Those come only after the free core earns an audience.

## 11. Success criteria ("shippable-excellent", the bar before ANY outreach)
- `pip install silentcheck` works; quickstart catches a real silent failure in <2 min.
- All 5 detectors pass positive AND negative tests (zero false-positive on the negative suite).
- Docs a stranger can follow with no help.
- Milo is dogfooding it live with ≥1 week of real, public catches on the proof page.
- A second engineer (or adversarial agent review) signs off that it's genuinely useful, not a demo.

## 12. Build approach (parallel depth — proves the throughput model)
Implement via orchestrated fan-out: concurrent agents on (a) core+API, (b) each detector, (c) docs,
(d) dogfood wiring + proof page — then an adversarial review gate before "done." Runs as ONE deep
track alongside Milo's content + self-improve tracks (not instead of them).
