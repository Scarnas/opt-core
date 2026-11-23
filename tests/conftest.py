"""Make the logistics adapter example importable from the test suite.

The example is part of this repo and the README promises it works, so it is
tested here — but it stays OUT of src/opt_core/, which must remain free of
domain vocabulary and publishable on its own.
"""

import sys
from pathlib import Path

_EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "logistics_transfer"
sys.path.insert(0, str(_EXAMPLE))
