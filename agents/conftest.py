import asyncio
import sys
from pathlib import Path

import pytest

# Both exercises are written as standalone scripts (`python raw_agent.py`),
# which is the right shape for a Phase 0 learning exercise but means they
# aren't on sys.path as packages. This makes them importable for tests
# without changing how someone runs them by hand.
_AGENTS_DIR = Path(__file__).parent
for _sub in ["phase0_raw_tool_calling", "phase0_first_langgraph_agent"]:
    p = str(_AGENTS_DIR / _sub)
    if p not in sys.path:
        sys.path.insert(0, p)


@pytest.fixture(scope="session")
def event_loop_policy() -> asyncio.AbstractEventLoopPolicy:
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.get_event_loop_policy()
