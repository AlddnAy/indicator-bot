"""
Giriş noktası (ince dosya) — tüm mantık indicator_bot paketinde.

Çalıştırma (proje kökündeyken):
    python app.py

Flask CLI:
    flask --app app run

Neyi buraya yazma:
    İş kuralı, broker emirleri, webhook ayrıştırma — ilgili katmana git.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    # Başka dizinden `python .../app.py` çalışınca cwd'de .env olmayabilir; proje kökünü kullan.
    _project_root = Path(__file__).resolve().parent
    load_dotenv(_project_root / ".env")
except ImportError:
    pass

from indicator_bot.delivery.http.app_factory import create_app

logging.basicConfig(level=logging.INFO)
app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False)
