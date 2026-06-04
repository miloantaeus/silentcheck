"""dead_sink detector: the step shipped its result to an unreachable sink.

The classic silent SUCCESS: an agent ``POST``s to a webhook / ingest / notify
URL, the call "succeeds" locally (no exception, a ``200``/``ok`` is reported),
but the *sink* — the host that was supposed to receive the payload — is dead
(NXDOMAIN, connection refused, a retired Vercel/host domain). The write is lost
and nothing upstream ever notices. This detector fires ``high`` when the step
targets a sink URL that is *definitely* unreachable.

Design (matches DESIGN.md §4/§6 and the :class:`~silentcheck.core.Detector`
contract):

* **Pure over injected deps.** Reachability is a ``reachability_fn(url) -> bool``
  injected at construction, so unit tests need no real network. The default
  implementation does a short stdlib HEAD and is *fail-open* (returns ``True``,
  i.e. "assume reachable") on any timeout/ambiguous error, so the detector only
  fires on a *definite* failure (DNS resolution failure, connection refused).
  Ambiguity never produces a false alarm.
* **Soft-fail.** ``check`` never raises: URL extraction and the reachability
  probe are each wrapped so a malformed step or a buggy ``reachability_fn`` is
  downgraded to "no finding". ``Guard`` also wraps every detector, but this
  detector additionally guarantees it on its own.

Factory: ``dead_sink(reachability_fn=None, now_fn=None)``.
"""

from __future__ import annotations

import datetime as _dt
import re
from typing import Any, Callable

from ..core import Detector, Finding, Step


__all__ = ["DeadSinkDetector", "dead_sink"]


#: Matches an http(s) URL. Deliberately permissive on the path/query; we only
#: need the scheme+host to probe reachability.
_URL_RE = re.compile(r"https?://[^\s\"'<>)\]}]+", re.IGNORECASE)

#: ``meta`` keys that conventionally carry the sink/target URL, in priority
#: order. (Mirrors real-world payload fields: PayPal ``notify_url``, webhook
#: ``endpoint``, generic ``sink``/``url``/``target``.)
_SINK_META_KEYS: tuple[str, ...] = (
    "sink",
    "url",
    "target",
    "endpoint",
    "webhook",
    "notify_url",
    "callback",
    "callback_url",
    "host",
    "ingest",
    "ingest_url",
)

#: Default network probe budget (seconds). Short on purpose — a dead-sink probe
#: must be cheap and must never dominate the guarded call's latency.
_DEFAULT_TIMEOUT_S: float = 2.0


def _utc_now_iso() -> str:
    """Default timestamp factory: timezone-aware UTC ISO-8601 string."""
    return _dt.datetime.now(_dt.timezone.utc).isoformat()


def _first_url_in(value: Any) -> str | None:
    """Best-effort extract the first http(s) URL from an arbitrary value.

    Handles the common shapes a step ``result``/``expects`` takes: a bare
    string, a dict (scanning string values), or a list/tuple of those. Returns
    ``None`` if nothing URL-shaped is found. Never raises.
    """
    try:
        if value is None:
            return None
        if isinstance(value, str):
            m = _URL_RE.search(value)
            return m.group(0) if m else None
        if isinstance(value, dict):
            # Scan values; prefer conventional sink keys first for determinism.
            for key in _SINK_META_KEYS:
                if key in value:
                    found = _first_url_in(value[key])
                    if found:
                        return found
            for v in value.values():
                found = _first_url_in(v)
                if found:
                    return found
            return None
        if isinstance(value, (list, tuple, set)):
            for item in value:
                found = _first_url_in(item)
                if found:
                    return found
            return None
        # Fall back to the string form of other scalars (e.g. a URL-like object).
        m = _URL_RE.search(str(value))
        return m.group(0) if m else None
    except Exception:
        # Soft-fail: extraction must never raise into the detector.
        return None


def _extract_sink_url(step: Step) -> str | None:
    """Find the sink URL the step targeted, scanning meta -> result -> expects.

    ``meta`` is checked first (an explicit caller-supplied sink is the strongest
    signal), then the returned ``result``, then the ``expects`` description.
    Never raises.
    """
    try:
        meta = step.meta if isinstance(step.meta, dict) else {}
        # 1) Explicit, conventionally-named sink keys in meta (strongest signal).
        for key in _SINK_META_KEYS:
            if key in meta:
                found = _first_url_in(meta[key])
                if found:
                    return found
        # 2) Any URL anywhere in meta.
        found = _first_url_in(meta)
        if found:
            return found
        # 3) A URL embedded in the result the step returned.
        found = _first_url_in(step.result)
        if found:
            return found
        # 4) A URL named in the expectation string.
        return _first_url_in(step.expects)
    except Exception:
        return None


