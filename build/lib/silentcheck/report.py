"""silentcheck reporting: local JSONL sink + summary.

A sink is anything with ``write(finding: Finding) -> None``. :class:`JsonlSink`
is the bundled implementation: it appends one JSON object per line to a file
(default ``~/.silentcheck/findings.jsonl``) and can summarise the file into
counts by detector and severity — the data behind the public "what silentcheck
caught this week" proof page (DESIGN.md §8).

Stdlib-only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .core import Finding


__all__ = ["JsonlSink", "default_sink_path"]


def default_sink_path() -> Path:
    """Return the default findings path (``~/.silentcheck/findings.jsonl``)."""
    return Path.home() / ".silentcheck" / "findings.jsonl"


class JsonlSink:
    """Append-only JSON-Lines sink for :class:`Finding` records.

    Args:
        path: target file. Defaults to ``~/.silentcheck/findings.jsonl``. The
              parent directory is created on first write (lazily) so importing
              silentcheck never touches the filesystem.

    The sink is intentionally simple and dependency-free: one JSON object per
    line, append mode, UTF-8. ``write`` is best-effort durable (flush each line)
    but, when used via ``Guard``, is additionally wrapped in the Guard's
    soft-fail so a disk error can never crash the user's agent.
    """

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path: Path = Path(path) if path is not None else default_sink_path()

    # -- write -------------------------------------------------------------- #

    def write(self, finding: Finding) -> None:
        """Append one finding as a JSON line, creating the dir if needed."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(finding.as_dict(), ensure_ascii=False)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    # -- read / summarise --------------------------------------------------- #

    def _iter_records(self) -> list[dict[str, Any]]:
        """Read all valid JSON records from the file (missing file -> [])."""
        if not self.path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    # Tolerate a partially-written / corrupt trailing line rather
                    # than blowing up a summary. Skip it.
                    continue
                if isinstance(obj, dict):
                    records.append(obj)
        return records

    def summary(self) -> dict[str, Any]:
        """Aggregate findings on disk into counts by detector and severity.

        Returns a dict::

            {
                "total": int,
                "by_detector": {name: count, ...},
                "by_severity": {"high": int, "med": int, "low": int, ...},
                "path": str,
            }

        Counts are stable regardless of file order. Unknown severities are
        counted under their literal value (the summary does not silently drop
        data it does not recognise).
        """
        records = self._iter_records()
        by_detector: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        for rec in records:
            det = str(rec.get("detector", "unknown"))
            sev = str(rec.get("severity", "unknown"))
            by_detector[det] = by_detector.get(det, 0) + 1
            by_severity[sev] = by_severity.get(sev, 0) + 1
        return {
            "total": len(records),
            "by_detector": by_detector,
            "by_severity": by_severity,
            "path": str(self.path),
        }
