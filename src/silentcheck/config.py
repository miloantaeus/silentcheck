"""silentcheck configuration: the pluggable detector registry.

The registry is the open-core split point (DESIGN.md §7): it maps a detector's
stable ``name`` to ``(factory, tier)`` where ``tier`` is ``"free"`` or
``"paid"``. In v1 all five core detectors are ``"free"``.

A *factory* is a zero-arg-friendly callable returning a configured
:class:`~silentcheck.core.Detector`. Factories live in
:mod:`silentcheck.detectors` (one file per detector); the detector authors
register them here by calling :func:`register`. This module ships the registry
*mechanism* plus the canonical tier table — it stays correct even before any
detector module has been imported, and detector modules self-register on import.

Stdlib-only.
"""

from __future__ import annotations

from typing import Callable

from .core import Detector


__all__ = [
    "Tier",
    "register",
    "get_factory",
    "make",
    "available",
    "tier_of",
    "REGISTRY",
    "TIERS",
]


#: Tier literal type alias (kept as a plain str union for runtime simplicity).
Tier = str  # "free" | "paid"

#: Canonical v1 tier table. This is the source of truth for the open-core split
#: and is intentionally independent of whether a detector module has been
#: imported yet, so ``tier_of("dead_sink")`` is answerable at import time.
#: v1: all five core detectors are free.
TIERS: dict[str, Tier] = {
    "status_truth": "free",
    "false_green": "free",
    "stale_read": "free",
    "dead_sink": "free",
    "swallowed_error": "free",
}

#: Live registry of ``name -> (factory, tier)``. Populated by ``register`` calls
#: in the detector modules. Starts empty (the detector agents extend it); the
#: tier of a known core name is still available via :func:`tier_of`/``TIERS``.
REGISTRY: dict[str, tuple[Callable[..., Detector], Tier]] = {}


def register(
    name: str,
    factory: Callable[..., Detector],
    *,
    tier: Tier | None = None,
) -> Callable[..., Detector]:
    """Register a detector ``factory`` under ``name``.

    Args:
        name:    the detector's stable name (must match ``Detector.name``).
        factory: callable returning a configured :class:`Detector`.
        tier:    ``"free"`` or ``"paid"``. If omitted, falls back to the
                 canonical :data:`TIERS` table, else defaults to ``"free"``.

    Returns:
        The factory, so this can be used as a decorator on a factory function.

    Raises:
        ValueError: if ``tier`` is not one of the allowed values.
    """
    resolved_tier = tier if tier is not None else TIERS.get(name, "free")
    if resolved_tier not in ("free", "paid"):
        raise ValueError(f"tier must be 'free' or 'paid', got {resolved_tier!r}")
    REGISTRY[name] = (factory, resolved_tier)
    # Keep the canonical tier table in sync for any newly-registered name.
    TIERS[name] = resolved_tier
    return factory


def get_factory(name: str) -> Callable[..., Detector]:
    """Return the registered factory for ``name`` (raises ``KeyError`` if absent)."""
    try:
        return REGISTRY[name][0]
    except KeyError:
        raise KeyError(
            f"no detector registered under {name!r}; "
            f"registered: {sorted(REGISTRY)}"
        ) from None


def make(name: str, **kwargs) -> Detector:
    """Instantiate the detector registered under ``name`` with ``**kwargs``."""
    return get_factory(name)(**kwargs)


def tier_of(name: str) -> Tier:
    """Return the tier (``"free"``/``"paid"``) for ``name``.

    Answerable for any canonical core name even before its module is imported;
    falls back to ``"free"`` for unknown names.
    """
    if name in REGISTRY:
        return REGISTRY[name][1]
    return TIERS.get(name, "free")


def available(tier: Tier | None = None) -> list[str]:
    """List registered detector names, optionally filtered by ``tier``."""
    if tier is None:
        return sorted(REGISTRY)
    return sorted(n for n, (_factory, t) in REGISTRY.items() if t == tier)
