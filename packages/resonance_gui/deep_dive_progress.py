"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import deep_dive_progress

sys.modules[__name__] = deep_dive_progress
