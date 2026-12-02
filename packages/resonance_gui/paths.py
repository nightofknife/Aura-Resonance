"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import paths

sys.modules[__name__] = paths
