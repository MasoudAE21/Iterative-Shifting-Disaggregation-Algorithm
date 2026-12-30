# Major v2 numerical parity for Isd.Reference

Add two data-driven parity tests to the C# test project. Commit the adjacent JSON
files as frozen test data and make them available from the test output directory.
Use the public `Isd.Reference` API and the existing test framework. No Python
runtime, database, network or real customer data is needed. Keep the existing
eight-day core test.

## What should pass

| File | Target [start, end) | Source / retained bills | Prorated | Covered / missing keys | Eligible days | Final Python method |
| --- | --- | ---: | ---: | ---: | ---: | --- |
| [major-v2-10x20.json](major-v2-10x20.json) | 2024-09-19 to 2024-10-09 | 25 / 22 | 5 | 155 / 45 | 20 | Uniform fallback |
| [major-v2-100x100.json](major-v2-100x100.json) | 2024-08-23 to 2024-12-01 | 701 / 698 | 109 | 7,601 / 2,399 | 99 | Exposure-scaled ISD |

**The 20-day case has two expectations.** The final Python cohort pipeline
requires full rank, at least `max(30, 5 × column_count)` eligible days and
condition number at most 1e8. The small design has rank 5 but only 20 days.
Python reports `fit_unavailable`, completes zero fits and exports uniform
allocations. The supplied C# guide describes a solver that can fit this short
design. Check both behaviors separately.

1. **10 × 20, Python export.** If the integration implements this gate, verify
   the fallback there. For a solver-only test, call `SolveDetailed` with
   `FitCount = 0` and all other settings unchanged to reproduce the uniform
   values. Compare with `python_output`. Expect C# `NoIterationsRequested`,
   zero fit days, null rank and no errors for that explicit zero-fit call.
   Record this as equivalence of allocations only. It does not establish that
   the integration detects short windows.
2. **10 × 20, fitted solver.** With 2 fits and 2 sweeps per fit, compare all
   values and fit diagnostics with `fitted_comparison`. This supplemental
   calculation uses NumPy least squares on the prepared Python design and the
   production Python sweep kernels without the 30-day check. Keep its results
   separate from the final Python export.
3. **100 × 100, fitted pipeline.** Use 2 fits and 2 sweeps per fit. Compare
   customer values and aggregates with `python_output` and fit diagnostics with
   `fitted_comparison`. This case passes the normal Python gate. Day 51
   (zero-based) has no coverage, no customer rows and an aggregate of zero.
   It contributes zero to MSE and is excluded from fitting.

Do not change production behavior or regenerate expected data to resolve a
failure. Report any difference in the integration policy separately from a
numerical mismatch.

## Build the inputs

- Read `bills` as the original `BillObservation` list, including the two
  disjoint bills and the overlength crossing bill in each file. Preserve
  `customer_id` and `bill_id` as strings. Pass `start_day`, `end_day_exclusive`
  and `total` unchanged. The source CSV's inclusive end has already been
  converted. The list is deliberately out of order. Avoid preclipping,
  proration or filling gaps in the test adapter.
- Parse `settings.target_start` as a Gregorian `DateOnly` for day zero. Use
  the entire matrix as the target window. Row d is day zero plus d days.
  Supply `daily_predictors` as a rectangular `double[,]` in the exact order
  of `predictor_columns`. It includes an intercept and has no exposure applied.
- Also build `DailyWeatherObservation` values from `weather[].date`,
  `apparent_temperature_c` and `max_wind_kmh`. Check the day-zero date,
  day count and every element of `WeatherFeatures.Extract` with default
  features against the supplied matrix. Its columns are intercept, trailing
  three-day mean HDD65, HDD65, CDD65 and wind-adjusted HDD65. Repeat the
  fitted test with the extracted matrix to check the weather path.

| Python JSON | C# setting | Value |
| --- | --- | --- |
| `settings.n_lr_models`, `n_disagg_cycles`, `alpha` | `FitCount`, `SweepsPerFit`, `Alpha` | 2, 2, 0.0001 |
| `target_start`, full span | `BillProcessing.DayZeroDate`, `TargetWindow` | First date, default full window |
| `bill_boundary_policy`, top-level `monthly_weights` | `BoundaryPolicy`, `MonthlyWeights` | `MonthlyWeightedProration`, January through December |
| `bill_duration_scope`, `max_bill_days` | `DurationScope`, `MaximumBillDays` | `CrossingBillsOnly`, 150 |
| `coverage_policy`, `exposure_scaled` | `ObservedSupport.ScaleByExposure` | Enable observed support and set true |
| `customer_summer_floor`, `summer_floor_fraction` | `SummerFloor.SummerFraction` | Enable summer floor and set 0.95 |
| `summer_min_covered_days`, `summer_fallback_fraction` | `MinimumSummerDays`, `FallbackFraction` | **10**, 0.10 |
| `redistribution_floor`, `individual_reference_strength` | `BillRelativeFloorFraction`, seasonal blend | Leave null, no blend |

