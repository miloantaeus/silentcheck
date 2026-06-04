"""silentcheck — catch the silent SUCCESS.

A runtime guardrail you wrap around your agent's LLM + tool calls. It runs a
battery of silent-failure detectors against each step's outcome and surfaces (or
blocks) findings — live, in production. See DESIGN.md.

Quickstart::

    from silentcheck import Guard, detectors

    guard = Guard([
        detectors.false_green(),
        detectors.status_truth(assert_fn=my_check),
        detectors.dead_sink(),
    ])

    result = guard.run("post_to_webhook", do_the_thing, expects="200 + persisted row")
    # -> raises GuardFinding if any detector fires; otherwise returns the result

Public surface:
    Guard, Detector, Finding, Step, GuardFinding, and the ``detectors`` namespace.
"""

from __future__ import annotations

from . import detectors as detectors  # re-export the detector namespace
from .core import Detector, Finding, Guard, GuardFinding, Step


__all__ = [
    "Guard",
    "Detector",
    "Finding",
    "Step",
    "GuardFinding",
    "detectors",
]

__version__ = "0.1.0"
