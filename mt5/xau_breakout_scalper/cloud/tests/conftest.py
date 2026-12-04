import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # mt5/xau_breakout_scalper
for p in (ROOT, ROOT / "panel"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))
