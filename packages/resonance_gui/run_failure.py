"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import run_failure

sys.modules[__name__] = run_failure
