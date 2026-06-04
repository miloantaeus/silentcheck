"""Tests for the ``swallowed_error`` detector.

Required by DESIGN.md §9: every detector ships a POSITIVE (must catch) and a
NEGATIVE (must not false-positive) test. The detector takes an injectable
``now_fn`` so these tests need no real clock and assert no time-dependence.
"""

from __future__ import annotations

from silentcheck import config, detectors
from silentcheck.core import Finding, Step
from silentcheck.detectors.swallowed_error import SwallowedErrorDetector


def _fixed_now() -> str:
    return "2026-06-04T00:00:00+00:00"


def _det(**kw) -> SwallowedErrorDetector:
    kw.setdefault("now_fn", _fixed_now)
    return detectors.swallowed_error(**kw)


# --------------------------------------------------------------------------- #
# POSITIVE: a caught exception was suppressed while the step reported success.
# --------------------------------------------------------------------------- #


def test_positive_meta_error_with_ok_result_fires_high():
    # The spec's canonical positive: meta={error:"boom"}, result ok -> fires high.
    step = Step(
        name="post_to_webhook",
        result={"ok": True},
        expects="200 + persisted row",
        meta={"error": "boom"},
    )
    finding = _det().check(step)

    assert finding is not None, "swallowed error under a green result must fire"
    assert isinstance(finding, Finding)
    assert finding.detector == "swallowed_error"
    assert finding.severity == "high"
    assert finding.step == "post_to_webhook"
    assert finding.ts == _fixed_now()  # injected clock used (no real time)
    assert "boom" in finding.evidence
    assert "error" in finding.evidence


def test_positive_swallowed_exc_marker_with_truthy_result():
    # meta["swallowed_exc"] (an actual exception object) + a non-failing result.
    step = Step(
        name="charge_card",
        result="charged",  # success-shaped, non-mapping
        meta={"swallowed_exc": ValueError("kaboom")},
    )
    finding = _det().check(step)

    assert finding is not None
    assert finding.severity == "high"
    assert "kaboom" in finding.evidence


def test_positive_error_marker_in_result_mapping():
    # Some callers stash the caught error on the result itself, still green.
    step = Step(
        name="sync_rows",
        result={"ok": True, "exception": "Timeout while writing"},
    )
    finding = _det().check(step)

    assert finding is not None
    assert "Timeout while writing" in finding.evidence


# --------------------------------------------------------------------------- #
# NEGATIVE: must NOT false-positive.
# --------------------------------------------------------------------------- #


def test_negative_clean_step_returns_none():
    # The spec's canonical negative: clean -> None.
    step = Step(name="post_to_webhook", result={"ok": True}, meta={})
    assert _det().check(step) is None


def test_negative_result_reports_the_failure_is_not_swallowed():
    # The error WAS surfaced (result says ok:False), so it was not swallowed.
    step = Step(
        name="post_to_webhook",
        result={"ok": False, "error": "boom"},
        meta={"error": "boom"},
    )
    assert _det().check(step) is None


def test_negative_status_error_result_is_not_swallowed():
    step = Step(
        name="post_to_webhook",
        result={"status": "error"},
        meta={"error": "boom"},
    )
    assert _det().check(step) is None


def test_negative_empty_error_marker_does_not_fire():
    # An empty/falsey marker is not a real captured exception.
    for empty in ("", None, [], {}, False):
        step = Step(name="s", result={"ok": True}, meta={"error": empty})
        assert _det().check(step) is None, f"empty marker {empty!r} must not fire"


def test_negative_no_marker_with_plain_result():
    step = Step(name="s", result="all good", meta={"latency_ms": 12})
    assert _det().check(step) is None


# --------------------------------------------------------------------------- #
# Contract: soft-fail + registry wiring.
# --------------------------------------------------------------------------- #


def test_soft_fail_never_raises_on_hostile_input():
    class _Boom:
        def __contains__(self, item):  # make `in` checks explode
            raise RuntimeError("hostile meta")

        def __bool__(self):
            raise RuntimeError("hostile meta")

    # A pathological meta must be downgraded to None, never raised.
    step = Step.__new__(Step)  # bypass dataclass to inject a hostile meta
    step.name = "s"
    step.result = {"ok": True}
    step.expects = None
    step.meta = _Boom()
    assert _det().check(step) is None


def test_registered_as_free_tier_and_makeable():
    assert config.tier_of("swallowed_error") == "free"
    assert "swallowed_error" in config.available()
    inst = config.make("swallowed_error")
    assert isinstance(inst, SwallowedErrorDetector)
    assert inst.name == "swallowed_error"
