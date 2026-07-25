def set_position_tpsl_via_playwright(
    settings: Any,
    *,
    symbol: str,
    stop: float | None = None,
    tp: float | None = None,
) -> dict[str, Any]:
    """
    Acik pozisyon satirinda TP/SL 'Ekle' -> fiyat yaz -> Onayla.
    Returns: {ok, stop_set, tp_set, note}
    """
    from playwright.sync_api import sync_playwright

    from indicator_bot.infrastructure.fund.playwright_terminal import (
        confirm_order_dialog,
        default_paths,
        dismiss_blocking_overlays,
        ensure_dirs,
        launch_browser,
        save_storage,
        select_symbol,
        shot,
        storage_exists,
    )

    if stop is None and tp is None:
        raise ValueError("stop veya tp gerekli")

    data_dir = _data_dir(settings)
    paths = default_paths(data_dir)
    ensure_dirs(paths)
    if not storage_exists(paths["storage"]):
        raise RuntimeError("Breakout storage yok")

    needle = (
        (symbol or "")
        .upper()
        .replace(".P", "")
        .replace("USDT", "")
        .replace("USD", "")
        .strip()
    )
    out: dict[str, Any] = {
        "ok": False,
        "stop_set": False,
        "tp_set": False,
        "symbol": symbol,
        "note": "",
    }

    def _open_positions_tab(trade: Any) -> None:
        for name in ("Pozisyonlar", "Positions"):
            tab = trade.get_by_role("tab", name=re.compile(name, re.I))
            if tab.count() == 0:
                tab = trade.get_by_text(re.compile(rf"^{name}", re.I))
            if tab.count() > 0:
                try:
                    tab.first.click(timeout=3000)
                    trade.wait_for_timeout(500)
                    return
                except Exception:  # noqa: BLE001
                    continue

    def _click_add_near(trade: Any, kind: str) -> bool:
        kind_l = kind.lower()
        if kind_l == "stop":
            pats = [
                r"Stop[- ]?loss.*Ekle",
                r"Add stop",
                r"SL.*Ekle",
                r"Stop[- ]?Loss",
            ]
        else:
            pats = [
                r"Take[- ]?profit.*Ekle",
                r"Add take",
                r"TP.*Ekle",
                r"Take[- ]?Profit",
            ]
        for pat in pats:
            btn = trade.get_by_role("button", name=re.compile(pat, re.I))
            if btn.count() > 0:
                try:
                    btn.first.click(timeout=3000)
                    trade.wait_for_timeout(400)
                    return True
                except Exception:  # noqa: BLE001
                    pass
            txt = trade.get_by_text(re.compile(pat, re.I))
            if txt.count() > 0:
                try:
                    txt.first.click(timeout=3000)
                    trade.wait_for_timeout(400)
                    return True
                except Exception:  # noqa: BLE001
                    pass

        row = trade.get_by_text(re.compile(rf"\b{re.escape(needle)}\b", re.I))
        scope = row.first if row.count() > 0 else trade
        for label in ("Ekle", "Add"):
            try:
                b = scope.get_by_role("button", name=re.compile(rf"^{label}$", re.I))
                if b.count() == 0:
                    b = scope.get_by_text(label, exact=True)
                if b.count() > 0:
                    idx = 0 if kind_l == "stop" else min(1, b.count() - 1)
                    b.nth(idx).click(timeout=3000)
                    trade.wait_for_timeout(400)
                    return True
            except Exception:  # noqa: BLE001
                continue
        try:
            b = trade.get_by_role("button", name=re.compile(r"^Ekle$|^Add$", re.I))
            if b.count() > 0:
                idx = 0 if kind_l == "stop" else min(1, b.count() - 1)
                b.nth(idx).click(timeout=3000)
                trade.wait_for_timeout(400)
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _fill_price_and_confirm(trade: Any, price: float) -> bool:
        price_s = _fmt_num(price)
        dismiss_blocking_overlays(trade)
        dlg = trade.locator(
            "[role='dialog'], [class*='modal' i], [class*='Dialog' i], "
            "[data-portaled-element='true']"
        )
        root = dlg.last if dlg.count() > 0 else trade
        filled = False
        for lab in (
            "Fiyat",
            "Price",
            "Trigger",
            "Tetik",
            "Stop",
            "Take profit",
        ):
            try:
                inp = root.locator(
                    f'xpath=.//*[contains(normalize-space(.), "{lab}")]'
                    f"/following::input[1]"
                )
                if inp.count() > 0 and inp.first.is_visible():
                    inp.first.fill("")
                    inp.first.fill(price_s)
                    filled = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not filled:
            inputs = root.locator('input[type="text"], input[type="number"]')
            for i in range(min(inputs.count(), 4)):
                try:
                    el = inputs.nth(i)
                    if not el.is_visible():
                        continue
                    el.fill("")
                    el.fill(price_s)
                    filled = True
                    break
                except Exception:  # noqa: BLE001
                    continue
        if not filled:
            return False
        if confirm_order_dialog(trade, skip_future=True):
            return True
        for name in ("Onayla", "Confirm", "Kaydet", "Save", "Ekle", "Add"):
            btn = trade.get_by_role("button", name=re.compile(rf"^{name}$", re.I))
            if btn.count() > 0:
                try:
                    btn.first.click(force=True)
                    trade.wait_for_timeout(800)
                    return True
                except Exception:  # noqa: BLE001
                    continue
        return False

    with _LOCK:
        with sync_playwright() as p:
            browser, context, page = launch_browser(
                p,
                headless=_headless(settings),
                storage_path=paths["storage"],
                settings=settings,
            )
            try:
                trade = _open_trade_page(
                    page, context, settings, symbol, paths["shots"]
                )
                dismiss_blocking_overlays(trade)
                select_symbol(trade, symbol)
                dismiss_blocking_overlays(trade)
                _open_positions_tab(trade)
                shot(trade, paths["shots"], f"tpsl_01_{needle}")

                if stop is not None:
                    if _click_add_near(trade, "stop"):
                        out["stop_set"] = _fill_price_and_confirm(trade, float(stop))
                    else:
                        out["note"] += "stop Ekle bulunamadi; "
                    shot(trade, paths["shots"], f"tpsl_stop_{needle}")

                if tp is not None:
                    dismiss_blocking_overlays(trade)
                    if _click_add_near(trade, "tp"):
                        out["tp_set"] = _fill_price_and_confirm(trade, float(tp))
                    else:
                        out["note"] += "tp Ekle bulunamadi; "
                    shot(trade, paths["shots"], f"tpsl_tp_{needle}")

                save_storage(context, paths["storage"])
                out["ok"] = bool(out["stop_set"] or out["tp_set"])
                if not out["ok"] and not out["note"]:
                    out["note"] = "TP/SL UI tiklanamadi"
                logger.info("TP/SL set %s -> %s", symbol, out)
                return out
            except Exception:
                try:
                    shot(page, paths["shots"], f"tpsl_err_{needle}")
                except Exception:  # noqa: BLE001
                    pass
                raise
            finally:
                browser.close()
