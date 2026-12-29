"""Half-hourly quality scans and isolated continuous-trajectory review jobs."""
from common import *
import shutil
import time
import csv
import math


def review_gap_limit():
    policy=read(BASE/'configs/active_execution.json')
    return float(policy.get('review_relative_gap_threshold',.01))


def mpc_replans_only(task,policy):
    # OL and MPC share the first plan. For an MPC-only review, assess the
    # decisions made after that shared plan rather than reopening the OL solve.
    if task.get('method')!='MPC':return False
    seed=task.get('seed_id','seed1')
    return (seed in set(policy.get('mpc_only_review_seeds',[])) or
        (policy.get('mpc_only_seed2_ar1',False) and seed=='seed2'
         and task.get('variant')=='historical_seed2_gap10'))


def window_passes(record,limit):
    gap=record.get('gap')
    return gap is not None and float(gap)<=limit+1e-10


def quality(task):
    out=Path(task['output'])
    path=out/'quality_summary.json'
    if not path.exists():return False
    q=read(path)
    solver_log=out/'solver_log.json'
    if not solver_log.exists():return False
    windows=read(solver_log)
    limit=review_gap_limit()
    policy=read(BASE/'configs/active_execution.json')
    replans_only=mpc_replans_only(task,policy)
    checked=windows[1:] if replans_only and windows and windows[0]['origin']==task['start_hour']*4 else windows
    passed=(bool(checked) and all(window_passes(s,limit) for s in checked)
        and q.get('all_follower_LPs_validated',False)
        and q.get('all_replans_nonworsening',False))
    if task.get('variant')=='remaining_window' and task['method']=='OL':
        metrics=read(out/'metrics.json')
        if metrics.get('reuse_certificate_scope')!='per_prosumer_actions':
            cfg=read(Path(task['worker_entry']).resolve().parents[1]/'configs/experiment.json')
            source=Path(cfg['initial_seed_directories'][task['scenario']])/f'start_{task["start_hour"]:02d}/OL/official_timeseries.csv'
            if source.exists():
                with source.open(newline='',encoding='utf-8-sig') as stream:old=list(csv.DictReader(stream))
                with (out/'official_timeseries.csv').open(newline='',encoding='utf-8-sig') as stream:new=list(csv.DictReader(stream))
                same=len(old)==len(new) and all(a['timestamp']==b['timestamp'] and all(
                    abs(float(a[f'bess_bus_{i}_kw'])-float(b[f'bess_bus_{i}_kw']))<=3e-5 for i in range(1,5)) for a,b in zip(old,new))
                metrics.update(old_OL_actions_reused=same,reuse_certified_under_new_objective=bool(same and passed),
                    reuse_certificate_scope='per_prosumer_actions')
                atomic_json(out/'metrics.json',metrics)
    return passed


def bad_origins(task):
    limit=review_gap_limit()
    windows=read(Path(task['output'])/'solver_log.json')
    if not isinstance(windows,list) or any(not isinstance(window,dict) for window in windows):
        raise ValueError(f'Invalid solver log format: {task["output"]}')
    policy=read(BASE/'configs/active_execution.json')
    if (mpc_replans_only(task,policy)
        and windows and windows[0]['origin']==task['start_hour']*4):
        windows=windows[1:]
    return [int(s['origin']) for s in windows
        if not window_passes(s,limit)]


def all_current_pairs_pass(queue):
    current=[t for t in queue if t['status']!='superseded']
    keys={(t.get('variant','historical'),t.get('season','spring'),t['scenario'],t['start_hour'],t['method']) for t in current}
    latest=[max((t for t in current if (t.get('variant','historical'),t.get('season','spring'),t['scenario'],t['start_hour'],t['method'])==key),
        key=lambda t:t.get('review_round',0)) for key in keys]
    return all(t['status']=='completed' and quality(t) for t in latest)


