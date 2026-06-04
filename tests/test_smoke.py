"""Smoke tests: report sink, config registry, and the detectors stub.

These guard the supporting modules so detector authors inherit a known-good
base (JsonlSink round-trips; the registry mechanism works; the empty detectors
namespace gives clear errors rather than mysterious AttributeErrors).
"""

from __future__ import annotations

import pytest

from silentcheck import Finding, detectors
from silentcheck import config
from silentcheck.report import JsonlSink, default_sink_path


# --------------------------------------------------------------------------- #
# report.JsonlSink
# --------------------------------------------------------------------------- #


def test_jsonlsink_write_and_summary(tmp_path):
    path = tmp_path / "findings.jsonl"
    sink = JsonlSink(path)
    sink.write(Finding("false_green", "high", "post", "no artifact", ts="t1"))
    sink.write(Finding("false_green", "high", "send", "no artifact", ts="t2"))
    sink.write(Finding("dead_sink", "med", "post", "nxdomain", ts="t3"))

    summary = sink.summary()
    assert summary["total"] == 3
    assert summary["by_detector"] == {"false_green": 2, "dead_sink": 1}
    assert summary["by_severity"] == {"high": 2, "med": 1}
    assert summary["path"] == str(path)


def test_jsonlsink_summary_missing_file_is_empty(tmp_path):
    sink = JsonlSink(tmp_path / "nope.jsonl")
    assert sink.summary() == {
        "total": 0,
        "by_detector": {},
        "by_severity": {},
        "path": str(tmp_path / "nope.jsonl"),
    }


def test_jsonlsink_tolerates_corrupt_line(tmp_path):
    path = tmp_path / "findings.jsonl"
    sink = JsonlSink(path)
    sink.write(Finding("d", "low", "s", "e", ts="t"))
    # Append a junk line directly.
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{not json\n")
    assert sink.summary()["total"] == 1


def test_default_sink_path_under_home():
    p = default_sink_path()
    assert p.name == "findings.jsonl"
    assert p.parent.name == ".silentcheck"


def test_jsonlsink_import_does_not_create_dir(tmp_path):
    # Constructing a sink must not touch the filesystem.
    target = tmp_path / "fresh" / "findings.jsonl"
    JsonlSink(target)
    assert not target.parent.exists()


# --------------------------------------------------------------------------- #
# config registry
# --------------------------------------------------------------------------- #


def test_registry_starts_with_core_tier_table_known():
    # Even before any detector module registers, the canonical tiers are known
    # and all five v1 detectors are 'free'.
    for name in (
        "status_truth",
        "false_green",
        "stale_read",
        "dead_sink",
        "swallowed_error",
    ):
        assert config.tier_of(name) == "free"


def test_register_make_and_available():
    from silentcheck.core import Detector, Step

    class _Dummy(Detector):
        name = "dummy_test_detector"

        def __init__(self, flag=False):
            self.flag = flag

        def check(self, step: Step):
            return None

    config.register("dummy_test_detector", _Dummy, tier="free")
    assert "dummy_test_detector" in config.available()
    assert "dummy_test_detector" in config.available("free")
    inst = config.make("dummy_test_detector", flag=True)
    assert isinstance(inst, _Dummy) and inst.flag is True
    assert config.tier_of("dummy_test_detector") == "free"


def test_register_rejects_bad_tier():
    with pytest.raises(ValueError):
        config.register("bad", lambda: None, tier="enterprise")


def test_get_factory_unknown_raises_keyerror():
    with pytest.raises(KeyError):
        config.get_factory("does_not_exist_xyz")


# --------------------------------------------------------------------------- #
# detectors namespace stub
# --------------------------------------------------------------------------- #


def test_detectors_core_resolves_to_same_named_factory():
    # All five v1 core detectors are wired in; accessing one by name resolves
    # to its same-named factory (a callable returning a configured Detector)
    # and the detector is registered as 'free'.
    for name in (
        "status_truth",
        "false_green",
        "stale_read",
        "dead_sink",
        "swallowed_error",
    ):
        factory = getattr(detectors, name)
        assert callable(factory)
        assert factory.__name__ == name
        assert name in config.available("free")


def test_detectors_unknown_name_lists_core():
    with pytest.raises(AttributeError, match="core detectors are"):
        _ = detectors.totally_made_up


def test_detectors_dir_lists_core_names():
    listing = dir(detectors)
    assert "false_green" in listing
    assert "swallowed_error" in listing
