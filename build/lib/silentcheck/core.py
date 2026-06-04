"""silentcheck core: data model + Guard orchestration.

Stdlib-only by design (DESIGN.md §6). No detector logic lives here — only the
orchestration and the data types every detector and sink agree on.

Design invariants enforced here:

* A detector that raises NEVER crashes the user's agent. ``Guard.run`` calls the
  user's ``fn`` first, then runs each detector inside a try/except. A buggy
  detector is downgraded to "no finding" (soft-fail). This is the whole point of
  the library: it must be safer to wrap a call than not to.
* Detectors are *pure* over their injected dependencies. The data model carries
  no clock and no network; anything time/IO-shaped is injected into the detector
  itself (e.g. ``now_fn``, ``reachability_fn``) so unit tests need no real clock
  or socket. ``core`` does not import ``socket``, ``time`` for logic, etc.
"""

from __future__ import annotations

import datetime as _dt
import functools
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Sequence


__all__ = [
    "Finding",
    "Step",
    "Detector",
    "Guard",
    "GuardFinding",
]


# --------------------------------------------------------------------------- #
# Data model
# --------------------------------------------------------------------------- #

#: Allowed severities, highest-impact first. Detectors should pick one of these.
SEVERITIES: tuple[str, ...] = ("high", "med", "low")


def _utc_now_iso() -> str:
    """Default timestamp factory: timezone-aware UTC ISO-8601 string."""
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


@dataclass
class Finding:
    """A single silent-failure detection.

    Attributes:
        detector: name of the detector that fired (matches ``Detector.name``).
        severity: one of ``"high" | "med" | "low"``.
        step:     name of the guarded step the finding is about.
        evidence: short human-readable explanation of *why* it fired.
        ts:       ISO-8601 timestamp (UTC). Defaults to "now" at construction.
    """

    detector: str
    severity: str
    step: str
    evidence: str
    ts: str = field(default_factory=_utc_now_iso)

    def as_dict(self) -> dict[str, str]:
        """Plain-dict view, suitable for JSON serialisation by a sink."""
        return {
            "detector": self.detector,
            "severity": self.severity,
            "step": self.step,
            "evidence": self.evidence,
            "ts": self.ts,
        }


@dataclass
class Step:
    """A guarded unit of work and its outcome.

    This is the object handed to every ``Detector.check``. It is built by
    ``Guard.run`` *after* the user's function has executed, so ``result`` is the
    real return value the detectors inspect.

    Attributes:
        name:    the step name (e.g. ``"post_to_webhook"``).
        result:  whatever the guarded function returned.
        expects: optional caller-supplied description of the expected outcome
                 (e.g. ``"200 + persisted row"``). Detectors may parse it.
        meta:    free-form context a caller can attach (e.g. the sink URL for
                 ``dead_sink``, a freshness budget for ``stale_read``).
    """

    name: str
    result: Any
    expects: str | None = None
    meta: dict = field(default_factory=dict)


class Detector(ABC):
    """Base class for all detectors.

    Contract:
        * ``name`` uniquely identifies the detector (used in findings + registry).
        * ``check(step)`` returns a :class:`Finding` when a silent failure is
          detected, else ``None``.
        * Implementations MUST be pure over their injected dependencies. Anything
          time- or IO-shaped (clock, network reachability, filesystem) is passed
          into ``__init__`` as an injectable callable so tests need no real
          clock/network. See the bundled detectors for the convention
          (``now_fn``, ``reachability_fn``, ...).
        * ``check`` SHOULD NOT raise. Even so, ``Guard`` wraps every call in a
          soft-fail guard, so a bug here can never reach the user's agent.
    """

    #: Stable, unique detector name. Subclasses MUST set this.
    name: str = "detector"

    @abstractmethod
    def check(self, step: Step) -> Finding | None:  # pragma: no cover - abstract
        """Inspect ``step`` and return a Finding if a silent failure is found."""
        raise NotImplementedError


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class GuardFinding(Exception):
    """Raised by ``Guard.run`` when detectors fire and ``raise_on_finding`` is set.

    Carries the structured findings so a caller can ``except GuardFinding as e``
    and inspect ``e.findings`` (or log them).
    """

    def __init__(self, findings: Sequence[Finding]):
        self.findings: list[Finding] = list(findings)
        detectors = ", ".join(sorted({f.detector for f in self.findings})) or "?"
        super().__init__(
            f"silentcheck: {len(self.findings)} finding(s) "
            f"from [{detectors}] — silent failure detected"
        )


# --------------------------------------------------------------------------- #
# Guard
# --------------------------------------------------------------------------- #

# A sink is any object with a ``write(finding: Finding) -> None`` method.
# (report.JsonlSink is the bundled implementation; tests may pass a list-like
# stub.) We deliberately duck-type rather than import report.py into core to keep
# the dependency arrow core <- report (report depends on core, never the reverse).


