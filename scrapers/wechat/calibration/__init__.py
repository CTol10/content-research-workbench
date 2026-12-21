"""Calibration helpers for WeChat PC coordinate recording.

Layers:
  1. Smart defaults + range validation (models.py, validator.py)
  2. Win32 transparent overlay guidance (overlay.py)
  3. OpenCV template matching (matcher.py, optional — not in this phase)
"""

from scrapers.wechat.calibration.models import (
    STEPS_V411,
    STEPS_V417,
    CalibrationStep,
)
from scrapers.wechat.calibration.overlay import CalibrationOverlay
from scrapers.wechat.calibration.validator import (
    ValidationResult,
    validate_point,
    validate_region,
)

__all__ = [
    "STEPS_V411",
    "STEPS_V417",
    "CalibrationOverlay",
    "CalibrationStep",
    "ValidationResult",
    "validate_point",
    "validate_region",
]
