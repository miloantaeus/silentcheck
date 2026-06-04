"""Tests for the stale_read detector.

Covers the spec's three cases plus the contract guarantees:

* POSITIVE  — result ts 2h old, budget 600s -> fires ``med`` (must catch).
* NEGATIVE  — fresh result within budget -> ``None`` (must NOT false-positive).
* NO TS     — result carries no timestamp -> ``None``.

Plus: injectable clock (no real time), soft-fail (a throwing extractor returns
None, never raises), end-to-end registry wiring, and a Guard integration showing
a stale read raises GuardFinding while a fresh one does not.

All deps are injected (``now_fn``, ``ts_fn``) so the suite needs no real clock.
"""

from __future__ import annotations

import datetime as _dt

import pytest

from silentcheck import Guard, GuardFinding, detectors
from silentcheck import config
from silentcheck.core import Finding, Step
from silentcheck.detectors.stale_read import StaleReadDetector, stale_read


UTC = _dt.timezone.utc

# A fixed "now" so tests are deterministic and clock-free.
NOW = _dt.datetime(2026, 6, 4, 12, 0, 0, tzinfo=UTC)


def _frozen_now():
    return NOW


def _iso(dt: _dt.datetime) -> str:
    return dt.isoformat()


# --------------------------------------------------------------------------- #
# POSITIVE: a stale timestamp must fire (med).
# --------------------------------------------------------------------------- #


def test_positive_two_hours_old_fires_med():
    # result ts is 2h old, budget 600s -> stale.
    two_hours_ago = NOW - _dt.timedelta(hours=2)
    det = stale_read(
        now_fn=_frozen_now,
        ts_key="updated_at",
        freshness_budget_seconds=600,
    )
    step = Step(
        name="read_price",
        result={"price": 100, "updated_at": _iso(two_hours_ago)},
        expects="fresh quote",
    )

    finding = det.check(step)

    assert finding is not None, "stale 2h-old read must fire"
    assert isinstance(finding, Finding)
    assert finding.detector == "stale_read"
    assert finding.severity == "med"
    assert finding.step == "read_price"
    # Evidence should mention the staleness and the budget.
    assert "7200s old" in finding.evidence
    assert "budget 600s" in finding.evidence


def test_positive_epoch_seconds_also_parses_and_fires():
    # Same staleness, but the timestamp is epoch seconds (int), not ISO.
    two_hours_ago = NOW - _dt.timedelta(hours=2)
    det = stale_read(
        now_fn=_frozen_now,
        ts_fn=lambda r: r["ts_epoch"],
        freshness_budget_seconds=600,
    )
    step = Step(name="snap", result={"ts_epoch": int(two_hours_ago.timestamp())})

    finding = det.check(step)
    assert finding is not None and finding.severity == "med"


def test_positive_meta_overrides_budget():
    # Instance budget is generous, but per-step meta tightens it -> fires.
    five_min_ago = NOW - _dt.timedelta(minutes=5)
    det = stale_read(
        now_fn=_frozen_now,
        ts_key="ts",
        freshness_budget_seconds=86400,  # 1 day default, would NOT fire
    )
    step = Step(
        name="cfg",
        result={"ts": _iso(five_min_ago)},
        meta={"freshness_budget_seconds": 60},  # 60s -> 300s age fires
    )

    finding = det.check(step)
    assert finding is not None and finding.severity == "med"


# --------------------------------------------------------------------------- #
# NEGATIVE: a fresh timestamp must NOT fire (no false positive).
# --------------------------------------------------------------------------- #


def test_negative_fresh_result_returns_none():
    # 30s old, budget 600s -> fresh.
    thirty_s_ago = NOW - _dt.timedelta(seconds=30)
    det = stale_read(
        now_fn=_frozen_now,
        ts_key="updated_at",
        freshness_budget_seconds=600,
    )
    step = Step(
        name="read_price",
        result={"price": 100, "updated_at": _iso(thirty_s_ago)},
    )

    assert det.check(step) is None


