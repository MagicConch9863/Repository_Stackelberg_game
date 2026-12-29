"""Eight hidden workers; persistent queue, checkpoint resume and German status."""
from pathlib import Path
import csv
import json
import os
import subprocess
import sys
import time

BASE=Path(__file__).resolve().parents[1]
PROJECT=BASE.parent
STATUS=BASE/'status'
sys.path.insert(0,str(PROJECT/'horizon_screening/code'))
from io_utils import atomic_json,atomic_text,exclusive_lock
from run_suite import Attached,process_info,KERNEL
sys.path.insert(0,str(BASE/'code'))
from prepare import prepare

BOOTSTRAP=("import pathlib,runpy,site,sys;site.sethelper();entry=sys.argv.pop(1);"
           "sys.path.insert(0,str(pathlib.Path(entry).parent));sys.argv[0]=entry;"
           "runpy.run_path(entry,run_name='__main__')")
SEASONS={'winter':'Winter','spring':'Frühling','summer':'Sommer','autumn':'Herbst'}
SCENARIOS={'ar1':'AR(1)','iid':'IID','perfect':'Perfect'}
CAPACITY_POLICY=None


def environment():
    env=os.environ.copy()
    env.update(PYTHONPATH=str(PROJECT/'venv/Lib/site-packages'),PYTHONIOENCODING='utf-8',
               PYTHONUNBUFFERED='1',MPLBACKEND='Agg')
    for name in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','BLIS_NUM_THREADS'):
        env[name]='1'
    return env


def hidden_process(command,stream):
    startup=subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow=0
    return subprocess.Popen(command,cwd=PROJECT,stdin=subprocess.DEVNULL,stdout=stream,
                            stderr=subprocess.STDOUT,env=environment(),startupinfo=startup,
                            creationflags=subprocess.CREATE_NO_WINDOW,close_fds=True)


def complete(task):
    folder=Path(task['output'])
    if not all((folder/name).exists() for name in ('metrics.json','quality_summary.json','official_timeseries.csv')):
        return False
    state=json.loads((folder/'progress.json').read_text(encoding='utf-8'))
    if state.get('status')!='completed' or state.get('current_step')!=304:return False
    with (folder/'official_timeseries.csv').open(encoding='utf-8-sig',newline='') as stream:
        if sum(1 for _ in csv.DictReader(stream))!=288:return False
    quality=json.loads((folder/'quality_summary.json').read_text(encoding='utf-8'))
    return quality['windows']==task['official_windows']


def publish(tasks,cfg,status='running'):
    counts={key:sum(t['status']==key for t in tasks) for key in ('completed','running','pending','failed')}
    atomic_json(STATUS/'suite_status.json',dict(version=cfg['version'],status=status,
                 updated_at=time.strftime('%Y-%m-%d %H:%M:%S'),counts=counts,cases=tasks))
    atomic_json(STATUS/'coordinator.json',dict(pid=os.getpid(),process_created=process_info(os.getpid())[1],
                 status=status,parallel_cases=cfg['parallel_cases'],threads_per_case=cfg['threads_per_case']))
    text=[f'Aktualisierungstest | Horizont 4 h | {cfg["parallel_cases"]} parallele Faelle | '
          f'{cfg["threads_per_case"]} Gurobi-Threads/Fall',
          f'Aktualisiert: {time.strftime("%Y-%m-%d %H:%M:%S")} | Status: {status}',
          f'Abgeschlossen {counts["completed"]}/48 | Laufend {counts["running"]}/8 | '
          f'Ausstehend {counts["pending"]} | Fehlgeschlagen {counts["failed"]}',
          'Reihenfolge: AR(1), Perfect, IID. Modellraster: 15 min; Auswertung: 72 h.',
          '16 uebernommene Anlaufintervalle + 288 Auswertungsintervalle = 304 Ausfuehrungsschritte.','']
    for task in tasks:
        if task['status']!='running':continue
        file=Path(task['output'])/'progress.json'
        progress=json.loads(file.read_text(encoding='utf-8')) if file.exists() else {}
        official=max(0,min(288,int(progress.get('current_step',16))-16))
        name=f'{SEASONS[task["season"]]} | {SCENARIOS[task["scenario"]]} | '
        name+=('P2V + Rampen' if task['objective']=='p2v_ramp' else 'Peak + Rampen')
        name+=f' | Update {task["update_minutes"]} min | Seed 1'
        text.append(f'LAEUFT {name} | Auswertung {official}/288 | '
                    f'Optimierungen {official//task["update_steps"]}/{task["official_windows"]} | PID {task["pid"]}')
    failed=[t['name'] for t in tasks if t['status']=='failed']
    if failed:text+=['','Fehlgeschlagene Faelle:']+failed
    atomic_text(STATUS/'terminal_status.log','\n'.join(text)+'\n')
    atomic_text(STATUS/'progress_brief.log','\n'.join(text[:5])+'\n')
    return counts


