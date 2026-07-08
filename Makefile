# ─────────────────────────────────────────────────────────────────────────
# Indicator-Bot — Makefile (kısayollar)
# ─────────────────────────────────────────────────────────────────────────
# Yerel (Docker'sız):
#   make run       → start.sh ile botu çalıştır
#   make test      → unit testler
#   make smoke     → webhook duman testi
#
# Docker (üretim):
#   make up        → konteyneri build edip ayağa kaldır
#   make down      → durdur
#   make logs      → canlı log
#   make restart   → yeniden başlat
#   make shell     → konteyner içine gir
#   make ps        → durum
# ─────────────────────────────────────────────────────────────────────────

# .PHONY: bunlar dosya değil komut — Make dosya arayıp kafası karışmasın.
.PHONY: run test smoke up down logs restart shell ps build help

PY := .venv/bin/python

help:  ## Komut listesini göster
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

# ── Yerel ──────────────────────────────────────────────────────────────────
run:  ## Botu yerelde çalıştır (start.sh)
	./start.sh

test:  ## Unit testleri çalıştır
	$(PY) -m pytest -q

smoke:  ## Webhook duman testi
	$(PY) scripts/smoke_test_webhook.py

# ── Docker ──────────────────────────────────────────────────────────────────
up:  ## TEK TUŞ: bot + ngrok tüneli birlikte (arka planda, build ederek)
	docker compose --profile tunnel up -d --build

bot:  ## Sadece botu başlat (ngrok'suz)
	docker compose up -d --build indicator-bot

down:  ## Konteyneri durdur
	docker compose down

logs:  ## Canlı log akışı
	docker compose logs -f

restart:  ## Konteyneri yeniden başlat
	docker compose restart

shell:  ## Konteyner içine bash ile gir
	docker compose exec indicator-bot bash

ps:  ## Konteyner durumu
	docker compose ps

build:  ## Sadece imajı build et
	docker compose build
