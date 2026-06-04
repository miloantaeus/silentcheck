"""stale_read detector: fire when a result's timestamp is older than its budget.

Silent-failure shape (DESIGN.md §4): an agent reads a value that *looks* fine
but is stale — a cached price, a control-plane snapshot whose writer died, a
"latest" file that stopped updating. The call returned 200/ok, so nothing else
notices. ``stale_read`` notices: it pulls a timestamp out of the result and
fires when ``now - ts`` exceeds a freshness budget.

Design contract (see ``core.Detector``):

* **Pure over injected deps.** The clock is injected as ``now_fn`` so tests need
  no real time. The timestamp is extracted from the result via an injected
  ``ts_key`` (a key/path into a mapping) or ``ts_fn`` (an arbitrary extractor),
  so the detector never reaches into the network or filesystem.
* **Soft-fail.** Any internal error (no timestamp present, unparseable value,
  a throwing ``ts_fn``) is downgraded to "no finding" -> ``None``. The detector
  never raises into the user's agent. ``Guard`` wraps ``check`` as well, but we
  keep our own guard so the contract holds even if called directly.
* **No false positives without evidence.** If no timestamp can be extracted, the
  detector stays silent (``None``) rather than guessing.

Factory: ``stale_read(...)`` (same-named per the detectors-package convention).
Self-registers under ``"stale_read"`` (tier ``"free"``) on import.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from ..config import register
from ..core import Detector, Finding, Step


__all__ = ["StaleReadDetector", "stale_read"]


#: Default freshness budget if neither the factory nor ``step.meta`` supplies one.
DEFAULT_FRESHNESS_BUDGET_SECONDS: float = 600.0

#: ``step.meta`` key a caller can use to override the budget per-step.
META_BUDGET_KEY: str = "freshness_budget_seconds"

#: ``step.meta`` key a caller can use to override the timestamp key per-step.
META_TS_KEY: str = "ts_key"


def _default_now() -> _dt.datetime:
    """Injectable clock default: timezone-aware UTC ``datetime``."""
    return _dt.datetime.now(_dt.timezone.utc)


def _as_aware_utc(value: _dt.datetime) -> _dt.datetime:
    """Coerce a ``datetime`` to timezone-aware UTC (naive is assumed UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=_dt.timezone.utc)
    return value.astimezone(_dt.timezone.utc)


def _parse_ts(value: Any) -> _dt.datetime | None:
    """Best-effort parse of an extracted timestamp into aware-UTC ``datetime``.

    Accepts:
        * ``datetime`` (naive treated as UTC),
        * ISO-8601 ``str`` (a trailing ``Z`` is normalised to ``+00:00``),
        * epoch seconds as ``int``/``float`` (but NOT ``bool``).

    Returns ``None`` for anything unparseable so the detector stays silent
    rather than firing on garbage.
    """
    if isinstance(value, _dt.datetime):
        return _as_aware_utc(value)
    # bool is an int subclass; never treat True/False as an epoch.
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(value), _dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith(("Z", "z")):
            raw = raw[:-1] + "+00:00"
        try:
            return _as_aware_utc(_dt.datetime.fromisoformat(raw))
        except ValueError:
            return None
    return None


def _extract_by_key(result: Any, key: str) -> Any:
    """Pull a value out of ``result`` by ``key``, supporting dotted paths.

    Works on mappings (``result["a"]["b"]`` for ``"a.b"``) and, as a fallback,
    plain attributes. Returns ``None`` if the path does not resolve.
    """
    current: Any = result
    for part in key.split("."):
        if isinstance(current, dict):
            if part not in current:
                return None
            current = current[part]
        else:
            current = getattr(current, part, None)
        if current is None:
            return None
    return current


