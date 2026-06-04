"""false_green detector: success claimed, no verifiable artifact.

The single most common silent failure in agent pipelines: a step *reports*
success (``{"ok": True}``, ``"done"``, ``status == "success"``) while the thing
it was supposed to produce does not exist — the row was never written, the file
is empty, the post never published. The result looks green; the work failed.

This detector fires (``high``) when **both** hold:

1. the step result *signals success* (a truthy ``ok``/``status``/``done`` field,
   or the whole result is a success-shaped scalar like ``True`` / ``"done"``),
   **and**
2. there is *no verifiable artifact* — either an injected ``artifact_check()``
   returned falsey, or ``expects`` names an artifact that cannot be found
   anywhere in the result.

Design contract (see ``core.py`` / DESIGN.md §4/§6):

* **Injectable deps, no real IO.** Artifact verification is the caller's
  responsibility and is injected as ``artifact_check: Callable[[], bool] | None``
  (e.g. ``lambda: db.exists(row_id)`` or ``lambda: path.stat().st_size > 0``).
  The clock is injected as ``now_fn`` so the finding timestamp is deterministic
  in tests. The detector itself opens no sockets and touches no filesystem.
* **Soft-fail.** Any internal error (a buggy ``artifact_check``, an exotic result
  type) is swallowed and the detector returns ``None``. A detector must never
  raise into the user's agent — ``Guard`` also guards this, but we belt-and-brace
  it here so a bad ``artifact_check`` can't even *look* like a finding.
* **Pure.** ``check`` derives its verdict only from ``step`` and the injected
  callables; it has no other side effects beyond (optionally) calling
  ``artifact_check`` once.
"""

from __future__ import annotations

import datetime as _dt
from typing import Any, Callable

from ..config import register
from ..core import Detector, Finding, Step


__all__ = ["FalseGreenDetector", "false_green"]


def _utc_now_iso() -> str:
    """Default timestamp factory: timezone-aware UTC ISO-8601 string."""
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


#: Keys on a dict-shaped result that, when truthy, signal "this step succeeded".
_SUCCESS_KEYS: tuple[str, ...] = ("ok", "done", "success", "succeeded")

#: A separate set of string-valued status fields we interpret. ``status`` /
#: ``state`` / ``result`` carry a *word* whose meaning we score against
#: :data:`_SUCCESS_WORDS` / :data:`_FAILURE_WORDS` rather than plain truthiness
#: (``status="error"`` is truthy as a string but obviously not a success).
_STATUS_KEYS: tuple[str, ...] = ("status", "state", "result")

#: Words (case-insensitive) that read as success when found in a status field
#: or as a bare scalar result.
_SUCCESS_WORDS: frozenset[str] = frozenset(
    {"ok", "done", "success", "succeeded", "complete", "completed", "finished", "pass", "passed"}
)

#: Words that explicitly read as failure — these veto a success signal.
_FAILURE_WORDS: frozenset[str] = frozenset(
    {"error", "fail", "failed", "failure", "denied", "rejected", "timeout", "timed_out", "false"}
)

#: Substrings in an ``expects`` description that mean "a concrete artifact must
#: exist" (a persisted row, a file, a URL/permalink, an id, ...). Used both to
#: decide whether ``expects`` demands an artifact and (loosely) to look for one
#: in the result.
_ARTIFACT_HINTS: tuple[str, ...] = (
    "artifact",
    "row",
    "record",
    "persist",
    "file",
    "path",
    "url",
    "link",
    "permalink",
    "id",
    "receipt",
    "commit",
    "written",
    "saved",
    "stored",
    "created",
    "uploaded",
)


def _is_success_signal(result: Any) -> bool:
    """Return True if ``result`` *claims* success (the green we distrust).

    Recognises three shapes:

    * dict with a truthy boolean-ish success key (``ok``/``done``/``success``),
    * dict with a status/state/result word that reads as success and is not a
      failure word,
    * a bare scalar that is itself a success signal (``True``, ``"done"``).

    A dict that carries an explicit *failure* word/flag is never a success
    signal (we don't want to flag an honestly-red step).
    """
    if isinstance(result, dict):
        # An explicit failure flag/word anywhere vetoes "success".
        for key in _SUCCESS_KEYS:
            if key in result and _looks_failure(result[key]):
                return False
        for key in _STATUS_KEYS:
            if key in result and isinstance(result[key], str):
                if result[key].strip().lower() in _FAILURE_WORDS:
                    return False
        # Now look for a positive success signal.
        for key in _SUCCESS_KEYS:
            if key in result and bool(result[key]) and not _looks_failure(result[key]):
                return True
        for key in _STATUS_KEYS:
            val = result.get(key)
            if isinstance(val, str) and val.strip().lower() in _SUCCESS_WORDS:
                return True
        return False

    if isinstance(result, str):
        return result.strip().lower() in _SUCCESS_WORDS

    if isinstance(result, bool):
        return result is True

    # Other scalar / None / containers: no explicit success claim.
    return False


def _looks_failure(val: Any) -> bool:
    """True if a scalar reads as an explicit failure (string failure word)."""
    if isinstance(val, str):
        return val.strip().lower() in _FAILURE_WORDS
    return False


def _expects_artifact(expects: str | None) -> bool:
    """True if the caller's ``expects`` text demands a concrete artifact."""
    if not expects:
        return False
    low = expects.lower()
    return any(hint in low for hint in _ARTIFACT_HINTS)


