"""``swallowed_error`` detector: caught-and-suppressed exception under a "success".

The classic silent failure: a step's body hit an exception, a broad
``except`` swallowed it, and the step *still* returned a success-shaped result.
The error never surfaced — no raise, no non-ok status — so the agent (and the
human) believe the work happened when it did not.

This detector fires when a guarded :class:`~silentcheck.core.Step` carries
evidence of a *swallowed* exception (in ``meta`` or in the result itself) while
the *outcome still looks successful*. Both halves are required:

* **Evidence of a caught error.** Any of the conventional keys is treated as a
  swallowed-exception marker when truthy:
  ``swallowed_exc``, ``swallowed_error``, ``error``, ``exception``, ``exc``,
  ``traceback`` (configurable via ``error_keys``). The same keys are also
  inspected on the result when it is a mapping.
* **A success-shaped outcome.** If the result *itself* clearly signals failure
  (e.g. ``{"ok": False}``, ``{"status": "error"}``, ``{"success": False}``)
  then the error was *not* swallowed — it was reported — so the detector stays
  silent. A success-shaped (or merely non-failing) result alongside an error
  marker is the bug.

Design contract (DESIGN.md §4/§6):

* **Pure over injected deps.** The only ambient dependency is the clock, taken
  as an injectable ``now_fn`` so unit tests need no real time source. There is
  no network or filesystem dependency.
* **Soft-fail.** ``check`` never raises into the caller's agent: any internal
  error is downgraded to "no finding" (``Guard`` also wraps this, but the
  detector is defensive in its own right).
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from ..core import Detector, Finding, Step


__all__ = ["SwallowedErrorDetector", "swallowed_error"]


#: Keys whose truthy presence marks a caught-and-suppressed exception.
DEFAULT_ERROR_KEYS: tuple[str, ...] = (
    "swallowed_exc",
    "swallowed_error",
    "error",
    "errors",
    "exception",
    "exc",
    "traceback",
)

#: ``(key, failure_value)`` pairs that mean the result *reported* the failure
#: (so it was not actually swallowed). Matching is case-insensitive for the
#: string sentinels.
_FAILURE_SIGNALS: tuple[tuple[str, Any], ...] = (
    ("ok", False),
    ("success", False),
    ("succeeded", False),
    ("status", "error"),
    ("status", "failed"),
    ("status", "failure"),
    ("status", "fail"),
    ("result", "error"),
    ("outcome", "error"),
)


def _is_truthy_error_marker(value: Any) -> bool:
    """Whether ``value`` looks like a real captured-error payload (not empty)."""
    if value is None:
        return False
    if isinstance(value, bool):
        # A bare ``error: True`` is a deliberate error marker; ``False`` is not.
        return value
    if isinstance(value, str):
        return value.strip() != ""
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    # Any other non-None object (an exception instance, etc.) counts.
    return True


class SwallowedErrorDetector(Detector):
    """Fires when an exception was caught/suppressed but the step reported success.

    Args:
        error_keys: meta/result keys whose truthy value marks a swallowed
            exception. Defaults to :data:`DEFAULT_ERROR_KEYS`.
        severity:   severity to stamp on the finding (default ``"high"`` — a
            swallowed error under a green status is the library's headline
            failure mode).
        now_fn:     injectable clock returning an ISO-8601 timestamp string for
            the finding. Defaults to the :class:`Finding` factory's own clock
            (i.e. left unset on the Finding) when ``None``.
    """

    name = "swallowed_error"

    def __init__(
        self,
        *,
        error_keys: Sequence[str] | None = None,
        severity: str = "high",
        now_fn: Callable[[], str] | None = None,
    ) -> None:
        self.error_keys: tuple[str, ...] = tuple(error_keys) if error_keys else DEFAULT_ERROR_KEYS
        self.severity = severity
        self._now_fn = now_fn

    # -- helpers ------------------------------------------------------------ #

    def _find_error_marker(self, container: Mapping[str, Any]) -> tuple[str, Any] | None:
        """Return ``(key, value)`` for the first truthy error marker, else None."""
        for key in self.error_keys:
            if key in container:
                value = container[key]
                if _is_truthy_error_marker(value):
                    return key, value
        return None

    @staticmethod
    def _result_reports_failure(result: Any) -> bool:
        """True if the *result itself* clearly signals failure (error not hidden).

        When the result already says it failed, the exception was surfaced, not
        swallowed — so the detector must stay silent to avoid a false positive.
        """
        if not isinstance(result, Mapping):
            # Non-mapping results carry no standard failure flag we can read; we
            # treat them as not-self-reporting (the meta marker decides).
            return False
        for key, failure_value in _FAILURE_SIGNALS:
            if key not in result:
                continue
            actual = result[key]
            if isinstance(failure_value, bool):
                if isinstance(actual, bool) and actual is failure_value:
                    return True
            elif isinstance(actual, str) and isinstance(failure_value, str):
                if actual.strip().lower() == failure_value:
                    return True
        return False

    def _make_finding(self, step: Step, evidence: str) -> Finding:
        kwargs: dict[str, Any] = {
            "detector": self.name,
            "severity": self.severity,
            "step": step.name,
            "evidence": evidence,
        }
        if self._now_fn is not None:
            kwargs["ts"] = self._now_fn()
        return Finding(**kwargs)

    # -- Detector API ------------------------------------------------------- #

    def check(self, step: Step) -> Finding | None:
        try:
            meta = step.meta if isinstance(step.meta, Mapping) else {}

            # 1) Look for a swallowed-exception marker in meta first, then in a
            #    mapping-shaped result (some callers stash the caught error there).
            marker = self._find_error_marker(meta)
            source = "meta"
            if marker is None and isinstance(step.result, Mapping):
                marker = self._find_error_marker(step.result)
                source = "result"
            if marker is None:
                return None  # No captured error anywhere -> nothing swallowed.

            # 2) If the result itself reports the failure, it was surfaced, not
            #    swallowed. No finding (avoid the false positive).
            if self._result_reports_failure(step.result):
                return None

            key, value = marker
            snippet = self._summarize(value)
            evidence = (
                f"caught exception was suppressed ({source}[{key!r}]={snippet}) "
                f"yet the step reported success "
                f"(result={self._summarize(step.result)})"
            )
            return self._make_finding(step, evidence)
        except Exception:
            # Soft-fail: a bug in the detector must never crash the user's agent.
            return None

    @staticmethod
    def _summarize(value: Any, *, limit: int = 120) -> str:
        """Short, safe repr of a value for the evidence string."""
        try:
            text = value if isinstance(value, str) else repr(value)
        except Exception:
            text = "<unrepresentable>"
        text = text.replace("\n", " ")
        if len(text) > limit:
            text = text[: limit - 1] + "…"
        return text


def swallowed_error(
    *,
    error_keys: Sequence[str] | None = None,
    severity: str = "high",
    now_fn: Callable[[], str] | None = None,
) -> SwallowedErrorDetector:
    """Factory for :class:`SwallowedErrorDetector` (see its docstring for args)."""
    return SwallowedErrorDetector(error_keys=error_keys, severity=severity, now_fn=now_fn)


# Self-register on import so ``config.make("swallowed_error", ...)`` works and the
# detector appears in ``config.available()``. Tier comes from the canonical
# ``config.TIERS`` table (v1: ``"free"``). Matches the status_truth convention.
from .. import config as _config  # noqa: E402  (deferred to avoid import cycle)

_config.register("swallowed_error", swallowed_error)
