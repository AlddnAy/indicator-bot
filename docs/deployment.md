# Sunucu Deploy — Tam Rehber

> Private repo. Bu dosya deploy için gereken **tüm** bilgileri içerir (SSH, token, .env).

---

## 1. Sunucu

| | |
|---|---|
| Host / IP | `164.92.163.222` |
| User | `root` |
| SSH | `root@164.92.163.222` |
| App path | `/root/indicator-bot` |
| Docker container | `indicator-bot` |
| Port | `5001` |
| Panel | http://164.92.163.222:5001/ |
| Health | http://164.92.163.222:5001/health |
| XRDP (opsiyonel) | port `3389` · XFCE |

---

## 2. SSH anahtarı

### Dosya yolları (Windows)

| | |
|---|---|
| Private key | `C:\Users\aymuh\.ssh\id_ed25519_indicator` |
| Public key | `C:\Users\aymuh\.ssh\id_ed25519_indicator.pub` |
| Comment | `cursor-deploy-indicator-bot` |

### Public key (authorized_keys’e eklenen)

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAID1e3GdhNCuY//FHO416UQcMqPkHd++7K4GjDyj0tnTC cursor-deploy-indicator-bot
```

### Private key (`id_ed25519_indicator`) — birebir kopyala

Dosya adı: `id_ed25519_indicator` (uzantısız), `C:\Users\<USER>\.ssh\` altına koy.

```
-----BEGIN OPENSSH PRIVATE KEY-----
b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQAAAAAAAAABAAAAMwAAAAtzc2gtZW
QyNTUxOQAAACA9XtxnYTQrmP/xRzuNelEHDKj5B3fvuyuBow8o9LZ0wgAAAKBMsV2pTLFd
qQAAAAtzc2gtZWQyNTUxOQAAACA9XtxnYTQrmP/xRzuNelEHDKj5B3fvuyuBow8o9LZ0wg
AAAEBMKWZFL+CyV8jBZTlpuP5fMGIXtdhDguDp5PoVou0DgT1e3GdhNCuY//FHO416UQcM
qPkHd++7K4GjDyj0tnTCAAAAG2N1cnNvci1kZXBsb3ktaW5kaWNhdG9yLWJvdAEC
-----END OPENSSH PRIVATE KEY-----
```

### Bağlanma

```powershell
ssh -i $env:USERPROFILE\.ssh\id_ed25519_indicator root@164.92.163.222
```

### `~/.ssh/config` (opsiyonel)

```
Host indicator-do
    HostName 164.92.163.222
    User root
    IdentityFile ~/.ssh/id_ed25519_indicator
    IdentitiesOnly yes
```

Sonra: `ssh indicator-do`

### Yeni PC’ye key taşıma

1. Eski PC’den kopyala:
   - `id_ed25519_indicator`
   - `id_ed25519_indicator.pub`
2. Hedef: `C:\Users\<USER>\.ssh\`
3. Windows’ta private key izinleri sıkı olsun (yalnızca sen okuyabil).
4. Test: `ssh -i ... root@164.92.163.222`

Sunucuya yeni public key eklemek:

```bash
mkdir -p /root/.ssh
echo "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAID1e3GdhNCuY//FHO416UQcMqPkHd++7K4GjDyj0tnTC cursor-deploy-indicator-bot" >> /root/.ssh/authorized_keys
chmod 600 /root/.ssh/authorized_keys
```

---

## 3. Token / kimlik bilgileri (canlı)

| Değişken | Değer |
|----------|--------|
| `WEBHOOK_TOKEN` | `Mx_ARw0oKmrW-QZAjNk1F68UFHUAipDRYyWSt8Hvky8` |
| `FUND_WORKER_TOKEN` | `HnKbNfFhQjhWp0LZreFj8OaXydy98MmM` |
| `SECRET_KEY` | `a819bf36833eef777d348f4b7bba7d6509844d22120d276456207da543ca2d32` |
| `FUND_WORKER_SERVER` | `http://164.92.163.222:5001` |
| `BREAKOUT_MODE` | `remote` |
| `BREAKOUT_WALLET_ID` | `WH56-GH39-NCB8-HF3U` |
| `BREAKOUT_EMAIL` | `aldnn.ay@gmail.com` |
| `BREAKOUT_IMAP_HOST` | `imap.gmail.com` |
| `BREAKOUT_IMAP_PORT` | `993` |
| `BREAKOUT_IMAP_PASSWORD` | `kkfrkehqlzwiitkk` (Gmail uygulama şifresi) |
| `BINANCE_API_KEY` | `y3WfoZFblkGjXvtp45C69NZLB6UoqiQAYEL23NRFDSsuRj0uPV2QmboW7B6s1vlP` |
| `BINANCE_API_SECRET` | `hzaJ7hA27dnUBXKzrPI8CTAD3jTOJgLmLEvbhGVWlVo8wks8F6kacAFzaGdJ87Hc` |
| `TELEGRAM_BOT_TOKEN` | `8711599856:AAGJ0hkEW4igarY2WHHqPrh_82DuOLy-iQ4` |
| `TELEGRAM_CHAT_ID` | `-1004345983902` |
| `NGROK_AUTHTOKEN` | `3BbxUzQwmSbx3O3IYQmVK8CrjMo_4KuDnSR8fwavYkkGD9AG9` |
| `NGROK_DOMAIN` | `uninscribed-emerie-noncouperative.ngrok-free.dev` |

---

## 4. PC worker `.env` (Playwright)

