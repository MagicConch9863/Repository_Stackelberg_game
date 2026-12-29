"""Feasible KKT MIP starts from exact fixed-price follower LPs; no model changes."""
import numpy as np
from scipy.optimize import linprog
from dual_certificate import dual_certificate


def clipped_prices(target,previous,settings):
    result=[];value=float(previous)
    for wanted in target:
        value=float(np.clip(wanted,max(settings['PB_MIN'],value-settings['PB_RAMP']),
                            min(settings['PB_MAX'],value+settings['PB_RAMP'])))
        result.append(value)
    return np.asarray(result)


def seed_model(core,built,forecasts,energies,pa,previous_pb,previous_grid,history_peak,history_valley,history_ramp,warm_pb=None,warm_plan=None):
    model,pb,variables,duals,dual_bounds,grid=built
    model.update()
    h=len(pa);settings=core.PHASE4_SETTINGS
    raw=sum(forecasts['load'][b]-forecasts['pv'][b] for b in core.BUS_ORDER)
    span=float(np.ptp(raw))
    proposals=[(np.zeros(h),None),(np.full(h,.15),None),
        (np.full(h,float(np.quantile(pa,.75))+.05)-pa,None)]
    if span>1e-9:proposals.append((.30*(raw-raw.min())/span,None))
    if warm_pb is not None and len(warm_pb)==h:proposals.insert(0,(np.asarray(warm_pb,float),None))
    reference_prices=None
    if warm_plan is not None:
        reference_prices=tuple(np.round(warm_plan['pb'],10))
        proposals.insert(0,(np.asarray(warm_plan['pb'],float),None))
        proposals.insert(0,(np.asarray(warm_plan['pb'],float),warm_plan))
    candidates=[];seen=set();previous_candidate=None;exact_preserved=False;rejections=[]
    model_vars=model.getVars()
    for proposal,preserved in proposals:
        price=np.asarray(proposal,float) if preserved is not None else clipped_prices(proposal,previous_pb,settings)
        assert len(price)==h
        key=tuple(np.round(price,10))
        if preserved is None:
            if key in seen:continue
            seen.add(key)
        start={f'PB[{t}]':float(price[t]) for t in range(h)}
        predicted=np.zeros(h)
        valid=True
        eps=float(settings['FLOW_TIE_BREAK_EUR_PER_KWH'])
        cost=np.r_[np.zeros(h),.25*(pa+price+eps),.25*(-pa+eps),
            np.full(2*h,settings['SOC_SOFT_PENALTY_EUR_PER_KWH']),
            np.full(h,.25*settings['BESS_DEGRADATION_EUR_PER_KWH'])]
        for bus in core.BUS_ORDER:
            tag=bus.replace(' ','_')
            packed=core._follower_lp(bus,forecasts['load'][bus]-forecasts['pv'][bus],energies[bus],0)
            aeq,beq,aub,bub,lb,ub=packed[:6]
            lp=linprog(cost,A_ub=aub,b_ub=bub,A_eq=aeq,b_eq=beq,
                       bounds=list(zip(lb,ub)),method='highs')
            if not lp.success:
                valid=False;break
            x=np.asarray(lp.x)
            if preserved is not None:
                # Import/export must follow the updated forecast even when actions are retained.
                action=np.asarray(preserved['bess_plans'][bus],float)
                net=forecasts['load'][bus]-forecasts['pv'][bus]+action
                energy=energies[bus]+.25*np.cumsum(action)
                soft_low,soft_high=packed[8:10]
                x=np.r_[action,np.maximum(net,0),np.maximum(-net,0),
                    np.maximum(soft_low-energy,0),np.maximum(energy-soft_high,0),abs(action)]
                assert len(x)==6*h
                if abs(float(cost@x)-lp.fun)>5e-5*max(1.,abs(lp.fun)):
                    rejections.append(f'Updated forecast changes follower optimum: {bus}')
                    valid=False;break
            mu=np.maximum(0,-lp.ineqlin.marginals)
            lower=np.maximum(0,lp.lower.marginals)
            upper=np.maximum(0,-lp.upper.marginals)
            cap=dual_bounds[bus]
            unfixed=(ub-lb)>1e-12
            lam=-lp.eqlin.marginals
            if preserved is not None:
                try:lam,mu,lower,upper=dual_certificate(cost,aeq,aub,bub,lb,ub,x,cap)
                except RuntimeError:
                    rejections.append(f'Inherited active-set certificate unavailable: {bus}')
                    valid=False;break
            if max(float(mu.max(initial=0)),float(lower[unfixed].max(initial=0)),
                   float(upper[unfixed].max(initial=0)))>cap+1e-7:
                valid=False;break
            for j in range(6*h):start[f'x_{tag}[{j}]']=float(x[j])
            for j,value in enumerate(lam):start[f'lam_{tag}[{j}]']=float(value)
            for j,value in enumerate(mu):
                slack=max(0.,float(bub[j]-aub[j]@x))
                start[f'mu_{tag}[{j}]']=float(value)
                start[f'slack_ineq_{tag}_{j}']=slack
                start[f'z_ineq_{tag}_{j}']=float(slack>1e-8 and value<=1e-8)
            for j in np.flatnonzero(unfixed):
                low=max(0.,float(x[j]-lb[j]));high=max(0.,float(ub[j]-x[j]))
                start[f'dl_{tag}_{j}']=float(lower[j]);start[f'du_{tag}_{j}']=float(upper[j])
                start[f'slack_lb_{tag}_{j}']=low;start[f'z_lb_{tag}_{j}']=float(low>1e-8 and lower[j]<=1e-8)
                start[f'slack_ub_{tag}_{j}']=high;start[f'z_ub_{tag}_{j}']=float(high>1e-8 and upper[j]<=1e-8)
            predicted+=x[h:2*h]-x[2*h:3*h]
        if not valid:
            continue
        start['peak']=float(predicted.max())
        start['valley']=float(predicted.min())
        ramps=abs(np.diff(np.r_[previous_grid,predicted]))
        for t,value in enumerate(ramps):start[f'ramp_{t}']=float(value)
        objective=start['peak']-start['valley']+settings['LEADER_RAMP_WEIGHT']*float(ramps.sum())
        violation=validate_start(model,start,model_vars)
        if violation>3e-5:
            if preserved is not None:rejections.append(f'Updated KKT feasibility violation: {violation:.8g}')
            continue
        candidate=(float(objective),start,violation)
        candidates.append(candidate)
        if preserved is not None:
            previous_candidate=candidate;exact_preserved=True
        elif key==reference_prices and previous_candidate is None:
            previous_candidate=candidate
    if not candidates:
        raise RuntimeError('No valid fixed-price KKT warm start; original model left unchanged')
    objective,start,violation=min(candidates,key=lambda item:item[0])
    if warm_plan is not None and previous_candidate is None:
        raise RuntimeError('No valid updated reference at previous prices; no action applied')
    for var in model_vars:var.Start=start[var.VarName]
    reference_type=('previous_actions_valid_under_updated_forecast' if exact_preserved else
        'followers_reoptimized_at_previous_prices' if previous_candidate is not None else 'initial_price_candidates')
    print(f'VALIDATED_KKT_START candidates={len(candidates)} objective={objective:.8f} max_violation={violation:.3g} reference={reference_type}',flush=True)
    return dict(candidates=len(candidates),objective=objective,max_constraint_violation=float(violation),
        previous_objective=previous_candidate[0] if previous_candidate is not None else None,
        previous_plan_preserved=exact_preserved,reference_type=reference_type,
        rejected_previous_action_reasons=rejections)


def validate_start(model,start,model_vars):
    assert set(start)=={v.VarName for v in model_vars}
    violation=0.
    for var in model_vars:
        value=start[var.VarName]
        violation=max(violation,var.LB-value,value-var.UB)
        if var.VType!='C':violation=max(violation,abs(value-round(value)))
    for con in model.getConstrs():
        row=model.getRow(con)
        lhs=sum(row.getCoeff(j)*start[row.getVar(j).VarName] for j in range(row.size()))
        value=abs(lhs-con.RHS) if con.Sense=='=' else (lhs-con.RHS if con.Sense=='<' else con.RHS-lhs)
        violation=max(violation,value)
    return violation
