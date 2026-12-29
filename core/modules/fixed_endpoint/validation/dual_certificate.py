"""Feasible KKT MIP starts from exact fixed-price follower LPs; no model changes."""
import numpy as np
from scipy.optimize import linprog
from scipy import sparse


def dual_certificate(cost,aeq,aub,bub,lb,ub,x,cap):
    # Near-degenerate optimal primal plans need a dual certificate on their own active set.
    free=(ub-lb)>1e-12
    tolerance=3e-5
    identity=sparse.eye(len(x),format='csc')
    matrix=sparse.hstack((sparse.csc_matrix(aeq.T),sparse.csc_matrix(aub.T),-identity,identity),format='csr')[free]
    bounds=[(None,None)]*len(aeq)
    bounds += [(0.,cap if slack<=tolerance else 0.) for slack in bub-aub@x]
    bounds += [(0.,cap if slack<=tolerance and active else 0.) for slack,active in zip(x-lb,free)]
    bounds += [(0.,cap if slack<=tolerance and active else 0.) for slack,active in zip(ub-x,free)]
    # Match the existing solver's stationarity tolerance for near-zero tie-break costs.
    stationarity_tolerance=5e-8
    objective=np.r_[np.zeros(len(aeq)),np.ones(len(aub)+2*len(x))]
    solved=linprog(objective,A_ub=sparse.vstack((matrix,-matrix)),
        b_ub=np.r_[-cost[free]+stationarity_tolerance,cost[free]+stationarity_tolerance],bounds=bounds,method='highs',
        options={'dual_feasibility_tolerance':1e-9,'primal_feasibility_tolerance':1e-9})
    if not solved.success:raise RuntimeError('No valid dual certificate for inherited primal plan')
    n,m,q=len(aeq),len(aub),len(x)
    return solved.x[:n],solved.x[n:n+m],solved.x[n+m:n+m+q],solved.x[n+m+q:]