def test_negative_exactly_at_budget_is_not_stale():
    # Age == budget is within budget (boundary): must NOT fire.
    at_budget = NOW - _dt.timedelta(seconds=600)
    det = stale_read(now_fn=_frozen_now, ts_key="ts", freshness_budget_seconds=600)
    step = Step(name="s", result={"ts": _iso(at_budget)})

    assert det.check(step) is None


# --------------------------------------------------------------------------- #
# NO TIMESTAMP / unparseable: stay silent (None), don't guess.
# --------------------------------------------------------------------------- #


def test_no_timestamp_present_returns_none():
    det = stale_read(now_fn=_frozen_now, ts_key="updated_at", freshness_budget_seconds=600)
    step = Step(name="read_price", result={"price": 100})  # no updated_at
    assert det.check(step) is None


def test_missing_dotted_path_returns_none():
    det = stale_read(now_fn=_frozen_now, ts_key="meta.ts", freshness_budget_seconds=600)
    step = Step(name="s", result={"meta": {}})  # path does not resolve
    assert det.check(step) is None


def test_unparseable_timestamp_returns_none():
    det = stale_read(now_fn=_frozen_now, ts_key="ts", freshness_budget_seconds=600)
    step = Step(name="s", result={"ts": "not-a-timestamp"})
    assert det.check(step) is None


def test_no_extractor_configured_returns_none():
    # Neither ts_key nor ts_fn nor meta['ts_key'] -> nothing to read.
    det = stale_read(now_fn=_frozen_now, freshness_budget_seconds=600)
    step = Step(name="s", result={"ts": _iso(NOW - _dt.timedelta(hours=2))})
    assert det.check(step) is None


# --------------------------------------------------------------------------- #
# Contract: soft-fail (a throwing extractor must not raise), naive ts = UTC.
# --------------------------------------------------------------------------- #


def test_soft_fail_throwing_ts_fn_returns_none_not_raise():
    def boom(_result):
        raise RuntimeError("extractor blew up")

    det = stale_read(now_fn=_frozen_now, ts_fn=boom, freshness_budget_seconds=600)
    step = Step(name="s", result={"whatever": 1})
    # Must NOT propagate the RuntimeError.
    assert det.check(step) is None


def test_naive_datetime_treated_as_utc_and_fires():
    # A naive datetime 2h in the past should be treated as UTC and fire.
    naive_two_h_ago = (NOW - _dt.timedelta(hours=2)).replace(tzinfo=None)
    det = stale_read(now_fn=_frozen_now, ts_fn=lambda r: r["ts"], freshness_budget_seconds=600)
    step = Step(name="s", result={"ts": naive_two_h_ago})
    finding = det.check(step)
    assert finding is not None and finding.severity == "med"


# --------------------------------------------------------------------------- #
# Registry + Guard integration.
# --------------------------------------------------------------------------- #


def test_registered_free_and_makeable():
    assert config.tier_of("stale_read") == "free"
    assert "stale_read" in config.available()
    assert "stale_read" in config.available("free")
    inst = config.make("stale_read", now_fn=_frozen_now, ts_key="ts")
    assert isinstance(inst, StaleReadDetector)


def test_detectors_namespace_exposes_factory():
    # Eager import in detectors/__init__.py exposes the factory directly.
    assert detectors.stale_read is stale_read


def test_guard_raises_on_stale_and_passes_on_fresh():
    det = stale_read(now_fn=_frozen_now, ts_key="ts", freshness_budget_seconds=600)
    guard = Guard([det])

    stale = {"ts": _iso(NOW - _dt.timedelta(hours=2))}
    with pytest.raises(GuardFinding) as ei:
        guard.run("read", lambda: stale)
    assert any(f.detector == "stale_read" for f in ei.value.findings)

    fresh = {"ts": _iso(NOW - _dt.timedelta(seconds=10))}
    # Fresh read must return the result, not raise.
    assert guard.run("read", lambda: fresh) == fresh
