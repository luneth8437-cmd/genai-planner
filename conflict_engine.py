"""Entry point kept at the project root: python -I conflict_engine.py ...

The code is in src/conflict_engine.py. Shortcuts, MCP configurations, scheduled tasks and
their permission rules call this file, so it stays here; it only hands over.
"""
import importlib.util
import runpy
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

if __name__ == "__main__":
    runpy.run_path(str(SRC / "conflict_engine.py"), run_name="__main__")
else:  # Imported because the root came first on sys.path: hand over the real module.
    _spec = importlib.util.spec_from_file_location(__name__, SRC / "conflict_engine.py")
    _module = importlib.util.module_from_spec(_spec)
    sys.modules[__name__] = _module
    _spec.loader.exec_module(_module)