class StaleReadDetector(Detector):
    """Fire ``med`` when the result's timestamp is older than the freshness budget.

    Args:
        now_fn:   injectable clock returning an aware ``datetime`` (default UTC now).
        ts_key:   key (or dotted path) into the result mapping to read the
                  timestamp from (e.g. ``"updated_at"`` or ``"meta.ts"``).
        ts_fn:    alternative extractor ``result -> ts`` for non-mapping results.
                  Takes precedence over ``ts_key`` when both are given.
        freshness_budget_seconds: max allowed age in seconds before firing.
        severity: severity to report (default ``"med"`` per the detector spec).

    Either ``ts_key`` or ``ts_fn`` should be provided; both may be overridden
    per-step via ``step.meta`` (``"ts_key"`` / ``"freshness_budget_seconds"``).
    If no timestamp can be extracted/parsed, ``check`` returns ``None`` (no
    false positive).
    """

    name = "stale_read"

    def __init__(
        self,
        *,
        now_fn: Callable[[], _dt.datetime] | None = None,
        ts_key: str | None = None,
        ts_fn: Callable[[Any], Any] | None = None,
        freshness_budget_seconds: float = DEFAULT_FRESHNESS_BUDGET_SECONDS,
        severity: str = "med",
    ) -> None:
        self.now_fn: Callable[[], _dt.datetime] = now_fn or _default_now
        self.ts_key = ts_key
        self.ts_fn = ts_fn
        self.freshness_budget_seconds = freshness_budget_seconds
        self.severity = severity

    # -- internal helpers --------------------------------------------------- #

    def _resolve_budget(self, step: Step) -> float:
        """Per-step ``meta`` budget overrides the instance default when valid."""
        raw = step.meta.get(META_BUDGET_KEY) if step.meta else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        return self.freshness_budget_seconds

    def _extract_ts(self, step: Step) -> Any:
        """Pull the raw timestamp value out of the step's result.

        Precedence: instance ``ts_fn`` > per-step ``meta['ts_key']`` >
        instance ``ts_key``.
        """
        if self.ts_fn is not None:
            return self.ts_fn(step.result)
        key = None
        if step.meta:
            meta_key = step.meta.get(META_TS_KEY)
            if isinstance(meta_key, str):
                key = meta_key
        if key is None:
            key = self.ts_key
        if key is None:
            return None
        return _extract_by_key(step.result, key)

    # -- public API --------------------------------------------------------- #

    def check(self, step: Step) -> Finding | None:
        """Return a Finding if the result's timestamp exceeds the budget, else None."""
        try:
            raw_ts = self._extract_ts(step)
            if raw_ts is None:
                # No timestamp present -> nothing to judge. Stay silent.
                return None
            ts = _parse_ts(raw_ts)
            if ts is None:
                # Unparseable timestamp -> don't fire on garbage.
                return None

            now = _as_aware_utc(self.now_fn())
            budget = self._resolve_budget(step)
            age_seconds = (now - ts).total_seconds()

            if age_seconds <= budget:
                return None

            return Finding(
                detector=self.name,
                severity=self.severity,
                step=step.name,
                evidence=(
                    f"result timestamp is {age_seconds:.0f}s old "
                    f"(budget {budget:.0f}s); ts={ts.isoformat()} "
                    f"now={now.isoformat()} — likely stale read"
                ),
            )
        except Exception:
            # Soft-fail: a detector bug must never crash the user's agent.
            return None


def stale_read(
    *,
    now_fn: Callable[[], _dt.datetime] | None = None,
    ts_key: str | None = None,
    ts_fn: Callable[[Any], Any] | None = None,
    freshness_budget_seconds: float = DEFAULT_FRESHNESS_BUDGET_SECONDS,
    severity: str = "med",
) -> StaleReadDetector:
    """Factory for :class:`StaleReadDetector` (see its docstring for args)."""
    return StaleReadDetector(
        now_fn=now_fn,
        ts_key=ts_key,
        ts_fn=ts_fn,
        freshness_budget_seconds=freshness_budget_seconds,
        severity=severity,
    )


# Self-register on import so ``config.make("stale_read", ...)`` works and the
# detector shows up in ``config.available()``. Tier is 'free' per the v1 table.
register("stale_read", stale_read, tier="free")
