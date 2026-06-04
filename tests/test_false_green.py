"""Tests for the false_green detector.

Contract under test (DESIGN.md §4, task spec):
  Fires (high) when a step result signals success/ok/done BUT no verifiable
  artifact exists. Artifact verification is an INJECTED ``artifact_check``
  callable so the test needs no real network/filesystem/clock. Soft-fails
  (returns None, never raises) on any internal error.

Required cases:
  * POSITIVE (must catch): result={"ok": True}, artifact_check=lambda: False -> fires.
  * NEGATIVE (must NOT false-positive): artifact_check=lambda: True -> None.
"""

from __future__ import annotations

from silentcheck import Finding, Guard, GuardFinding, Step, detectors
from silentcheck import config
from silentcheck.detectors.false_green import FalseGreenDetector, false_green


FIXED_TS = "2026-06-04T00:00:00+00:00"


def _det(artifact_check=None, **kw):
    """Build a detector with a fixed clock so ``ts`` is deterministic."""
    return false_green(artifact_check=artifact_check, now_fn=lambda: FIXED_TS, **kw)


# --------------------------------------------------------------------------- #
# POSITIVE: success claimed, artifact verifiably absent -> must fire (high)
# --------------------------------------------------------------------------- #


def test_positive_ok_true_but_no_artifact_fires():
    det = _det(artifact_check=lambda: False)
    step = Step(name="post_to_webhook", result={"ok": True}, expects="200 + persisted row")
    finding = det.check(step)

    assert finding is not None, "false green (ok:True + no artifact) must be caught"
    assert isinstance(finding, Finding)
    assert finding.detector == "false_green"
    assert finding.severity == "high"
    assert finding.step == "post_to_webhook"
    assert finding.ts == FIXED_TS
    assert "artifact" in finding.evidence.lower()


def test_positive_minimal_spec_case():
    # Exact spec line: result={ok:True}, artifact_check=lambda:False -> fires.
    finding = _det(artifact_check=lambda: False).check(Step("s", {"ok": True}))
    assert finding is not None and finding.severity == "high"


def test_positive_expects_artifact_but_result_has_none():
    # No artifact_check injected; the caller's ``expects`` demands an artifact
    # (a permalink/url) and the success result carries none -> fire.
    det = _det()  # no artifact_check
    step = Step(name="yt_post", result={"status": "done"}, expects="published permalink url")
    finding = det.check(step)
    assert finding is not None
    assert finding.severity == "high"
    assert "expects" in finding.evidence.lower()


def test_positive_status_success_string():
    det = _det(artifact_check=lambda: False)
    finding = det.check(Step("ingest", {"status": "success"}))
    assert finding is not None


def test_positive_bare_done_string_result():
    det = _det(artifact_check=lambda: False)
    finding = det.check(Step("job", "done"))
    assert finding is not None


# --------------------------------------------------------------------------- #
# NEGATIVE: must NOT false-positive
# --------------------------------------------------------------------------- #


def test_negative_artifact_present_does_not_fire():
    # Exact spec line: artifact_check=lambda:True -> None.
    det = _det(artifact_check=lambda: True)
    step = Step(name="post_to_webhook", result={"ok": True}, expects="200 + persisted row")
    assert det.check(step) is None


def test_negative_no_success_signal_does_not_fire():
    # A plain data result with no ok/done/status success claim is out of scope.
    det = _det(artifact_check=lambda: False)
    assert det.check(Step("read", {"rows": [1, 2, 3]})) is None


def test_negative_explicit_failure_is_not_a_false_green():
    # An honestly-red step ({"ok": False} / status="error") must not be flagged
    # as a *false* green — it isn't claiming success.
    det = _det(artifact_check=lambda: False)
    assert det.check(Step("a", {"ok": False})) is None
    assert det.check(Step("b", {"status": "error"})) is None


def test_negative_success_with_artifact_in_result_and_no_check():
    # No artifact_check, expects an artifact, but the result clearly carries one
    # (a non-empty url) -> do not false-positive.
    det = _det()
    step = Step(
        name="post",
        result={"ok": True, "url": "https://example.com/p/1"},
        expects="a published url",
    )
    assert det.check(step) is None


def test_negative_success_no_check_no_expects():
    # Success claimed, but the caller injected neither an artifact_check nor an
    # artifact-demanding ``expects`` -> we have no evidence the artifact is
    # missing, so we must not fire (conservative; avoids noise).
    det = _det()
    assert det.check(Step("s", {"ok": True})) is None


def test_negative_empty_url_artifact_check_true_still_passes():
    # artifact_check is authoritative: if it says the artifact exists, we trust
    # it even though the result's inline url is empty.
    det = _det(artifact_check=lambda: True)
    assert det.check(Step("s", {"ok": True, "url": ""}, expects="url")) is None


# --------------------------------------------------------------------------- #
# Soft-fail + purity: a detector must never raise into the user's agent
# --------------------------------------------------------------------------- #


def test_soft_fail_buggy_artifact_check_does_not_raise():
    def boom() -> bool:
        raise RuntimeError("db connection exploded")

    det = _det(artifact_check=boom)
    # A broken artifact_check must not raise, and must not be treated as proof
    # of an artifact. With no usable verification and no artifact-demanding
    # expects, the conservative result is None (no finding) -- but crucially:
    # NO exception escapes.
    assert det.check(Step("s", {"ok": True})) is None


def test_soft_fail_buggy_check_falls_through_to_expects():
    def boom() -> bool:
        raise RuntimeError("nope")

    det = _det(artifact_check=boom)
    # Broken check + expects-an-artifact + result-has-none -> still catch it via
    # the expects path (and still no raise).
    finding = det.check(Step("s", {"ok": True}, expects="persisted row id"))
    assert finding is not None and finding.severity == "high"


def test_soft_fail_exotic_result_type_returns_none():
    class Weird:
        def __bool__(self):  # pragma: no cover - defensive
            raise ValueError("cannot coerce")

    det = _det(artifact_check=lambda: False)
    # Must not raise regardless of how strange the result object is.
    assert det.check(Step("s", Weird())) is None


# --------------------------------------------------------------------------- #
# Wiring: registry + Guard integration (the real integration path)
# --------------------------------------------------------------------------- #


def test_factory_and_registry_wired():
    assert isinstance(false_green(), FalseGreenDetector)
    assert FalseGreenDetector.name == "false_green"
    # Importing the package self-registers the factory at tier "free".
    assert "false_green" in config.available()
    assert "false_green" in config.available("free")
    assert config.tier_of("false_green") == "free"
    assert isinstance(config.make("false_green"), FalseGreenDetector)
    # The detectors namespace resolves it too.
    assert detectors.false_green is false_green


def test_guard_raises_on_false_green():
    guard = Guard([_det(artifact_check=lambda: False)])
    try:
        guard.run("post", lambda: {"ok": True}, expects="persisted row")
    except GuardFinding as exc:
        assert len(exc.findings) == 1
        assert exc.findings[0].detector == "false_green"
    else:  # pragma: no cover - must have raised
        raise AssertionError("Guard should have raised GuardFinding on a false green")


def test_guard_passes_when_artifact_verified():
    guard = Guard([_det(artifact_check=lambda: True)])
    # No finding -> returns the result unchanged, no raise.
    assert guard.run("post", lambda: {"ok": True}, expects="persisted row") == {"ok": True}
