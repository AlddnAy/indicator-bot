"""
Modül olarak çalıştırma giriş noktası:
    python -m indicator_bot

PYTHONPATH'te paket kökü (indicator-bot klasörü) olmalı; genelde komutu bu klasörde
çalıştırırsın. `app.py` ile aynı uygulamayı başlatır — fark yok, sadece import yolu farklı.

NOT: Varsayılan port `app.py` ile tutarlı (5001). Daha önce burada 5000 vardı;
iki giriş noktasının farklı varsayılan kullanması karışıklığa yol açıyordu.
Her zaman `.env` içindeki PORT'u kullan; yoksa 5001.
"""

from __future__ import annotations

import logging
import os

from indicator_bot.delivery.http.app_factory import create_app

if __name__ == "__main__":
    # INFO seviyesi: başlangıç + emir akışı loglarını görmek için yeterli.
    logging.basicConfig(level=logging.INFO)

    # Composition root → Flask uygulaması.
    app = create_app()

    # Varsayılan 5001 — app.py ile aynı. .env içindeki PORT öncelikli.
    port = int(os.environ.get("PORT", "5001"))
    app.run(host="0.0.0.0", port=port, debug=False)
