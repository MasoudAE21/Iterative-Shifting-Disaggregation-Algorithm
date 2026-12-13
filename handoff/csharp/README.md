# ISD handoff for the C# product

Start with **Step 1 and its eight-day acceptance fixture**. In Step 2 the product owner selects individual changes. Steps 3 and 4 are decision checklists for the team with database and product access. A guarantee already provided by the product can close a checklist item with evidence and zero new C# code.

Copy this folder into the C# project. Its three files are this guide, [the input and expected results](core-example.json), and [an optional PowerShell comparison script](Verify-Step1.ps1). The reference values were generated at commit `3d9e0b4f1aa9068f1b36a0dc2fc7e8e4a47b34a1`. The specification and tests below can be used offline. For provenance, the publication is [Quinn et al., Section 3, Eqs. 9–23 and Algorithm 1](https://www.mdpi.com/1424-8220/25/3/895).

## Step 1. Implement the paper algorithm

**Start in memory.** Write a solver entry point that takes bills, a daily matrix, fit count, sweeps per fit, and alpha. Implement initialization and one bill update first. Use checks 1 and 2 below before wiring in regression and running check 3. Database mapping, persistence and peak reports belong to later steps.

**Contract.** Accept a collection of interval observations and a daily predictor matrix on a common day axis. Each observation carries a source/customer ID, stable bill ID, inclusive start day, exclusive end day and finite nonnegative total. The matrix has one row per day across the full modeled span. Accept the outer fit count, sweeps per fit and blending fraction `alpha` in [0,1]. Return the reconciled daily aggregate. Retain the bill allocations as solver state so the caller can verify totals and later expose customer-day estimates if selected.

The paper accepts different predictors. To reproduce the Section 3 example as implemented here, use columns in order: intercept, HDD65, HDD55, wind-adjusted HDD65, CDD65. With daily mean air temperature T in °F, HDDb = max(b − T, 0) and CDD65 = max(T − 65, 0). Multiply HDD65 by (152 + w)/160 for daily mean wind w ≤ 8 mph, otherwise by (72 + w)/80. Fit all domain days with unscaled columns. The product can supply this matrix directly.

```text
Visit bills in stable order by customer ID, start, end, then bill ID.
Give every day of each bill its total divided by its length.
Sum the contributions by day to form the current aggregate.
Repeat for the configured number of fits:
    Fit ordinary least squares to the current aggregate using the fixed matrix.
    Compute one prediction per day and hold these predictions fixed.
    Repeat for the configured number of sweeps:
        For each bill in order, operating on its full interval:
            old = current daily allocation of this bill
            other = current aggregate on the interval - old
            residual = elementwise max(prediction on the interval - other, 0)
            If the residual has meaningful positive mass:
                target = bill total * residual / sum(residual)
                new = (1 - alpha) * old + alpha * target
            Otherwise keep old.
            Store new and immediately restore the interval aggregate to other + new.
        Check bill totals and rebuild the aggregate from the stored allocations.
Return the aggregate and the allocation state needed by the caller.
```

**Python conventions for reproducibility.** Use binary64 arithmetic and ordinal ID ordering. The rank-aware minimum-norm least-squares solve uses a relative singular-value cutoff of `max(dayCount, columnCount) * 2^-52`. A deficient paper design can still yield valid predictions. Keep zero bills exactly zero. The reference skips regression for an all-zero set. It treats residual mass up to `64 * 2^-52 * billLength * max(1, maxAbsPredictionOnBill, maxAbsOtherOnBill)` as zero. In C#, `double.Epsilon` is the smallest positive subnormal value. Use `2.2204460492503131e-16` for the machine precision ε in C#.

Use compensated summation, scale positive residuals by their maximum before normalization, and reconcile roundoff to the earliest largest bill-day. The bill tolerance is `1e-8 + 1e-10 * abs(billTotal)`. Fail for larger corrections, nonfinite results or materially negative contributions. Apply the following rules to reproduce the reference behavior at the limits of floating-point precision.

