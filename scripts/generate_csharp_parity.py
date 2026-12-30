"""Generate the synthetic Major v2 parity cases. Run from the repository root with -m."""
import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy as np
import pandas as pd

from isd import data, pipeline, solver, weather
from isd.bill_window import MONTH_WEIGHTS, apply_bill_window, resolve_window
from isd.config import Config
from isd.customer_floor import attach_customer_floors, normalize_consumption


ROOT = Path(__file__).resolve().parents[1]
PROFILE = "configs/major_final_v2.json"
DEST = ROOT / "handoff/csharp/parity"
CASES = [(10, 20, date(2024, 9, 19)), (100, 100, date(2024, 8, 23))]


def intervals(customer, days):
    # Half-open source offsets. Customers 4 and 5 straddle the summer threshold.
    special = {
        1: [(-145, 5), (5, 12), (12, 20)],
        2: [(-147, 4), (4, 9), (12, 18)],
        3: [(-4, 6), (6, 11), (11, 20)],
        4: [(0, 9)],
        5: [(0, 10)],
        6: [(0, 3), (6, 15), (15, 20)],
        7: [(-8, 0), (1, 7), (7, 16)],
        8: [(3, 10), (10, 20)],
        9: [(0, 5), (9, 20)],
        10: [(0, 7), (7, 13), (13, 20)],
    }
    if days == 20:
        rows = list(special[customer])
        if customer in (3, 8, 10):
            rows[-1] = (rows[-1][0], 26)
        if customer == 7:
            rows.append((20, 24))
        return rows
    if customer in (4, 5):
        return special[customer]

    # Leave day 51 uncovered across the entire population. Stagger the
    # remaining gaps so that exposure varies on both sides of that day.
    rows = special.get(customer, []).copy()
    start = 20 if rows else (customer % 8 - 4)
    if customer % 13 == 0:
        start = 55
    period = 0
    while start < days:
        if start == 51:
            start = 52
        end = start + 8 + (customer * 3 + start) % 12
        if start < 51:
            end = min(end, 51)
        period += 1
        if (customer + period) % 5 == 0 and end < days:
            start = end
        else:
            rows.append((start, end))
            start = end
    if customer == 7:
        rows.append((days + 20, days + 25))
    return rows


