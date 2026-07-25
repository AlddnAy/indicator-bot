#!/bin/bash
set -euo pipefail
APP=/root/indicator-bot
FILES=(
  indicator_bot/infrastructure/fund/email_inbox.py
  indicator_bot/infrastructure/fund/live_cache.py
  indicator_bot/infrastructure/fund/playwright_terminal.py
  indicator_bot/infrastructure/fund/tpsl_ui.py
  indicator_bot/infrastructure/binance_futures/position.py
  indicator_bot/infrastructure/fund/session_watch.py
  indicator_bot/infrastructure/fund/symbol_allowlist.py
  indicator_bot/infrastructure/fund/open_sync.py
  indicator_bot/infrastructure/fund/playwright_orders.py
  indicator_bot/infrastructure/persistence/position_repo.py
  indicator_bot/infrastructure/runtime_config.py
  indicator_bot/infrastructure/position_tracker/tracker.py
  indicator_bot/delivery/http/static/index.html
  indicator_bot/delivery/http/routes.py
  scripts/breakout_session_login.py
  scripts/fund_local_worker.py
  scripts/import_fund_breakout_canonical.py
)
cd "$APP"
for f in "${FILES[@]}"; do
  docker cp "$APP/$f" "indicator-bot:/app/$f"
done
docker restart indicator-bot
sleep 8
curl -sf http://127.0.0.1:5001/health && echo
docker exec indicator-bot grep -c login_imap_email_confirm_flow /app/indicator_bot/infrastructure/fund/playwright_terminal.py
echo DEPLOY_CONTAINER_OK