- **Summation.** Start `sum` and `correction` at zero. For each value in order, compute `v = value - correction`, `next = sum + v`, `correction = (next - sum) - v`, then `sum = next`. Return `sum`. Use a separate accumulator per day when rebuilding the aggregate.
- **Prediction.** Compute the minimum-norm fit from the singular value decomposition of X. With largest singular value σmax, retain σ strictly greater than `σmax * max(dayCount, columnCount) * ε`. For each retained component add `vᵢ * ((uᵢᵀ y) / σᵢ)` to the coefficient vector. Compute the daily prediction as X times that vector. Use an existing numerical library with equivalent semantics. Record the rank when diagnosing a discrepancy.
- **Subtraction.** On each bill-day compute `other = aggregate - old`. If it falls below `-64 * ε * max(1, abs(aggregate), abs(old))`, fail. Otherwise clamp it to at least zero. Compute the residual threshold over the entire bill. A zero-total bill restores `other` and an all-zero allocation immediately.
- **Normalization and reconciliation.** For positive residual mass above threshold, divide residuals by their maximum, then divide those weights by their compensated sum before multiplying by the bill total. After initialization and each blended update compute `delta = billTotal - compensatedSum(allocation)`. Within tolerance add delta to the earliest day attaining the largest allocation. Require finite, nonnegative corrected values.
- **Aggregate drift.** After each sweep independently rebuild daily totals from bill allocations in canonical order. For a day with m contributing bills (count zero bills too), let `gamma = m * ε / (1 - m * ε)`. Require `abs(incremental - rebuilt) <= gamma * abs(rebuilt) + m * 1e-8`. Continue from the rebuilt total.

**Accept Step 1 with three checks.**

1. A bill of 6 starts at [3, 3]. Given aggregate [5, 7], fixed prediction [7, 5] and alpha 0.05, one visit produces [3.1, 2.9] and restores [5.1, 6.9].
2. Two customers each have a bill of 6 over the same two days. Start both at [3, 3], fix prediction [8, 4], and use alpha 1. One sequential sweep gives the first customer [5, 1] and the second [3, 3]. An implementation that updates both against the starting aggregate fails here.
3. Run [the eight-day fixture](core-example.json) using its daily weather and ordered bills. Compare **every** bill-day and aggregate day after one fit/one sweep and again after two fits/two sweeps per fit. The JSON contains Python-generated expectations in bill order and day order. Use `abs(actual - expected) <= 1e-8 + 1e-10 * abs(expected)` per value. Repeat with shuffled input followed by the canonical sort. The fixture parameters make the updates visible. The paper's suggested starting settings for three or more source series are 10 fits, 10 sweeps and alpha 0.05.

### Run the fixture in the new project

The fixture uses zero-based integer day offsets. Bill arrays span `start_day` through `end_day_exclusive - 1`. Every weather array and aggregate is indexed by absolute day 0 through 7. Build the unscaled five-column matrix from the two weather arrays. As a quick check, day 0 has row `[1, 30, 20, 29.25, 0]`, and the initialized daily aggregate is `[16, 16, 16, 16, 9, 9, 9, 9]`. The fixture's mode, engine, preset and commit fields identify how the expected numbers were produced.

Start each run with fresh uniform allocations. Run once with one fit and one sweep, then again with the JSON's configured fit and sweep counts. In the C# test, compare the resulting blocks with `after_first_sweep` and `after_final_sweep`. Within each block, `bill_days[k][j]` is bill k's allocation at `start_day + j` in the fixture's listed bill order. `aggregate[d]` is the reconciled sum on day d. Each block contains 16 bill-day and eight aggregate values. Check the array dimensions as well as the numbers.

To use the optional checker, serialize the **actual C# results** to a JSON object with those same two block names and their `bill_days` and `aggregate` arrays. Keep full double precision. From the copied folder, run the following in PowerShell. A successful comparison reports 48 values. A mismatch identifies its block and position and raises an error. The same tolerance can also be used in the product's native test framework.

```powershell
.\Verify-Step1.ps1 -ActualPath .\actual.json
```

### Additional Step 1 acceptance cases

| Case | Expected behavior |
|---|---|
| Zero or single-day bill | A zero bill stays exactly zero. A one-day bill always retains its total. An all-zero population returns zero daily totals with zero fits. |
| Zero residual on a positive bill | Start with old [1, 5], aggregate [3, 9], prediction [−1, 0]. Allocation stays [1, 5] and the restored aggregate is [3, 9]. |
| Alpha endpoints | With the first hand example, alpha 0 gives [3, 3]. Alpha 1 gives [5, 1]. |
| Rank-deficient design | For X with rows [1, 1], [1, 1] and response [2, 4], expect rank 1, minimum-norm coefficients [1.5, 1.5] and predictions [3, 3]. |
| Invalid subtraction | A day with aggregate 3 and old allocation 4 fails the subtraction bound. |

## Step 2. Select project modifications individually

Every row is **undecided** for the C# product. Select, defer or omit each row. Implement only selected behavior and its dependencies. A choice can be fixed in the product without creating a runtime switch. For each selection, record the reason, the required input, and one example that changes when enabled. Re-run the Step 1 fixture with the original settings after adding an option.

