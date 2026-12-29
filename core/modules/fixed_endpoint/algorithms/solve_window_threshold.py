"""Same Follower KKT, variable remaining horizon, and persistent Leader extrema."""
from common import *
import math
import time
import numpy as np
from initial_reference import seed_model


def build(core,forecasts,energies,pa,previous_pb,previous_grid,history_peak,history_valley,history_ramp,warm_pb=None):
    gp,GRB,settings=core.gp,core.GRB,core.PHASE4_SETTINGS
    h=len(pa)
    assert 1<=h<=96 and history_peak>=history_valley
    model=gp.Model('FixedMidnightP2V')
    cfg=read(BASE/'configs/experiment.json')
    for key,value in dict(OutputFlag=settings['SOLVER_OUTPUT'],Threads=8,MIPGap=cfg['target_gap'],
        MIPGapAbs=cfg['absolute_gap'],FeasibilityTol=1e-7,IntFeasTol=1e-8,
        NumericFocus=1,Heuristics=.05,NoRelHeurTime=0.,MIPFocus=3,Cuts=3,Presolve=2,Symmetry=2,Seed=1).items():
        model.setParam(key,value)
    pb=model.addVars(h,lb=settings['PB_MIN'],ub=settings['PB_MAX'],name='PB')
    for t in range(h):
        previous=previous_pb if t==0 else pb[t-1]
        model.addConstr(pb[t]-previous<=settings['PB_RAMP'])
        model.addConstr(previous-pb[t]<=settings['PB_RAMP'])
        if warm_pb is not None and t<len(warm_pb):pb[t].Start=float(warm_pb[t])
    variables={};duals={};bounds={}
    for bus in core.BUS_ORDER:
        baseline=forecasts['load'][bus]-forecasts['pv'][bus]
        variables[bus],_,duals[bus],bounds[bus]=core._add_follower_kkt(model,bus,baseline,energies[bus],pa,pb,0)
    peak=model.addVar(lb=float(history_peak),name='peak')
    valley=model.addVar(lb=-GRB.INFINITY,ub=float(history_valley),name='valley')
    grid=[];ramps=[]
    for t in range(h):
        power=gp.quicksum(variables[b][h+t]-variables[b][2*h+t] for b in core.BUS_ORDER)
        grid.append(power)
        model.addConstr(peak>=power)
        model.addConstr(valley<=power)
        delta=power-(previous_grid if t==0 else grid[t-1])
        absolute=model.addVar(lb=0,name=f'ramp_{t}')
        model.addConstr(absolute>=delta);model.addConstr(absolute>=-delta)
        ramps.append(absolute)
    # Subtract sunk history; this preserves every optimizer and improves gap scaling.
    model.setObjective(peak-valley-(float(history_peak)-float(history_valley))
        +settings['LEADER_RAMP_WEIGHT']*gp.quicksum(ramps),GRB.MINIMIZE)
    return model,pb,variables,duals,bounds,grid


def validate_followers(core,forecasts,energies,pa,pb,primal):
    from scipy.optimize import linprog
    h=len(pa);checks={}
    settings=core.PHASE4_SETTINGS
    eps=float(settings['FLOW_TIE_BREAK_EUR_PER_KWH'])
    cost=np.r_[np.zeros(h),.25*(pa+pb+eps),.25*(-pa+eps),
        np.full(2*h,settings['SOC_SOFT_PENALTY_EUR_PER_KWH']),
        np.full(h,.25*settings['BESS_DEGRADATION_EUR_PER_KWH'])]
    for bus in core.BUS_ORDER:
        aeq,beq,aub,bub,lb,ub=core._follower_lp(bus,forecasts['load'][bus]-forecasts['pv'][bus],energies[bus],0)[:6]
        lp=linprog(cost,A_ub=aub,b_ub=bub,A_eq=aeq,b_eq=beq,bounds=list(zip(lb,ub)),method='highs')
        assert lp.success,(bus,lp.message)
        error=abs(float(cost@primal[bus])-float(lp.fun))
        if error>5e-5*max(1.,abs(float(lp.fun))):
            raise RuntimeError(f'Follower LP optimality validation failed: {bus}, difference={error}')
        checks[bus]=dict(lp_cost=float(lp.fun),kkt_cost=float(cost@primal[bus]),absolute_cost_difference=error)
    return checks


