"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import battle_progress

sys.modules[__name__] = battle_progress
