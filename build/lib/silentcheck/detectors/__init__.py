"""silentcheck detectors namespace (registry stub).

This package is the extension point for the detector battery (DESIGN.md §4/§6).
**One file per detector**; each module:

1. defines a :class:`~silentcheck.core.Detector` subclass, and
2. exposes a snake_case *factory* of the same name as the detector
   (e.g. ``false_green()`` -> ``FalseGreenDetector``), and
3. self-registers via :func:`silentcheck.config.register` on import.

Usage in the public API (DESIGN.md §5)::

    from silentcheck import detectors
    guard = Guard([
        detectors.false_green(),
        detectors.status_truth(assert_fn=my_check),
        detectors.dead_sink(),
    ])

The five v1 core detector names are declared in :data:`CORE_DETECTORS` so the
namespace can give a precise "not implemented yet" error for a core detector
that has not been wired in, instead of a bare ``AttributeError``.

Detector authors: append your factory import below (or rely on the lazy loader)
and add tests (positive + negative) per DESIGN.md §9. This stub starts with no
factories wired — it is deliberately empty so the detector agents extend it.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..core import Detector


#: Canonical v1 detector names (snake_case factory names). The detector agents
#: each add one module named exactly for the detector and a same-named factory.
CORE_DETECTORS: tuple[str, ...] = (
    "status_truth",
    "false_green",
    "stale_read",
    "dead_sink",
    "swallowed_error",
)

# Factories are re-exported here as detector modules are added. Authors may
# either import explicitly, e.g.:
#     from .false_green import false_green
# (and add "false_green" to __all__), or rely on the lazy __getattr__ below,
# which imports the like-named submodule on first access and returns its
# same-named attribute.
__all__: list[str] = []


def __getattr__(name: str) -> Any:
    """Lazily resolve a detector factory by importing its submodule.

    ``detectors.false_green`` imports ``silentcheck.detectors.false_green`` and
    returns its ``false_green`` attribute (the factory). This lets authors drop
    in ``detectors/<name>.py`` with a same-named factory and have it work with
    no edits to this file. Falls back to a clear error for core detectors that
    are declared but not yet implemented.
    """
    try:
        module = importlib.import_module(f"{__name__}.{name}")
    except ModuleNotFoundError as exc:
        # Only swallow the "this submodule does not exist" case; a real import
        # error inside an existing detector module must propagate.
        if exc.name not in (f"{__name__}.{name}", name):
            raise
        if name in CORE_DETECTORS:
            raise AttributeError(
                f"detector {name!r} is a declared v1 core detector but is not "
                f"implemented yet (expected module "
                f"silentcheck/detectors/{name}.py with a {name}() factory)."
            ) from None
        raise AttributeError(
            f"module {__name__!r} has no detector {name!r}; "
            f"core detectors are: {', '.join(CORE_DETECTORS)}"
        ) from None
    try:
        return getattr(module, name)
    except AttributeError:
        raise AttributeError(
            f"detector module {module.__name__!r} does not expose a {name!r} "
            f"factory (each detector module must define a same-named factory)."
        ) from None


def __dir__() -> list[str]:
    """Surface core detector names for tab-completion / introspection."""
    return sorted(set(__all__) | set(CORE_DETECTORS))


# --------------------------------------------------------------------------- #
# Registered detectors. Each implemented detector module is imported here so it
# self-registers (via ``config.register`` on import) and is eagerly available as
# ``detectors.<name>`` without relying on the lazy ``__getattr__`` fallback. The
# lazy loader above still serves any not-yet-listed core detector unchanged.
#
# All five v1 core detectors are wired below. To add a detector, drop in
# ``detectors/<name>.py`` with a same-named factory that self-registers, then add
# one ``from .<name> import <name> as <name>`` line here.
# --------------------------------------------------------------------------- #
from .dead_sink import dead_sink as dead_sink  # noqa: E402
from .false_green import false_green as false_green  # noqa: E402
from .stale_read import stale_read as stale_read  # noqa: E402
from .status_truth import status_truth as status_truth  # noqa: E402
from .swallowed_error import swallowed_error as swallowed_error  # noqa: E402

# Surface every wired core detector in ``__all__`` (so ``from ... import *`` and
# tab-completion see them). ``CORE_DETECTORS`` is the canonical v1 list; this
# stays correct as detectors are added/removed above.
for _name in CORE_DETECTORS:
    if _name in globals() and _name not in __all__:
        __all__.append(_name)
del _name
