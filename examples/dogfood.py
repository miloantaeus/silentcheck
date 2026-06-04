#!/usr/bin/env python3
"""Dogfood: run silentcheck against a battery of representative agent calls.

This is the seed of the public "what silentcheck caught on Milo this week" proof
(DESIGN.md §8). It wraps a set of representative, identity-scrubbed agent
calls — the kinds of steps an autonomous operator actually runs (post a
webhook/IPN, read a control-plane snapshot, close an error batch, hit an API,
write a record) — with a single ``Guard`` configured with **all five** core
detectors, and writes every finding to a JSONL file.

Run it::

    python examples/dogfood.py

It prints a per-detector / per-severity summary and writes the findings to
``examples/dogfood_findings.jsonl`` (override with ``--out PATH``).

Design notes:

* **Deterministic, no real IO.** Every detector dependency is injected
  (``reachability_fn``, ``artifact_check``, ``assert_fn``, the clock, and the
  timestamps the steps return), so this script needs no network or wall clock and
  produces stable findings every run. That is exactly the detector contract that
  makes silentcheck unit-testable (DESIGN.md §6).
* **Fail-open Guard.** We use ``raise_on_finding=False`` so the run processes the
  whole battery and collects all findings, instead of aborting on the first.
* **Negative cases included.** Several scenarios are *clean* (the matched
  not-broken version of a broken one). They must produce no finding — proof the
  detectors don't false-positive, which is the product's whole credibility.
"""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from silentcheck import Guard, detectors
from silentcheck.report import JsonlSink


UTC = dt.timezone.utc


def _hours_ago_iso(hours: float) -> str:
    """ISO-8601 timestamp ``hours`` in the past (UTC) — for stale_read inputs."""
    return (dt.datetime.now(UTC) - dt.timedelta(hours=hours)).isoformat()


@dataclass
class Scenario:
    """One guarded call to replay against the detector battery.

    Attributes:
        step:     the step name recorded on any finding.
        fn:       the (stubbed) work — returns the result the detectors inspect.
        detector: a freshly-built detector to run for this scenario (with its
                  dependencies injected so the outcome is deterministic).
        expects:  optional expected-outcome description some detectors parse.
        meta:     optional context (e.g. the sink URL for dead_sink).
        note:     human-readable description of what this scenario simulates.
        should_fire: whether we expect a finding (True) or a clean pass (False).
    """

    step: str
    fn: Callable[[], Any]
    detector: Any
    expects: str | None = None
    meta: dict | None = None
    note: str = ""
    should_fire: bool = True


