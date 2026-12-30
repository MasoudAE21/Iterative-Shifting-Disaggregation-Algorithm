"""Check the frozen handoff from both the Python and C# input perspectives."""
import json
import math
from datetime import timedelta

import numpy as np
import pytest

from isd import solver
from isd.config import Config
from scripts.generate_csharp_parity import CASES, DEST, build_case


def compare(actual, expected):
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys()
        for key in expected:
            compare(actual[key], expected[key])
    elif isinstance(expected, list):
        for a, e in zip(actual, expected, strict=True):
            compare(a, e)
    elif isinstance(expected, float):
        assert math.isfinite(actual) and abs(actual - expected) <= 1e-8 + 1e-10 * abs(expected)
    else:
        assert actual == expected


@pytest.mark.parametrize("count,days,first", CASES)
def test_frozen_parity_cases(count, days, first, tmp_path):
    case = json.loads((DEST / f"major-v2-{count}x{days}.json").read_text())
    compare(build_case(tmp_path, count, days, first), case)
    cfg = Config(**case["settings"])
    prep = case["preparation"]
    output = case["python_output"]
    fitted = case["fitted_comparison"]
    ids = case["customer_ids"]
    expected = np.array(fitted.get("customer_days", output["customer_days"]), dtype=float)
    actual = np.array(output["customer_days"], dtype=float)
    assert expected.shape == actual.shape == (count, days)
    assert np.isfinite(actual).sum() == (155 if days == 20 else 7601)
    assert (actual == 0).any()
    assert output["fit_day_count"] == (0 if days == 20 else 99)
    assert output["fallback_reason"] == ("fit_unavailable" if days == 20 else None)
    np.testing.assert_array_equal(np.isfinite(actual), np.isfinite(expected))
    np.testing.assert_allclose(np.nansum(actual, axis=0), output["aggregate"], atol=1e-8, rtol=1e-10)

    # Check half-open boundaries and calendar weights directly from the source bills.
    by_id = {b["bill_id"]: b for b in case["bills"]}
    support = np.zeros_like(expected, dtype=bool)
    starts, lengths, totals, floors = [], [], [], []
    for row in prep["bill_ledger"]:
        bill = by_id.pop(row["bill_id"])
        i = ids.index(bill["customer_id"])
        a, b = bill["start_day"], bill["end_day_exclusive"]
        left, right = max(a, 0), min(b, days)
        if right <= left:
            assert row["action"] == "excluded"
            continue
        if b - a > 150:
            assert row["action"] == "excluded_duration"
            continue
        assert (left, right) == (row["start_day"], row["end_day_exclusive"])
        assert not support[i, left:right].any()
        support[i, left:right] = True
        weights = [case["monthly_weights"][(first + timedelta(days=d)).month - 1] for d in range(a, b)]
        total = bill["total"] * math.fsum(weights[left-a:right-a]) / math.fsum(weights)
        compare(row["total"], total)
        for grid in (actual, expected):
            compare(math.fsum(grid[i, left:right]), total)
            assert np.all(grid[i, left:right] >= row["daily_floor"] - 1e-8)
        if days == 20:
            np.testing.assert_allclose(actual[i, left:right], total / (right - left), atol=1e-8, rtol=1e-10)
        starts.append(left)
        lengths.append(right - left)
        totals.append(total)
        floors.append(row["daily_floor"])
    assert not by_id
    np.testing.assert_array_equal(support, np.isfinite(expected))
    np.testing.assert_array_equal(support.sum(axis=0), prep["covered_customers"])
    mask = support.any(axis=0)
    np.testing.assert_array_equal(mask, prep["fit_mask"])
    exposure = support.mean(axis=0)
    np.testing.assert_array_equal(exposure, prep["exposure"])

    # Use raw features, as in the C# README, and the separate Python reference
    # sweep. Compare all six MSE observations and every covered allocation.
    x = np.asarray(case["daily_predictors"]) * exposure[:, None]
    state = solver.State(np.array(starts), np.array(lengths), np.array(totals),
                         np.r_[0, np.cumsum(lengths)], days, daily_floors=np.array(floors))
    alloc = solver.initialize(state, cfg)
    initial = alloc.copy()
    y, _ = solver.aggregate_kernel(alloc, state.starts, state.lengths, state.offsets, days)
    errors = []
    for fit in (1, 2):
        beta, _, rank, _ = np.linalg.lstsq(x[mask], y[mask], rcond=None)
        assert rank == fitted["regression_rank"] == 5
        prediction = x @ beta
        for sweep in (0, 1, 2):
            if sweep:
                solver.reference_sweep(alloc, y, prediction, state, cfg)
                y, _ = solver.aggregate_kernel(alloc, state.starts, state.lengths, state.offsets, days)
            errors.append(dict(fit_number=fit, sweep_number=sweep,
                               mean_squared_error=float(np.mean((y - prediction) ** 2))))
    compare(errors, fitted["fit_errors"])
    assert np.max(np.abs(alloc - initial)) > 1e-5
    np.testing.assert_allclose(alloc, expected[support], atol=1e-8, rtol=1e-10)
    np.testing.assert_allclose(y, fitted.get("aggregate", output["aggregate"]), atol=1e-8, rtol=1e-10)
