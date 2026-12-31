import pytest

from app.db import database
from case_benchmark import run as case_run
from concurrency_benchmark import percentiles, summarize
from history_benchmark import run as history_run
from stability_benchmark import Timings, combine, run


def test_percentiles_and_bounded_histogram():
    timings = Timings()
    values = list(range(1, 101))
    for v in values:
        timings.add(v / 1000)
    assert timings.result() == {"count": 100, "p95_ms": 95, "p99_ms": 99, "max_ms": 100}
    assert summarize([(1, 2, 3, v) for v in values])["total"] == percentiles(values)
    assert summarize([])["total"]["max"] is None


def test_slow_writes_are_counted_across_clients():
    a, b = Timings(), Timings()
    a.add(1.0, {"begin": 550})
    b.add(1.2, {"begin": 999})
    b.add(0.99999, {"begin": 5})
    result = combine([(a,), (b,)], 0)
    assert result["at_least_1s"] == 2
    assert result["slowest_ms"] == {"begin": 999}


@pytest.mark.parametrize("pinned", [True, False])
def test_report_preserves_a_snapshot_across_publications(pinned, monkeypatch):
    monkeypatch.setattr("app.reports.EARLY_ROWS", 1)
    result = run(200, 2, 2, 1, report_seconds=2, pin_report=pinned)
    reports = result["reports"]
    assert reports["pinned"] is pinned
    assert result["verified"] and reports["verified_entries"] > 0
    assert reports["overlapping_publications"] > 0
    assert reports["overlapping_edits"] > 0


@pytest.mark.parametrize("varied", [False, True])
def test_long_history_workload_checks_search_results(varied):
    result = history_run(500, 1, varied)
    assert result["verified"] and result["indexed"]


def test_three_downloads_release_space_and_verify_every_chapter(tmp_path):
    engine = database(tmp_path)
    try:
        result = case_run(tmp_path, 4200, engine, paged=True, history=500, downloads=3)
    finally:
        engine.dispose()
    assert len(result["paused_downloads"]) == 2
    for download in result["paused_downloads"]:
        assert download["rows"] == result["bundle"]["rows"] == 4200
        assert download["files"] == result["bundle"]["files"]
    space = result["export_space"]
    assert 0 < space["peak_reserved_mib"] <= space["limit_mib"]
    assert space["remaining_reserved_mib"] == 0


def test_short_stability_run():
    result = run(200, 1, 3, 1, disk_mib_s=4)
    assert result["competing_db"]["payload_mib"] >= 1
    assert result["publications_per_minute"] > 0
    assert result["checkpoint_per_generation"]["count"] == result["publications"]
    assert result["longest_checkpoint_ms"] >= 0
    assert set(result["writes"]["slowest_ms"]) == {
        "queue",
        "checkout_and_begin",
        "statements",
        "commit",
        "archive_and_close",
    }
    assert result["verified"]
    assert result["publications"] >= 1
    assert result["writes"]["count"] >= 3
    assert result["reads"]["count"]
    assert result["audit_count"] == result["writes"]["count"] + 2 * (
        1 + result["publications"]
    )
