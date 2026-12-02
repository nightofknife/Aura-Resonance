"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import independent_progress_controller

sys.modules[__name__] = independent_progress_controller