def tail(result,executed):
    h=result['horizon_steps']
    plan=dict(pb=result['pb'][executed:],bess_plans={b:u[executed:] for b,u in result['bess_plans'].items()})
    if 'primal_plans' in result:
        plan['primal_plans']={b:[v for block in range(6) for v in x[block*h+executed:(block+1)*h]]
            for b,x in result['primal_plans'].items()}
    return plan


def initial_state(saved,start):
    ctx=saved['context']
    state={k:ctx[k] for k in ('energy','previous_pb','previous_grid','history_peak','history_valley','history_ramp')}
    state.update(next_step=start,rows=[],solves=[],warm_plan=tail(saved['result'],0),warm_pb=saved['result']['pb'])
    return state


def review_task(source,number,pair,dependency=None):
    original=source.get('review_of',source['name'])
    return dict(name=f'{original}__review_{number:03d}',review_of=original,review_round=number,
        variant=source.get('variant','historical'),season=source.get('season','spring'),threads=source.get('threads',16),
        seed_id=source.get('seed_id','seed1'),seed=source.get('seed',20250903),
        scenario=source['scenario'],start_hour=source['start_hour'],steps=source['steps'],method=source['method'],
        output=str(pair/source['method']),source_output=source['output'],status='pending',launches=0,
        dependency=dependency,worker_entry=str(pair.parents[3]/'code/run_managed_case.py'))


def seed_review(task,source,full_restart):
    # An MPC-only review inherits the executed prefix and the original shared
    # initial plan. Recompute from the first bad replan so physical state and
    # all later decisions remain one continuous trajectory.
    old=Path(source['output']);out=Path(task['output']);pair=out.parent
    assert out.resolve().is_relative_to((pair.parents[3]/'reviews').resolve())
    bad=bad_origins(source)
    out.mkdir(parents=True,exist_ok=False)
    (out/'windows').mkdir()
    shutil.copy2(old/'manifest.json',out/'manifest.json')
    # Reviews use the current runtime-only solver budget and validated warm start.
    manifest=read(out/'manifest.json')
    for source_path,old_hash in manifest['source_hashes'].items():
        if source_path.endswith(('solve_window.py','initial_reference.py')):
            manifest['source_hashes'][source_path]=digest(ROOT/source_path)
    atomic_json(out/'manifest.json',manifest)
    start=task['start_hour']*4
    initial=read(old.parent/'initial_plan.json')
    # An OL review must solve a fresh initial window; the old plan is only a warm start.
    if not (task['method']=='OL' and full_restart) and not (pair/'initial_plan.json').exists():
        shutil.copy2(old.parent/'initial_plan.json',pair/'initial_plan.json')
    task['review_origins']=bad
    if full_restart:
        state=initial_state(initial,start)
    else:
        # A later changed action requires replay of all subsequent physical states.
        origin=min(bad)
        saved=read(old/'windows'/f'{origin:03d}.json')
        checkpoint=read(old/'checkpoint.json')
        state=initial_state(saved,origin)
        state['rows']=checkpoint['rows'][:origin-start]
        state['solves']=[dict(s,source='inherited_review_prefix') for s in checkpoint['solves'] if s['origin']<origin]
        previous=read(old/'windows'/f'{origin-1:03d}.json')['result']
        state['warm_plan']=tail(previous,1);state['warm_pb']=state['warm_plan']['pb']
        for path in (old/'windows').glob('*.json'):
            if int(path.stem)<origin:shutil.copy2(path,out/'windows'/path.name)
        shutil.copy2(old.parent/'initial_plan.json',pair/'initial_plan.json')
    atomic_json(out/'checkpoint.json',state)
    atomic_json(out/'review_provenance.json',dict(source_output=str(old),
        source_manifest_sha256=digest(old/'manifest.json'),review_round=task['review_round'],
        replay_from=state['next_step'],inherited_prefix_rows=len(state['rows']),bad_origins=bad,
        windows_recomputed_in_continuous_order=True,threads=task.get('threads',16),max_window_budget_s=3600))


