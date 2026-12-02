"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import trade_catalog

sys.modules[__name__] = trade_catalog