def write_sources(folder, customers, days, first):
    rows = []
    for customer in range(1, customers + 1):
        for i, (start, end) in enumerate(intervals(customer, days)):
            rate = 3 + (17 * customer + 11 * i) % 31
            total = rate * (end - start) + (customer + i) % 4 * 0.25
            if (customer == 6 and i == 1) or (customer % 19 == 0 and i == 0):
                total = 0.0
            rows.append((f"{customer:011}", first + timedelta(days=start),
                         first + timedelta(days=end - 1), total, 40, 1, 1))
    # Deliberately submit bills out of canonical update order.
    pd.DataFrame(rows[::-1], columns=data.COLUMNS).to_csv(
        folder / "bills.csv", index=False, lineterminator="\n")
    with (folder / "weather.csv").open("w", encoding="utf-8", newline="") as stream:
        stream.write("timezone\nAsia/Tehran\n\n")
        stream.write("time,apparent_temperature_mean (°C),wind_speed_10m_max (km/h)\n")
        for day in range(days):
            temp = 8 + ((7 * day + day // 5) % 19) + (day % 3) * 0.25
            wind = 4 + ((11 * day + day // 3) % 33)
            stream.write(f"{first + timedelta(days=day)},{temp},{wind}\n")


def trace(state, design, mask, cfg, *, short_case):
    """Replay the Python kernels to capture sweep 0 and post-reconciliation MSE."""
    a = solver.initialize(state, cfg)
    args = state.starts, state.lengths, state.offsets, state.n_days
    y, _ = solver.aggregate_kernel(a, *args)
    errors = []
    for fit in range(1, cfg.n_lr_models + 1):
        if short_case:
            # Supplemental C# solver comparison only. The real cohort run
            # already fell back. Fit the full-rank design without the 30-day gate.
            beta, _, rank, _ = np.linalg.lstsq(design[mask], y[mask], rcond=None)
            prediction = design @ beta
        else:
            _, prediction, info = solver.lstsq_diagnostics(design, y, mask, cfg)
            rank = info["rank"]
        if rank != design.shape[1]:
            raise ValueError("Expected a full-rank fixture")
        for sweep in range(cfg.n_disagg_cycles + 1):
            if sweep:
                solver.scaled_sweep(
                    a, y, prediction, state.starts, state.lengths, state.totals,
                    state.offsets, cfg.alpha, cfg.reconciliation_atol, cfg.reconciliation_rtol,
                    daily_floors=state.daily_floors)
                solver.conservation_kernel(a, state.totals, state.offsets,
                                           cfg.reconciliation_atol, cfg.reconciliation_rtol)
                y, _ = solver.aggregate_kernel(a, *args)
            errors.append(dict(fit_number=fit, sweep_number=sweep,
                               mean_squared_error=float(np.mean((y - prediction) ** 2))))
    return a, y, errors


def matrix(customers, days, values):
    grid = np.full((len(customers), days), np.nan)
    positions = {key: i for i, key in enumerate(customers)}
    for customer, day, value in values:
        grid[positions[customer], day] = value
    return [[None if np.isnan(v) else float(v) for v in row] for row in grid]


def build_case(folder, count, days, first):
    base = Config(**json.loads((ROOT / PROFILE).read_text())["simulation"])
    end = (first + timedelta(days=days)).isoformat()
    cfg = replace(base, target_start=first.isoformat(), target_end_exclusive=end,
                  simulation_start=first.isoformat(), simulation_end_exclusive=end,
                  n_lr_models=2, n_disagg_cycles=2).validate()
    if cfg.initialization != "uniform" or cfg.individual_reference_strength or not cfg.customer_summer_floor:
        raise ValueError("Sweep tracing requires the Major v2 initialization and floors")
    write_sources(folder, count, days, first)
    source, audit = data.read_bills(folder / "bills.csv", cfg)
    if audit["record_status_counts"] != {"accepted": len(source)}:
        raise ValueError(audit)
    seconds, observations, _ = weather.read_weather(folder / "weather.csv")
    origin, stop = resolve_window(seconds, observations, cfg)
    daily = weather.daily_integral(seconds, observations, np.arange(origin, stop), cfg.timezone)
    features = weather.model_weather_features(daily, cfg.feature_preset)
    bills = [dict(customer_id=r.SubscriptionNumber, bill_id=r.bill_id,
                  start_day=int(r.start_ordinal - origin),
                  end_day_exclusive=int(r.end_ordinal - origin), total=r.Consumption)
             for r in source.itertuples()]
    windowed, _ = apply_bill_window(normalize_consumption(source, cfg), cfg, origin, stop)
    selected, classes, _ = pipeline.population(attach_customer_floors(windowed, cfg), cfg)
    accepted = selected[selected.record_status == "accepted"]
    modeled, result, lookup, diag, design, mask, exposure = pipeline.allocate_model(
        accepted, classes, daily, origin, cfg, folder)
    short = days == 20
    if short != (result is None) or (short and "rank/count/condition" not in diag["fallback_detail"]):
        raise ValueError(diag)
    pipeline.export_outputs(selected, classes, daily, origin, cfg, folder, "parity",
                            modeled, result, lookup, diag)
    target = pd.read_parquet(folder / "target_customer_daily.parquet")
    aggregate = pd.read_parquet(folder / "aggregate_daily.parquet")
    ids = sorted(classes)
    if len(ids) != count or diag["modeled_customers"] != count or len(target) != count * days:
        raise ValueError("Fixture lost customers or target days")
    grid = matrix(ids, days, ((r.SubscriptionNumber, (r.date_gregorian - first).days,
                              r.estimated_consumption) for r in target.itertuples()))
    ledger = []
    for r in selected.itertuples():
        item = dict(bill_id=r.bill_id, action=r.window_action)
        if r.record_status == "accepted":
            item.update(start_day=int(r.start_ordinal - origin), end_day_exclusive=int(r.end_ordinal - origin),
                        total=r.Consumption, summer_days=int(r.summer_covered_days),
                        floor_source=r.floor_source, daily_floor=r.daily_floor)
        ledger.append(item)
    state = data.prepare_state(modeled, origin, days)
    alloc, totals, errors = trace(state, design, mask, cfg, short_case=short)
    fitted = dict(fit_status="FullRank", fit_day_count=int(mask.sum()),
                  regression_rank=design.shape[1], fit_errors=errors)
    if short:
        fitted["customer_days"] = matrix(ids, days, (
            (r.SubscriptionNumber, int(state.starts[i]) + j, alloc[state.offsets[i] + j])
            for i, r in enumerate(modeled.itertuples()) for j in range(state.lengths[i])))
        fitted["aggregate"] = totals.tolist()
    else:
        np.testing.assert_array_equal(alloc, result.allocations)
        np.testing.assert_array_equal(totals, result.y)
    output = dict(method=target.loc[target.estimated_consumption.notna(), "method"].unique().item(),
                  fallback_reason=diag["fallback_reason"], fit_day_count=0 if short else int(mask.sum()),
                  customer_days=grid, aggregate=aggregate.combined_observed_support_sum.tolist())
    return {
        "profile": PROFILE, "original_fits": base.n_lr_models, "original_sweeps": base.n_disagg_cycles,
        "settings": cfg.as_dict(), "monthly_weights": list(MONTH_WEIGHTS.values()),
        "customer_ids": ids, "bills": bills,
        "weather": [dict(date=str(r.date_gregorian), apparent_temperature_c=r.apparent_temperature_mean_C,
                         max_wind_kmh=r.wind_max_kmh) for r in daily.itertuples()],
        "predictor_columns": list(features), "daily_predictors": features.to_numpy().tolist(),
        "preparation": dict(bill_ledger=ledger, covered_customers=diag["n_cohort_covered"],
                            exposure=exposure.tolist(), fit_mask=mask.tolist(),
                            scaling=diag["feature_scaling"], python_design=design.tolist()),
        "python_output": output, "fitted_comparison": fitted,
    }


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    files = [DEST / "README.md"]
    for count, days, first in CASES:
        with TemporaryDirectory() as temp:
            case = build_case(Path(temp), count, days, first)
        path = DEST / f"major-v2-{count}x{days}.json"
        path.write_text(json.dumps(case, indent=2, allow_nan=False) + "\n", encoding="utf-8", newline="\n")
        files.append(path)
        print(path.name, case["python_output"]["method"], sum(case["preparation"]["covered_customers"]))
    with ZipFile(DEST.parent.parent / "csharp-parity.zip", "w") as archive:
        for path in files:
            archive.writestr(ZipInfo(path.name), path.read_bytes(), compress_type=ZIP_DEFLATED)


if __name__ == "__main__":
    main()
