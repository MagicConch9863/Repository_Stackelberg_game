"""Use the existing horizon-study model with an independent update interval."""
from pathlib import Path
import sys

BASE=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BASE.parent/'horizon_screening/code'))
from run_case import main

if __name__=='__main__':
    main(experiment_base=BASE)
