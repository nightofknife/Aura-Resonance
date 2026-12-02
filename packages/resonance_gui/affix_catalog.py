"""Compatibility import for the legacy Qt console."""

import sys
from packages.resonance_desktop import affix_catalog

sys.modules[__name__] = affix_catalog
