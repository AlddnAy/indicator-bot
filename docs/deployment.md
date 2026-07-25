# Sunucu Deploy

## Sunucu bilgisi

| | |
|---|---|
| Host | `164.92.163.222` |
| SSH | `root@164.92.163.222` (key: `~/.ssh/id_ed25519_indicator`) |
| App path | `/root/indicator-bot` |
| Docker | `indicator-bot` container, port `5001` |
| Panel | `http://164.92.163.222:5001/` |

## Docker (sunucuda)

```bash
cd /root/indicator-bot
docker compose up -d --build
docker compose logs -f
```

Sağlık:

```bash
curl -s http://127.0.0.1:5001/health
```

## Hızlı dosya deploy

`scripts/deploy_to_server.sh` — değişen dosyaları container'a kopyalar:

```bash
# Yerel (Git Bash / WSL)
bash scripts/deploy_to_server.sh
```

Manuel (Windows PowerShell):

```powershell
$KEY = "$env:USERPROFILE\.ssh\id_ed25519_indicator"
$BASE = "c:\Users\aymuh\OneDrive\Belgeler\GitHub\indicator-bot"
scp -i $KEY "$BASE\indicator_bot\infrastructure\fund\playwright_terminal.py" root@164.92.163.222:/root/indicator-bot/indicator_bot/infrastructure/fund/
ssh -i $KEY root@164.92.163.222 "docker cp /root/indicator-bot/indicator_bot/infrastructure/fund/playwright_terminal.py indicator-bot:/app/indicator_bot/infrastructure/fund/ && docker restart indicator-bot"
```

## Breakout geçmiş import

Panel ile Breakout gerçeğini eşitlemek için:

```bash
docker exec -e PYTHONPATH=/app -w /app indicator-bot \
  python scripts/import_fund_breakout_canonical.py --db /app/data/indicator_bot.db
```

## Sunucu desktop (XRDP — opsiyonel)

Sunucuda Chromium + Playwright kurulu (proxy gelene kadar worker PC'de):

- XRDP port `3389`
- XFCE desktop
- Chromium `--no-sandbox` wrapper

Worker şu an **PC'de** çalıştırılmalı (Cloudflare). Proxy alındığında sunucuya systemd service olarak taşınabilir.

## `.env` sunucu güncelleme

```bash
ssh -i ~/.ssh/id_ed25519_indicator root@164.92.163.222
nano /root/indicator-bot/.env
docker restart indicator-bot
```

Kritik alanlar: `BREAKOUT_MODE=remote`, `FUND_WORKER_TOKEN`, `BREAKOUT_WALLET_ID`

## Worker sunucuya taşıma (gelecek)

Residential proxy alındığında:

1. `.env` → `BREAKOUT_PROXY_URL=...`
2. `playwright install chromium` (sunucuda)
3. `fund_local_worker.py` → systemd service
4. PC worker'ı kapat
