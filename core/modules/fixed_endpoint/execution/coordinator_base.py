"""Hidden, resumable workers for the active fixed-terminal comparison scope."""
from common import *
import subprocess
import time
from run_suite import Attached,process_info,KERNEL
from quality_reviews import inspect_and_queue,quality,all_current_pairs_pass


def environment():
    env=os.environ.copy()
    env.update(PYTHONIOENCODING='utf-8',PYTHONUNBUFFERED='1',MPLBACKEND='Agg')
    for key in ('OMP_NUM_THREADS','OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','NUMEXPR_NUM_THREADS','BLIS_NUM_THREADS'):
        env[key]='1'
    return env


def worker_interpreter():
    """Use a windowless Windows worker when the installation provides one."""
    base=Path(getattr(sys,'_base_executable',sys.executable))
    windowless=base.with_name('pythonw.exe')
    return str(windowless if os.name=='nt' and windowless.exists() else base)


def hidden(command,stream):
    startup=subprocess.STARTUPINFO()
    startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow=0
    return subprocess.Popen(command,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=stream,
        stderr=subprocess.STDOUT,env=environment(),startupinfo=startup,
        creationflags=subprocess.CREATE_NO_WINDOW,close_fds=True)


def progress_snapshot(path):
    # Windows readers can briefly collide with atomic progress-file replacement.
    for attempt in range(6):
        try:return read(path)
        except (OSError,ValueError):time.sleep(.03*(attempt+1))
    return {}


def complete(task):
    folder=Path(task['output'])
    if not all((folder/n).exists() for n in ('metrics.json','quality_summary.json','official_timeseries.csv','progress.json')):
        return False
    progress=progress_snapshot(folder/'progress.json')
    return progress.get('status')=='completed' and progress.get('current_step')==task['steps']


def publish(queue,status='running'):
    counts={s:sum(t['status']==s for t in queue) for s in ('completed','running','pending','failed')}
    policy=read(BASE/'configs/active_execution.json')
    parallel=int(policy.get('parallel_cases',8))
    threads=int(policy.get('threads_per_case',8))
    atomic_json(BASE/'status/suite_status.json',dict(status=status,updated_at=time.strftime('%Y-%m-%d %H:%M:%S'),
        counts=counts,cases=queue))
    scope=' / '.join(sorted({t['scenario'].upper() for t in queue}))
    lines=[f'Fixed terminal OL/MPC | {scope} | four seasons | P2V + Ramp | end 24:00',
        f'{parallel} active workers maximum | new launches: {threads} Gurobi threads | SOC 50% | no warmup',
        'OLD: historical extrema | NEW: remaining-window P2V; previous actual power in ramp only',
        (f'Validated feasible reference + objective guard | Seed 2 target <={policy.get("review_relative_gap_threshold",.10):.0%}; OL 1800 s, MPC budgets {"+".join(map(str,policy.get("review_mpc_time_limits_s",[60,120,1200])))} s per window | reviews {"on" if policy.get("enable_quality_reviews",True) else "off"}'
         if policy.get('timed_mode',False) else
         f'Validated feasible reference + objective guard | Seed 2 window target <={policy.get("review_relative_gap_threshold",.10):.0%}; no per-window time limit | reviews off'
         if not policy.get('enable_quality_reviews',True) else
         f'Validated feasible reference + objective guard | review acceptance: every gap <={policy.get("review_relative_gap_threshold",.01):.0%}'),
        f'Completed {counts["completed"]}/{len(queue)} | Running {counts["running"]}/{parallel} | Pending {counts["pending"]} | Failed {counts["failed"]}',
        'MPC uses the shared initial plan where available; otherwise its own initial solve.','']
    for task in queue:
        if task['status']!='running':continue
        path=Path(task['output'])/'progress.json'
        p=progress_snapshot(path) if path.exists() else {}
        gap=p.get('gap')
        label=(f'REVIEW {task["review_round"]:03d}' if task.get('review_round') else
            'SEED1 METHOD' if task.get('variant','').startswith('seed1_method_') else
            'NEW' if task.get('variant')=='remaining_window' else 'OLD')
        seed_label={'seed1':'Seed 1','seed2':'Seed 2','seed3':'Seed 3',
                    'seed4':'Seed 4','seed5':'Seed 5'}.get(task.get('seed_id','seed1'),'Seed ?')
        season=task.get('season','spring')
        lines.append(f'{seed_label} {label} {task["method"]:3} {season:6} {task["scenario"]:7} | start {task["start_hour"]:02d}:00 | '
            f'{p.get("current_step",0)}/{task["steps"]} | {p.get("phase","starting")} | '
            f'H={p.get("horizon_steps",task["steps"])} | gap={gap:.2%}' if gap is not None else
            f'{seed_label} {label} {task["method"]:3} {season:6} {task["scenario"]:7} | start {task["start_hour"]:02d}:00 | '
            f'{p.get("current_step",0)}/{task["steps"]} | {p.get("phase","starting")} | '
            f'H={p.get("horizon_steps",task["steps"])} | gap=pending')
    for task in queue:
        if task['status']=='failed':lines.append(f'FAILED {task["name"]}: {task.get("reason",task.get("exit_code"))}')
    lines.append(f'Total active workers: {counts["running"]}')
    monitor=BASE/'status/quality_monitor.json'
    if monitor.exists():
        audit=progress_snapshot(monitor)
        lines.append(f'Quality scan: {audit.get("checked_at","pending")} | next: {audit.get("next_check_at","pending")}')
    atomic_text(BASE/'status/terminal_status.log','\n'.join(lines)+'\n')
    atomic_text(BASE/'status/overall_status.log','\n'.join(lines)+'\n')
    return counts


