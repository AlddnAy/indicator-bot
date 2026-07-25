import json
from pathlib import Path
p = Path("/root/indicator-bot/data/runtime_config.json")
d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
d["fund_panel_since"] = "2026-07-21"
p.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print("runtime_config fund_panel_since OK")
