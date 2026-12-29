"""Inspect or run the four-hour peak and ramp comparison."""
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.run_policy import main
if __name__ == "__main__":
    raise SystemExit(main('four_hour_peak'))
