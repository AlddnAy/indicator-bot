# ─────────────────────────────────────────────────────────────────────────
# Indicator-Bot — Üretim imajı (Faz J)
# ─────────────────────────────────────────────────────────────────────────
# Hafif python tabanı. slim → küçük imaj, gereksiz sistem paketi yok.
FROM python:3.11-slim

# Python davranış ayarları:
#   PYTHONUNBUFFERED=1  → loglar anında akar (docker logs gecikmesiz)
#   PYTHONDONTWRITEBYTECODE=1 → .pyc üretme (konteynerde gereksiz)
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# curl + Playwright Chromium + xvfb (headed Chrome Cloudflare için)
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl xvfb xauth \
        libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
        libdbus-1-3 libxkbcommon0 libatspi2.0-0 libx11-6 libxcomposite1 \
        libxdamage1 libxext6 libxfixes3 libxrandr2 libgbm1 libpango-1.0-0 \
        libcairo2 libasound2 libwayland-client0 \
    && rm -rf /var/lib/apt/lists/*

# Önce SADECE requirements kopyala → katman cache.
COPY requirements.txt requirements-breakout.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-breakout.txt \
    && playwright install chromium

# Uygulama kodunu kopyala (.dockerignore dışındakiler).
COPY . .

# data klasörü (SQLite DB + breakout_storage_state) — compose'da volume.
RUN mkdir -p /app/data

# Headless Cloudflare'de sık takılır → xvfb ile headed.
ENV BREAKOUT_PLAYWRIGHT_HEADLESS=false \
    BREAKOUT_SESSION_WATCH_BROWSER=true \
    DISPLAY=:99

# Panel + webhook portu.
EXPOSE 5001

# Botu başlat (sanal ekran altında headed Chromium).
CMD ["sh", "-c", "Xvfb :99 -screen 0 1400x900x24 -ac +extension GLX +render -noreset & export DISPLAY=:99; sleep 1; exec python app.py"]
