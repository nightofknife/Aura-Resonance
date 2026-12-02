"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import update_checker

sys.modules[__name__] = update_checker