| Choice | Python behavior and dependency | Acceptance example |
|---|---|---|
| Balanced customer cohort | Fit customers whose accepted bills cover the whole target. Fit on target days with complete weather and full cohort coverage. Other eligible bills can receive labeled uniform estimates. | A partial customer stays outside regression. Its accepted days can still have estimates. |
| Observed-support cohort | Alternative to the balanced policy. Include partial customers, permit internal gaps and fit on target days with complete weather and positive support. Multiply **every** design column, including the intercept, by covered modeled customers / modeled customers. Recorded zero bills count toward exposure. | Two modeled customers, one covered that day, give exposure 0.5. The uncovered customer-day stays missing. |
| Cohort design scaling and fit fallback | Center non-intercept features and scale by population standard deviation on fit rows, then transform the full domain. Cohort checks include full rank, at least max(30, 5 × columns) fit days and condition ≤ 1e8. Python routes recognized availability failures to labeled uniform allocation. | A zero-spread feature triggers a recorded fallback on a nonzero cohort. An arithmetic failure propagates. |
| Alternative daily predictors | Choose only a needed preset. Python supports intercept-only, winter HDD65, winter HDD65 plus wind-adjusted HDD65, daily apparent HDD65, and the Town design. Town uses daily mean apparent temperature, maximum wind, HDD65, CDD65, wind-adjusted HDD65 and a trailing three-day HDD65 mean. The first two days use their own HDD65. | Reproduce the columns on a warm day, a cold windy day and the first three days. Town uses °F = 1.8 × °C + 32, maximum km/h divided by 1.609, and the Step 1 wind multiplier. Column order is intercept, three-day mean HDD65, HDD65, CDD65, wind-adjusted HDD65. |
| Station Fourier predictor | Fit an annual harmonic curve to available station totals within the target. Use that curve alone with an intercept or as an additional Town predictor. Use finite target-period station totals on unique dates. With t in days since 2000-01-01, fit an intercept and sin/cos pairs at angles 2πkt/period for k = 1…harmonics. The example uses 365.2425 days and three harmonics. Require full rank. In the combined Town design insert the fitted curve immediately after the intercept. | Reproduce the curve on known dates and label same-period comparison as in-sample. |
| Bill boundary policy | Choose full intervals, exclusion of crossing bills, day-count proration, clipping with the full total, or month-weighted proration. The weighted variant uses a target window and multiplies the source total by retained / original sums of calendar-day weights. | A crossing bill has the expected retained interval and effective total. Daily weights from January through December are [1, 1, 0.57, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1, 0.2, 0.55, 0.8]. A bill of 157 over Feb 28 and Mar 1 in a non-leap year retains 57 if only Mar 1 is in scope. Preserve the source total and label proration. |
| Bill duration limit | Optional independent limit on the original length, applied before proration. Its scope can cover all bills or only bills crossing a boundary. | With a boundary-only 150-day limit, distinguish a 151-day crossing bill from a contained bill of the same length. |
| Per-unit normalization | Divide accepted bill consumption by a positive integral unit count once, before boundary adjustments and floors. Changes the output unit. | A 60 m³ bill for three units becomes 20 m³/unit. Retain the source quantity. |
| Seasonal initialization | Begin with positive daily weights normalized within each bill. Python uses 1 + apparent-temperature HDD65, optionally after reserving a daily floor. | With unequal weights, the starting allocation changes and still sums to the total. |
| Individual reference blend | After each bill update, blend its result with a fixed, bill-normalized seasonal reference using strength s: (1 − s) × updated + s × reference. Applies even on a zero-residual visit. Can use uniform initialization. | Use a zero residual and a nonuniform reference to isolate the effect of this choice. |
| Bill-relative daily floor | Reserve fraction × bill mean on every day of the proposed allocation. Spread the remaining volume by the residual weights. The seasonal reference uses the same reserve if selected. | A zero residual weight on one day still leaves its reserved amount in the proposal. |
| Customer summer floor | Alternative floor source. Compute each customer's June–September baseline from effective bill means weighted by covered summer days. If coverage is sufficient use the selected fraction of baseline, otherwise use a fallback fraction of that bill's mean. Cap each floor at the bill mean. | Check customers just below and at the minimum covered days, and a low-volume bill that forces the cap. |
| Tuning and population selection | Fit count, sweep count and alpha already belong to Step 1. Select product values and any consumption-type or cohort filters explicitly. Seeded pilot sampling and grid searches are research conveniences. | Reproduce one small run with the chosen settings and the same roster. |

**Order when combining options.** The current pipeline filters and audits records, normalizes units if requested, applies bill boundary and duration rules, computes floors on effective intervals, selects the population, builds features and exposure, initializes, shifts, then exports. Reference blending follows the regular shift. Capture the effective totals, fit mask, design columns and daily exposure when comparing two implementations.

**Profile examples.** City g013 uses five fits, three sweeps, alpha 0.00001, observed support, Town predictors, monthly weighting, a 150-day boundary-only limit, uniform initialization and reference strength 0.1. Its summer fraction is 0.95 with a 10-day threshold and a fallback of 0.1 of bill mean. It keeps whole-customer totals and selects type 40. The later major-v2 profile uses 75 fits, ten sweeps, alpha 0.0001 and reference strength zero. Reproduce a named profile only if its combination is selected.

