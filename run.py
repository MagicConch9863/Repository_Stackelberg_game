"""Repository-wide explicit entry; without --execute it only describes a case."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from core.run_policy import main
if __name__ == "__main__":
    raise SystemExit(main())
