"""status_truth detector: the "200-but-wrong" silent failure.

The classic silent success: a call returns an HTTP 2xx (or ``ok == True``) so
every naive check passes, yet the *content* is wrong — an error body, an empty
payload, a "success" envelope wrapping a failure. The transport says yes; the
semantics say no. Nobody notices because the status code lied.

This detector fires ``high`` when **both** hold:

1. the result *looks* successful — an HTTP 2xx status, or a truthy ``ok`` flag
   (the two cheapest, most common success signals an agent's tool returns), and
2. a caller-supplied ``assert_fn(result)`` — the real semantic check — returns
   a falsey value.

If the caller gives no ``assert_fn`` there is nothing to contradict the status,
so the detector is a deliberate no-op (returns ``None``). It only ever speaks
when it has positive evidence that a *successful-looking* result is wrong; it
never second-guesses a result that did not claim success in the first place.

Design notes (DESIGN.md §4/§6):

* **Pure over injected deps.** No clock, no network. ``now_fn`` (timestamp) and
  the semantic predicate ``assert_fn`` are injected so unit tests need neither a
  real clock nor real IO. ``assert_fn`` is supplied per-detector (it encodes
  *this* step's notion of "actually correct").
* **Soft-fail, always.** Reading an arbitrary user result is inherently risky
  (weird types, exploding ``__getitem__``/properties, an ``assert_fn`` that
  raises). Every inspection is wrapped so a bug here returns ``None`` and never
  raises into the user's agent — the same contract ``Guard`` enforces, honoured
  defensively at the source too.

Stdlib-only.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from ..core import Detector, Finding, Step


__all__ = ["StatusTruthDetector", "status_truth"]


def _utc_now_iso() -> str:
    """Default timestamp factory: timezone-aware UTC ISO-8601 string."""
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _looks_successful(result: Any) -> bool:
    """Return True if ``result`` carries a *success* signal.

    Two cheap, common signals an agent tool returns:

    * an HTTP status in the 2xx range (``status`` or ``status_code``, on a dict
      key or an attribute), or
    * a truthy ``ok`` flag (dict key or attribute) — but only when it is an
      explicit boolean-ish success marker, not merely a truthy random value.

    Every access is defensive: a missing key/attr or an exploding property must
    not be mistaken for a signal, and must never raise.
    """
    # --- HTTP status (2xx) -------------------------------------------------- #
    status = _get(result, "status")
    if status is None:
        status = _get(result, "status_code")
    if _is_2xx(status):
        return True

    # --- ok == True --------------------------------------------------------- #
    ok = _get(result, "ok")
    if ok is True:  # strictly True, not just truthy, to avoid false signals
        return True

    return False


def _get(obj: Any, key: str) -> Any:
    """Best-effort read of ``key`` from a mapping key *or* an attribute.

    Returns ``None`` on anything unexpected (missing, raising property, etc.).
    Never raises — this is the soft-fail boundary for result inspection.
    """
    # Mapping-style access first (the common tool-result shape is a dict).
    try:
        if hasattr(obj, "__getitem__") and not isinstance(obj, (str, bytes)):
            try:
                return obj[key]  # type: ignore[index]
            except (KeyError, IndexError, TypeError):
                pass
    except Exception:
        pass
    # Then attribute access (e.g. a requests.Response-like object).
    try:
        return getattr(obj, key, None)
    except Exception:
        return None


def _is_2xx(status: Any) -> bool:
    """True if ``status`` is (or parses to) an int in [200, 300). Never raises."""
    try:
        code = int(status)
    except (TypeError, ValueError):
        return False
    return 200 <= code < 300


class StatusTruthDetector(Detector):
    """Detect a successful-looking result that fails its semantic check.

    Args:
        assert_fn: the real correctness predicate for the guarded step. Given
            the step's ``result``, it returns truthy when the result is actually
            correct. If ``None`` (the default), the detector is a no-op — there
            is no ground truth to contradict the status code.
        severity:  severity to report (default ``"high"`` — a lying success is
            the worst kind of silent failure: every cheap check passed).
        now_fn:    injectable timestamp factory (for deterministic tests).

    The detector fires only when the result *claims* success (HTTP 2xx or
    ``ok is True``) **and** ``assert_fn(result)`` is falsey. A failing-looking
    result, or a passing ``assert_fn``, yields ``None``.
    """

    name = "status_truth"

    def __init__(
        self,
        assert_fn: Callable[[Any], Any] | None = None,
        *,
        severity: str = "high",
        now_fn: Callable[[], str] = _utc_now_iso,
    ) -> None:
        self.assert_fn = assert_fn
        self.severity = severity
        self.now_fn = now_fn

    def check(self, step: Step) -> Finding | None:
        # No semantic predicate -> nothing to contradict the status -> no-op.
        if self.assert_fn is None:
            return None

        try:
            result = step.result

            # Only meaningful when the result *looks* successful. A genuinely
            # failing-looking result is not a "silent" success — other detectors
            # (or the caller's own error handling) own that case.
            if not _looks_successful(result):
                return None

            # The semantic check is the ground truth. A truthy verdict means the
            # successful-looking result is also actually correct -> no finding.
            if self.assert_fn(result):
                return None

            # 200-but-wrong: transport says success, semantics say failure.
            evidence = (
                "result reports success (HTTP 2xx or ok=True) but the supplied "
                "assert_fn rejected it: the status code is lying about the "
                "outcome (200-but-wrong silent failure)"
            )
            return Finding(
                detector=self.name,
                severity=self.severity,
                step=step.name,
                evidence=evidence,
                ts=self.now_fn(),
            )
        except Exception:
            # Soft-fail: a bug in inspection or in the user's assert_fn must
            # never crash the agent. No finding is the safe default.
            return None


def status_truth(
    assert_fn: Callable[[Any], Any] | None = None,
    *,
    severity: str = "high",
    now_fn: Callable[[], str] = _utc_now_iso,
) -> StatusTruthDetector:
    """Factory for :class:`StatusTruthDetector` (see its docstring for args)."""
    return StatusTruthDetector(assert_fn, severity=severity, now_fn=now_fn)


# Self-register on import so ``config.make("status_truth", ...)`` works and the
# detector appears in ``config.available()``. Tier comes from the canonical
# TIERS table (v1: "free").
from .. import config as _config  # noqa: E402  (deferred to avoid import cycle)

_config.register("status_truth", status_truth)
