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

# curl → healthcheck için gerekli (compose'daki health testi kullanır).
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Önce SADECE requirements kopyala → katman cache: kod değişince bağımlılık
# yeniden kurulmaz, sadece requirements değişince kurulur (hızlı build).
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Uygulama kodunu kopyala (.dockerignore dışındakiler).
COPY . .

# data klasörü (SQLite DB) — compose'da volume olarak mount edilecek.
RUN mkdir -p /app/data

# Panel + webhook portu.
EXPOSE 5001

# Botu başlat. .env env_file ile, data ise volume ile dışarıdan gelir.
CMD ["python", "app.py"]
