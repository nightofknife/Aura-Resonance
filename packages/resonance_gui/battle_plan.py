"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import battle_plan

sys.modules[__name__] = battle_plan
