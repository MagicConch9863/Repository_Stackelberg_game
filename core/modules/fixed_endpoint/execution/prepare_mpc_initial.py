"""Solve only the first MPC plan when a repeatedly failed OL has no baseline."""

import argparse
import os
import sys
import time
from pathlib import Path
import numpy as np
import pandas as pd

parser = argparse.ArgumentParser()
parser.add_argument("--case-root", required=True)
parser.add_argument("--start-hour", type=int, required=True)
args = parser.parse_args()
case_root = Path(args.case_root).resolve()
sys.path.insert(0, str(case_root / "code"))
from common import read, digest, fingerprint, atomic_json, configure, forecast
from run_case import context
import solve_window

runtime_threads = int(read(case_root / "configs/active_execution.json")["threads_per_case"])
assert 1 <= runtime_threads <= 32
original_build = solve_window.build


def build_with_runtime_threads(*values, **keywords):
    built = original_build(*values, **keywords)
    built[0].Params.Threads = runtime_threads
    return built


solve_window.build = build_with_runtime_threads

cfg = read(case_root / "configs/experiment.json")
assert cfg["scenarios"] == ["ar1"] and args.start_hour in cfg["start_hours"]
start = args.start_hour * 4
pair = case_root / "results/ar1" / f"start_{args.start_hour:02d}"
initial = pair / "initial_plan.json"
if initial.exists():
    sys.exit(0)
out = pair / "MPC"
out.mkdir(parents=True, exist_ok=True)
file = case_root / "inputs/ar1.csv"
frame = pd.read_csv(file)
assert len(frame) == 97
core = configure()
prices = frame.pa_eur_per_kwh.to_numpy(float)[1:]
energy = {bus: float(core.BUS_CONFIG[bus]["bess_e_max"]) * .5 for bus in core.BUS_ORDER}
initial_grid = float(sum(frame.iloc[start][f"bus_{i}_load"]-
                         frame.iloc[start][f"bus_{i}_pv"] for i in range(1, 5)))
state = dict(next_step=start, energy=energy, previous_pb=0.,
             previous_grid=initial_grid, history_peak=initial_grid,
             history_valley=initial_grid, history_ramp=0.,
             warm_pb=None, warm_plan=None, rows=[], solves=[])
ctx = context(state, "ar1", digest(file))
pred = forecast(frame, "ar1", start, cfg["rho"])


def progress(update):
    payload = dict(status="running", phase="initial_plan",
                   method="MPC", scenario="ar1", start_hour=args.start_hour,
                   current_step=0, total_steps=96-start, origin=start,
                   horizon_steps=96-start, pid=os.getpid(),
                   updated_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    payload.update(update)
    atomic_json(out / "progress.json", payload)


progress({})
result = solve_window.solve(core, pred, state, prices[start:], cfg['mpc_time_limits_s'], progress)
saved = dict(context=ctx, context_hash=fingerprint(ctx), result=result,
             forecast_load={bus: values.tolist() for bus, values in pred["load"].items()},
             forecast_pv={bus: values.tolist() for bus, values in pred["pv"].items()})
atomic_json(initial, saved)
atomic_json(pair / "mpc_initial_provenance.json", dict(
    origin=start, initial_solution="MPC_own_first_plan",
    ol_baseline_available=False, input_sha256=digest(file),
    source="same_model_and_information_as_original_OL_initial_solve",
    gap=result["gap"], elapsed_s=result["elapsed_s"]))
print(f"Prepared MPC-only initial plan: {case_root.name}, {args.start_hour:02d}:00", flush=True)
