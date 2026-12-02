"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import black_moon_catalog

sys.modules[__name__] = black_moon_catalog
