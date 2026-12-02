"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import config_repository

sys.modules[__name__] = config_repository