Yeni PC’de proje kökünde `.env`:

```env
PORT=5001
WEBHOOK_TOKEN=Mx_ARw0oKmrW-QZAjNk1F68UFHUAipDRYyWSt8Hvky8
SECRET_KEY=a819bf36833eef777d348f4b7bba7d6509844d22120d276456207da543ca2d32

ENABLE_BINANCE=false
TRADE_MODE=futures
DB_PATH=./data/indicator_bot.db

BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=WH56-GH39-NCB8-HF3U
BREAKOUT_PLAYWRIGHT_HEADLESS=false
BREAKOUT_WATCH_HEADLESS=false

FUND_WORKER_SERVER=http://164.92.163.222:5001
FUND_WORKER_TOKEN=HnKbNfFhQjhWp0LZreFj8OaXydy98MmM

BREAKOUT_EMAIL=aldnn.ay@gmail.com
BREAKOUT_IMAP_HOST=imap.gmail.com
BREAKOUT_IMAP_PORT=993
BREAKOUT_IMAP_PASSWORD=kkfrkehqlzwiitkk
```

Worker başlat:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r requirements-breakout.txt
playwright install chromium
python scripts/breakout_session_login.py --imap-auto
python scripts/fund_local_worker.py
```

Oturum dosyası: `data/breakout_storage_state.json` (eski PC’den kopyalanabilir).

---

## 5. Sunucu `.env` (kritik satırlar)

Sunucu: `/root/indicator-bot/.env`

```env
PORT=5001
WEBHOOK_TOKEN=Mx_ARw0oKmrW-QZAjNk1F68UFHUAipDRYyWSt8Hvky8
ENABLE_BINANCE=true
BINANCE_API_KEY=y3WfoZFblkGjXvtp45C69NZLB6UoqiQAYEL23NRFDSsuRj0uPV2QmboW7B6s1vlP
BINANCE_API_SECRET=hzaJ7hA27dnUBXKzrPI8CTAD3jTOJgLmLEvbhGVWlVo8wks8F6kacAFzaGdJ87Hc
TRADE_MODE=futures
FUTURES_BASE_URL=https://fapi.binance.com
DB_PATH=./data/indicator_bot.db
SECRET_KEY=a819bf36833eef777d348f4b7bba7d6509844d22120d276456207da543ca2d32

TELEGRAM_BOT_TOKEN=8711599856:AAGJ0hkEW4igarY2WHHqPrh_82DuOLy-iQ4
TELEGRAM_CHAT_ID=-1004345983902

BREAKOUT_MODE=remote
BREAKOUT_WALLET_ID=WH56-GH39-NCB8-HF3U
FUND_WORKER_TOKEN=HnKbNfFhQjhWp0LZreFj8OaXydy98MmM
BREAKOUT_EMAIL=aldnn.ay@gmail.com
BREAKOUT_IMAP_PASSWORD=kkfrkehqlzwiitkk
```

Güncelleme:

```bash
ssh -i ~/.ssh/id_ed25519_indicator root@164.92.163.222
nano /root/indicator-bot/.env
docker restart indicator-bot
```

---

## 6. Docker (sunucuda)

```bash
cd /root/indicator-bot
docker compose up -d --build
docker compose logs -f
curl -s http://127.0.0.1:5001/health
```

---

## 7. Hızlı dosya deploy

`scripts/deploy_to_server.sh` — değişen dosyaları container’a kopyalar + restart + (opsiyonel) fund import.

### Windows PowerShell — tipik akış

```powershell
$KEY = "$env:USERPROFILE\.ssh\id_ed25519_indicator"
$BASE = "c:\Users\aymuh\OneDrive\Belgeler\GitHub\indicator-bot"

# Örnek: tek dosya
scp -i $KEY "$BASE\indicator_bot\delivery\http\static\index.html" `
  root@164.92.163.222:/root/indicator-bot/indicator_bot/delivery/http/static/index.html

# Sunucuda deploy script
ssh -i $KEY root@164.92.163.222 "sed -i 's/\r$//' /root/indicator-bot/scripts/deploy_to_server.sh; cd /root/indicator-bot && bash scripts/deploy_to_server.sh"
```

### Manuel docker cp

```powershell
ssh -i $KEY root@164.92.163.222 "docker cp /root/indicator-bot/indicator_bot/delivery/http/static/index.html indicator-bot:/app/indicator_bot/delivery/http/static/index.html && docker restart indicator-bot"
```

---

## 8. Breakout geçmiş import

```bash
docker exec -e PYTHONPATH=/app -w /app indicator-bot \
  python scripts/import_fund_breakout_canonical.py --db /app/data/indicator_bot.db --replace
```

Kaynak JSON: `data/fund_breakout_trades.json`

---

## 9. Webhook (TradingView)

```
https://uninscribed-emerie-noncouperative.ngrok-free.dev/webhook?token=Mx_ARw0oKmrW-QZAjNk1F68UFHUAipDRYyWSt8Hvky8
```

veya doğrudan:

```
http://164.92.163.222:5001/webhook?token=Mx_ARw0oKmrW-QZAjNk1F68UFHUAipDRYyWSt8Hvky8
```

---

## 10. Worker sunucuya taşıma (gelecek)

Residential proxy alındığında:

1. `.env` → `BREAKOUT_PROXY_URL=...`
2. Sunucuda `playwright install chromium`
3. `fund_local_worker.py` → systemd
4. PC worker’ı kapat (tek worker)

Şimdilik worker **PC’de** kalmalı (Cloudflare).
