"""Shared fixed-terminal experiment definitions. Importing never starts a solve."""
from pathlib import Path
import hashlib
import json
import os
import sys
import time

for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','BLIS_NUM_THREADS'):
    os.environ[key]='1'
os.environ['MPLBACKEND']='Agg'
BASE=Path(__file__).resolve().parents[1]
ROOT=BASE.parent
CORE=BASE/'source/forecast_mpc'
sys.path.insert(0,str(BASE/'code'))
from io_utils import atomic_json,atomic_text,exclusive_lock
sys.path.insert(0,str(BASE/'code'))


def read(path):
    for attempt in range(8):
        try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
        except (OSError,ValueError):
            if attempt==7:raise
            time.sleep(.04*(attempt+1))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,allow_nan=False).encode()).hexdigest()


def configure():
    config=BASE/'configs/experiment.json'
    if config.exists() and read(config).get('license_file'):
        os.environ['GRB_LICENSE_FILE']=read(config)['license_file']
    sys.path.insert(0,str(CORE))
    from experiment_core import stackelberg_mpc as core
    core.PHASE4_SETTINGS.update(GRID_EXCHANGE_MODE='grid_export',GUROBI_THREADS=8,
        LEADER_RAMP_WEIGHT=.05,BESS_DEGRADATION_EUR_PER_KWH=.05,SOLVER_OUTPUT=1)
    return core


def task_name(scenario,start,method):
    return f'{scenario}_start_{start:02d}_{method}'


def pair_folder(scenario,start):
    return BASE/'results'/scenario/f'start_{start:02d}'


def tasks():
    result=[]
    for method in ('OL','MPC'):
        for start in read(BASE/'configs/experiment.json')['start_hours']:
            for scenario in read(BASE/'configs/experiment.json')['scenarios']:
                result.append(dict(name=task_name(scenario,start,method),method=method,
                    scenario=scenario,start_hour=start,steps=(24-start)*4,
                    output=str(pair_folder(scenario,start)/method),status='pending',launches=0))
    return result


def forecast(frame,scenario,origin,rho=.9):
    """origin=0 is 00:00; frame row zero is the sole preceding history sample."""
    import numpy as np
    h=96-origin
    assert 0<=origin<96 and len(frame)==97
    prediction={'load':{},'pv':{}}
    for i in range(1,5):
        bus=f'Bus {i}'
        nominal=frame[f'bus_{i}_nominal_load'].to_numpy(float)
        actual=frame[f'bus_{i}_load'].to_numpy(float)
        residual=actual[origin]-nominal[origin]
        correction=rho**np.arange(1,h+1)*residual if scenario=='ar1' else 0.
        prediction['load'][bus]=np.maximum(0,nominal[origin+1:]+correction)
        prediction['pv'][bus]=frame[f'bus_{i}_pv'].to_numpy(float)[origin+1:].copy()
    return prediction