## Step 3. Check what the product database already supplies

Review each row with a representative database snapshot during C# integration. Record **already guaranteed** with a constraint, query or sample result, **needs handling** with the smallest required change and its owner, or **irrelevant** with the reason. Keep the approved source-to-solver mapping alongside the product adapter.

| Check | Evidence or decision to record |
|---|---|
| Identity and population | Which DB keys identify a customer and bill version? Can the query preserve leading zeros, select the intended types, keep repeatable ordering and return every bill needed over the model span? Establish the reporting denominator. |
| Dates and units | Verify calendar, local day, source endpoints and volume basis. In the current export both endpoints are inclusive. Equal dates give one day. Convert to an exclusive end once. Check whether stored totals are already prorated or divided by unit count. |
| Row validity | Count null, nonfinite and negative quantities, reversed intervals and recorded zeros. Determine the meaning of corrections, cancellations and zero readings. Check optional fields only for selected features. |
| Bill relationships | Distinguish exact duplicates, conflicting versions, overlaps within one customer's history, valid adjacency, overlaps across customers, internal gaps and uncovered boundaries. Python can quarantine the affected customer's history. Confirm the DB's revision rules before adopting that behavior. |
| Effective intervals and coverage | Ensure one accepted contribution per customer-day. Verify source and effective totals on a crossing bill. Check availability of summer history or other feature lookback if selected. |
| Weather and optional station data | Confirm units, dates and coverage for every modeled bill-day. Paper-example features use mean air temperature and mean wind. Town features require mean apparent temperature and maximum wind. For hourly input check timezone, midnight brackets and gaps. For daily input verify what the date label represents. Check station coverage only if selected. |
| Read consistency and failures | Identify how to read a repeatable bill/weather snapshot and trace a result to it. Decide which failures reject the run, quarantine a customer, or produce a labeled fallback. Check existing product handling before adding an adapter or import path. |

**Exit check.** Map one ordinary bill, one boundary case, one recorded zero and one missing day from database fields through the selected policies. Compare the effective ledger and fit population with the expected result. The product can use its existing query, keys and versioning guarantees to satisfy these checks.

## Step 4. Verify outputs and measure the production path

| Check | Acceptance evidence or implementation decision |
|---|---|
| Accounting | Independently sum stored allocations per accepted effective bill over its full retained interval. Check finite, nonnegative values, tolerance and selected floors. Recompute daily aggregates from contributions. A requested reporting slice should reconcile to its share of each bill. |
| Coverage and status | Check uniqueness of customer/date keys, exactly one contribution per accepted bill-day, and no allocations outside support. Preserve a covered zero as zero and an unavailable day as missing with a reason. Distinguish modeled, uniform fallback and all-zero shortcut. |
| Algorithm parity | Compare the Step 1 fixture and an enabled/disabled case for each selected option. For combinations, freeze a small worked case with the selected roster and settings. Check the effective bills, fit-day mask, exposure, allocations and aggregate against independently calculated expectations. Report the first differing bill and date and the maximum error. |
| Product outputs | Decide which consumers need customer-day values, aggregate totals, individual peaks, shared-cohort peaks, explicit dates or report windows. Check the selected results against saved allocations. Python chooses the earliest date on exact peak ties and uses a fixed complete-coverage cohort for shared peaks. |
| Accuracy evidence | Where measured daily totals exist, align geography, customer types, units, period and cohort before scoring. Report coverage with the metric. Conservation establishes accounting correctness. Customer-level accuracy requires customer-level evidence. |
| Write and read-back | If estimates are persisted, check selected dates, missing values and precision after a round trip. Decide how the product identifies a run and handles interruption or retry. Verify a retry leaves one complete result for the chosen run/version. |
| Performance and maintenance | Agree on realistic bill count, total retained bill-days, target span, runtime and memory limits with the product team. Time input, model preparation, fitting/sweeps and output separately. Record peak memory, compare the same snapshot before and after an optimization, and repeat numerical checks. |

**Implementation guidance.** Start with one readable solver and a tested least-squares routine. If there are B retained bill-days, each sweep touches O(B) contributions. Store one allocation per retained bill-day and one aggregate per modeled day. Overlapping bills rely on preceding writes in the same sweep. If measurements show allocation pressure, try flat buffers and reusable scratch space before introducing parallelism. Keep database and report formatting code outside the numerical loop. Add persistence formats, checkpointing and bulk exports only for a named product consumer or a measured operational need.

**Completion record.** For the C# release, retain the selected options and reasons, database guarantees and gaps, fixture comparisons, one representative runtime/memory measurement and the outputs accepted by the product owner. These decisions can be made in their respective steps.