def _default_reachability_fn(timeout_s: float = _DEFAULT_TIMEOUT_S) -> Callable[[str], bool]:
    """Build the default stdlib HEAD-based reachability probe.

    Returns a ``reachability_fn(url) -> bool`` that is **fail-open**: it returns
    ``False`` only on a *definite* reachability failure (DNS resolution failure /
    connection refused, i.e. ``URLError`` wrapping ``OSError``/``gaierror``), and
    ``True`` for everything else — reachable hosts, HTTP error statuses
    (4xx/5xx still mean the host answered), timeouts, and any unexpected error.
    This keeps the detector from raising false alarms on ambiguous conditions:
    it fires only when the sink is provably dead.

    Importing this module does no network IO; the probe runs only when the
    returned callable is invoked (i.e. only inside ``check``).
    """
    import socket
    import urllib.error
    import urllib.request

    def _reachable(url: str) -> bool:
        req = urllib.request.Request(url, method="HEAD")
        try:
            urllib.request.urlopen(req, timeout=timeout_s)
            return True
        except urllib.error.HTTPError:
            # The host answered (with an HTTP error). Not a dead sink.
            return True
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", None)
            # Definite "host does not exist / refused" => dead sink.
            if isinstance(reason, (socket.gaierror,)):
                return False
            if isinstance(reason, ConnectionError):  # refused / reset
                return False
            if isinstance(reason, socket.timeout):
                # Ambiguous (slow/blocked, not provably dead): fail open.
                return True
            if isinstance(reason, OSError):
                # Other OS-level errors (e.g. EHOSTUNREACH / ENETUNREACH /
                # ECONNREFUSED surfaced as OSError) => treat as dead sink.
                return False
            # Unknown URLError reason: be conservative, assume reachable.
            return True
        except Exception:
            # Any other error (incl. timeouts surfaced differently): fail open.
            return True

    return _reachable


class DeadSinkDetector(Detector):
    """Fire ``high`` when a step targets a sink URL that is definitely unreachable.

    The detector extracts a sink URL from the step (meta -> result -> expects)
    and asks the injected ``reachability_fn`` whether it is reachable. It fires
    *only* when reachability is a definite ``False`` — never on "no URL found"
    and never on an ambiguous/timeout result from the default probe.

    Args:
        reachability_fn: ``url -> bool``. Injected for testability; ``False``
                         means "definitely unreachable" and triggers the
                         finding. Defaults to a short, fail-open stdlib HEAD
                         probe (see :func:`_default_reachability_fn`).
        now_fn:          ``() -> iso8601 str`` clock for the finding timestamp.
                         Injected so tests can pin ``ts``. Defaults to UTC now.
    """

    name = "dead_sink"

    def __init__(
        self,
        reachability_fn: Callable[[str], bool] | None = None,
        now_fn: Callable[[], str] | None = None,
    ) -> None:
        # Note: the default probe is constructed lazily-but-eagerly here; it does
        # NO network IO at construction (only when invoked inside ``check``).
        self.reachability_fn: Callable[[str], bool] = (
            reachability_fn if reachability_fn is not None else _default_reachability_fn()
        )
        self.now_fn: Callable[[], str] = now_fn if now_fn is not None else _utc_now_iso

    def check(self, step: Step) -> Finding | None:
        """Return a ``high`` Finding iff the step's sink URL is definitely dead."""
        try:
            url = _extract_sink_url(step)
            if not url:
                # No sink to judge -> nothing to say. (Not every step has a sink.)
                return None

            try:
                reachable = self.reachability_fn(url)
            except Exception:
                # Soft-fail: a buggy/erroring reachability_fn must not raise and
                # must not produce a false alarm -> treat as "reachable".
                return None

            # Fire ONLY on a definite negative. Truthy/ambiguous -> no finding.
            if reachable is False:
                return Finding(
                    detector=self.name,
                    severity="high",
                    step=step.name,
                    evidence=(
                        f"sink {url!r} is unreachable — the step reported success "
                        f"but its target host did not resolve/accept the connection; "
                        f"the write was silently lost."
                    ),
                    ts=self.now_fn(),
                )
            return None
        except Exception:
            # Absolute backstop: this detector never raises into the Guard/agent.
            return None


def dead_sink(
    reachability_fn: Callable[[str], bool] | None = None,
    now_fn: Callable[[], str] | None = None,
) -> DeadSinkDetector:
    """Factory for :class:`DeadSinkDetector` (the ``detectors.dead_sink()`` form).

    Mirrors the other core-detector factories: zero-arg friendly, with optional
    injectable deps for production tuning and tests.
    """
    return DeadSinkDetector(reachability_fn=reachability_fn, now_fn=now_fn)


# Self-register on import so ``config.make("dead_sink")`` / the registry work.
# Tier is 'free' for all five v1 core detectors (config.TIERS is the source of
# truth; passing tier explicitly keeps this robust if imported in isolation).
from .. import config as _config  # noqa: E402  (deferred to avoid import cycle)

_config.register("dead_sink", dead_sink, tier="free")
