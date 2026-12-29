"""Append 56 MPC3h cases after the current 2h/6h batch, without stopping workers."""
from pathlib import Path
import ast
import csv
import hashlib
import json
import shutil
import sys
import time

BASE=Path(__file__).resolve().parents[1]
ROOT=BASE.parent
HS=ROOT/'horizon_screening'
sys.path.insert(0,str(HS/'code'))
from io_utils import atomic_json
from run_suite import process_info


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def main():
    assert (BASE/'status/STOP').exists()
    coordinator=read(BASE/'status/coordinator.json')
    code,created=process_info(coordinator['pid'])
    assert code!=259 or created!=coordinator['process_created'], 'Dispatcher must acknowledge STOP first'
    cfg=read(BASE/'configs/plan.json')
    state=read(BASE/'status/suite_status.json')
    assert cfg['parallel_cases']==14 and cfg['threads_per_case']==16
    assert cfg['pause_quality_reviews'] is True
    old_workers={t['name']:(t.get('pid'),t.get('process_created')) for t in state['cases'] if t['status']=='running'}
    assert all(not t.get('quality_review') for t in state['cases'] if t['status']=='running')
    shared=read(HS/'inputs/warmup_sources.json')
    new=[]
    for label,seed in [('S1',20250903),('S2',20250917),('S3',20251001)]:
        for season in ('winter','spring','summer','autumn'):
            for scenario in (('perfect','iid','ar1') if label=='S1' else ('iid','ar1')):
                for objective in ('p2v_ramp','peak_ramp'):
                    if label=='S1':
                        metadata=shared[f'{objective}/{season}/{scenario}']
                        warm=HS/'inputs'/metadata['file']
                        assert hashlib.sha256(warm.read_bytes()).hexdigest()==metadata['sha256']
                    else:
                        warm=BASE/'warmup/seed_pairs'/f'{objective}_{season}_{scenario}_{seed}.csv'
                        assert warm.with_suffix('.json').exists()
                    with warm.open(encoding='utf-8-sig',newline='') as stream:
                        rows=list(csv.DictReader(stream))
                    assert [int(r['execution_step']) for r in rows]==list(range(16))
                    assert rows[0]['timestamp'].endswith('20:00:00') and rows[-1]['timestamp'].endswith('23:45:00')
                    name=f'5_{len(new):03d}_{objective}_{season}_{scenario}_{label}_MPC_H12'
                    output=BASE/'results/horizon_seeds'/objective/'MPC_H12'/season/scenario/f'seed_{seed}'
                    new.append(dict(name=name,stage=5,season=season,scenario=scenario,seed=seed,seed_label=label,
                        objective=objective,method='MPC',horizon=12,rho=.9,output=str(output),status='pending',
                        attempt=0,retry_after=0,shared_warmup=str(warm),generate_warmup=False,
                        warmup_sha256=hashlib.sha256(warm.read_bytes()).hexdigest()))
    assert len(new)==56 and len({t['output'] for t in new})==56
    assert [sum(t['seed']==s for t in new) for s in (20250903,20250917,20251001)]==[24,16,16]
    assert sum(t['scenario']=='perfect' for t in new)==8
    assert not {t['name'] for t in state['cases']}.intersection(t['name'] for t in new), 'MPC3h already queued'
    tree=ast.parse((HS/'code/run_case.py').read_text(encoding='utf-8-sig'))
    horizon_calls=[n for n in ast.walk(tree) if isinstance(n,ast.Call) and n.args
                   and isinstance(n.args[0],ast.Constant) and n.args[0].value=='--horizon']
    assert len(horizon_calls)==1 and 12 in next(ast.literal_eval(k.value) for k in horizon_calls[0].keywords if k.arg=='choices')
    backup=BASE/'status'/time.strftime('before_mpc3h_%Y%m%d_%H%M%S')
    backup.mkdir()
    for source in (BASE/'configs/plan.json',BASE/'status/suite_status.json'):
        shutil.copy2(source,backup/source.name)
    cfg['cases'].extend(new)
    cfg['stages']={'0':cfg['stages']['0'],'5':'MPC 3h, S1/S2/S3; vier Jahreszeiten; Perfect/IID/AR(1); beide Ziele',
                   **{k:v for k,v in cfg['stages'].items() if k!='0'}}
    cfg['priority_text']='Prioritaet: restliche MPC2h/6h S2/S3; freie Plaetze danach MPC3h S1/S2/S3. Qualitaetspruefungen pausiert.'
    state['cases'].extend(new)
    assert old_workers=={t['name']:(t.get('pid'),t.get('process_created')) for t in state['cases'] if t['status']=='running'}
    state['updated_at']=time.strftime('%Y-%m-%d %H:%M:%S')
    atomic_json(BASE/'configs/plan.json',cfg)
    atomic_json(BASE/'status/suite_status.json',state)
    atomic_json(BASE/'status/mpc3h_preflight.json',dict(new_cases=56,by_seed={'S1':24,'S2':16,'S3':16},
        horizon_steps=12,perfect_runs=8,parallel_cases=14,threads_per_case=16,
        time_limits_s=[60,120,600],shared_prehistory=True,retained_running_workers=old_workers,
        quality_reviews_paused=True,backup=str(backup)))
    print(f'Queued 56 MPC3h cases; retained {len(old_workers)} active workers unchanged.',flush=True)


if __name__=='__main__':main()
