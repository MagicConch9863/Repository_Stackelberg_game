"""Hidden continuous quality replay; original trajectories stay intact."""
from pathlib import Path
import csv
import importlib.util
import json
import math
import shutil
import sys
import time
from datetime import datetime
from resource_schedule import global_limit,extra_running

EXPERIMENT = Path(__file__).resolve().parents[1]
ROOT = EXPERIMENT.parent
BASE = EXPERIMENT/'review'
STATUS = BASE/'status'
sys.path.insert(0, str(ROOT/'horizon_screening/code'))
from io_utils import atomic_json, atomic_text, exclusive_lock
from review_case import prepare as rewind

spec = importlib.util.spec_from_file_location('interval_coordinator', EXPERIMENT/'code/coordinator.py')
scheduler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scheduler)
original_environment=scheduler.environment


def execution_settings():
    path=BASE/'configs/execution.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def review_environment():
    env=original_environment()
    license_path=execution_settings().get('license_file')
    if license_path:
        if not Path(license_path).is_file():raise ValueError('Configured review license file is missing')
        env['GRB_LICENSE_FILE']=license_path
    return env


scheduler.environment=review_environment


def prepare():
    for folder in ('status', 'configs', 'inputs', 'logs', 'code', 'results'):
        (BASE/folder).mkdir(parents=True, exist_ok=True)
    cfg = json.loads((EXPERIMENT/'configs/experiment.json').read_text())
    execution=execution_settings()
    cfg['parallel_cases']=max(1,global_limit(execution)-extra_running(scheduler.process_info))
    cfg['threads_per_case']=int(execution.get('threads_per_case',cfg['threads_per_case']))
    assert 1<=cfg['parallel_cases']<=14 and cfg['threads_per_case']==8
    limits=execution.get('review_time_limits_s',[60,120,600])
    assert limits and all(0<int(value)<=3600 for value in limits)
    cfg['solver_review'] = dict(origins=list(range(16, 304)), time_limits_s=limits)
    # Strictly review every subsequent window so the replacement stays consistent.
    atomic_json(BASE/'configs/experiment.json', cfg)
    for source in (EXPERIMENT/'inputs').iterdir():
        if source.is_file() and not (BASE/'inputs'/source.name).exists():
            shutil.copy2(source, BASE/'inputs'/source.name)
    wrapper = BASE/'code/run_case.py'
    wrapper.write_text(
        'import sys\nfrom pathlib import Path\n'
        f"sys.path.insert(0, {str(EXPERIMENT/'code')!r})\n"
        'from review_control import run_worker\nrun_worker()\n', encoding='utf-8')
    rows = list(csv.DictReader((EXPERIMENT/'analysis/gap_review/review_cases.csv').open(encoding='utf-8-sig')))
    # Review only the newly simulated 60/120-minute intervals.
    rows = [r for r in rows if int(r['update_minutes']) in (60, 120)]
    rows.sort(key=lambda r:(int(r['update_minutes'])==15, -int(r['gap_gt20']), -float(r['max_gap_pct'])))
    tasks = []
    for r in rows:
        if int(r['gap_gt20']) == 0:
            continue
        tasks.append(dict(name=r['case'], objective=r['objective'], season=r['season'],
                          scenario=r['scenario'], seed=20250903, seed_label='Seed 1', horizon=16,
                          update_steps=int(r['update_minutes'])//15, update_minutes=int(r['update_minutes']),
                          official_windows=288//(int(r['update_minutes'])//15),
                          output=str((BASE/'results'/r['case']).resolve()),
                          source=str((ROOT/r['source']).resolve()), original_high_gap_windows=int(r['gap_gt20']),
                          status='pending', launches=0))
    assert len(tasks) == 46
    if execution.get('case_order'):
        order=execution['case_order']
        assert set(order)=={t['name'] for t in tasks} and len(order)==len(tasks)
        tasks.sort(key=lambda t:order.index(t['name']))
    atomic_json(BASE/'configs/review_cases.json', tasks)
    return cfg, tasks


