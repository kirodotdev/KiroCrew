"""Compatibility import for the canonical shared media contract."""
import sys
from .cardinal import media_contracts as _canonical
sys.modules[__name__] = _canonical
