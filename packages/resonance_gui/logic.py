"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import logic

sys.modules[__name__] = logic
