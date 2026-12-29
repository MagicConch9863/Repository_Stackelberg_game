"""Append the matched-marginal rho=0.1 study while the dispatcher is stopped."""
from pathlib import Path
import csv
import sys
import time

BASE=Path(__file__).resolve().parents[1]
ROOT=BASE.parent
sys.path.insert(0,str(BASE/'code'))
sys.path.insert(0,str(ROOT/'horizon_screening/code'))
from prepare import read
from io_utils import atomic_json,exclusive_lock


def build_tasks():
    tasks=[]
    for season in ('winter','spring','summer','autumn'):
        for objective in ('p2v_ramp','peak_ramp'):
            warm=BASE/'warmup/rho_0p1'/f'{objective}_{season}_S1.csv'
            for method in ('MPC','OL'):
                h=16 if method=='MPC' else 96
                tasks.append(dict(name=f'rho01_{len(tasks):02d}_{objective}_{season}_ar1_Seed1_{method}',
                    stage=-1,season=season,scenario='ar1',seed=20250903,objective=objective,
                    method=method,horizon=h,rho=.1,
                    output=str(BASE/'results/rho_0p1'/objective/f'{method}_H{h}'/season/'ar1/seed_20250903'),
                    status='pending',attempt=0,retry_after=0,
                    shared_warmup=str(warm),generate_warmup=method=='MPC'))
    assert len(tasks)==16 and len({t['name'] for t in tasks})==16
    return tasks


def main():
    if not (BASE/'status/STOP').exists():raise RuntimeError('Stop dispatcher before appending tasks')
    with exclusive_lock(BASE/'status/coordinator.lock'):
        cfg=read(BASE/'configs/plan.json');state=read(BASE/'status/suite_status.json')
        tasks=build_tasks()
        names={t['name'] for t in state['cases']}
        assert not names.intersection(t['name'] for t in tasks), 'rho=0.1 already prepared'
        backup=BASE/'status'/time.strftime('before_rho01_%Y%m%d_%H%M%S')
        backup.mkdir()
        atomic_json(backup/'plan.json',cfg);atomic_json(backup/'suite_status.json',state)
        state['cases'].extend(tasks);cfg['cases'].extend(tasks)
        cfg['stages']={'-1':'AR(1), rho=0.1; gleiche marginale Standardabweichung',**cfg['stages']}
        cfg['priority_text']='Prioritaet: AR(1) rho=0.1; danach MPC3h. Bestehende Resultate bleiben erhalten; Qualitaetspruefungen pausiert.'
        atomic_json(BASE/'configs/plan.json',cfg)
        atomic_json(BASE/'status/suite_status.json',state)
        with (BASE/'configs/rho01_cases.csv').open('w',encoding='utf-8-sig',newline='') as f:
            w=csv.DictWriter(f,fieldnames=list(tasks[0]));w.writeheader();w.writerows(tasks)
        print('Prepared 16 rho=0.1 cases; MPC4h and OL24h; Seed 1; two objectives; four seasons.',flush=True)


if __name__=='__main__':main()
