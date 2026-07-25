from pathlib import Path

p = Path(
    r"C:\Users\aymuh\OneDrive\Belgeler\GitHub\indicator-bot"
    r"\indicator_bot\infrastructure\fund\playwright_orders.py"
)
text = p.read_text(encoding="utf-8")
marker = "\ndef _try_set_market(page: Any) -> None:"
if "def set_position_tpsl_via_playwright" in text:
    print("already present")
    raise SystemExit(0)
if marker not in text:
    raise SystemExit("marker not found")

fn = Path(__file__).with_name("_tpsl_fn_snippet.py").read_text(encoding="utf-8")
p.write_text(text.replace(marker, "\n" + fn + marker, 1), encoding="utf-8")
print("inserted ok")
