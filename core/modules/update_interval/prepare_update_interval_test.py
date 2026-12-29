"""Freeze the existing inputs and shared prehistory; prepare 48 paired cases."""
from pathlib import Path
import csv
import hashlib
import json
import shutil

BASE=Path(__file__).resolve().parents[1]
PROJECT=BASE.parent
SOURCE=PROJECT/'horizon_screening'


def prepare():
    for folder in ('configs','inputs/warmup','logs','status','results','tests'):
        (BASE/folder).mkdir(parents=True,exist_ok=True)
    cfg=json.loads((SOURCE/'configs/experiment.json').read_text(encoding='utf-8-sig'))
    cfg.update(version='update_interval_4h_v1',horizon_steps=16,parallel_cases=8,
               threads_per_case=8,time_limits_s=[60,120,600],target_gap=.10,
               task_count=48,update_intervals_minutes=[60,120],
               scheduler_poll_seconds=15,max_case_restarts=1,
               comparison='MPC 4h: updates every 15, 60 and 120 minutes',
               queue_order=['ar1','perfect','iid'])
    path=BASE/'configs/experiment.json'
    if path.exists():assert json.loads(path.read_text(encoding='utf-8'))==cfg,'Existing experiment config differs'
    else:path.write_text(json.dumps(cfg,indent=2),encoding='utf-8')
    copies=[Path(season+'.csv') for season in cfg['dates']]
    copies += [Path('calibration.json'),Path('warmup_sources.json')]
    warm_sources=json.loads((SOURCE/'inputs/warmup_sources.json').read_text(encoding='utf-8'))
    copies += [Path(item['file']) for item in warm_sources.values()]
    ledger=[]
    for relative in copies:
        source=SOURCE/'inputs'/relative;target=BASE/'inputs'/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():assert source.read_bytes()==target.read_bytes(),str(target)
        else:shutil.copy2(source,target)
        ledger.append(dict(file=str(relative),sha256=hashlib.sha256(target.read_bytes()).hexdigest()))
    (BASE/'configs/input_files.json').write_text(json.dumps(ledger,indent=2),encoding='utf-8')
    tasks=[]
    for scenario in cfg['queue_order']:
        for season in ('summer','autumn','winter','spring'):
            for objective in ('p2v_ramp','peak_ramp'):
                for stride in (4,8):
                    name=f'{objective}_{season}_{scenario}_U{15*stride:03d}'
                    out=BASE/'results'/objective/f'update_{15*stride}min'/season/scenario/'seed_20250903'
                    tasks.append(dict(name=name,season=season,scenario=scenario,objective=objective,
                                      seed=20250903,seed_label='Seed 1',horizon=16,update_steps=stride,
                                      update_minutes=15*stride,official_windows=288//stride,
                                      output=str(out),status='pending',launches=0))
    assert len(tasks)==48 and sum(t['scenario']=='ar1' for t in tasks)==16
    with (BASE/'configs/cases.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(tasks[0]));writer.writeheader();writer.writerows(tasks)
    baseline=list(csv.DictReader((PROJECT/'paper/data/chapter45/horizon_updated/cases.csv').open(encoding='utf-8-sig')))
    baseline=[r for r in baseline if r['method']=='MPC' and r['horizon']=='16' and r['seed']=='20250903']
    assert len(baseline)==24
    with (BASE/'configs/reused_baselines.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(baseline[0]));writer.writeheader();writer.writerows(baseline)
    (BASE/'Versuchsplan.txt').write_text(
        'Aktualisierungsintervall bei vier Stunden Planungshorizont\n'
        '48 neue Dreitagesfaelle; zuerst 16 AR(1), danach Perfect und IID.\n'
        '8 parallele Faelle, je 8 Gurobi-Threads; numerische Bibliotheken: 1 Thread.\n'
        'Modellraster 15 min; Aktualisierung 60 oder 120 min; Ausfuehrung von 4 bzw. 8 Planpunkten.\n'
        '288 Auswertungsintervalle; gemeinsame gespeicherte Anlaufphase mit 16 Intervallen.\n'
        'Pro Fall 72 bzw. 36 neue MILP-Fenster. Lastmessung: letztes abgeschlossenes Intervall.\n'
        'Vier Jahreszeiten; Perfect, IID, AR(1), rho=0.9; gleiche marginale Standardabweichung.\n'
        'P2V + Rampen und Peak + Rampen; Seed 1 = 20250903.\n'
        'Zeitlimits 60/120/600 s; Ziel-Gap 10 Prozent. Beste physikalisch gueltige Loesung wird '
        'nach dem zweiten Versuch akzeptiert; hoehere Gaps werden zur spaeteren Pruefung markiert.\n'
        '0--100 Prozent SOC hart; 20--80 Prozent weich; Netzeinspeisung erlaubt.\n'
        'Kosten, Randbedingungen, Eingaben und 15-min-Kennzahlen unveraendert.\n'
        'Status: status/terminal_status.log; Detailprotokolle: logs/*.log und results/**/terminal.log.\n'
        'Fortsetzen: start.ps1. Anhalten: leere Datei status/STOP erstellen.\n',encoding='utf-8')
    return cfg,tasks


if __name__=='__main__':
    cfg,tasks=prepare()
    print(f'{len(tasks)} cases prepared; parallel={cfg["parallel_cases"]}; Gurobi threads={cfg["threads_per_case"]}')
