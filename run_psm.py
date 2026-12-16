"""Run from this checkout without installing a package; runtime is relative to this project."""
from pathlib import Path
import os
import sys

if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    sys.path.insert(0, str(base / "src"))
    os.chdir(base)
    from psm.__main__ import main
    sys.exit(main())