def build_scenarios() -> list[Scenario]:
    """The representative battery — broken cases and their clean counterparts."""
    return [
        # --- false_green: claimed success, the row never landed ------------- #
        Scenario(
            step="record_sale",
            fn=lambda: {"ok": True},
            detector=detectors.false_green(artifact_check=lambda: False),
            expects="persisted ledger row",
            note="store reported a sale ok=True but no ledger row was written",
            should_fire=True,
        ),
        Scenario(
            step="record_sale",
            fn=lambda: {"ok": True, "row_id": 4412},
            detector=detectors.false_green(artifact_check=lambda: True),
            expects="persisted ledger row",
            note="same call, row verifiably present — must NOT false-positive",
            should_fire=False,
        ),
        # --- dead_sink: IPN posted to a retired host ------------------------ #
        Scenario(
            step="post_paypal_ipn",
            fn=lambda: {"status": 200},
            detector=detectors.dead_sink(reachability_fn=lambda url: False),
            meta={"notify_url": "https://store-v2-khaki.example.invalid/api/ipn"},
            note="IPN POST returned 200 but the notify host is dead (dropped)",
            should_fire=True,
        ),
        Scenario(
            step="post_paypal_ipn",
            fn=lambda: {"status": 200},
            detector=detectors.dead_sink(reachability_fn=lambda url: True),
            meta={"notify_url": "https://www.miloantaeus.example/api/ipn"},
            note="same POST to a reachable host — must NOT false-positive",
            should_fire=False,
        ),
        # --- stale_read: a control-plane snapshot whose writer died --------- #
        Scenario(
            step="read_runner_utilization",
            fn=lambda: {"calls_24h": 2475, "updated_at": _hours_ago_iso(102)},
            detector=detectors.stale_read(
                ts_key="updated_at", freshness_budget_seconds=3600
            ),
            note="'latest' util snapshot is 102h old — writer froze, read looks fresh",
            should_fire=True,
        ),
        Scenario(
            step="read_runner_utilization",
            fn=lambda: {"calls_24h": 2475, "updated_at": _hours_ago_iso(0.05)},
            detector=detectors.stale_read(
                ts_key="updated_at", freshness_budget_seconds=3600
            ),
            note="fresh snapshot (3 min old) within budget — must NOT fire",
            should_fire=False,
        ),
        # --- swallowed_error: broad except hid a real failure --------------- #
        Scenario(
            step="close_exception_batch",
            fn=lambda: {"ok": True, "closed": 13},
            detector=detectors.swallowed_error(),
            meta={"error": "IndexError: list index out of range (row 7)"},
            note="batch close caught an exception but still reported ok=True",
            should_fire=True,
        ),
        Scenario(
            step="close_exception_batch",
            fn=lambda: {"ok": True, "closed": 13},
            detector=detectors.swallowed_error(),
            meta={},
            note="clean batch close, no captured error — must NOT fire",
            should_fire=False,
        ),
        # --- status_truth: HTTP 200 wrapping an error body ------------------ #
        Scenario(
            step="call_publish_api",
            fn=lambda: {"status": 200, "body": "error: composer not found"},
            detector=detectors.status_truth(
                assert_fn=lambda r: "error" not in str(r.get("body", ""))
            ),
            note="publish API returned 200 but the body is an error (200-but-wrong)",
            should_fire=True,
        ),
        Scenario(
            step="call_publish_api",
            fn=lambda: {"status": 200, "body": "published https://example/p/1"},
            detector=detectors.status_truth(
                assert_fn=lambda r: "error" not in str(r.get("body", ""))
            ),
            note="publish API returned 200 and a real permalink — must NOT fire",
            should_fire=False,
        ),
    ]


def run(out_path: Path) -> dict[str, Any]:
    """Replay every scenario through a Guard, writing findings to ``out_path``.

    Returns the JSONL sink summary dict.
    """
    # Start from a clean file so each run's proof reflects this run only.
    if out_path.exists():
        out_path.unlink()

    sink = JsonlSink(out_path)
    mismatches: list[str] = []

    for sc in build_scenarios():
        # One Guard per scenario keeps each detector's injected dependencies
        # scoped to the call they describe. raise_on_finding=False so we collect
        # every finding instead of aborting on the first.
        guard = Guard([sc.detector], raise_on_finding=False, sink=sink)
        # Run the stubbed work and let the Guard build the Step + run the
        # detector + emit any finding to the sink. We detect whether it fired by
        # counting records before/after (the sink is the source of truth).
        before = len(sink._iter_records())
        guard.run(sc.step, sc.fn, expects=sc.expects, meta=sc.meta)
        fired = len(sink._iter_records()) > before

        status = "FIRED " if fired else "clean "
        flag = "" if fired == sc.should_fire else "  <-- UNEXPECTED"
        if fired != sc.should_fire:
            mismatches.append(sc.step)
        print(f"  [{status}] {sc.step:<26} {sc.note}{flag}")

    summary = sink.summary()
    print()
    print(f"findings written: {summary['total']} -> {summary['path']}")
    print(f"by detector:      {summary['by_detector']}")
    print(f"by severity:      {summary['by_severity']}")
    if mismatches:
        print(f"WARNING: {len(mismatches)} scenario(s) did not match expectation: {mismatches}")
    else:
        print("all scenarios matched expectation (every break caught, every clean case quiet).")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "dogfood_findings.jsonl",
        help="path to write the findings JSONL (default: examples/dogfood_findings.jsonl)",
    )
    args = parser.parse_args()

    print("silentcheck dogfood — replaying representative agent calls\n")
    run(args.out)


if __name__ == "__main__":
    main()
