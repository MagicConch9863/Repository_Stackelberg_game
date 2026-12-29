"""Isolated, restartable OL4h correlation comparison; existing queues stay stopped."""
from pathlib import Path
import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / 'study_queue/rho_ol4h'
HS = ROOT / 'horizon_screening'
sys.path.insert(0, str(HS / 'code'))
from io_utils import atomic_json, atomic_text


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def tasks():
    return [dict(season=s, rho=r, name=f'{s}_rho_{str(r).replace(".", "p")}_OL4h',
                 output=str(BASE / 'results' / f'rho_{str(r).replace(".", "p")}' / s))
            for r in (.1, .5, .9) for s in ('winter', 'spring', 'summer', 'autumn')]


def prepare():
    for name in ('code', 'configs', 'inputs', 'logs', 'status', 'warmup'):
        (BASE / name).mkdir(parents=True, exist_ok=True)
    cfg = read(HS / 'configs/experiment.json')
    cfg.update(horizon_steps=16, threads_per_case=12, parallel_cases=12,
               time_limits_s=[60, 120, 600], target_gap=.1,
               objective='p2v_ramp', solver_review={})
    atomic_json(BASE / 'configs/experiment.json', cfg)
    policy = dict(version='rho_ol4h_60_120_600_v1', target_gap=.1, acceptance_gap=.2,
                  ol_window_s=60, ol_time_limits_s=[60, 120, 600],
                  mpc_window_s=60, mpc_no_incumbent_total_s=780,
                  threads_per_case=12, parallel_cases=12,
                  validation_tolerance=cfg['validation_tolerance'])
    atomic_json(BASE / 'status/deadline_policy.json', policy)
    # The shared runner hashes these helpers for provenance; imports use HS/code.
    for name in ('ol_feasibility.py', 'peak_window.py'):
        shutil.copy2(HS / 'code' / name, BASE / 'code' / name)
    shutil.copy2(HS / 'inputs/calibration.json', BASE / 'inputs/calibration.json')
    frozen = list(csv.DictReader((ROOT / 'paper/data/chapter45/horizon_updated/daily_metrics.csv').open(encoding='utf-8-sig')))
    for task in tasks():
        s, rho = task['season'], task['rho']
        if rho == .9:
            sources = {r['source'] for r in frozen if r['objective'] == 'p2v_ramp'
                       and r['season'] == s and r['scenario'] == 'ar1'
                       and r['method'] == 'MPC' and r['horizon'] == '16'
                       and r['seed'] == '20250903'}
            assert len(sources) == 1
            source = ROOT / sources.pop()
        else:
            source = ROOT / f'study_queue/results/rho_{str(rho).replace(".", "p")}/p2v_ramp/MPC_H16/{s}/ar1/seed_20250903'
        manifest = read(source / 'manifest.json')
        assert manifest['config']['rho'] == rho
        assert manifest['config']['measurement'] == 'previous_completed_interval'
        assert manifest['config']['iid_aggregate_std_fraction'] == cfg['iid_aggregate_std_fraction']
        with (source / 'timeseries.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        assert len(rows) == 304
        target = BASE / 'warmup' / (task['name'] + '.csv')
        with target.open('w', encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows[:16])
        atomic_json(target.with_suffix('.json'), dict(source=str(source), rho=rho,
                    seed=20250903, rows=16, reuse='Exact saved MPC prehistory'))
    atomic_json(BASE / 'configs/tasks.json', tasks())


def worker(args):
    import run_case
    warm = BASE / 'warmup' / f'{args.season}_rho_{str(args.rho).replace(".", "p")}_OL4h.csv'
    output = BASE / 'results' / f'rho_{str(args.rho).replace(".", "p")}' / args.season
    sys.argv = [str(HS / 'code/run_case.py'), '--input', str(HS / 'inputs' / f'{args.season}.csv'),
                '--season', args.season, '--family', 'matched', '--scenario', 'ar1',
                '--method', 'OL', '--seed', '20250903', '--horizon', '16',
                '--objective', 'p2v_ramp', '--rho', str(args.rho),
                '--shared-warmup', str(warm), '--output', str(output), '--execute']
    run_case.main(experiment_base=BASE)


def schedule():
    from run_suite import Attached, process_info
    from io_utils import exclusive_lock
    with exclusive_lock(BASE / 'status/scheduler.lock'):
        state_path = BASE / 'status/tasks.json'
        work = read(state_path) if state_path.exists() else tasks()
        active = {}
        handles = []
        for task in work:
            if task.get('status') == 'running':
                old = Attached(task['pid'], task.get('process_created'))
                if old.poll() is None:
                    active[task['name']] = old
        env = os.environ.copy()
        env.update({k: '1' for k in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
                                    'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'BLIS_NUM_THREADS')})
        env['PYTHONIOENCODING'] = 'utf-8'
        interpreter = ROOT / 'venv/Scripts/pythonw.exe'
        while True:
            for task in work:
                name = task['name']
                out = Path(task['output'])
                progress = read(out / 'progress.json') if (out / 'progress.json').exists() else {}
                task['step'] = progress.get('current_step', 0)
                if name in active:
                    code = active[name].poll()
                    if code is not None:
                        del active[name]
                        task['exit_code'] = code
                        task['status'] = 'completed' if progress.get('status') == 'completed' else 'pending'
                        task['retry_after'] = time.time() + 30
                elif progress.get('status') == 'completed':
                    task['status'] = 'completed'
                if (task.get('status') != 'completed' and name not in active
                        and time.time() >= task.get('retry_after', 0)
                        and not (BASE / 'status/STOP').exists()):
                    attempts = task.get('attempts', 0)
                    if attempts >= 3:
                        task['status'] = 'failed'
                        continue
                    log = (BASE / 'logs' / f'{name}.log').open('ab', buffering=0)
                    handles.append(log)
                    proc = subprocess.Popen([str(interpreter), '-u', str(Path(__file__).resolve()),
                                             '--worker', '--season', task['season'], '--rho', str(task['rho'])],
                                            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                                            stdout=log, stderr=subprocess.STDOUT,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                    task.update(status='running', pid=proc.pid,
                                process_created=process_info(proc.pid)[1], attempts=attempts+1,
                                started_at=time.strftime('%Y-%m-%d %H:%M:%S'))
                    active[name] = proc
            completed = sum(t.get('status') == 'completed' for t in work)
            lines = [f'Updated: {time.strftime("%Y-%m-%d %H:%M:%S")}',
                     f'OL4h / P2V + Ramp / AR(1) / Seed 1 | completed {completed}/12 | running {len(active)}/12',
                     'rho: 0.1 / 0.5 / 0.9; four seasons; 12 Gurobi threads per case',
                     'Window budget: 60 / 120 / 600 s; gap target 10%; valid incumbent accepted after second stage',
                     '16 saved warmup steps + 288 official steps; replan every 16 steps; old queue stays stopped.']
            for task in work:
                lines.append(f'{task.get("status", "pending").upper():9} {task["name"]:34} | step {task.get("step", 0)}/304 | PID {task.get("pid", "-")}')
            atomic_text(BASE / 'status/progress_brief.log', '\n'.join(lines)+'\n')
            atomic_json(state_path, work)
            if not active and (completed == 12 or all(t.get('status') in ('completed', 'failed') for t in work)):
                break
            if (BASE / 'status/STOP').exists():
                break
            time.sleep(10)
        for handle in handles:
            handle.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--prepare', action='store_true')
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--season')
    parser.add_argument('--rho', type=float)
    args = parser.parse_args()
    if args.prepare:
        prepare()
    elif args.worker:
        worker(args)
    else:
        schedule()
