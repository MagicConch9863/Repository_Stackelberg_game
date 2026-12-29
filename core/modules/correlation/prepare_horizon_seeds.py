"""Append 2h/6h MPC S2/S3; preserve and pause all existing quality reviews."""
from pathlib import Path
import csv
import hashlib
import json
import itertools
import math
import shutil
import sys
import time

BASE=Path(__file__).resolve().parents[1]
ROOT=BASE.parent
sys.path.insert(0,str(ROOT/'horizon_screening/code'))
from io_utils import atomic_json


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def main():
    assert (BASE/'status/STOP').exists(), 'Stop the dispatcher before editing its saved queue'
    cfg=read(BASE/'configs/plan.json')
    state=read(BASE/'status/suite_status.json')
    assert not any(t['status']=='running' for t in state['cases']), 'Pause running reviews first'
    backup=BASE/'status'/time.strftime('before_horizon_seeds_%Y%m%d_%H%M%S')
    backup.mkdir()
    shutil.copy2(BASE/'configs/plan.json',backup/'plan.json')
    shutil.copy2(BASE/'status/suite_status.json',backup/'suite_status.json')
    new=[]
    for label,seed in [('S2',20250917),('S3',20251001)]:
        for season in ('winter','spring','summer','autumn'):
            for scenario in ('iid','ar1'):
                for objective in ('p2v_ramp','peak_ramp'):
                    warm=BASE/'warmup/seed_pairs'/f'{objective}_{season}_{scenario}_{seed}.csv'
                    metadata=read(warm.with_suffix('.json'))
                    manifest=read(Path(metadata['source'])/'manifest.json')
                    assert (manifest['season'],manifest['scenario'],manifest['seed'],manifest['method']) == (season,scenario,seed,'MPC')
                    assert manifest['config']['horizon_steps']==16 and manifest['config']['rho']==.9
                    # Earlier input files have shorter forecast buffers; compare the actual prehistory values.
                    with (ROOT/'horizon_screening/inputs'/f'{season}.csv').open(encoding='utf-8-sig',newline='') as stream:
                        nominal=list(itertools.islice(csv.DictReader(stream),17))
                    with (Path(metadata['source'])/'realization.csv').open(encoding='utf-8-sig',newline='') as stream:
                        realization=list(itertools.islice(csv.DictReader(stream),17))
                    assert len(realization)==17
                    for a,b in zip(nominal,realization):
                        assert a['timestamp']==b['timestamp']
                        for bus in range(1,5):
                            assert math.isclose(float(a[f'bus_{bus}_nominal_load']),float(b[f'bus_{bus}_nominal_load']),abs_tol=1e-10)
                            assert math.isclose(float(a[f'bus_{bus}_pv'])*manifest['pv_scale'],float(b[f'bus_{bus}_pv']),abs_tol=1e-10)
                    with warm.open(encoding='utf-8-sig',newline='') as stream:
                        rows=list(csv.DictReader(stream))
                    assert [int(r['execution_step']) for r in rows]==list(range(16))
                    for horizon in (8,24):
                        name=f'0_{len(new):03d}_{objective}_{season}_{scenario}_{label}_MPC_H{horizon:02d}'
                        output=BASE/'results/horizon_seeds'/objective/f'MPC_H{horizon:02d}'/season/scenario/f'seed_{seed}'
                        new.append(dict(name=name,stage=0,season=season,scenario=scenario,seed=seed,
                            seed_label=label,objective=objective,method='MPC',horizon=horizon,rho=.9,
                            output=str(output),status='pending',attempt=0,retry_after=0,
                            shared_warmup=str(warm),generate_warmup=False,
                            warmup_sha256=hashlib.sha256(warm.read_bytes()).hexdigest()))
    assert len(new)==64 and len({t['output'] for t in new})==64
    assert all(sum(t['horizon']==h and t['seed']==s for t in new)==16
               for h in (8,24) for s in (20250917,20251001))
    existing={t['name'] for t in state['cases']}
    assert not existing.intersection(t['name'] for t in new), 'Horizon seed study already prepared'
    state['cases'].extend(new)
    cfg['cases'].extend(new)
    cfg.update(pause_quality_reviews=True,
        priority_text='Prioritaet: neue MPC-Studie 2h/6h, S2/S3. Alle Qualitaetspruefungen bleiben pausiert.')
    cfg['stages']={'0':'MPC 2h/6h, S2/S3; vier Jahreszeiten; IID/AR(1); beide Ziele',**cfg['stages']}
    atomic_json(BASE/'configs/plan.json',cfg)
    state['updated_at']=time.strftime('%Y-%m-%d %H:%M:%S')
    atomic_json(BASE/'status/suite_status.json',state)
    atomic_json(BASE/'status/horizon_seeds_preflight.json',dict(new_cases=64,
        seeds={'S2':20250917,'S3':20251001},horizons_steps=[8,24],rho=.9,
        scenarios=['iid','ar1'],same_marginal_amplitude=True,
        shared_warmup_files=32,quality_reviews_paused=True,backup=str(backup)))
    print('Prepared 64 MPC cases: 2h/6h, S2/S3. Existing quality checkpoints preserved.',flush=True)


if __name__=='__main__':main()