def _result_has_artifact(result: Any) -> bool:
    """Best-effort: does ``result`` itself carry a plausible artifact value?

    This is intentionally permissive — its only job is to *avoid* a false
    positive when the caller said "expects a url/id/..." and the result clearly
    contains one. It is not a verifier; that is what ``artifact_check`` is for.

    A dict is considered to hold an artifact if any artifact-hinted key maps to
    a non-empty, non-failure value (e.g. ``{"url": "https://...", "ok": True}``
    or ``{"id": 42}``). Empty string / None / empty collections do NOT count —
    an empty ``"url": ""`` is exactly the silent failure we want to catch.
    """
    if isinstance(result, dict):
        for key, val in result.items():
            kl = str(key).lower()
            if any(hint in kl for hint in _ARTIFACT_HINTS):
                if _truthy_artifact(val):
                    return True
        return False
    # A bare non-empty string result *could* be an artifact (e.g. a returned
    # URL/id), but only if it isn't merely a status word.
    if isinstance(result, str):
        s = result.strip()
        return bool(s) and s.lower() not in _SUCCESS_WORDS and s.lower() not in _FAILURE_WORDS
    return False


def _truthy_artifact(val: Any) -> bool:
    """An artifact value counts only if it's present and non-empty/non-failure."""
    if val is None:
        return False
    if isinstance(val, str):
        s = val.strip()
        return bool(s) and s.lower() not in _FAILURE_WORDS
    if isinstance(val, (list, tuple, set, dict)):
        return len(val) > 0
    if isinstance(val, bool):
        return val is True
    # numbers (incl 0 → treat 0 as a real id is risky, but an explicit numeric
    # artifact field present at all is more signal than noise) and other scalars:
    return True


class FalseGreenDetector(Detector):
    """Fire when a step claims success but no verifiable artifact exists.

    Args:
        artifact_check: optional zero-arg callable returning ``True`` iff the
            expected artifact verifiably exists (row in db, non-empty file,
            live permalink...). Injected by the caller so the detector needs no
            real IO. If omitted, the detector falls back to ``expects``-based
            artifact reasoning only.
        now_fn: injectable clock returning an ISO-8601 string for the finding
            timestamp (defaults to UTC now). Lets tests assert a fixed ``ts``.
        severity: severity to emit (defaults to ``"high"`` — a false green is a
            high-impact silent failure).
    """

    name = "false_green"

    def __init__(
        self,
        artifact_check: Callable[[], bool] | None = None,
        *,
        now_fn: Callable[[], str] = _utc_now_iso,
        severity: str = "high",
    ) -> None:
        self.artifact_check = artifact_check
        self.now_fn = now_fn
        self.severity = severity

    def check(self, step: Step) -> Finding | None:
        """Return a Finding iff ``step`` is a false green, else ``None``.

        Soft-fail: any internal error returns ``None`` (never raises).
        """
        try:
            result = step.result

            # 1) No success claim → nothing to distrust. (Honest reds and plain
            #    data results are out of scope for this detector.)
            if not _is_success_signal(result):
                return None

            # 2) The result claims success. Decide whether an artifact is
            #    verifiably present.
            #
            #    (a) If an artifact_check was injected, it is authoritative: a
            #        falsey return means the artifact does NOT exist → false green.
            if self.artifact_check is not None:
                try:
                    verified = bool(self.artifact_check())
                except Exception:
                    # A buggy artifact_check must not crash us, and must not be
                    # treated as proof of an artifact. Treat as "unverified" and
                    # fall through to expects-based reasoning below rather than
                    # asserting a finding off a broken check.
                    verified = None  # type: ignore[assignment]
                if verified is True:
                    return None
                if verified is False:
                    return self._finding(
                        step,
                        "step signalled success but the injected artifact_check() "
                        "reported no artifact exists (verifiable artifact missing).",
                    )
                # verified is None (check errored) → fall through.

            # (b) No (working) artifact_check. Use ``expects``: if the caller said
            #     the step must produce an artifact, and the result carries none,
            #     that is a false green.
            if _expects_artifact(step.expects) and not _result_has_artifact(result):
                return self._finding(
                    step,
                    f"step signalled success and expects an artifact "
                    f"({step.expects!r}) but none is present in the result.",
                )

            # Success claimed, and we have no evidence the artifact is missing:
            # do not fire (avoid false positives — that's the negative-test path).
            return None
        except Exception:
            # Belt-and-brace soft-fail: never raise into the user's agent.
            return None

    # -- helpers ------------------------------------------------------------ #

    def _finding(self, step: Step, evidence: str) -> Finding:
        return Finding(
            detector=self.name,
            severity=self.severity,
            step=step.name,
            evidence=evidence,
            ts=self.now_fn(),
        )


def false_green(
    artifact_check: Callable[[], bool] | None = None,
    *,
    now_fn: Callable[[], str] = _utc_now_iso,
    severity: str = "high",
) -> FalseGreenDetector:
    """Factory: build a configured :class:`FalseGreenDetector`.

    Mirrors the detector's constructor so callers can write
    ``detectors.false_green(artifact_check=lambda: path.exists())``.
    """
    return FalseGreenDetector(artifact_check=artifact_check, now_fn=now_fn, severity=severity)


# Self-register on import so ``config.make("false_green")`` / ``config.available()``
# see this detector. Tier comes from the canonical TIERS table ("free" in v1).
register(FalseGreenDetector.name, false_green)