def seed_review(task):
    destination = Path(task['output'])
    if (destination/'review_plan.json').exists():
        return
    source = Path(task['source'])
    state = json.loads((source/'checkpoint.json').read_text())
    bad = [int(s['origin']) for s in state['solves'] if s['origin']>=16 and
           (s.get('gap') is None or not math.isfinite(s['gap']) or s['gap']>.20)]
    assert bad and state['next_step']==304
    origin=min(bad)
    rewind(source, destination, targets={str(origin):.10})
    # A new execution manifest records the explicit stride; retain the old one as provenance.
    shutil.copy2(destination/'manifest.json', destination/'source_manifest.json')
    (destination/'manifest.json').unlink()
    plan=json.loads((destination/'review_plan.json').read_text())
    plan.update(targets={}, flagged_origins=bad, target_gap=.10, time_limits_s=[60,120,600],
                policy='continuous_replay_from_first_gap_gt20;all_replayed_windows_le10',
                quality_review=False)
    atomic_json(destination/'review_plan.json', plan)
    check=json.loads((destination/'checkpoint.json').read_text())
    assert check['next_step']==origin and len(check['rows'])==origin
    assert all(s['origin']<origin for s in check['solves'])
    for i,bus in enumerate(check['energy'],1):
        assert check['energy'][bus]==check['rows'][-1][f'soc_bus_{i}_kwh']


def run_worker():
    tasks=json.loads((BASE/'configs/review_cases.json').read_text())
    output=Path(sys.argv[sys.argv.index('--output')+1]).resolve()
    task=next(t for t in tasks if Path(t['output'])==output)
    seed_review(task)
    import hashlib
    atomic_json(output/'resume_policy.json',dict(
        updated_at=time.strftime('%Y-%m-%d %H:%M:%S'),
        candidate_selection='best independent certificate if cross-solve bounds conflict',
        solve_policy_sha256=hashlib.sha256((ROOT/'horizon_screening/code/solve_policy.py').read_bytes()).hexdigest(),
        time_limits_s=execution_settings().get('review_time_limits_s',[60,120,600]),
        mathematical_model_unchanged=True,original_results_unchanged=True))
    sys.path.insert(0, str(ROOT/'horizon_screening/code'))
    from run_case import main
    main(experiment_base=BASE)


def publish(tasks, cfg, status='running'):
    counts={k:sum(t['status']==k for t in tasks) for k in ('completed','running','pending','failed')}
    now=time.strftime('%Y-%m-%d %H:%M:%S')
    atomic_json(STATUS/'suite_status.json', dict(status=status, updated_at=now, counts=counts, cases=tasks))
    atomic_json(STATUS/'coordinator.json', dict(pid=__import__('os').getpid(),
                process_created=scheduler.process_info(__import__('os').getpid())[1], status=status))
    text=['Qualitaetspruefung | 4-h-MPC | 60/120 min Aktualisierung',
          f'Aktualisiert: {now} | Status: {status}',
          f'Abgeschlossen {counts["completed"]}/{len(tasks)} | Laufend {counts["running"]}/{cfg["parallel_cases"]} | '
          f'Ausstehend {counts["pending"]} | Nicht bestanden {counts["failed"]}',
          f'{cfg["parallel_cases"]} parallele Faelle, je {cfg["threads_per_case"]} Gurobi-Threads; Zeitlimits '+
          '/'.join(str(value) for value in cfg['solver_review']['time_limits_s'])+' s; Ziel-Gap <=10%.',
          'Nur 60/120-min-Faelle; 15-min-Basis von der Pruefung ausgeschlossen. Originaldaten bleiben unveraendert.']
    for task in tasks:
        if task['status']!='running':continue
        folder=Path(task['output']);file=folder/'progress.json'
        p=json.loads(file.read_text()) if file.exists() else {}
        planfile=folder/'review_plan.json';plan=json.loads(planfile.read_text()) if planfile.exists() else {}
        gap=p.get('best_gap');gaptext=f'{100*gap:.2f}%' if gap is not None else '--'
        text.append(f'LAEUFT {task["name"]} | Schritt {p.get("current_step",plan.get("replay_from",0))}/304 | '
                    f'Gap {gaptext} | Versuch {p.get("last_attempt_limit_s","--")} s | PID {task["pid"]}')
    if counts['failed']:
        text+=['', 'Weiterhin zu pruefen:']+[t['name'] for t in tasks if t['status']=='failed']
    atomic_text(STATUS/'terminal_status.log','\n'.join(text)+'\n')
    atomic_text(STATUS/'progress_brief.log','\n'.join(text[:5])+'\n')
    return counts


