"""Tests for the dead_sink detector.

No real network or clock: ``reachability_fn`` and ``now_fn`` are injected.

* POSITIVE: a step targeting an unreachable sink (``reachability_fn -> False``)
  MUST fire a single ``high`` ``dead_sink`` finding.
* NEGATIVE: a step targeting a reachable sink (``reachability_fn -> True``) MUST
  NOT fire (no false positive). Likewise a step with no sink URL, and a step
  whose ``reachability_fn`` raises (soft-fail) MUST NOT fire.
"""

from __future__ import annotations

import pytest

from silentcheck import config
from silentcheck.core import Finding, Guard, GuardFinding, Step
from silentcheck.detectors import dead_sink
from silentcheck.detectors.dead_sink import DeadSinkDetector


# A pinned clock so findings have a deterministic timestamp in assertions.
_FIXED_TS = "2026-06-04T00:00:00+00:00"


def _fixed_now() -> str:
    return _FIXED_TS


# --------------------------------------------------------------------------- #
# POSITIVE: unreachable sink must fire high
# --------------------------------------------------------------------------- #


def test_positive_unreachable_sink_fires_high():
    det = dead_sink(reachability_fn=lambda u: False, now_fn=_fixed_now)
    step = Step(
        name="post_to_webhook",
        result={"status": 200, "ok": True},
        expects="200 + persisted row",
        meta={"sink": "https://store-v2-khaki.vercel.app/api/ipn"},
    )
    finding = det.check(step)

    assert isinstance(finding, Finding)
    assert finding.detector == "dead_sink"
    assert finding.severity == "high"
    assert finding.step == "post_to_webhook"
    assert finding.ts == _FIXED_TS
    # Evidence names the offending sink URL so a human can act on it.
    assert "store-v2-khaki.vercel.app" in finding.evidence


def test_positive_url_in_result_fires():
    # No meta sink; the URL is only present in the returned result.
    det = dead_sink(reachability_fn=lambda u: False, now_fn=_fixed_now)
    step = Step(
        name="notify",
        result="posted to https://dead.example.invalid/hook ok",
    )
    finding = det.check(step)
    assert isinstance(finding, Finding)
    assert finding.severity == "high"
    assert "dead.example.invalid" in finding.evidence


def test_positive_url_in_expects_fires():
    det = dead_sink(reachability_fn=lambda u: False, now_fn=_fixed_now)
    step = Step(
        name="ship",
        result={"done": True},
        expects="delivered to https://gone.example.invalid/ingest",
    )
    finding = det.check(step)
    assert isinstance(finding, Finding)
    assert finding.severity == "high"


def test_positive_fires_through_guard_and_raises():
    # End-to-end: Guard should raise GuardFinding when the sink is dead.
    guard = Guard([dead_sink(reachability_fn=lambda u: False, now_fn=_fixed_now)])
    with pytest.raises(GuardFinding) as ei:
        guard.run(
            "post_to_webhook",
            lambda: {"status": 200},
            expects="200",
            meta={"notify_url": "https://dead.example.invalid/ipn"},
        )
    findings = ei.value.findings
    assert len(findings) == 1
    assert findings[0].detector == "dead_sink"
    assert findings[0].severity == "high"


# --------------------------------------------------------------------------- #
# NEGATIVE: must NOT false-positive
# --------------------------------------------------------------------------- #


def test_negative_reachable_sink_does_not_fire():
    det = dead_sink(reachability_fn=lambda u: True, now_fn=_fixed_now)
    step = Step(
        name="post_to_webhook",
        result={"status": 200, "ok": True},
        expects="200 + persisted row",
        meta={"sink": "https://www.miloantaeus.com/api/ipn"},
    )
    assert det.check(step) is None


def test_negative_no_sink_url_does_not_fire():
    # A step with no URL anywhere has no sink to judge -> no finding.
    # reachability_fn returns False, proving the detector does NOT fire merely
    # because the probe would say "unreachable"; it must first FIND a URL.
    det = dead_sink(reachability_fn=lambda u: False, now_fn=_fixed_now)
    step = Step(name="compute", result={"value": 42, "status": "ok"})
    assert det.check(step) is None


def test_negative_reachability_fn_raises_soft_fails_to_none():
    # A buggy/erroring reachability_fn must be swallowed (soft-fail) and produce
    # NO finding (no false alarm), never propagate.
    def _boom(_url: str) -> bool:
        raise RuntimeError("network exploded")

    det = dead_sink(reachability_fn=_boom, now_fn=_fixed_now)
    step = Step(
        name="post",
        result={"status": 200},
        meta={"url": "https://whatever.example.invalid/hook"},
    )
    # Must not raise, must return None.
    assert det.check(step) is None


def test_negative_ambiguous_truthy_nonbool_does_not_fire():
    # The contract: fire ONLY on a definite ``False``. A truthy/ambiguous value
    # (e.g. None meaning "unknown") must NOT fire.
    det_unknown = dead_sink(reachability_fn=lambda u: None, now_fn=_fixed_now)
    det_truthy = dead_sink(reachability_fn=lambda u: 1, now_fn=_fixed_now)
    step = Step(
        name="post",
        result={"status": 200},
        meta={"url": "https://x.example.invalid/hook"},
    )
    assert det_unknown.check(step) is None
    assert det_truthy.check(step) is None


def test_negative_guard_does_not_raise_when_reachable():
    guard = Guard([dead_sink(reachability_fn=lambda u: True, now_fn=_fixed_now)])
    out = guard.run(
        "post_to_webhook",
        lambda: {"status": 200},
        meta={"sink": "https://www.miloantaeus.com/api/ipn"},
    )
    assert out == {"status": 200}  # returned normally, no GuardFinding


# --------------------------------------------------------------------------- #
# Wiring: name, factory, registry
# --------------------------------------------------------------------------- #


def test_detector_name_and_factory_type():
    det = dead_sink(reachability_fn=lambda u: True)
    assert isinstance(det, DeadSinkDetector)
    assert det.name == "dead_sink"


def test_registered_free_in_config():
    # Importing the module self-registers the factory at tier 'free'.
    assert "dead_sink" in config.available()
    assert "dead_sink" in config.available("free")
    assert config.tier_of("dead_sink") == "free"
    made = config.make("dead_sink", reachability_fn=lambda u: True)
    assert isinstance(made, DeadSinkDetector)


def test_default_reachability_fn_does_no_network_at_construction():
    # Constructing with the DEFAULT probe must not perform network IO or raise;
    # the probe only runs when check() finds a URL and invokes it. We assert
    # construction succeeds and a no-URL step returns None without any network.
    det = dead_sink(now_fn=_fixed_now)  # default reachability_fn
    assert det.check(Step(name="noop", result={"ok": True})) is None
