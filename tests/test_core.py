"""Core tests: Guard composition, soft-fail, and raise_on_finding behavior.

These cover the contract that matters most for a guardrail library:
* detectors compose (multiple run; all matching findings are collected);
* a detector that *throws* never crashes the user's call (soft-fail);
* ``raise_on_finding`` toggles raise-vs-return, and a clean run returns the
  result untouched;
* the sink receives findings, and a broken sink also never crashes the call.
"""

from __future__ import annotations

import datetime as dt

import pytest

from silentcheck import Detector, Finding, Guard, GuardFinding, Step


# --------------------------------------------------------------------------- #
# Test doubles (pure, dependency-injected — no clock/network)
# --------------------------------------------------------------------------- #


class AlwaysFires(Detector):
    """A detector that always reports a finding."""

    def __init__(self, name: str = "always", severity: str = "high") -> None:
        self.name = name
        self._severity = severity

    def check(self, step: Step) -> Finding | None:
        return Finding(
            detector=self.name,
            severity=self._severity,
            step=step.name,
            evidence=f"fired on result={step.result!r}",
            ts="2026-06-04T00:00:00+00:00",
        )


class NeverFires(Detector):
    """A detector that never reports anything."""

    name = "never"

    def check(self, step: Step) -> Finding | None:
        return None


class Exploding(Detector):
    """A deliberately-broken detector that raises on every check.

    The whole point of the library: this must NOT crash ``run``.
    """

    name = "exploding"

    def check(self, step: Step) -> Finding | None:
        raise RuntimeError("detector bug: this must be swallowed by Guard")


class ResultMatchesExpects(Detector):
    """A small content detector: fires when result != expects.

    Demonstrates a detector reading ``Step.result`` + ``Step.expects`` purely.
    """

    name = "matches_expects"

    def check(self, step: Step) -> Finding | None:
        if step.expects is not None and str(step.result) != step.expects:
            return Finding(
                detector=self.name,
                severity="med",
                step=step.name,
                evidence=f"expected {step.expects!r} but got {step.result!r}",
            )
        return None


class ListSink:
    """An in-memory sink (duck-typed: has .write)."""

    def __init__(self) -> None:
        self.findings: list[Finding] = []

    def write(self, finding: Finding) -> None:
        self.findings.append(finding)


class BrokenSink:
    """A sink whose write() always raises."""

    def write(self, finding: Finding) -> None:
        raise IOError("disk on fire")


# --------------------------------------------------------------------------- #
# Composition
# --------------------------------------------------------------------------- #


def test_run_returns_result_when_no_detector_fires():
    guard = Guard([NeverFires()], raise_on_finding=True)
    out = guard.run("step1", lambda: 42)
    assert out == 42


def test_run_forwards_kwargs_to_fn():
    guard = Guard([NeverFires()])
    out = guard.run("add", lambda a, b: a + b, a=2, b=3)
    assert out == 5


def test_composition_collects_findings_from_all_firing_detectors():
    sink = ListSink()
    guard = Guard(
        [AlwaysFires("d1"), NeverFires(), AlwaysFires("d2")],
        raise_on_finding=False,
        sink=sink,
    )
    out = guard.run("multi", lambda: "x")
    assert out == "x"
    # Both firing detectors recorded; the silent one did not.
    names = sorted(f.detector for f in sink.findings)
    assert names == ["d1", "d2"]


def test_content_detector_reads_result_and_expects():
    sink = ListSink()
    guard = Guard([ResultMatchesExpects()], raise_on_finding=False, sink=sink)
    # result != expects -> fires
    guard.run("post", lambda: "500", expects="200")
    assert len(sink.findings) == 1
    assert sink.findings[0].detector == "matches_expects"
    # result == expects -> clean
    sink.findings.clear()
    guard.run("post", lambda: "200", expects="200")
    assert sink.findings == []


# --------------------------------------------------------------------------- #
# Soft-fail: a throwing detector must NEVER crash run()
# --------------------------------------------------------------------------- #


def test_exploding_detector_does_not_crash_run():
    guard = Guard([Exploding()], raise_on_finding=True)
    # Must return normally despite the detector raising internally.
    out = guard.run("safe", lambda: "result")
    assert out == "result"


def test_exploding_detector_isolated_from_good_detectors():
    sink = ListSink()
    guard = Guard(
        [Exploding(), AlwaysFires("good"), Exploding()],
        raise_on_finding=False,
        sink=sink,
    )
    out = guard.run("mix", lambda: "ok")
    assert out == "ok"
    # The good detector still fires; the two exploding ones are swallowed.
    assert [f.detector for f in sink.findings] == ["good"]


def test_exploding_detector_with_raise_on_finding_still_returns_when_alone():
    # No *valid* finding is produced, so even with raise_on_finding=True there
    # is nothing to raise.
    guard = Guard([Exploding()], raise_on_finding=True)
    assert guard.run("s", lambda: 1) == 1


