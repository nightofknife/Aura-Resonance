"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import battle_catalog

sys.modules[__name__] = battle_catalog
