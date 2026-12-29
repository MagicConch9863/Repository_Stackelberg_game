"""Execute a paired OL or shrinking-horizon MPC trajectory, ending at midnight."""
from common import *
import argparse
import math
import time
import numpy as np
import pandas as pd
from solve_window import solve


def remaining_plan(result,executed):
    h=result['horizon_steps']
    plan=dict(pb=result['pb'][executed:],bess_plans={b:u[executed:] for b,u in result['bess_plans'].items()})
    if 'primal_plans' in result:
        plan['primal_plans']={b:np.asarray(x).reshape(6,h)[:,executed:].ravel().tolist()
            for b,x in result['primal_plans'].items()}
    return plan


def context(state,scenario,input_hash):
    return dict(scenario=scenario,input_sha256=input_hash,origin=state['next_step'],
        energy=state['energy'],previous_pb=state['previous_pb'],previous_grid=state['previous_grid'],
        history_peak=state['history_peak'],history_valley=state['history_valley'],
        history_ramp=state['history_ramp'])


def metrics(state,initial_grid,started,method):
    rows=state['rows']
    grid=np.array([r['realized_net_kw'] for r in rows])
    raw=np.array([r['uncontrolled_net_kw'] for r in rows])
    delta=np.diff(np.r_[initial_grid,grid])
    gaps=[r['gap'] for r in state['solves']]
    return dict(method=method,steps=len(rows),start=rows[0]['timestamp'],end=rows[-1]['interval_end'],
        peak_kw=float(grid.max()),valley_kw=float(grid.min()),p2v_kw=float(np.ptp(grid)),
        volatility_kw=float(delta.std(ddof=1)),max_ramp_kw=float(abs(delta).max()),
        uncontrolled_peak_kw=float(raw.max()),uncontrolled_p2v_kw=float(np.ptp(raw)),
        peak_change_pct=float(100*(grid.max()/raw.max()-1)) if raw.max()>0 else None,
        full_leader_objective=float(np.ptp(grid)+.05*abs(delta).sum()),
        evaluation_objective_scope='executed_intervals_only_with_previous_power_in_first_ramp',
        logical_solver_s=sum(r['elapsed_s'] for r in state['solves']),
        physical_solver_s=sum(r['elapsed_s'] for r in state['solves'] if not r['shared_initial']),
        worker_wall_s=time.monotonic()-started,max_gap=max(gaps),mean_gap=float(np.mean(gaps)),
        windows_above_target=sum(not r['target_met'] for r in state['solves']),
        all_replans_nonworsening=all(r['nonworsening_verified'] for r in state['solves'][1:]),
        replans_with_updated_follower_reference=sum(r['reference_type']=='followers_reoptimized_at_previous_prices'
            for r in state['solves'][1:]),
        final_energy_kwh=state['energy'],initial_soc=.5,battery_warmup_steps=0)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--scenario',choices=['perfect','iid','ar1'],required=True)
    parser.add_argument('--start-hour',type=int,choices=[0,8,16],required=True)
    parser.add_argument('--method',choices=['OL','MPC'],required=True)
    parser.add_argument('--execute',action='store_true')
    args=parser.parse_args()
    if not args.execute:parser.error('--execute is required')
    started=time.monotonic()
    cfg=read(BASE/'configs/experiment.json')
    assert args.scenario in cfg['scenarios']
    core=configure()
    out=pair_folder(args.scenario,args.start_hour)/args.method
    (out/'windows').mkdir(parents=True,exist_ok=True)
    file=BASE/'inputs'/f'{args.scenario}.csv'
    frame=pd.read_csv(file)
    prices=frame.pa_eur_per_kwh.to_numpy(float)[1:]
    start=args.start_hour*4
    initial_grid=float(sum(frame.iloc[start][f'bus_{i}_load']-frame.iloc[start][f'bus_{i}_pv'] for i in range(1,5)))
    energies={b:float(core.BUS_CONFIG[b]['bess_e_max'])*.5 for b in core.BUS_ORDER}
    for b in energies:
        assert energies[b]==core.BUS_CONFIG[b]['bess_e_init']
    model_sources=[Path(core.__file__),Path(sys.modules['p4_common'].__file__),
                   Path(sys.modules['settings'].__file__),Path(__file__),Path(__file__).with_name('solve_window.py'),
                   Path(__file__).with_name('common.py'),Path(__file__).with_name('initial_reference.py'),
                   Path(__file__).with_name('dual_certificate.py')]
    manifest=dict(config=cfg,method=args.method,scenario=args.scenario,start_hour=args.start_hour,
        end=cfg['end'],input_sha256=digest(file),initial_energy=energies,initial_previous_grid=initial_grid,
        initial_previous_pb=0.,initial_observation_time=str(frame.iloc[start]['timestamp']),
        original_model_settings=dict(core.PHASE4_SETTINGS),
        source_hashes={str(p.relative_to(ROOT)):digest(p) for p in model_sources})
    manifest=json.loads(json.dumps(manifest,default=str))
    if (out/'manifest.json').exists():
        assert read(out/'manifest.json')==manifest,'Source or inputs changed; refusing incompatible resume'
    else:
        atomic_json(out/'manifest.json',manifest)
    state_path=out/'checkpoint.json'
    state=read(state_path) if state_path.exists() else dict(next_step=start,energy=energies,
        previous_pb=0.,previous_grid=initial_grid,history_peak=initial_grid,history_valley=initial_grid,
        history_ramp=0.,warm_pb=None,warm_plan=None,rows=[],solves=[])
    if state['next_step']==start and state['warm_plan'] is None:
        seed_file=Path(cfg['initial_seed_directories'][args.scenario])/f'start_{args.start_hour:02d}'/'initial_plan.json'
        if seed_file.exists():
            old=read(seed_file)
            assert old['context']['input_sha256']==manifest['input_sha256']
            assert old['context']['energy']==energies
            assert old['context']['origin']==start
            state['warm_plan']=remaining_plan(old['result'],0)
            state['warm_pb']=state['warm_plan']['pb']
            atomic_json(out/'initial_seed_provenance.json',dict(source=str(seed_file),sha256=digest(seed_file),
                purpose='warm_start_only; revised objective must be validated independently'))
    initial_file=out.parent/'initial_plan.json'
    while state['next_step']<96:
        origin=state['next_step'];h=96-origin
        assert h>=1
        ctx=context(state,args.scenario,manifest['input_sha256'])
        ctx_hash=fingerprint(ctx)
        forecasts=forecast(frame,args.scenario,origin,cfg['rho'])
        progress=dict(status='running',phase='planning',method=args.method,scenario=args.scenario,
            start_hour=args.start_hour,current_step=origin-start,total_steps=96-start,
            origin=origin,horizon_steps=h,decision_time=str(frame.iloc[origin+1]['timestamp']),pid=os.getpid())
        def publish(detail):
            atomic_json(out/'progress.json',dict(progress,**detail,updated_at=time.strftime('%Y-%m-%d %H:%M:%S')))
        publish({})
        window_file=out/'windows'/f'{origin:03d}.json'
        shared_initial=(origin==start)
        if shared_initial and initial_file.exists():
            saved=read(initial_file)
            assert saved['context_hash']==ctx_hash,'OL/MPC initial states or information differ'
            result=saved['result']
            actual_source='shared_initial'
        elif window_file.exists():
            saved=read(window_file)
            assert saved['context_hash']==ctx_hash
            result=saved['result'];actual_source='checkpoint_window'
        else:
            if args.method=='MPC' and origin==start:
                raise RuntimeError('The common OL initial solution must be available before MPC starts')
            limits=[cfg['ol_time_limit_s']] if origin==start else cfg['mpc_time_limits_s']
            result=solve(core,forecasts,state,prices[origin:],limits,publish)
            actual_source='own_solve'
            saved=dict(context=ctx,context_hash=ctx_hash,result=result,
                forecast_load={b:a.tolist() for b,a in forecasts['load'].items()},
                forecast_pv={b:a.tolist() for b,a in forecasts['pv'].items()})
            atomic_json(window_file,saved)
            if origin==start:
                atomic_json(initial_file,saved)
        if not window_file.exists():
            atomic_json(window_file,saved)
        assert result['horizon_steps']==h
        logical_shared=(args.method=='MPC' and origin==start)
        state['solves'].append(dict(origin=origin,horizon_steps=h,objective=result['objective'],
            best_bound=result['best_bound'],gap=result['gap'],elapsed_s=result['elapsed_s'],
            absolute_gap=result['absolute_gap'],target_met=result['target_met'],
            previous_plan_objective=result['previous_plan_objective'],
            nonworsening_verified=result['nonworsening_verified'],
            improvement_over_previous=result['improvement_over_previous'],
            reference_type=result['reference_type'],previous_actions_preserved=result['previous_actions_preserved'],
            shared_initial=logical_shared,source=actual_source,
            follower_validation_max=max(v['absolute_cost_difference'] for v in result['follower_checks'].values())))
        execute=h if args.method=='OL' else 1
        for lead in range(execute):
            k=origin+lead
            timestamp=pd.Timestamp(frame.iloc[k+1]['timestamp'])
            row=dict(step=k-start,origin=origin,timestamp=str(timestamp),
                interval_end=str(timestamp+pd.Timedelta(minutes=15)),
                pb_eur_per_kwh=float(result['pb'][lead]),pa_eur_per_kwh=float(prices[k]))
            raw=0.;aggregate=0.
            for i,bus in enumerate(core.BUS_ORDER,1):
                action=float(result['bess_plans'][bus][lead])
                before=state['energy'][bus];after=before+.25*action
                cap=core.BUS_CONFIG[bus]['bess_e_max']
                assert math.isfinite(action) and abs(action)<=core.BUS_CONFIG[bus]['bess_kw']+3e-5
                assert -3e-5<=after<=cap+3e-5
                load=float(frame.iloc[k+1][f'bus_{i}_load'])
                pv=float(frame.iloc[k+1][f'bus_{i}_pv'])
                row.update({f'energy_before_bus_{i}':before,f'soc_bus_{i}_kwh':after,
                            f'bess_bus_{i}_kw':action,f'load_bus_{i}_kw':load,f'pv_bus_{i}_kw':pv})
                state['energy'][bus]=after;raw+=load-pv;aggregate+=action
            grid=raw+aggregate
            row.update(uncontrolled_net_kw=raw,bess_kw=aggregate,realized_net_kw=grid)
            state['rows'].append(row)
            state['history_peak']=max(state['history_peak'],grid)
            state['history_valley']=min(state['history_valley'],grid)
            state['history_ramp']+=abs(grid-state['previous_grid'])
            state['previous_grid']=grid;state['previous_pb']=row['pb_eur_per_kwh']
        state['next_step']=origin+execute
        state['warm_pb']=result['pb'][execute:]
        state['warm_plan']=remaining_plan(result,execute)
        atomic_json(state_path,state)
        pd.DataFrame(state['rows']).to_csv(out/'timeseries.csv',index=False)
        atomic_json(out/'solver_log.json',state['solves'])
        publish(dict(phase='executed',current_step=state['next_step']-start,gap=result['gap']))
        print(f'{args.method} {args.scenario} {args.start_hour:02d}:00 | {state["next_step"]-start}/{96-start} | H={h} | gap={result["gap"]:.4f}',flush=True)
    assert len(state['rows'])==96-start
    assert state['rows'][-1]['interval_end']==cfg['end']
    pd.DataFrame(state['rows']).to_csv(out/'official_timeseries.csv',index=False)
    result_metrics=metrics(state,initial_grid,started,args.method)
    if args.method=='OL':
        source=Path(cfg['initial_seed_directories'][args.scenario])/f'start_{args.start_hour:02d}/OL/official_timeseries.csv'
        if source.exists():
            old_frame=pd.read_csv(source)
            result_metrics['old_OL_actions_reused']=bool(np.allclose(old_frame.bess_kw.to_numpy(),
                pd.DataFrame(state['rows']).bess_kw.to_numpy(),atol=3e-5,rtol=0.))
            result_metrics['reuse_certified_under_new_objective']=bool(result_metrics['old_OL_actions_reused']
                and result_metrics['windows_above_target']==0)
    atomic_json(out/'metrics.json',result_metrics)
    atomic_json(out/'quality_summary.json',dict(windows=len(state['solves']),max_gap=result_metrics['max_gap'],
        windows_above_target=result_metrics['windows_above_target'],
        all_replans_nonworsening=result_metrics['all_replans_nonworsening'],
        gap_basis='remaining_predicted_P2V_plus_ramps',
        reference_policy=cfg['reference_policy'],
        all_follower_LPs_validated=True,initial_plan_sha256=digest(initial_file)))
    atomic_json(out/'progress.json',dict(status='completed',method=args.method,scenario=args.scenario,
        start_hour=args.start_hour,current_step=96-start,total_steps=96-start,end=cfg['end']))


if __name__=='__main__':main()
