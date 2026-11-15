"""Run current checkout experiments and trace a calendar day's solver trajectory."""
import argparse
import csv
import json
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
import sys
import time


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from run_pipeline import CONFIG, BILLS_PATH
import isd.pipeline as pipeline


def main():
    start_time = time.perf_counter()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--date', default='2025-02-10', help='Gregorian YYYY-MM-DD')
    parser.add_argument('--config', type=Path, default=ROOT / 'configs/my_experiment.json',
                        help='JSON overrides (default: configs/my_experiment.json)')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--bills', type=Path)
    parser.add_argument('--weather', type=Path)
    parser.add_argument('--max-customers', type=int, help='Optional faster sampled experiment; changes population')
    args = parser.parse_args()
    day = date.fromisoformat(args.date)
    settings = json.loads(args.config.read_text(encoding='utf-8-sig')) if args.config else {}
    overrides = dict(settings.get('simulation', settings))
    # Experiment-only: avoid checkpoints and customer export copies.
    overrides.update(checkpoint=False, resume=False, export_customer_daily_csv=False)
    def input_path(cli_value, key, fallback):
        value = cli_value if cli_value is not None else settings.get(key, fallback)
        if value is None:
            return None
        path = Path(value)
        return path if path.is_absolute() else ROOT / path
    bills_path = input_path(args.bills, 'bills_path', BILLS_PATH)
    weather_path = input_path(args.weather, 'weather_path', None)
    if args.max_customers is not None:
        if args.max_customers < 1:
            parser.error('--max-customers must be positive')
        overrides['max_customers'] = args.max_customers
    cfg = replace(CONFIG, **overrides)
    cfg.validate()
    output_base = input_path(None, 'output_directory', ROOT / 'outputs')
    out = args.output or output_base / ('day_experiment_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    out.mkdir(parents=True, exist_ok=False)
    (out / 'experiment_config.json').write_text(json.dumps(cfg.as_dict(), indent=2))
    (out / 'experiment_inputs.json').write_text(json.dumps({
        'bills_path': str(bills_path),
        'weather_path': str(weather_path) if weather_path is not None else None,
        'trace_date': day.isoformat(), 'source_settings': settings,
    }, indent=2))
    original_allocate, original_solve = pipeline.allocate_model, pipeline.solve
    with (out / 'day_iteration_trace.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['date', 'stage', 'lr_iteration', 'disaggregation_cycle', 'modeled_total_m3', 'regression_prediction_m3'])
        def allocate(accepted, classes, daily, origin, *rest, **kwargs):
            index = (day - date(1970, 1, 1)).days - origin
            if not 0 <= index < len(daily):
                raise ValueError('Trace date is outside the simulation domain')
            def observe(stage, outer, cycle, total, prediction):
                writer.writerow([day.isoformat(), stage, outer, cycle, float(total[index]),
                                 '' if prediction is None else float(prediction[index])])
                stream.flush()
            def solve(*a, **kw):
                return original_solve(*a, **kw, observer=observe)
            pipeline.solve = solve
            return original_allocate(accepted, classes, daily, origin, *rest, **kwargs)
        pipeline.allocate_model = allocate
        try:
            pipeline.run(ROOT, cfg, out, bills_path=bills_path, weather_path=weather_path,
                         experiment_minimal=True)
        finally:
            pipeline.allocate_model, pipeline.solve = original_allocate, original_solve
    print(f'Experiment saved: {out}')
    end_time = time.perf_counter()
    execution_time = end_time - start_time
    print(f"Execution time: {execution_time:.2f} seconds")


if __name__ == '__main__':
    main()
