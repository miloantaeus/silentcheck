"""Tests for the status_truth detector (the "200-but-wrong" silent failure).

Mandatory coverage (per task + DESIGN.md §9):

* POSITIVE — a successful-looking result that the assert_fn rejects MUST fire
  (the whole point: catch the lying status code).
* NEGATIVE — a result the assert_fn accepts MUST NOT fire (no false positive).

Plus the contract corners: no-assert_fn no-op, the ``ok is True`` signal, the
non-2xx short-circuit, soft-fail when the assert_fn raises, injected ``now_fn``
determinism, and end-to-end behaviour through ``Guard`` + the config registry.
"""

from __future__ import annotations

import pytest

from silentcheck import Guard, GuardFinding, detectors
from silentcheck import config
from silentcheck.core import Finding, Step
from silentcheck.detectors.status_truth import StatusTruthDetector, status_truth


def _step(result, name="call_api"):
    return Step(name=name, result=result)


# --------------------------------------------------------------------------- #
# POSITIVE: must catch the 200-but-wrong case
# --------------------------------------------------------------------------- #


def test_positive_http_200_but_assert_rejects_fires_high():
    # status 200 (transport success) but body is an error -> assert_fn says no.
    det = status_truth(
        assert_fn=lambda r: "err" not in r.get("body", ""),
        now_fn=lambda: "2026-06-04T00:00:00+00:00",
    )
    result = {"status": 200, "body": "err"}

    finding = det.check(_step(result))

    assert finding is not None, "200-but-wrong must produce a finding"
    assert isinstance(finding, Finding)
    assert finding.detector == "status_truth"
    assert finding.severity == "high"
    assert finding.step == "call_api"
    assert finding.evidence  # non-empty explanation
    assert finding.ts == "2026-06-04T00:00:00+00:00"  # injected now_fn honoured


def test_positive_ok_true_but_assert_rejects_fires():
    # The other success signal: ok == True, yet the payload is empty/wrong.
    det = status_truth(assert_fn=lambda r: bool(r.get("data")))
    result = {"ok": True, "data": None}

    finding = det.check(_step(result))

    assert finding is not None
    assert finding.severity == "high"


def test_positive_status_code_attribute_on_object():
    # Works on a requests.Response-like object (attribute access, not a dict).
    class Resp:
        status_code = 204
        text = "boom"

    det = status_truth(assert_fn=lambda r: "boom" not in r.text)

    assert det.check(_step(Resp())) is not None


def test_positive_custom_severity_is_honoured():
    det = status_truth(assert_fn=lambda r: False, severity="med")
    finding = det.check(_step({"status": 200}))
    assert finding is not None and finding.severity == "med"


# --------------------------------------------------------------------------- #
# NEGATIVE: must NOT false-positive
# --------------------------------------------------------------------------- #


def test_negative_http_200_and_assert_passes_returns_none():
    # 200 AND the body is correct -> assert passes -> no finding.
    det = status_truth(assert_fn=lambda r: "err" not in r.get("body", ""))
    result = {"status": 200, "body": "all good"}

    assert det.check(_step(result)) is None


def test_negative_ok_true_and_assert_passes_returns_none():
    det = status_truth(assert_fn=lambda r: bool(r.get("data")))
    assert det.check(_step({"ok": True, "data": [1, 2, 3]})) is None


def test_negative_no_assert_fn_is_noop_even_when_clearly_wrong():
    # With no semantic predicate there is nothing to contradict the status,
    # so the detector must stay silent (deliberate no-op), even on an error body.
    det = status_truth()  # assert_fn=None
    assert det.check(_step({"status": 200, "body": "err"})) is None


def test_negative_non_2xx_result_does_not_fire():
    # A 500 is not a *silent* success; this detector owns only success-looking
    # results. assert_fn would reject, but the result never claimed success.
    det = status_truth(assert_fn=lambda r: False)
    assert det.check(_step({"status": 500, "body": "err"})) is None


def test_negative_ok_false_does_not_fire():
    # ok is False -> not a success signal -> no-op (even with a rejecting assert).
    det = status_truth(assert_fn=lambda r: False)
    assert det.check(_step({"ok": False})) is None


def test_negative_no_success_signal_at_all_does_not_fire():
    # Plain dict, no status / ok keys -> not success-looking -> None.
    det = status_truth(assert_fn=lambda r: False)
    assert det.check(_step({"payload": 123})) is None


# --------------------------------------------------------------------------- #
# Soft-fail: a buggy assert_fn / weird result must never raise out of check()
# --------------------------------------------------------------------------- #


def test_soft_fail_when_assert_fn_raises_returns_none():
    def boom(_r):
        raise RuntimeError("assert_fn blew up")

    det = status_truth(assert_fn=boom)
    # Must not propagate the RuntimeError; soft-fail to None.
    assert det.check(_step({"status": 200})) is None


def test_soft_fail_when_result_access_explodes_returns_none():
    class Hostile:
        @property
        def status(self):  # exploding property
            raise ValueError("nope")

        def __getitem__(self, k):
            raise ValueError("nope")

    det = status_truth(assert_fn=lambda r: False)
    assert det.check(_step(Hostile())) is None


# --------------------------------------------------------------------------- #
# Registry wiring + factory identity
# --------------------------------------------------------------------------- #


def test_factory_builds_detector_and_name_matches():
    det = detectors.status_truth(assert_fn=lambda r: True)
    assert isinstance(det, StatusTruthDetector)
    assert det.name == "status_truth"


def test_registered_free_tier_and_makeable():
    assert "status_truth" in config.available()
    assert config.tier_of("status_truth") == "free"
    inst = config.make("status_truth", assert_fn=lambda r: False)
    assert isinstance(inst, StatusTruthDetector)


# --------------------------------------------------------------------------- #
# End-to-end through Guard
# --------------------------------------------------------------------------- #


def test_guard_raises_on_200_but_wrong():
    guard = Guard([status_truth(assert_fn=lambda r: r.get("body") != "err")])
    with pytest.raises(GuardFinding) as ei:
        guard.run("call_api", lambda: {"status": 200, "body": "err"})
    findings = ei.value.findings
    assert len(findings) == 1 and findings[0].detector == "status_truth"


def test_guard_passes_through_when_correct():
    guard = Guard([status_truth(assert_fn=lambda r: r.get("body") == "ok")])
    out = guard.run("call_api", lambda: {"status": 200, "body": "ok"})
    assert out == {"status": 200, "body": "ok"}  # returned, not raised
