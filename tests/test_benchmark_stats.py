"""The benchmark harness's statistics. The harness itself needs Docker and is never run by pytest."""
from benchmarks.run import oha_cell, pct, spread


def test_percentiles_interpolate_between_ranks():
    values = [float(v) for v in range(1, 11)]
    assert pct(values, 50) == 5.5
    assert pct(values, 95) == 9.55
    assert pct([7.0], 95) == 7.0


def test_spread_reports_median_and_range_across_runs():
    assert spread([3.0, 1.0, 2.0, 10.0, 4.0]) == {"median": 3.0, "min": 1.0, "max": 10.0, "runs": 5}


def oha_report(codes, errors, seconds=2.0, p95=0.004):
    return {"summary": {"total": seconds}, "latencyPercentiles": {"p95": p95},
            "statusCodeDistribution": codes, "errorDistribution": errors}


def test_throughput_counts_only_successful_responses():
    # oha's own requestsPerSec counted 45,893 refused connections per second as throughput.
    cell = oha_cell(oha_report({"200": 900, "429": 100}, {"Connection refused (os error 111)": 50}))
    assert cell["rps"] == 450.0
    assert (cell["ok"], cell["non_2xx"], cell["errors"]) == (900, 100, 50)
    assert cell["p95_ms"] == 4.0


def test_all_failed_cell_has_zero_throughput_and_no_latency():
    cell = oha_cell(oha_report({}, {"Connection refused (os error 111)": 46151}, p95=None))
    assert cell["rps"] == 0
    assert cell["p95_ms"] is None
