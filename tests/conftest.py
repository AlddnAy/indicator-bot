"""
pytest paylaşılan fixture'ları ve setup.

Proje kökünü sys.path'e ekleyerek 'indicator_bot' paketinin doğrudan import edilmesini sağlar
(setup.py / pyproject olmadan da test'ler çalışsın diye).
"""

from __future__ import annotations

import sys
from pathlib import Path

# tests/ klasörünün üzerindeki proje kökü.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
