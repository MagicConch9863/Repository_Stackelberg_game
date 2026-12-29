"""Run a fixed-endpoint case using the execution options in its experiment config."""
from common import *
import argparse
import time
import numpy as np
import solve_window

parser = argparse.ArgumentParser(add_help=False)
parser.add_argument('--scenario')
parser.add_argument('--start-hour', type=int)
parser.add_argument('--method')
args, _ = parser.parse_known_args()
cfg = read(BASE/'configs/experiment.json')
options = cfg.get('execution', {})
policy = read(BASE/'configs/active_execution.json')
threads = int(policy.get('threads_per_case', 8))
assert 1 <= threads <= 32
review = os.environ.get('SIM_REVIEW_OUTPUT')
round_number = int(os.environ.get('SIM_REVIEW_ROUND', '0'))
bad_origins = set(json.loads(os.environ.get('SIM_REVIEW_ORIGINS', '[]')))
original_build = solve_window.build
original_solve = solve_window.solve
original_seed = solve_window.seed_model


def build_with_resources(*values, **keywords):
    built = original_build(*values, **keywords)
    built[0].Params.Threads = threads
    built[0].Params.Seed = 1 + round_number
    return built


def seed_from_other_start(*values, **keywords):
    """Offer a completed earlier-start price plan as a checked proposal."""
    if args.method == 'MPC' and args.start_hour == 8 and args.scenario == 'ar1':
        horizon = len(values[4])
        origin = 96 - horizon
        source = BASE/'results/ar1/start_00/MPC/windows'/f'{origin:03d}.json'
        if origin > 32 and source.exists():
            try:
                candidate = np.asarray(read(source)['result']['pb'], float)
                if len(candidate) == horizon and np.isfinite(candidate).all():
                    values = list(values)
                    values[10] = candidate
            except (OSError, ValueError, KeyError, TypeError):
                pass
    return original_seed(*values, **keywords)


def solve_with_budget(core, forecasts, state, pa, limits, progress=None):
    budget = options.get('budget', 'standard')
    if budget == 'unlimited':
        limits = [None]
    elif budget == 'primary_mpc' and args.method == 'MPC':
        limits = policy.get('primary_mpc_time_limits_s', [60, 120, 1200])
    elif budget == 'review_mpc':
        limits = ([1800] if args.method == 'OL' else
                  policy.get('review_mpc_time_limits_s', [600, 2400]))
    elif review and (state['next_step'] in bad_origins or len(limits) == 1):
        limits = [3600]
    try:
        return original_solve(core, forecasts, state, pa, limits, progress)
    except RuntimeError as exc:
        if (budget != 'review_mpc' or review or args.method != 'MPC'
                or 'No incumbent after budgets' not in str(exc)):
            raise
        return original_solve(core, forecasts, state, pa, [600], progress)


solve_window.build = build_with_resources
solve_window.solve = solve_with_budget
reference = options.get('reference', 'default')
if reference in ('stable', 'tolerant'):
    sys.path.insert(0, str(BASE/'code'))
    if reference == 'stable':
        from stable_start import seed_model as reference_seed_model
    else:
        from tolerant_reference import seed_model as reference_seed_model
    solve_window.seed_model = reference_seed_model
elif reference == 'cross_start':
    solve_window.seed_model = seed_from_other_start
elif reference != 'default':
    raise ValueError(f'Unknown reference strategy: {reference}')

sys.path.insert(0, str(BASE/'code'))
import run_case
out = Path(review) if review else pair_folder(args.scenario, args.start_hour)/args.method
if review:
    assert out.resolve().is_relative_to((BASE/'reviews').resolve())
    run_case.pair_folder = lambda scenario, start: out.parent
out.mkdir(parents=True, exist_ok=True)
checkpoint = read(out/'checkpoint.json') if (out/'checkpoint.json').exists() else {}
record = dict(activated_at=time.strftime('%Y-%m-%d %H:%M:%S'), threads=threads,
              solver_seed=1+round_number, review_round=round_number,
              resume_origin=checkpoint.get('next_step', args.start_hour*4),
              wrapper_sha256=digest(__file__), execution=options)
with (out/'runtime_history.jsonl').open('a', encoding='utf-8') as stream:
    stream.write(json.dumps(record)+'\n')
atomic_json(out/'runtime_execution.json', record)
run_case.main()