def stop_owned(task):
    code,created=process_info(task['pid'])
    if code!=259 or created!=task.get('process_created'):return
    handle=KERNEL.OpenProcess(1,False,task['pid'])
    if handle:
        try:KERNEL.TerminateProcess(handle,130)
        finally:KERNEL.CloseHandle(handle)


def main():
    cfg,planned=prepare()
    path=STATUS/'suite_status.json'
    tasks=json.loads(path.read_text(encoding='utf-8'))['cases'] if path.exists() else planned
    assert [t['name'] for t in tasks]==[t['name'] for t in planned]
    active={}
    for task in tasks:
        if complete(task):task['status']='completed';continue
        if task['status']=='running':
            code,created=process_info(task['pid'])
            if code==259 and created==task.get('process_created'):
                active[task['name']]=(Attached(task['pid'],created),None,task)
            else:task.update(status='pending',recovered_after_interruption=True)
    while True:
        if (STATUS/'STOP').exists():
            for _,stream,task in active.values():
                stop_owned(task);task['status']='pending'
                if stream:stream.close()
            publish(tasks,cfg,'stopped');return
        for name,(process,stream,task) in list(active.items()):
            code=process.poll()
            if code is None:continue
            if stream:stream.close()
            if complete(task):
                task.update(status='completed',exit_code=0,finished_at=time.strftime('%Y-%m-%d %H:%M:%S'))
            else:
                task.update(status='pending' if task['launches']<=cfg['max_case_restarts'] else 'failed',
                            exit_code=code or 1)
            del active[name]
        if CAPACITY_POLICY is not None:
            CAPACITY_POLICY(tasks,active,cfg)
        for task in tasks:
            if len(active)>=cfg['parallel_cases']:break
            if task['status']!='pending':continue
            target=Path(task['output']).resolve()
            assert target.is_relative_to((BASE/'results').resolve())
            command=[sys.executable,'-S','-u','-c',BOOTSTRAP,str(BASE/'code/run_case.py'),
                     '--input',str(BASE/'inputs'/f'{task["season"]}.csv'),
                     '--season',task['season'],'--family','matched','--scenario',task['scenario'],
                     '--method','MPC','--seed',str(task['seed']),'--horizon','16',
                     '--objective',task['objective'],'--update-steps',str(task['update_steps']),
                     '--output',str(target),'--execute']
            stream=(BASE/'logs'/f'{task["name"]}.log').open('a',encoding='utf-8')
            stream.write(f'\nSTART {time.strftime("%Y-%m-%d %H:%M:%S")} | {task["name"]}\n');stream.flush()
            try:process=hidden_process(command,stream)
            except OSError as exc:
                stream.close();task.update(status='failed',launch_error=str(exc));continue
            task.update(status='running',pid=process.pid,process_created=process_info(process.pid)[1],
                        launches=task['launches']+1,started_at=time.strftime('%Y-%m-%d %H:%M:%S'))
            active[task['name']]=(process,stream,task)
            publish(tasks,cfg)
            time.sleep(1)
        counts=publish(tasks,cfg)
        if not active and not counts['pending']:
            publish(tasks,cfg,'completed' if not counts['failed'] else 'completed_with_failures');return
        time.sleep(cfg['scheduler_poll_seconds'])


if __name__=='__main__':
    STATUS.mkdir(parents=True,exist_ok=True)
    sys.stdout=(STATUS/'coordinator_stdout.log').open('a',encoding='utf-8',buffering=1)
    sys.stderr=(STATUS/'coordinator_stderr.log').open('a',encoding='utf-8',buffering=1)
    with exclusive_lock(STATUS/'coordinator.lock'):main()