def test_fn_exception_propagates_unchanged():
    # silentcheck does not swallow the user's own errors — only adds detection
    # on top of a returned result.
    guard = Guard([AlwaysFires()], raise_on_finding=True)

    def boom():
        raise ValueError("user code failed")

    with pytest.raises(ValueError, match="user code failed"):
        guard.run("explodes", boom)


# --------------------------------------------------------------------------- #
# raise_on_finding behavior
# --------------------------------------------------------------------------- #


def test_raise_on_finding_true_raises_guardfinding():
    guard = Guard([AlwaysFires("d")], raise_on_finding=True)
    with pytest.raises(GuardFinding) as exc:
        guard.run("step", lambda: "x")
    assert len(exc.value.findings) == 1
    assert exc.value.findings[0].detector == "d"


def test_raise_on_finding_false_returns_result_and_does_not_raise():
    sink = ListSink()
    guard = Guard([AlwaysFires("d")], raise_on_finding=False, sink=sink)
    out = guard.run("step", lambda: "payload")
    assert out == "payload"
    assert len(sink.findings) == 1  # still logged


def test_guardfinding_carries_all_findings():
    guard = Guard([AlwaysFires("a"), AlwaysFires("b")], raise_on_finding=True)
    with pytest.raises(GuardFinding) as exc:
        guard.run("step", lambda: 0)
    assert sorted(f.detector for f in exc.value.findings) == ["a", "b"]


# --------------------------------------------------------------------------- #
# Sink robustness
# --------------------------------------------------------------------------- #


def test_findings_logged_to_sink_before_raise():
    sink = ListSink()
    guard = Guard([AlwaysFires("d")], raise_on_finding=True, sink=sink)
    with pytest.raises(GuardFinding):
        guard.run("step", lambda: "x")
    # Even though it raised, the finding was persisted first.
    assert len(sink.findings) == 1


def test_broken_sink_does_not_crash_run():
    # A failing sink must also never crash the user's agent.
    guard = Guard([AlwaysFires("d")], raise_on_finding=False, sink=BrokenSink())
    out = guard.run("step", lambda: "ok")
    assert out == "ok"


def test_no_sink_is_fine():
    guard = Guard([AlwaysFires("d")], raise_on_finding=False, sink=None)
    assert guard.run("step", lambda: "ok") == "ok"


# --------------------------------------------------------------------------- #
# Decorator + context manager forms
# --------------------------------------------------------------------------- #


def test_decorator_step_returns_result_and_fires():
    sink = ListSink()
    guard = Guard([AlwaysFires("d")], raise_on_finding=False, sink=sink)

    @guard.step("decorated", expects="x")
    def work(a, b):
        return a * b

    assert work(2, 3) == 6
    assert len(sink.findings) == 1
    assert sink.findings[0].step == "decorated"


def test_decorator_defaults_step_name_to_fn_name():
    sink = ListSink()
    guard = Guard([AlwaysFires("d")], raise_on_finding=False, sink=sink)

    @guard.step()
    def my_named_fn():
        return 1

    my_named_fn()
    assert sink.findings[0].step == "my_named_fn"


def test_decorator_raises_when_configured():
    guard = Guard([AlwaysFires("d")], raise_on_finding=True)

    @guard.step("dstep")
    def work():
        return "x"

    with pytest.raises(GuardFinding):
        work()


def test_context_manager_evaluates_result_on_exit():
    sink = ListSink()
    guard = Guard([ResultMatchesExpects()], raise_on_finding=False, sink=sink)
    with guard.check("ctx", expects="200") as rec:
        rec.result = "500"
    assert len(sink.findings) == 1
    assert sink.findings[0].step == "ctx"


def test_context_manager_raises_on_finding():
    guard = Guard([AlwaysFires("d")], raise_on_finding=True)
    with pytest.raises(GuardFinding):
        with guard.check("ctx") as rec:
            rec.result = "anything"


def test_context_manager_block_exception_propagates_and_skips_detection():
    sink = ListSink()
    guard = Guard([AlwaysFires("d")], raise_on_finding=True, sink=sink)
    with pytest.raises(KeyError):
        with guard.check("ctx") as rec:
            rec.result = "partial"
            raise KeyError("inside block")
    # Block raised -> no result to inspect -> no findings recorded/raised by guard.
    assert sink.findings == []


# --------------------------------------------------------------------------- #
# Data model sanity
# --------------------------------------------------------------------------- #


def test_finding_default_ts_is_iso_utc():
    f = Finding(detector="d", severity="low", step="s", evidence="e")
    # Parses as an ISO-8601 timestamp and is timezone-aware.
    parsed = dt.datetime.fromisoformat(f.ts)
    assert parsed.tzinfo is not None


def test_finding_as_dict_roundtrip_keys():
    f = Finding(detector="d", severity="high", step="s", evidence="e", ts="T")
    assert f.as_dict() == {
        "detector": "d",
        "severity": "high",
        "step": "s",
        "evidence": "e",
        "ts": "T",
    }


def test_step_defaults():
    s = Step(name="n", result=123)
    assert s.expects is None
    assert s.meta == {}


def test_detector_is_abstract():
    with pytest.raises(TypeError):
        Detector()  # type: ignore[abstract]
