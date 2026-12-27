from concurrency_benchmark import percentiles, summarize
from stability_benchmark import Timings, run


def test_percentiles_and_bounded_histogram():
    timings = Timings()
    values = list(range(1, 101))
    for v in values:
        timings.add(v / 1000)
    assert timings.result() == {"count": 100, "p95_ms": 95, "p99_ms": 99, "max_ms": 100}
    assert summarize([(1, 2, 3, v) for v in values])["total"] == percentiles(values)
    assert summarize([])["total"]["max"] is None


def test_short_stability_run():
    result = run(200, 1, 3, 1)
    assert result["verified"]
    assert result["publications"] >= 1
    assert result["writes"]["count"] >= 3
    assert result["reads"]["count"]
    assert result["audit_count"] == result["writes"]["count"] + 2 * (
        1 + result["publications"]
    )