def coordinate():
    scheduler.BASE=BASE
    scheduler.STATUS=STATUS
    scheduler.prepare=prepare
    scheduler.publish=publish
    scheduler.CAPACITY_POLICY=apply_capacity
    with exclusive_lock(STATUS/'coordinator.lock'):
        scheduler.main()


def apply_capacity(tasks,active,cfg):
    """Apply the scheduled total limit, retaining every last committed checkpoint."""
    total=global_limit(execution_settings())
    extra=extra_running(scheduler.process_info)
    limit=max(1,total-extra)
    if cfg['parallel_cases']!=limit:
        cfg['parallel_cases']=limit
        atomic_json(BASE/'configs/experiment.json',cfg)
    paused=[]
    def investment(item):
        folder=Path(item[2]['output'])
        log=folder/'terminal.log'
        try:
            last=log.read_text(encoding='utf-8').splitlines()[-1][:19]
            elapsed=time.time()-datetime.strptime(last,'%Y-%m-%d %H:%M:%S').timestamp()
        except (OSError,ValueError,IndexError):elapsed=0
        return elapsed
    while len(active)>limit:
        name=min(active,key=lambda key:investment(active[key]))
        process,stream,task=active.pop(name)
        if scheduler.complete(task):
            task.update(status='completed',exit_code=0)
        else:
            scheduler.stop_owned(task)
            checkpoint=Path(task['output'])/'checkpoint.json'
            step=json.loads(checkpoint.read_text())['next_step']
            event=dict(paused_at=time.strftime('%Y-%m-%d %H:%M:%S'),resume_step=step,
                       reason='scheduled capacity reduction',previous_pid=task['pid'])
            task.setdefault('resource_pauses',[]).append(event)
            task.update(status='pending',launches=max(0,task['launches']-1))
            paused.append(dict(case=name,**event))
        if stream:stream.close()
    if paused:
        with (STATUS/'resource_changes.jsonl').open('a',encoding='utf-8') as stream:
            for entry in paused:stream.write(json.dumps(entry)+'\n')
    path=STATUS/'resource_policy.json'
    policy=dict(global_parallel_limit=total,main_parallel_limit=limit,extra_running=extra,
                threads_per_case=8,switch_at=execution_settings().get('capacity_schedule',{}).get('switch_at'))
    old=json.loads(path.read_text()) if path.exists() else {}
    if policy!=old:atomic_json(path,policy)


def guard():
    with exclusive_lock(STATUS/'guard.lock'):
        while not (STATUS/'STOP').exists():
            path=STATUS/'coordinator.json'
            state=json.loads(path.read_text()) if path.exists() else {}
            if state.get('status') in ('completed','completed_with_failures'):return
            code,created=scheduler.process_info(state.get('pid',0))
            if not (code==259 and created==state.get('process_created')):
                with (STATUS/'guard.log').open('a',encoding='utf-8') as stream:
                    p=scheduler.hidden_process([sys.executable,'-S','-u','-c',scheduler.BOOTSTRAP,
                                               str(Path(__file__)), 'coordinator'], stream)
                    stream.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} Koordinator PID {p.pid}\n')
            time.sleep(60)


if __name__=='__main__':
    STATUS.mkdir(parents=True, exist_ok=True)
    mode=sys.argv[1]
    if mode=='prepare':
        cfg,tasks=prepare()
        for task in (tasks[0], next(t for t in tasks if t['update_minutes']==120)):
            seed_review(task)
        print(f'{len(tasks)} reviews prepared; checkpoint continuity checked for 60 and 120 min.')
    else:
        sys.stdout=(STATUS/f'{mode}_stdout.log').open('a',encoding='utf-8',buffering=1)
        sys.stderr=(STATUS/f'{mode}_stderr.log').open('a',encoding='utf-8',buffering=1)
        try:
            coordinate() if mode=='coordinator' else guard()
        except RuntimeError as exc:
            if 'Another coordinator holds' not in str(exc):raise