def objective_and_validation(task,require_validation=True):
    """Read a completed trajectory; validation controls whether it counts as good."""
    if task['status']!='completed':return None
    out=Path(task['output'])
    try:
        objective=float(read(out/'metrics.json')['full_leader_objective'])
        validation=read(out/'quality_summary.json')
    except (OSError,ValueError,KeyError,TypeError):return None
    if not math.isfinite(objective):return None
    if require_validation and not (validation.get('all_follower_LPs_validated')
            and validation.get('all_replans_nonworsening')):return None
    return objective


def inspect_objective_reviews(queue,policy,now,path,interval):
    """Review completed MPC trajectories against the paired OL leader objective."""
    by_name={task['name']:task for task in queue}
    events=[]
    unresolved=[]
    allowed_seeds=set(policy.get('allowed_seeds',[]))
    paused_seeds=set(policy.get('paused_review_seeds',[]))
    paused_scenarios=set(policy.get('paused_scenarios',[]))
    paused_seasons=set(policy.get('paused_seasons',[]))
    paused_variants=set(policy.get('paused_variants',[]))
    max_rounds=policy.get('review_max_rounds')
    for base in (task for task in queue if task['method']=='MPC' and not task.get('review_round')):
        seed=base.get('seed_id','seed1')
        if ((allowed_seeds and seed not in allowed_seeds) or seed in paused_seeds
            or base['scenario'] in paused_scenarios
            or base.get('season','spring') in paused_seasons
            or base.get('variant','historical') in paused_variants):continue
        name=base['name']
        ol_name=name.replace('_MPC_seed1_method','_OL').replace('_MPC','_OL')
        ol=by_name.get(ol_name)
        if ol is None:continue
        ol_objective=objective_and_validation(ol)
        if ol_objective is None:continue
        reviews=[task for task in queue if task.get('review_of')==name and task['method']=='MPC']
        completed=[(objective_and_validation(task,False),task) for task in [base,*reviews]]
        completed=[(value,task) for value,task in completed if value is not None]
        if not completed:continue
        validated=[(value,task) for value,task in completed
            if objective_and_validation(task) is not None]
        mpc_objective,source=min(validated or completed,key=lambda item:item[0])
        # A previously completed improvement remains valid even when a later
        # review produced a worse trajectory. Only unresolved pairs are queued.
        if validated and mpc_objective<=ol_objective+1e-9:continue
        active=any(task['status'] in ('running','pending') for task in reviews)
        number=max((task['review_round'] for task in reviews),default=0)+1
        root=Path(base['output']).parents[3]
        pair=root/'reviews'/base['scenario']/f'start_{base["start_hour"]:02d}'/f'round_{number:03d}'
        while pair.exists():
            number+=1
            pair=root/'reviews'/base['scenario']/f'start_{base["start_hour"]:02d}'/f'round_{number:03d}'
        state=('running_or_pending' if active else
               'round_limit_reached' if max_rounds is not None and number>int(max_rounds) else
               'ready_to_queue')
        unresolved.append(dict(name=name,ol_objective=ol_objective,
            best_mpc_objective=mpc_objective,
            worse_percent=(100*(mpc_objective/ol_objective-1) if abs(ol_objective)>1e-12 else None),
            validated_mpc_available=bool(validated),status=state,next_review_round=number))
        if state!='ready_to_queue':continue
        review=review_task(source,number,pair)
        # The full trajectory is replayed from the same initial plan. A new
        # action at any window can change all later physical states.
        seed_review(review,source,True)
        queue.append(review)
        events.append(dict(action='full_objective_MPC_review',name=review['name']))
    atomic_json(path,dict(checked_epoch=now,checked_at=time.strftime('%Y-%m-%d %H:%M:%S'),
        next_check_at=time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(now+interval)),
        interval_s=interval,unresolved_completed_pairs=unresolved,events=events,
        quality_rule='Validated MPC full leader objective below the paired OL objective'))
    with (BASE/'status/quality_monitor_history.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps(dict(checked_epoch=now,events=events,unresolved=unresolved))+'\n')
    return bool(events)


def inspect_and_queue(queue,force=False):
    policy=read(BASE/'configs/active_execution.json')
    interval=policy.get('review_interval_s',1800)
    path=BASE/'status/quality_monitor.json'
    now=time.time()
    if path.exists() and not force and now-read(path)['checked_epoch']<interval:return False
    if policy.get('review_mode')=='leader_objective':
        return inspect_objective_reviews(queue,policy,now,path,interval)
    base=[t for t in queue if not t.get('review_round')]
    events=[];unresolved=[]
    for source_ol in (t for t in base if t['method']=='OL'):
        review_variants=set(policy.get('review_variants',[]))
        if review_variants and source_ol.get('variant','historical') not in review_variants:continue
        if (source_ol.get('seed_id','seed1') in set(policy.get('paused_review_seeds',[]))
            or source_ol['scenario'] in set(policy.get('paused_scenarios',[]))
            or source_ol.get('season','spring') in set(policy.get('paused_seasons',[]))
            or source_ol.get('variant','historical') in set(policy.get('paused_variants',[]))):continue
        scenario,hour=source_ol['scenario'],source_ol['start_hour']
        variant=source_ol.get('variant','historical')
        season=source_ol.get('season','spring')
        group=[t for t in queue if t['status']!='superseded' and t['scenario']==scenario and t['start_hour']==hour and t.get('variant','historical')==variant and t.get('season','spring')==season]
        # A seed1-method MPC can supersede the historical MPC at 08:00.
        # Its variant has a separate queue identity, leaving the historical
        # OL without a current MPC partner. Defer that pair until both exist.
        ol_cases=[t for t in group if t['method']=='OL']
        mpc_cases=[t for t in group if t['method']=='MPC']
        if not ol_cases or not mpc_cases:continue
        current_ol=max(ol_cases,key=lambda t:t.get('review_round',0))
        current_mpc=max(mpc_cases,key=lambda t:t.get('review_round',0))
        ol_bad=current_ol['status']=='completed' and not quality(current_ol)
        mpc_bad=current_mpc['status']=='completed' and not quality(current_mpc)
        if not (ol_bad or mpc_bad):continue
        unresolved.append(dict(variant=variant,season=season,scenario=scenario,start_hour=hour,OL=ol_bad,MPC=mpc_bad))
        mpc_only=bool((policy.get('mpc_only_seed2_ar1',False) and source_ol.get('seed_id')=='seed2' and scenario=='ar1')
            or source_ol.get('seed_id') in set(policy.get('mpc_only_review_seeds',[])))
        if mpc_only and not mpc_bad:continue
        if current_ol['status'] in ('running','pending') and not mpc_only:continue
        if current_mpc.get('review_round') and current_mpc['status']=='running':continue
        number=max(t.get('review_round',0) for t in queue if t['scenario']==scenario
            and t['start_hour']==hour and t.get('variant','historical')==variant
            and t.get('season','spring')==season)+1
        root=Path(source_ol['output']).parents[3]
        pair=root/'reviews'/scenario/f'start_{hour:02d}'/f'round_{number:03d}'
        while (pair/'MPC').exists() or (pair/'OL').exists():
            number+=1
            pair=root/'reviews'/scenario/f'start_{hour:02d}'/f'round_{number:03d}'
        # Existing pending dependent work is obsolete if its initial solve failed quality.
        if current_mpc.get('review_round') and current_mpc['status']=='pending':current_mpc['status']='superseded'
        if ol_bad and not mpc_only:
            ol=review_task(current_ol,number,pair)
            seed_review(ol,current_ol,True)
            mpc=review_task(current_mpc,number,pair,ol['name'])
            mpc['source_output']=next(t['output'] for t in base if t['scenario']==scenario and t['start_hour']==hour
                and t['method']=='MPC' and t.get('variant','historical')==variant and t.get('season','spring')==season)
            mpc['review_origins']=bad_origins(dict(output=mpc['source_output'])) if (Path(mpc['source_output'])/'solver_log.json').exists() else []
            queue.extend((ol,mpc))
            events.append(dict(action='new_initial_solve_and_paired_MPC_replay',name=ol['name'],bad_origins=ol['review_origins']))
        elif mpc_bad:
            mpc=review_task(current_mpc,number,pair)
            seed_review(mpc,current_mpc,False)
            queue.append(mpc)
            events.append(dict(action='continuous_MPC_replay_from_first_bad_window',name=mpc['name'],bad_origins=mpc['review_origins']))
    # Check executed prefixes against the OL trajectory at the same timestamps.
    if policy.get('mpc_only_seed2_ar1',False):
        for source in base:
            if not (source.get('variant')=='historical_seed2_gap10' and source['method']=='MPC'
                    and source['status']=='running' and source.get('seed_id')=='seed2'):continue
            if any(t.get('review_of')==source['name'] and t['status'] in ('running','pending') for t in queue):continue
            out=Path(source['output']);checkpoint=out/'checkpoint.json'
            ol_file=out.parent/'OL/official_timeseries.csv'
            if not checkpoint.exists() or not ol_file.exists():continue
            try:
                rows=read(checkpoint).get('rows',[])
                if len(rows)<2:continue
                with ol_file.open(newline='',encoding='utf-8-sig') as stream:
                    ol_rows=list(csv.DictReader(stream))[:len(rows)]
                if len(ol_rows)!=len(rows):continue
                mpc_power=[float(r['realized_net_kw']) for r in rows]
                ol_power=[float(r['realized_net_kw']) for r in ol_rows]
                peak_worse=max(mpc_power)>max(ol_power)+1e-6
                p2v_worse=(max(mpc_power)-min(mpc_power)>
                    max(ol_power)-min(ol_power)+1e-6)
                bad=bad_origins(source)
                if not (peak_worse or p2v_worse) or not bad:continue
                number=max(t.get('review_round',0) for t in queue if t.get('review_of',t['name'])==source['name'])+1
                root=out.parents[3]
                pair=root/'reviews'/source['scenario']/f'start_{source["start_hour"]:02d}'/f'round_{number:03d}'
                while pair.exists():
                    number+=1
                    pair=root/'reviews'/source['scenario']/f'start_{source["start_hour"]:02d}'/f'round_{number:03d}'
                review=review_task(source,number,pair)
                seed_review(review,source,False)
                queue.append(review)
                events.append(dict(action='early_MPC_prefix_review',name=review['name'],
                    executed_steps=len(rows),peak_worse=peak_worse,p2v_worse=p2v_worse))
            except (OSError,ValueError,KeyError,TypeError) as exc:
                events.append(dict(action='prefix_check_deferred',name=source['name'],reason=str(exc)))
    for task in queue:
        if task['status']=='failed':
            # Primary cases already receive coordinator startup retries. A
            # deterministic model failure needs inspection, not an endless
            # five-minute restart loop with the same checkpoint and inputs.
            if not task.get('review_round'):
                continue
            if task.get('review_round') and task.get('seed_id','seed1') in set(policy.get('paused_review_seeds',[])):
                continue
            task.update(status='pending',launches=0)
            events.append(dict(action='resume_failed_checkpoint',name=task['name']))
    atomic_json(path,dict(checked_epoch=now,checked_at=time.strftime('%Y-%m-%d %H:%M:%S'),
        next_check_at=time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(now+interval)),
        interval_s=interval,unresolved_completed_pairs=unresolved,events=events,
        quality_rule=f'MPC replans relative gap <={review_gap_limit():.0%}; shared OL initial solve excluded when MPC-only; Follower and nonworsening validations pass'))
    with (BASE/'status/quality_monitor_history.jsonl').open('a',encoding='utf-8') as stream:
        stream.write(json.dumps(dict(checked_epoch=now,events=events,unresolved=unresolved))+'\n')
    return bool(events)
