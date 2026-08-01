import sys
from pathlib import Path

# Both exercises are written as standalone scripts (`python raw_agent.py`),
# which is the right shape for a Phase 0 learning exercise but means they
# aren't on sys.path as packages. This makes them importable for tests
# without changing how someone runs them by hand.
_AGENTS_DIR = Path(__file__).parent
for _sub in ["phase0_raw_tool_calling", "phase0_first_langgraph_agent"]:
    p = str(_AGENTS_DIR / _sub)
    if p not in sys.path:
        sys.path.insert(0, p)