def solve(core,forecasts,state,pa,limits,progress=None):
    tick=time.monotonic()
    model,pb,x,duals,dual_bounds,grid=build(core,forecasts,state['energy'],pa,
        state['previous_pb'],state['previous_grid'],state['history_peak'],state['history_valley'],
        state['history_ramp'],state.get('warm_pb'))
    cfg=read(BASE/'configs/experiment.json')
    constant=state['history_peak']-state['history_valley']+core.PHASE4_SETTINGS['LEADER_RAMP_WEIGHT']*state['history_ramp']
    attempts=[];callback_time=[0.]
    def callback(m,where):
        if where!=core.GRB.Callback.MIP or progress is None or time.monotonic()-callback_time[0]<30:return
        callback_time[0]=time.monotonic()
        best=float(m.cbGet(core.GRB.Callback.MIP_OBJBST));bound=float(m.cbGet(core.GRB.Callback.MIP_OBJBND))
        progress(dict(phase='solving',elapsed_s=time.monotonic()-tick,
            objective=best+constant if abs(best)<1e90 else None,bound=bound+constant if abs(bound)<1e90 else None,
            gap=abs(best-bound)/abs(best) if 1e-12<abs(best)<1e90 and abs(bound)<1e90 else None))
    try:
        seed=seed_model(core,(model,pb,x,duals,dual_bounds,grid),forecasts,state['energy'],pa,
            state['previous_pb'],state['previous_grid'],state['history_peak'],state['history_valley'],
            state['history_ramp'],state.get('warm_pb'),state.get('warm_plan'))
        previous=seed['previous_objective']
        if previous is not None:
            model.addConstr(model.getObjective()<=previous-constant+cfg['nonworsening_tolerance'],
                name='previous_plan_objective_guard')
            print(f'UPDATED_REFERENCE_GUARD full_objective<={previous:.8f} type={seed["reference_type"]}',flush=True)
        for attempt_index,limit in enumerate(limits):
            if limit is not None:
                model.Params.TimeLimit=limit
            start=time.monotonic()
            model.optimize(callback)
            attempts.append(dict(limit_s=limit,elapsed_s=time.monotonic()-start,status=int(model.Status),
                gap=float(model.MIPGap) if model.SolCount and math.isfinite(model.MIPGap) else None))
            if model.SolCount and (model.MIPGap<=cfg['target_gap']
                or model.ObjVal-model.ObjBound<=cfg['absolute_gap']+1e-8):break
            # The third MPC budget is only needed above a 20% relative gap.
            if attempt_index==1 and model.SolCount and model.MIPGap<=.20:break
        if not model.SolCount:
            raise RuntimeError(f'No incumbent after budgets {limits}; no action applied.')
        violations=dict(constraint=float(model.ConstrVio),bound=float(model.BoundVio),integrality=float(model.IntVio))
        if max(violations.values())>3e-5:
            raise RuntimeError(f'Numerical validation failed: {violations}')
        if not all(math.isfinite(float(v)) for v in (model.ObjVal,model.ObjBound,model.MIPGap)):
            raise RuntimeError('Nonfinite numerical certificate')
        if model.ObjBound>model.ObjVal+1e-7*max(1.,abs(model.ObjVal)):
            raise RuntimeError('Lower bound exceeds incumbent')
        full_objective=float(model.ObjVal)+constant
        if previous is not None and full_objective>previous+cfg['nonworsening_tolerance']+3e-5:
            raise RuntimeError('Reoptimization is worse than its validated updated reference; no action applied')
        primal={b:np.array([x[b][j].X for j in range(6*len(pa))]) for b in core.BUS_ORDER}
        prices=np.array([pb[t].X for t in range(len(pa))])
        follower_checks=validate_followers(core,forecasts,state['energy'],pa,prices,primal)
        result=dict(pb=prices.tolist(),bess_plans={b:primal[b][:len(pa)].tolist() for b in core.BUS_ORDER},
            primal_plans={b:primal[b].tolist() for b in core.BUS_ORDER},
            planned_grid=[float(g.getValue()) for g in grid],gap=float(model.MIPGap),
            objective=full_objective,best_bound=float(model.ObjBound)+constant,status=int(model.Status),
            incremental_objective=float(model.ObjVal),incremental_bound=float(model.ObjBound),
            removed_history_constant=constant,absolute_gap=float(model.ObjVal-model.ObjBound),
            target_met=bool(model.MIPGap<=cfg['target_gap'] or model.ObjVal-model.ObjBound<=cfg['absolute_gap']+1e-8),
            previous_plan_objective=previous,nonworsening_verified=previous is not None,
            reference_type=seed['reference_type'],previous_actions_preserved=seed['previous_plan_preserved'],
            improvement_over_previous=previous-full_objective if previous is not None else None,
            start_validation=seed,
            elapsed_s=time.monotonic()-tick,attempts=attempts,horizon_steps=len(pa),
            violations=violations,follower_checks=follower_checks,
            max_dual_bound_fraction=max(d.X/dual_bounds[b] for b in core.BUS_ORDER for d in duals[b]))
        return result
    finally:
        model.dispose()