class Guard:
    """Wrap an agent's LLM/tool calls and run silent-failure detectors on each.

    Args:
        detectors:        the detector battery to run on every guarded step.
        raise_on_finding: if True (default), ``run`` raises :class:`GuardFinding`
                          when any detector fires; if False it returns the
                          result and only logs the findings.
        sink:             optional object with ``write(Finding)`` to persist
                          findings (typically ``report.JsonlSink``). If omitted,
                          findings are not persisted (only raised/returned).

    The core guarantee: wrapping a call with ``Guard`` is always at least as safe
    as calling it directly. ``run`` invokes the user's ``fn`` first; detector
    bugs are isolated and downgraded to no-finding (soft-fail), so the only new
    exception a caller can see is the intentional :class:`GuardFinding`.
    """

    def __init__(
        self,
        detectors: list[Detector],
        *,
        raise_on_finding: bool = True,
        sink: Any | None = None,
    ) -> None:
        self.detectors: list[Detector] = list(detectors)
        self.raise_on_finding = raise_on_finding
        self.sink = sink

    # -- internal helpers --------------------------------------------------- #

    def _run_detectors(self, step: Step) -> list[Finding]:
        """Run every detector against ``step``, soft-failing on detector bugs.

        A detector that raises (or returns a non-``Finding`` truthy value) is
        treated as producing no finding. It never propagates to the caller.
        """
        findings: list[Finding] = []
        for det in self.detectors:
            try:
                finding = det.check(step)
            except Exception:
                # Soft-fail: a broken detector must never crash the user's agent.
                # We intentionally swallow here — that is the contract.
                continue
            if isinstance(finding, Finding):
                findings.append(finding)
        return findings

    def _emit(self, findings: list[Finding]) -> None:
        """Persist findings to the sink (if any), soft-failing on sink bugs."""
        if self.sink is None:
            return
        for finding in findings:
            try:
                self.sink.write(finding)
            except Exception:
                # A failing sink must also never crash the user's agent.
                continue

    def _evaluate(self, step: Step) -> list[Finding]:
        """Run detectors on a Step, emit findings, and raise if configured."""
        findings = self._run_detectors(step)
        if findings:
            self._emit(findings)
            if self.raise_on_finding:
                raise GuardFinding(findings)
        return findings

    # -- public API: imperative -------------------------------------------- #

    def run(
        self,
        step_name: str,
        fn: Callable[..., Any],
        *,
        expects: str | None = None,
        meta: dict | None = None,
        **kw: Any,
    ) -> Any:
        """Execute ``fn(**kw)``, run detectors on the outcome, return the result.

        Args:
            step_name: name recorded on the Step / findings.
            fn:        the function to execute (the guarded work).
            expects:   optional expected-outcome description for detectors.
            meta:      optional context dict for detectors.
            **kw:      forwarded verbatim to ``fn``.

        Returns:
            Whatever ``fn`` returned.

        Raises:
            GuardFinding: if any detector fires and ``raise_on_finding`` is True.

        Note:
            Exceptions raised by ``fn`` itself propagate unchanged — silentcheck
            does not swallow the user's errors. It only adds detection on top of
            a *returned* result.
        """
        result = fn(**kw)
        step = Step(name=step_name, result=result, expects=expects, meta=dict(meta or {}))
        self._evaluate(step)
        return result

    # -- public API: decorator --------------------------------------------- #

    def step(
        self,
        name: str | None = None,
        *,
        expects: str | None = None,
        meta: dict | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Decorator form of :meth:`run`.

        Example::

            @guard.step("post_to_webhook", expects="200 + persisted row")
            def post(...):
                ...

        The step name defaults to the wrapped function's ``__name__``.
        """

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            step_name = name or getattr(fn, "__name__", "step")

            @functools.wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                result = fn(*args, **kwargs)
                step = Step(
                    name=step_name,
                    result=result,
                    expects=expects,
                    meta=dict(meta or {}),
                )
                self._evaluate(step)
                return result

            return wrapper

        return decorator

    # -- public API: context manager --------------------------------------- #

    @contextmanager
    def check(
        self,
        step_name: str,
        *,
        expects: str | None = None,
        meta: dict | None = None,
    ) -> Iterator["_StepRecorder"]:
        """Context-manager form.

        Use when the result is produced by a block rather than a single call.
        Set the outcome via the yielded recorder; detectors run on exit::

            with guard.check("post_to_webhook", expects="200 + row") as rec:
                rec.result = do_the_thing()

        If the block raises, the error propagates and detectors are NOT run
        (there is no successful result to inspect) — consistent with ``run``.
        """
        recorder = _StepRecorder()
        yield recorder
        # Only evaluate on a clean exit (no exception escaped the block); if the
        # block raised, control never reaches here because the exception
        # propagates out of the generator's yield.
        step = Step(
            name=step_name,
            result=recorder.result,
            expects=expects,
            meta=dict(meta or {}),
        )
        self._evaluate(step)


class _StepRecorder:
    """Mutable holder for the result produced inside a ``Guard.check`` block."""

    __slots__ = ("result",)

    def __init__(self) -> None:
        self.result: Any = None