def main():
    cfg=read(BASE/'configs/experiment.json')
    policy=read(BASE/'configs/active_execution.json')
    planned=[t for t in tasks() if t['scenario'] in policy['scenarios']]
    if policy.get('extra_case_file'):planned+=read(policy['extra_case_file'])
    for path in policy.get('additional_case_files',[]):planned+=read(path)
    status=BASE/'status/suite_status.json'
    queue=read(status)['cases'] if status.exists() else planned
    planned_names={t['name'] for t in planned}
    assert {t['name'] for t in queue if not t.get('review_round')}==planned_names
    assert all(t.get('review_of') in planned_names for t in queue if t.get('review_round'))
    active={}
    atomic_json(BASE/'status/coordinator.json',dict(pid=os.getpid(),created=process_info(os.getpid())[1],
        parallel_cases=int(policy.get('parallel_cases',cfg['parallel_cases'])),
        threads_per_case=int(policy.get('threads_per_case',8))))
    for task in queue:
        if complete(task):task['status']='completed';continue
        if task['status']=='running':
            code,created=process_info(task['pid'])
            if code==259 and created==task.get('process_created'):
                runtime_record=Path(task['output'])/'runtime_execution.json'
                if runtime_record.exists():
                    task['runtime_threads']=int(read(runtime_record).get('threads',8))
                active[task['name']]=(Attached(task['pid'],created),None,task)
            else:task['status']='pending'
    # Seed 3–5 keep their original OL baselines. Legacy OL reviews and their
    # dependent MPC jobs are obsolete; only independent MPC reviews may run.
    for task in queue:
        if (task.get('review_round') and task.get('seed_id') in ('seed3','seed4','seed5')
            and task['status']=='pending' and (task['method']=='OL' or task.get('dependency'))):
            task['status']='superseded'
    while True:
        live_policy=read(BASE/'configs/active_execution.json')
        independent_reviews_done=all((ROOT/f'fixed_endpoint_seed2_constraint_v2_{season}_start_{hour:02d}_test'
                                      /f'results/ar1/start_{hour:02d}/MPC/constraint_review_summary.json').exists()
                                     for season,hour in (('spring',0),('spring',8),('summer',0),('summer',8),('autumn',8)))
        if live_policy.get('expand_after_seed2_constraint_reviews') and independent_reviews_done:
            live_policy['parallel_cases']=14
            live_policy['expand_after_seed2_constraint_reviews']=False
            atomic_json(BASE/'configs/active_execution.json',live_policy)
        recovery_08=bool(live_policy.get('recovery_08_ol_only',False))
        if recovery_08:
            recovery_cases=[t for t in queue if t.get('seed_id') in ('seed3','seed4','seed5')
                            and not t.get('review_round') and t['scenario']=='ar1'
                            and t['start_hour']==8 and t['method']=='OL']
            if recovery_cases and all(t['status']=='completed' for t in recovery_cases):
                live_policy['recovery_08_ol_only']=False
                live_policy['parallel_cases']=14
                recovery_08=False
                atomic_json(BASE/'configs/active_execution.json',live_policy)
        review_after=set(live_policy.get('review_after_primary_seeds',[]))
        if review_after:
            primary=[t for t in queue if t.get('seed_id') in review_after and not t.get('review_round')]
            if primary and all(t['status']=='completed' for t in primary):
                live_policy['enable_quality_reviews']=True
                live_policy['paused_review_seeds']=['seed1']
                live_policy['review_after_primary_seeds']=[]
                atomic_json(BASE/'configs/active_execution.json',live_policy)
        paused=set(live_policy.get('paused_scenarios',[]))
        paused_seasons=set(live_policy.get('paused_seasons',[]))
        paused_variants=set(live_policy.get('paused_variants',[]))
        paused_review_seeds=set(live_policy.get('paused_review_seeds',[]))
        paused_primary_ol=bool(live_policy.get('paused_primary_ol',False))
        allowed_seeds=set(live_policy.get('allowed_seeds',[]))
        mpc_only=bool(live_policy.get('mpc_only_seed2_ar1',False))
        if live_policy.get('phase_gate')=='ar1_quality_complete' and 'rw' in paused:
            ar_tasks=[t for t in queue if t['scenario']=='ar1' and t.get('variant','historical') not in paused_variants and t['start_hour'] in (0,8)]
            if ar_tasks and all_current_pairs_pass(ar_tasks):
                paused.remove('rw')
                live_policy['paused_scenarios']=sorted(paused)
                live_policy['phase_gate']='released_after_ar1_quality_complete'
                atomic_json(BASE/'configs/active_execution.json',live_policy)
        for name,(process,stream,task) in list(active.items()):
            if (not (paused_primary_ol and not task.get('review_round') and task['method']=='OL')
                and not (recovery_08 and not (task.get('seed_id') in ('seed3','seed4','seed5')
                                      and not task.get('review_round') and task['scenario']=='ar1'
                                      and task['start_hour']==8 and task['method']=='OL'))
                and task['scenario'] not in paused and task.get('season','spring') not in paused_seasons
                and task.get('variant','historical') not in paused_variants
                and not (task.get('review_round') and task.get('seed_id','seed1') in paused_review_seeds)
                and (not allowed_seeds or task.get('seed_id','seed1') in allowed_seeds)
                and not (mpc_only and task.get('seed_id')=='seed2' and task['scenario']=='ar1' and task['method']=='OL' and task.get('review_round'))):continue
            code,created=process_info(process.pid)
            if code==259 and created==task.get('process_created'):
                handle=KERNEL.OpenProcess(1,False,process.pid)
                if handle:
                    try:KERNEL.TerminateProcess(handle,130)
                    finally:KERNEL.CloseHandle(handle)
            mpc_only_review_ol=(task.get('review_round') and task.get('seed_id') in ('seed3','seed4','seed5') and task['method']=='OL')
            task['status']='superseded' if (mpc_only_review_ol or (mpc_only and task.get('seed_id')=='seed2' and task['scenario']=='ar1' and task['method']=='OL' and task.get('review_round'))) else 'pending'
            if stream:stream.close()
            del active[name]
        if mpc_only:
            for task in queue:
                if (task.get('seed_id')=='seed2' and task['scenario']=='ar1' and task.get('review_round')
                    and task['status']=='pending' and (task['method']=='OL' or task.get('dependency'))):
                    task['status']='superseded'
        parallel_limit=int(live_policy.get('parallel_cases',cfg['parallel_cases']))
        if len(active)>parallel_limit:
            excess=len(active)-parallel_limit
            victims=sorted(active.items(),key=lambda item:(
                item[1][2].get('variant')=='historical_seed2',
                not bool(item[1][2].get('review_round'))))[:excess]
            for name,(process,stream,task) in victims:
                code,created=process_info(process.pid)
                if code==259 and created==task.get('process_created'):
                    handle=KERNEL.OpenProcess(1,False,process.pid)
                    if handle:
                        try:KERNEL.TerminateProcess(handle,130)
                        finally:KERNEL.CloseHandle(handle)
                task['status']='pending'
                task['last_pause_reason']='parallel_limit_reduced'
                if stream:stream.close()
                del active[name]
                print(f'Paused {name} at checkpoint after reducing the parallel limit to {parallel_limit}',flush=True)
        target_threads=int(live_policy.get('threads_per_case',8))
        for name,(process,stream,task) in list(active.items()):
            if task.get('runtime_threads',target_threads)==target_threads:continue
            code,created=process_info(process.pid)
            if code==259 and created==task.get('process_created'):
                handle=KERNEL.OpenProcess(1,False,process.pid)
                if handle:
                    try:KERNEL.TerminateProcess(handle,130)
                    finally:KERNEL.CloseHandle(handle)
            task['status']='pending'
            task['last_pause_reason']='gurobi_threads_changed'
            if stream:stream.close()
            del active[name]
            print(f'Restarting {name} at checkpoint with {target_threads} Gurobi threads',flush=True)
        if (BASE/'status/STOP').exists():
            for process,stream,task in active.values():
                code,created=process_info(process.pid)
                if code==259 and created==task.get('process_created'):
                    handle=KERNEL.OpenProcess(1,False,process.pid)
                    if handle:
                        try:KERNEL.TerminateProcess(handle,130)
                        finally:KERNEL.CloseHandle(handle)
                task['status']='pending'
                if stream:stream.close()
            publish(queue,'stopped')
            return
        for name,(process,stream,task) in list(active.items()):
            code=process.poll()
            if code is None:continue
            if stream:stream.close()
            if task.pop('initial_preparation',False) and code==0 and (Path(task['output']).parent/'initial_plan.json').exists():
                task.update(status='pending',launches=0,exit_code=0)
            elif complete(task):task.update(status='completed',exit_code=0)
            else:
                no_incumbent=False
                if task.get('variant')=='historical_seed2_gap10':
                    log_path=BASE/'logs'/f'{task["name"]}.log'
                    if log_path.exists():
                        with log_path.open('rb') as log_stream:
                            log_stream.seek(max(0,log_path.stat().st_size-4096))
                            no_incumbent=b'No incumbent after budgets' in log_stream.read()
                retry_once=no_incumbent and task.get('no_incumbent_retry_count',0)<1
                startup_retry=(code==9)
                if startup_retry:
                    task['startup_retry_count']=task.get('startup_retry_count',0)+1
                    task['retry_not_before_epoch']=time.time()+30
                if retry_once:
                    task['no_incumbent_retry_count']=1
                    task['launches']=0
                task.update(status='pending' if retry_once or startup_retry or task['launches']<2 else 'failed',exit_code=code or 1)
            del active[name]
        if live_policy.get('enable_quality_reviews',True):
            try:
                inspect_and_queue(queue)
            except (OSError,ValueError) as exc:
                print(f'Quality scan deferred after transient read error: {exc}',file=sys.stderr,flush=True)
        priority_scenario=live_policy.get('priority_scenario','ar1')
        # Spread new primary work across Seeds 3-5 while retaining live solves.
        active_seed_counts={seed:sum(t.get('seed_id')==seed for _,_,t in active.values())
                            for seed in ('seed3','seed4','seed5')}
        pending_seed_index={}
        next_seed_index={seed:0 for seed in active_seed_counts}
        for task in queue:
            if (task['status']=='pending' and task.get('seed_id') in active_seed_counts
                and task['scenario']==priority_scenario and task['method']=='MPC'
                and task.get('retry_not_before_epoch',0)<=time.time()
                and (Path(task['output']).parent/'initial_plan.json').exists()):
                seed=task['seed_id']
                pending_seed_index[task['name']]=next_seed_index[seed]
                next_seed_index[seed]+=1
        pending=sorted((t for t in queue if t['status']=='pending'),
            key=lambda t:(t['scenario']!=priority_scenario,
                not t.get('variant','').startswith('seed1_method_'),
                t.get('variant')!='historical_seed2',
                not (t.get('seed_id')=='seed2' and t['scenario']=='ar1' and t.get('season')=='spring' and t['start_hour']==0),
                not (t.get('seed_id')=='seed2' and t['scenario']=='ar1' and t.get('season') in ('summer','autumn') and t['start_hour']==8),
                active_seed_counts.get(t.get('seed_id'),0)+pending_seed_index.get(t['name'],1000),
                bool(t.get('review_round')),
                t['method']!='MPC',t['start_hour']))
        launched_this_cycle=0
        for task in pending:
            if task.get('retry_not_before_epoch',0)>time.time():continue
            if paused_primary_ol and not task.get('review_round') and task['method']=='OL':continue
            if recovery_08 and not (task.get('seed_id') in ('seed3','seed4','seed5')
                                    and not task.get('review_round') and task['scenario']=='ar1'
                                    and task['start_hour']==8 and task['method']=='OL'):continue
            if task['scenario'] in paused or task.get('season','spring') in paused_seasons or task.get('variant','historical') in paused_variants:continue
            if task.get('review_round') and task.get('seed_id','seed1') in paused_review_seeds:continue
            if allowed_seeds and task.get('seed_id','seed1') not in allowed_seeds:continue
            if mpc_only and task.get('seed_id')=='seed2' and task['scenario']=='ar1' and task['method']=='OL':continue
            if task.get('dependency'):
                dependency=next(t for t in queue if t['name']==task['dependency'])
                if dependency['status']!='completed' or not quality(dependency):continue
            initial=Path(task['output']).parent/'initial_plan.json'
            prepare_initial=bool(task['method']=='MPC' and not task.get('review_round')
                                 and task.get('seed_id') in ('seed3','seed4','seed5')
                                 and task['scenario']=='ar1' and not initial.exists()
                                 and paused_primary_ol)
            if task['method']=='MPC' and not initial.exists():
                if not prepare_initial:
                    source=next(t for t in queue if t['name']==task.get('initial_source_name',task_name(task['scenario'],task['start_hour'],'OL')))
                    if source['status']=='failed':task.update(status='failed',reason='Initial OL solve failed')
                    continue
            if len(active)>=int(live_policy.get('parallel_cases',cfg['parallel_cases'])) or launched_this_cycle>=4:break
            target=Path(task['output']).resolve()
            allowed=[(BASE/'results').resolve(),(BASE/'reviews').resolve()]+[Path(p).resolve() for p in policy.get('extra_results_roots',[])]
            assert any(target.is_relative_to(root) for root in allowed)
            entry=str(BASE/'code/prepare_mpc_initial.py') if prepare_initial else task.get('worker_entry',str(BASE/'code'/policy['worker_entry']))
            # Use one worker interpreter for both primary runs and reviews.
            command=([worker_interpreter(),'-u',entry,
                      '--case-root',str(Path(task['output']).parents[3]),
                      '--start-hour',str(task['start_hour'])] if prepare_initial else
                     [worker_interpreter(),'-u',entry,'--scenario',task['scenario'],
                      '--start-hour',str(task['start_hour']),'--method',task['method'],'--execute'])
            stream=(BASE/'logs'/f'{task["name"]}.log').open('a',encoding='utf-8')
            stream.write(f'\nSTART {time.strftime("%Y-%m-%d %H:%M:%S")} | {task["name"]}\n');stream.flush()
            if task.get('review_round'):
                env=environment()
                env.update(SIM_REVIEW_OUTPUT=task['output'],SIM_REVIEW_ROUND=str(task['review_round']),
                    SIM_REVIEW_ORIGINS=json.dumps(task.get('review_origins',[])))
                startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
                process=subprocess.Popen(command,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=stream,
                    stderr=subprocess.STDOUT,env=env,startupinfo=startup,
                    creationflags=subprocess.CREATE_NO_WINDOW,close_fds=True)
            else:process=hidden(command,stream)
            task.update(status='running',pid=process.pid,process_created=process_info(process.pid)[1],
                        launches=task['launches']+1,started_at=time.strftime('%Y-%m-%d %H:%M:%S'),
                        runtime_threads=target_threads,initial_preparation=prepare_initial)
            active[task['name']]=(process,stream,task)
            launched_this_cycle+=1
            publish(queue)
        counts=publish(queue)
        if not active and not counts['pending']:
            if not all_current_pairs_pass(queue):
                time.sleep(10);continue
            publish(queue,'completed' if not counts['failed'] else 'completed_with_failures')
            return
        time.sleep(10)


if __name__=='__main__':
    (BASE/'status').mkdir(parents=True,exist_ok=True)
    sys.stdout=(BASE/'status/coordinator_stdout.log').open('a',encoding='utf-8',buffering=1)
    sys.stderr=(BASE/'status/coordinator_stderr.log').open('a',encoding='utf-8',buffering=1)
    with exclusive_lock(BASE/'status/coordinator.lock'):main()
