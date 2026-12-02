"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import scuffle_progress

sys.modules[__name__] = scuffle_progress
