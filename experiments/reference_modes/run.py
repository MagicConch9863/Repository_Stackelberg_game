"""Inspect or run the S1 through S4 control modes."""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.run_policy import main
if __name__ == "__main__":
    raise SystemExit(main('reference_modes'))