Use uniform initialization and whole-customer m³. Apply exposure once.
Python standardizes the four non-intercept columns on eligible days before
scaling every column by exposure. With the intercept and full rank, a
regression on the raw columns scaled by exposure spans the same space. The
Python tests check this path independently. Do not feed
`preparation.python_design` to an exposure-scaling solver. That matrix
already includes exposure.

## Compare the results

1. Map `customer_days[i][d]` to the key `(customer_ids[i], d)`. A JSON
   `null` means the C# row must be absent. A numeric zero requires a row.
   Check for duplicates, missing and extra keys, ordinal customer/day order,
   finite nonnegative values and the exact count in the table. Sum rows by
   day and compare the entire `aggregate` vector, including uncovered days.
2. Require `FullRank`, rank 5 and 20 or 99 fit days for the fitted calls.
   Check the returned target bounds and all six ordered `fit_errors` rows.
   Compare `fit_number`, `sweep_number` and `mean_squared_error`.
   Sweep 0 is before the first update of each fit. Each subsequent error uses
   the reconciled aggregate and that fit's fixed prediction. Divide the sum
   of squared differences by **all** 20 or 100 days.
3. Compare integer fields, IDs, dates and key sets exactly. For every numeric
   estimate, aggregate, feature, MSE and bill sum use double precision and
   `abs(actual - expected) <= 1e-8 + 1e-10 * abs(expected)`. Reject nonfinite
   values explicitly. Avoid rounding or a relative-only comparison.
4. Use `preparation.bill_ledger` for reconciliation. Join to original bills
   by `bill_id`. Each retained interval is disjoint from that customer's other
   retained intervals. Sum its returned rows and compare with its effective
   `total`. Check the daily lower bound `daily_floor` within tolerance.
   `excluded` and `excluded_duration` entries have no effective interval.
   The ledger is expected data, never a replacement input.
5. Reconstruct daily distinct customer counts from the returned rows. Compare
   with `preparation.covered_customers`, `exposure` (divide by 10 or 100) and
   `fit_mask` (positive support before the availability check). The diagnostic
   fields `scaling` and `python_design` can help isolate differences.

Useful checks in both cases include customer 1's 150-day crossing bill
retained after proration, customer 2's 151-day crossing bill rejected before
proration, and customers 4 and 5 with 9 and 10 summer days respectively.
For customer 6, days 3–5 are absent and days 6–14 are covered zeros.
All customer IDs have 11 digits including leading zeros.

Run the C# suite in Release mode with `dotnet test .\Isd.Reference.sln --configuration Release`.
Report the command, tests passed or failed, comparison path, row counts,
fit status, rank, fit days and maximum absolute errors for customer values,
daily sums, bill reconciliation and MSE. On failure include the first
mismatching key or fit/sweep, expected, actual and allowed error.

## Python provenance

The source is `configs/major_final_v2.json` in the Python repository at
`08bcdd97f651a7c9930ed8a200b7a7e0a2305dd6`, matching the saved Major v2
run `20261129T093857Z_cd5acf05`. Synthetic bills, weather and shorter dates
replace the original data. The original 75 fits and 10 sweeps per fit are
reduced to 2 and 2. Each JSON contains the complete resolved Python settings.
These cases test numerical equivalence, not accuracy against meter readings.

The generator uses Python 3.12.4, NumPy 2.3.5, pandas 3.0.1 and Numba 0.68.0.
It reads the normal bill and weather formats, applies the pipeline policies,
calls `allocate_model` and reads the customer and aggregate exports from
`export_outputs`. A kernel replay records MSE at the C# reporting points.
For the large case its allocations and totals match the final solver exactly.
In the Python checkout with the accompanying generator, regenerate with
`python -m scripts.generate_csharp_parity` and verify with
`python -m pytest -q tests/test_csharp_parity.py`.
