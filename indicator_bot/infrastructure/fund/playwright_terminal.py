"""
Breakout Terminal — Playwright oturum yardımcıları (Faz 34a).

Resmi API yok; emir UI üzerinden. Bu modül:
  - headed/headless tarayıcı
  - storage_state kaydet/yükle
  - dashboard'da "Open Terminal" bekle / tıkla
  - screenshot al

Gerçek LIMIT emir (34b) ayrı fonksiyonlarda gelecek.
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

DEFAULT_PORTAL_URL = "https://portal.breakoutprop.com/sign-in"
DEFAULT_DASHBOARD_URL = "https://portal.breakoutprop.com/app/dashboard"
DEFAULT_DASHBOARD_HINT = "portal.breakoutprop.com"

# TR/EN olası buton metinleri (ekran görüntüsünde "Open Terminal").
OPEN_TERMINAL_NAMES = ("Open Terminal", "Terminali Aç", "Open terminal")


def default_paths(data_dir: str | Path = "./data") -> dict[str, Path]:
    root = Path(data_dir)
    return {
        "storage": root / "breakout_storage_state.json",
        "shots": root / "breakout_shots",
    }


def ensure_dirs(paths: dict[str, Path]) -> None:
    paths["shots"].mkdir(parents=True, exist_ok=True)
    paths["storage"].parent.mkdir(parents=True, exist_ok=True)


def shot(page: Any, shots_dir: Path, name: str) -> Path:
    """Sayfa ekran görüntüsü kaydet."""
    ensure_dirs({"shots": shots_dir, "storage": shots_dir})
    path = shots_dir / f"{int(time.time())}_{name}.png"
    page.screenshot(path=str(path), full_page=False)
    logger.info("Breakout screenshot: %s", path)
    return path


def storage_exists(storage_path: Path) -> bool:
    return storage_path.is_file() and storage_path.stat().st_size > 50


def parse_proxy_url(raw: str | None) -> dict[str, str] | None:
    """
    BREAKOUT_PROXY_URL → Playwright proxy dict.

    Desteklenen örnekler:
      http://user:pass@host:8080
      https://host:443
      socks5://user:pass@host:1080
    """
    url = (raw or "").strip()
    if not url:
        return None
    # scheme yoksa http varsay
    if "://" not in url:
        url = "http://" + url
    parsed = urlparse(url)
    if not parsed.hostname:
        raise ValueError(f"Geçersiz BREAKOUT_PROXY_URL (host yok): {raw!r}")
    scheme = (parsed.scheme or "http").lower()
    if scheme not in ("http", "https", "socks5", "socks5h"):
        raise ValueError(
            f"BREAKOUT_PROXY_URL scheme desteklenmiyor: {scheme} "
            "(http|https|socks5|socks5h)"
        )
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme in ("http",) else 1080
    server = f"{scheme}://{parsed.hostname}:{port}"
    out: dict[str, str] = {"server": server}
    if parsed.username:
        out["username"] = unquote(parsed.username)
    if parsed.password is not None:
        out["password"] = unquote(parsed.password)
    return out


def resolve_playwright_proxy(
    settings: Any | None = None,
    *,
    proxy: dict[str, str] | None = None,
    proxy_url: str | None = None,
) -> dict[str, str] | None:
    """proxy arg > proxy_url arg > settings.breakout_proxy_url > env."""
    if proxy:
        return proxy
    raw = proxy_url
    if not raw and settings is not None:
        raw = getattr(settings, "breakout_proxy_url", None)
    if not raw:
        raw = os.environ.get("BREAKOUT_PROXY_URL", "").strip() or None
    return parse_proxy_url(raw)


def launch_browser(
    playwright: Any,
    *,
    headless: bool = False,
    storage_path: Path | None = None,
    proxy: dict[str, str] | None = None,
    proxy_url: str | None = None,
    settings: Any | None = None,
):
    """
    Chromium context aç (Cloudflare / bot tespitini azaltacak ayarlar).
    storage_path varsa önceki oturumu yükle.
    Residential proxy: BREAKOUT_PROXY_URL veya proxy=/proxy_url=.
    Returns: (browser, context, page)
    """
    # headless=True eski otomasyon imzasını güçlü verir; "new" daha az şüpheli.
    launch_kwargs: dict[str, Any] = {
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--disable-dev-shm-usage",
            "--no-sandbox",
            "--disable-infobars",
        ],
    }
    if headless:
        launch_kwargs["headless"] = True
        launch_kwargs["args"].append("--headless=new")
    else:
        launch_kwargs["headless"] = False

    proxy_cfg = resolve_playwright_proxy(
        settings, proxy=proxy, proxy_url=proxy_url
    )
    if proxy_cfg:
        launch_kwargs["proxy"] = proxy_cfg
        logger.info("Playwright proxy: %s", proxy_cfg.get("server"))

    last_launch_err: Exception | None = None
    browser = None
    for channel in ("chrome", None):
        try:
            kw = dict(launch_kwargs)
            if channel:
                kw["channel"] = channel
            browser = playwright.chromium.launch(**kw)
            break
        except Exception as exc:  # noqa: BLE001
            last_launch_err = exc
    if browser is None:
        raise last_launch_err or RuntimeError("Chromium başlatılamadı")
    kwargs: dict[str, Any] = {
        "viewport": {"width": 1400, "height": 900},
        "locale": "tr-TR",
        "timezone_id": "Europe/Istanbul",
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "color_scheme": "dark",
    }
    # Context-level proxy Playwright'ta launch'ta verilir; ekstra gerekmez.
    if storage_path and storage_exists(storage_path):
        kwargs["storage_state"] = str(storage_path)
        logger.info("Breakout storage yüklendi: %s", storage_path)
    context = browser.new_context(**kwargs)
    context.add_init_script(
        """
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        window.chrome = { runtime: {} };
        """
    )
    page = context.new_page()
    return browser, context, page


def launch_persistent_watch_context(
    playwright: Any,
    profile_dir: Path,
    *,
    headless: bool = False,
    storage_path: Path | None = None,
    settings: Any | None = None,
):
    """
    Canlı sync için kalıcı Chrome profili — tarayıcı kapanmaz, CF cookie'leri kalır.
    Returns: (playwright_instance, context, page) — caller browser.close() yapmamalı.
    """
    profile_dir.mkdir(parents=True, exist_ok=True)
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-dev-shm-usage",
        "--no-sandbox",
        "--disable-infobars",
    ]
    if headless:
        args.append("--headless=new")

    proxy_cfg = resolve_playwright_proxy(settings)
    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": headless,
        "args": args,
        "viewport": {"width": 1400, "height": 900},
        "locale": "tr-TR",
        "timezone_id": "Europe/Istanbul",
        "user_agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
        ),
        "color_scheme": "dark",
    }
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
        logger.info("Playwright watch proxy: %s", proxy_cfg.get("server"))

    last_err: Exception | None = None
    for channel in ("chrome", None):
        try:
            launch_kw = dict(kwargs)
            if channel:
                launch_kw["channel"] = channel
            context = playwright.chromium.launch_persistent_context(**launch_kw)
            context.add_init_script(
                """
                Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
                window.chrome = { runtime: {} };
                """
            )
            if storage_path and storage_exists(storage_path):
                try:
                    import json

                    state = json.loads(storage_path.read_text(encoding="utf-8"))
                    cookies = state.get("cookies") or []
                    if cookies:
                        context.add_cookies(cookies)
                except Exception as exc:  # noqa: BLE001
                    logger.debug("storage cookie import: %s", exc)
            page = context.pages[0] if context.pages else context.new_page()
            logger.info(
                "Breakout watch oturumu (%s, %s)",
                "headless" if headless else "headed",
                channel or "chromium",
            )
            return context, page
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            logger.debug("launch_persistent channel=%s: %s", channel, exc)
    if last_err is not None:
        raise last_err
    raise RuntimeError("Breakout watch context açılamadı")


def page_looks_like_cloudflare(page: Any) -> bool:
    try:
        body = (page.inner_text("body") or "").lower()
        title = (page.title() or "").lower()
    except Exception:  # noqa: BLE001
        return False
    hints = (
        "cloudflare",
        "güvenlik doğrulaması",
        "just a moment",
        "checking your browser",
        "attention required",
        "cf-browser-verification",
        "ray id",
        "botlara karşı",
    )
    blob = body + " " + title
    return any(h in blob for h in hints)


def wait_through_cloudflare(page: Any, *, timeout_ms: int = 90_000) -> None:
    """
    Cloudflare ara sayfası varsa geçmesini bekle.
    Geçmezse TimeoutError — genelde datacenter IP / headless engeli.
    """
    if not page_looks_like_cloudflare(page):
        return
    logger.warning("Cloudflare doğrulama sayfası görüldü — bekleniyor…")
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        page.wait_for_timeout(1500)
        if not page_looks_like_cloudflare(page):
            logger.info("Cloudflare geçildi")
            page.wait_for_timeout(1000)
            return
        # Bazen challenge bitince URL aynı kalır ama spinner kaybolur
        if page_looks_like_terminal(page) or page_looks_like_dashboard(page):
            logger.info("Cloudflare sonrası UI görüldü")
            return
    proxy_hint = (
        "BREAKOUT_PROXY_URL residential proxy ayarla"
        if not resolve_playwright_proxy()
        else "proxy çalışıyor mu / IP residential mi kontrol et"
    )
    raise TimeoutError(
        "Cloudflare bot koruması geçilemedi. "
        f"Trade sayfası açılmıyor — {proxy_hint}. "
        "Oturum tazele: python scripts/breakout_session_login.py --imap-auto"
    )


def save_storage(context: Any, storage_path: Path) -> Path:
    ensure_dirs({"storage": storage_path, "shots": storage_path.parent / "breakout_shots"})
    context.storage_state(path=str(storage_path))
    logger.info("Breakout storage kaydedildi: %s", storage_path)
    return storage_path


def page_looks_like_sign_in(page: Any) -> bool:
    """Sign-in / login sayfası (dashboard ile karışmasın)."""
    try:
        url = (page.url or "").lower()
    except Exception:  # noqa: BLE001
        return False
    if any(x in url for x in ("sign-in", "/login", "sign_in")):
        return True
    if page_looks_like_email_confirm(page):
        return False
    try:
        if _portal_email_input_visible(page):
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def page_looks_like_dashboard(page: Any) -> bool:
    """Dashboard sinyalleri (sign-in sayfasındaki 'ACTIVE' vb. metinlere düşme)."""
    if page_looks_like_sign_in(page):
        return False
    try:
        url = (page.url or "").lower()
        if "sign-in" in url or "/login" in url:
            return False
    except Exception:  # noqa: BLE001
        pass
    hints = (
        "Open Terminal",
        "Terminali Aç",
        "Welcome Back",
        "New Evaluation",
        "Goals Overview",
        "Account Balance",
        "Turbo Eval",
    )
    for h in hints:
        try:
            loc = page.get_by_text(h, exact=False)
            if loc.count() > 0 and loc.first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def page_looks_like_terminal(page: Any) -> bool:
    """Terminal emir formu sinyalleri."""
    for label in ("Limit", "Al", "Sat", "Buy", "Sell", "Uzun", "Miktar", "Emir formu"):
        try:
            loc = page.get_by_text(label, exact=True)
            if loc.count() > 0 and loc.first.is_visible():
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def wait_for_login_success(
    page: Any, *, timeout_ms: int = 600_000, context: Any | None = None
) -> str:
    """
    Mail doğrulaması sonrası: dashboard VEYA terminal görünene kadar bekle.
    Auth popup sekmeleri otomatik kapatılır.

    Returns: "dashboard" | "terminal"
    """
    ctx = context or page.context
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        dismiss_auth_popup_pages(ctx, keep_page=None)

        candidates = list(ctx.pages) if ctx.pages else [page]
        for p in candidates:
            try:
                if p.is_closed():
                    continue
                if page_looks_like_auth_popup(p):
                    continue
                if page_looks_like_sign_in(p):
                    continue
                if page_looks_like_terminal(p):
                    logger.info("Login OK — Terminal UI görüldü (%s)", p.url or "")
                    try:
                        p.bring_to_front()
                    except Exception:  # noqa: BLE001
                        pass
                    return "terminal"
                if page_looks_like_dashboard(p):
                    logger.info("Login OK — Dashboard görüldü (%s)", p.url or "")
                    try:
                        p.bring_to_front()
                    except Exception:  # noqa: BLE001
                        pass
                    return "dashboard"
                for name in OPEN_TERMINAL_NAMES:
                    btn = p.get_by_role("button", name=re.compile(name, re.I))
                    if btn.count() > 0 and btn.first.is_visible():
                        logger.info("Login OK — Open Terminal butonu")
                        try:
                            p.bring_to_front()
                        except Exception:  # noqa: BLE001
                            pass
                        return "dashboard"
                    link = p.get_by_role("link", name=re.compile(name, re.I))
                    if link.count() > 0 and link.first.is_visible():
                        try:
                            p.bring_to_front()
                        except Exception:  # noqa: BLE001
                            pass
                        return "dashboard"
            except Exception:  # noqa: BLE001
                continue
        try:
            page.wait_for_timeout(1000)
        except Exception:  # noqa: BLE001
            time.sleep(1.0)
    raise TimeoutError(
        "Giriş tamamlanmadı — dashboard/terminal görünmedi. "
        "Mail linkine tıkladın mı? Screenshot klasörüne bak."
    )


def wait_for_open_terminal(page: Any, *, timeout_ms: int = 600_000) -> None:
    """
    Kullanıcı mail linkini tıklayana kadar 'Open Terminal' / dashboard bekle.
    (Geriye uyumluluk — içeride wait_for_login_success kullanır.)
    """
    state = wait_for_login_success(page, timeout_ms=timeout_ms)
    if state == "terminal":
        return
    # Dashboard: Open Terminal görünür olmalı (veya zaten tıklanmış)
    last_err: Exception | None = None
    for name in OPEN_TERMINAL_NAMES:
        try:
            page.get_by_role("button", name=re.compile(name, re.I)).first.wait_for(
                state="visible", timeout=5_000
            )
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        try:
            page.get_by_text(name, exact=False).first.wait_for(
                state="visible", timeout=3_000
            )
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    if page_looks_like_dashboard(page):
        return
    raise TimeoutError(
        "Open Terminal görünmedi — mail linkine tıkladın mı / dashboard'da mısın?"
    ) from last_err


def click_open_terminal(page: Any, context: Any | None = None) -> Any:
    """
    Dashboard'daki Open Terminal'e tıkla.
    Breakout yeni sekme açar (trade.breakoutprop.com) — o sekmeyi döndür.

    Buton bazen <button> değil; div/span — birden fazla selector dene.
    """
    ctx = context or page.context

    def _find_open_terminal():
        selectors = [
            lambda: page.get_by_role("button", name=re.compile(r"Open\s*Terminal", re.I)),
            lambda: page.get_by_role("link", name=re.compile(r"Open\s*Terminal", re.I)),
            lambda: page.locator("text=Open Terminal"),
            lambda: page.get_by_text("Open Terminal", exact=True),
            lambda: page.get_by_text(re.compile(r"Open\s*Terminal", re.I)),
            lambda: page.locator("xpath=//*[contains(normalize-space(.), 'Open Terminal')]"),
            lambda: page.locator("xpath=//*[contains(normalize-space(.), 'Terminali Aç')]"),
        ]
        for make in selectors:
            try:
                loc = make()
                if loc.count() > 0:
                    # Görünür olanı tercih et
                    for i in range(min(loc.count(), 5)):
                        el = loc.nth(i)
                        try:
                            if el.is_visible():
                                return el
                        except Exception:  # noqa: BLE001
                            continue
                    return loc.first
            except Exception:  # noqa: BLE001
                continue
        return None

    locator = _find_open_terminal()
    if locator is None:
        # Yedek: Wallet ID'den trade URL'si
        trade = _goto_trade_from_wallet_id(page, ctx)
        if trade is not None:
            return trade
        raise RuntimeError("Open Terminal butonu bulunamadı.")

    try:
        with ctx.expect_page(timeout=15_000) as new_page_info:
            locator.click(force=True)
        target = new_page_info.value
        target.wait_for_load_state("domcontentloaded")
        logger.info("Open Terminal → yeni sekme: %s", target.url)
        return target
    except Exception:  # noqa: BLE001
        try:
            locator.click(force=True)
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(2500)
        if len(ctx.pages) > 1:
            target = ctx.pages[-1]
            target.bring_to_front()
            logger.info("Open Terminal → son sekme: %s", target.url)
            return target
        # Hâlâ dashboard'daysak wallet URL dene
        trade = _goto_trade_from_wallet_id(page, ctx)
        if trade is not None:
            return trade
        logger.info("Open Terminal → aynı sekme")
        return page


_WALLET_ID_RE = re.compile(
    r"\b([A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4}-[A-Z0-9]{4})\b"
)
_WALLET_ID_COMPACT_RE = re.compile(r"\b(W[A-Z0-9]{15})\b")


def _normalize_wallet_id(raw: str) -> str:
    s = re.sub(r"[^A-Z0-9]", "", (raw or "").upper())
    if len(s) == 16:
        return f"{s[0:4]}-{s[4:8]}-{s[8:12]}-{s[12:16]}"
    return (raw or "").strip()


def extract_wallet_id_from_page(page: Any) -> str | None:
    try:
        body = page.inner_text("body") or ""
    except Exception:  # noqa: BLE001
        body = ""
    m = _WALLET_ID_RE.search(body)
    if m:
        return m.group(1)
    compact = re.sub(r"[^A-Z0-9]", "", body.upper())
    m2 = re.search(r"(W[A-Z0-9]{15})", compact)
    if m2:
        return _normalize_wallet_id(m2.group(1))
    try:
        html = page.content() or ""
        m = _WALLET_ID_RE.search(html)
        if m:
            return m.group(1)
        compact_h = re.sub(r"[^A-Z0-9]", "", html.upper())
        m3 = re.search(r"(W[A-Z0-9]{15})", compact_h)
        if m3:
            return _normalize_wallet_id(m3.group(1))
    except Exception:  # noqa: BLE001
        pass
    return None


def dismiss_session_failed(page: Any) -> bool:
    for text in (
        "Session Failed. Click To Retry.",
        "Session Failed",
        "Click To Retry",
    ):
        loc = page.get_by_text(text, exact=False)
        if loc.count() > 0:
            try:
                loc.first.click(force=True)
                logger.info("Session Failed → Retry tıklandı")
                page.wait_for_timeout(3500)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def dismiss_cookie_consent(page: Any) -> bool:
    """Breakout portal cookie banner — emir/giriş formunu engellemesin."""
    for name in (
        "Accept All Cookies",
        "Accept all cookies",
        "Accept All",
        "Tümünü Kabul Et",
        "Tüm çerezleri kabul et",
        "Kabul Et",
        "Accept",
    ):
        try:
            btn = page.get_by_role("button", name=re.compile(re.escape(name), re.I))
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click(timeout=3000)
                page.wait_for_timeout(400)
                logger.info("Cookie banner kapatıldı: %s", name)
                return True
        except Exception:  # noqa: BLE001
            continue
    try:
        btn = page.get_by_text(re.compile(r"accept all cookies", re.I))
        if btn.count() > 0 and btn.first.is_visible():
            btn.first.click(timeout=3000)
            page.wait_for_timeout(400)
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def dismiss_blocking_overlays(page: Any, *, rounds: int = 3) -> bool:
    """
    Emir formunu engelleyen modal/overlay'i kapat.
    Job #9: bg-ds-dialogoverlay pointer events yakalıyordu → Limit tıklanamıyordu.
    """
    closed = False
    for _ in range(max(1, rounds)):
        overlay = page.locator(
            "[class*='dialogoverlay' i], [class*='DialogOverlay' i], "
            "[data-portaled-element='true'].fixed.inset-0, "
            "[data-overlay-container] [class*='dialogoverlay' i]"
        )
        try:
            if overlay.count() == 0 or not overlay.first.is_visible():
                break
        except Exception:  # noqa: BLE001
            break

        # Önce modal içindeki onay / kapat
        for pat in (
            r"^Onayla$",
            r"^Confirm$",
            r"^Tamam$",
            r"^OK$",
            r"^Kapat$",
            r"^Close$",
            r"^Anladım$",
            r"^Got it$",
            r"^Vazgeç$",
            r"^Cancel$",
        ):
            btn = page.get_by_role("button", name=re.compile(pat, re.I))
            try:
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(force=True)
                    page.wait_for_timeout(400)
                    closed = True
                    logger.info("Overlay buton kapatıldı: %s", pat)
                    break
            except Exception:  # noqa: BLE001
                continue
        else:
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(350)
                closed = True
                logger.info("Overlay Escape ile kapatılmaya çalışıldı")
            except Exception:  # noqa: BLE001
                pass

        try:
            if overlay.count() == 0 or not overlay.first.is_visible():
                break
        except Exception:  # noqa: BLE001
            break
    return closed


def wait_dashboard_ready(page: Any, *, timeout_ms: int = 90_000) -> None:
    """Open Terminal / Wallet ID / Retry sonrası içerik."""
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        dismiss_session_failed(page)
        if page.get_by_text("Open Terminal", exact=False).count() > 0:
            logger.info("Dashboard hazır: Open Terminal görünür")
            return
        if extract_wallet_id_from_page(page):
            logger.info("Dashboard hazır: Wallet ID görünür")
            return
        page.wait_for_timeout(1000)
    logger.warning("Dashboard hazır timeout — devam")


def to_trade_pair_slug(symbol: str) -> str:
    """
    Binance/TV sembol → Breakout trade URL slug.
    DOGE / DOGEUSDT / DOGEUSDT.P → doge-usd
    BTCUSDT → btc-usd
    """
    s = (symbol or "DOGE").upper().replace(".P", "").replace(":", "").strip()
    if s.endswith("USDT"):
        s = s[:-4]
    elif s.endswith("USD") and len(s) > 3:
        s = s[:-3]
    s = re.sub(r"[^A-Z0-9]", "", s) or "DOGE"
    return f"{s.lower()}-usd"


def trade_url_for(wallet_id: str, symbol: str = "DOGE") -> str:
    wallet = _normalize_wallet_id(wallet_id)
    slug = to_trade_pair_slug(symbol)
    return f"https://trade.breakoutprop.com/app/account/{wallet}/trade/{slug}"


def _wallet_from_trade_url(url: str) -> str | None:
    m = re.search(r"/app/account/([^/]+)/trade/", url or "", re.I)
    if not m:
        return None
    return _normalize_wallet_id(m.group(1))


def _goto_trade_from_wallet_id(
    page: Any,
    context: Any,
    wallet_id: str | None = None,
    *,
    symbol: str = "DOGE",
) -> Any | None:
    import os

    wallet = wallet_id or extract_wallet_id_from_page(page)
    if not wallet:
        env_w = (os.environ.get("BREAKOUT_WALLET_ID") or "").strip()
        if env_w:
            wallet = _normalize_wallet_id(env_w)
    if not wallet:
        logger.warning("Wallet ID bulunamadı — trade URL yedeği yok")
        return None
    url = trade_url_for(wallet, symbol)
    logger.info("Trade URL yedeği: %s", url)
    new_page = context.new_page()
    new_page.goto(url, wait_until="domcontentloaded")
    new_page.wait_for_timeout(2500)
    return new_page


def goto_trade_pair(page: Any, symbol: str = "DOGE") -> None:
    """
    Mevcut trade sekmesinde pair'i URL ile değiştir.
    Örn. .../trade/btc-usd → .../trade/doge-usd
    """
    import os

    url = page.url or ""
    wallet = _wallet_from_trade_url(url)
    if not wallet:
        env_w = (os.environ.get("BREAKOUT_WALLET_ID") or "").strip()
        if env_w:
            wallet = _normalize_wallet_id(env_w)
    if not wallet:
        raise RuntimeError(
            "Wallet ID yok — trade pair URL'si kurulamadı. "
            ".env'e BREAKOUT_WALLET_ID ekle."
        )
    target = trade_url_for(wallet, symbol)
    if (url or "").rstrip("/").lower() == target.rstrip("/").lower():
        logger.info("Zaten doğru pair: %s", target)
        return
    logger.info("Pair URL: %s → %s", url, target)
    page.goto(target, wait_until="domcontentloaded")
    page.wait_for_timeout(2000)
    wait_for_terminal_trade_ui(page, timeout_ms=60_000)


def wait_for_terminal_trade_ui(page: Any, *, timeout_ms: int = 120_000) -> None:
    """
    Terminal emir formu yüklendi mi?
    Önce Cloudflare varsa bekle; sonra Buy/Sell + Limit + fiyat/miktar.
    """
    wait_through_cloudflare(page, timeout_ms=min(90_000, timeout_ms))
    candidates = (
        "Al",
        "Buy",
        "Sell",
        "Sat",
        "Limit",
        "Uzun",
        "Long",
        "Short",
        "Kısa",
        "Emir formu",
        "Order form",
        "Miktar",
        "Quantity",
        "Limit price",
        "Limit fiyatı",
        "Take profit",
        "Stop loss",
        "TP/SL",
    )
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        if page_looks_like_cloudflare(page):
            wait_through_cloudflare(page, timeout_ms=30_000)
        if _page_has_order_form(page):
            logger.info("Terminal emir formu algılandı (order form)")
            return
        for label in candidates:
            try:
                loc = page.get_by_text(label, exact=False)
                if loc.count() > 0 and loc.first.is_visible():
                    logger.info("Terminal UI işareti görüldü: %s", label)
                    return
            except Exception:  # noqa: BLE001
                pass
        page.wait_for_timeout(500)
    raise TimeoutError("Terminal emir formu yüklenmedi (Buy/Sell/Limit yok).")


def _page_has_order_form(page: Any) -> bool:
    """Breakout trade sayfasında sol emir formu var mı?"""
    try:
        return bool(
            page.evaluate(
                """() => {
                  const t = (document.body && document.body.innerText) || '';
                  const hasSide = /\\b(Buy|Sell|Uzun|Kısa|Long|Short)\\b/i.test(t);
                  const hasLimit = /\\bLimit\\b/i.test(t);
                  const hasQty = /\\b(Quantity|Miktar|Amount|Size)\\b/i.test(t);
                  const hasPrice = /Limit price|Limit fiyatı|Fiyat|Price/i.test(t);
                  return hasSide && hasLimit && (hasQty || hasPrice);
                }"""
            )
        )
    except Exception:  # noqa: BLE001
        return False


def wait_for_terminal_positions_ui(page: Any, *, timeout_ms: int = 60_000) -> None:
    """
    Terminal yüklendi mi? (pozisyon taraması için)
    Emir formu (Limit/Buy) veya Pozisyonlar sekmesi yeterli — ikisi de olabilir.
    """
    from indicator_bot.infrastructure.fund.tpsl_ui import open_positions_tab

    wait_through_cloudflare(page, timeout_ms=min(60_000, timeout_ms))
    candidates = (
        "Pozisyonlar",
        "Positions",
        "Open positions",
        "Open Positions",
        "Açık pozisyon",
        "Opening price",
        "Açılış fiyatı",
        "No open positions",
        "Açık pozisyon yok",
    )
    deadline = time.time() + timeout_ms / 1000.0
    while time.time() < deadline:
        if page_looks_like_cloudflare(page):
            wait_through_cloudflare(page, timeout_ms=30_000)

        url = (page.url or "").lower()
        if "trade.breakoutprop.com" in url and (
            _page_has_order_form(page) or page_looks_like_terminal(page)
        ):
            open_positions_tab(page)
            logger.info(
                "Terminal trade sayfası hazır (emir formu — pozisyon taraması OK)"
            )
            return

        for label in candidates:
            try:
                loc = page.get_by_text(label, exact=False)
                if loc.count() > 0 and loc.first.is_visible():
                    logger.info("Terminal pozisyon UI işareti: %s", label)
                    return
            except Exception:  # noqa: BLE001
                pass

        if page_looks_like_terminal(page):
            open_positions_tab(page)
            logger.info("Terminal UI görüldü — Pozisyonlar sekmesi açıldı")
            return

        page.wait_for_timeout(500)
    raise TimeoutError(
        "Terminal pozisyonlar sekmesi yüklenmedi (Pozisyonlar/Open positions yok)."
    )


def _portal_scopes(page: Any) -> list[Any]:
    """Ana sayfa + tüm iframe'ler (Privy dahil)."""
    scopes: list[Any] = [page]
    try:
        for fr in page.frames:
            if fr is page.main_frame:
                continue
            scopes.append(fr)
    except Exception:  # noqa: BLE001
        pass
    return scopes


def _portal_email_input_visible(page: Any) -> bool:
    selectors = (
        'input[type="email"]',
        'input[name="email"]',
        'input[autocomplete="email"]',
        'input[placeholder*="mail" i]',
        'input[placeholder*="Email" i]',
        'input[id*="email" i]',
    )
    for scope in _portal_scopes(page):
        for sel in selectors:
            try:
                loc = scope.locator(sel)
                n = min(loc.count(), 6)
                for i in range(n):
                    if loc.nth(i).is_visible():
                        return True
            except Exception:  # noqa: BLE001
                continue
    try:
        tb = page.get_by_role("textbox", name=re.compile(r"e-?mail", re.I))
        if tb.count() > 0 and tb.first.is_visible():
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def wait_for_portal_login_ui(page: Any, *, timeout_ms: int = 120_000) -> None:
    """
    Privy / e-posta giriş UI yüklenene kadar bekle.
    Gerekirse Log in → Continue with email tıkla.
    """
    wait_through_cloudflare(page, timeout_ms=min(90_000, timeout_ms))
    deadline = time.time() + timeout_ms / 1000.0
    email_triggers = (
        "Continue with email",
        "Continue with Email",
        "Email",
        "E-posta",
        "Log in with email",
        "Sign in with email",
    )
    login_triggers = ("Log in", "Sign in", "Login", "Giriş yap", "Giriş")
    while time.time() < deadline:
        if _portal_email_input_visible(page):
            return
        clicked = False
        for name in email_triggers:
            try:
                btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.I))
                if btn.count() == 0:
                    btn = page.get_by_text(re.compile(rf"^{re.escape(name)}$", re.I))
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click(timeout=3000)
                    page.wait_for_timeout(800)
                    clicked = True
                    break
            except Exception:  # noqa: BLE001
                continue
        if not clicked and not _portal_email_input_visible(page):
            for name in login_triggers:
                try:
                    btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.I))
                    if btn.count() == 0:
                        btn = page.get_by_role("link", name=re.compile(rf"^{re.escape(name)}$", re.I))
                    if btn.count() > 0 and btn.first.is_visible():
                        btn.first.click(timeout=3000)
                        page.wait_for_timeout(1000)
                        break
                except Exception:  # noqa: BLE001
                    continue
        # Privy embedded iframe
        for sel in (
            'iframe[src*="privy"]',
            'iframe[title*="Privy" i]',
            'iframe[id*="privy" i]',
        ):
            try:
                fr = page.frame_locator(sel)
                inner = fr.locator('input[type="email"], input[placeholder*="mail" i]')
                if inner.count() > 0 and inner.first.is_visible():
                    return
            except Exception:  # noqa: BLE001
                continue
        page.wait_for_timeout(700)


def fill_portal_email(
    page: Any,
    email_addr: str,
    *,
    shots_dir: Path | None = None,
) -> None:
    """
    Portal sign-in: e-posta yaz + gönder.
    Cloudflare bekle + Privy iframe içi input ara.
    """
    email_addr = (email_addr or "").strip()
    if not email_addr:
        raise ValueError("breakout_email boş")

    wait_for_portal_login_ui(page, timeout_ms=120_000)
    dismiss_cookie_consent(page)
    page.wait_for_timeout(500)

    # Bazen önce "Email" / "Continue with email" tıklanır
    for name in (
        "Continue with email",
        "Continue with Email",
        "Email",
        "E-posta",
        "Log in with email",
        "Sign in with email",
    ):
        try:
            btn = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.I))
            if btn.count() == 0:
                btn = page.get_by_text(re.compile(rf"^{re.escape(name)}$", re.I))
            if btn.count() > 0 and btn.first.is_visible():
                btn.first.click(timeout=3000)
                page.wait_for_timeout(600)
                break
        except Exception:  # noqa: BLE001
            continue

    selectors = (
        'input[type="email"]',
        'input[name="email"]',
        'input[autocomplete="email"]',
        'input[placeholder*="mail" i]',
        'input[placeholder*="Email" i]',
        'input[placeholder*="Type your email" i]',
        'input[id*="email" i]',
        'input[type="text"]',
    )

    def _scopes() -> list[Any]:
        scopes = _portal_scopes(page)
        for sel in (
            'iframe[src*="privy"]',
            'iframe[title*="Privy" i]',
            'iframe[id*="privy" i]',
        ):
            try:
                scopes.append(page.frame_locator(sel))
            except Exception:  # noqa: BLE001
                pass
        return scopes

    filled = False
    deadline = time.time() + 60.0
    while time.time() < deadline and not filled:
        for scope in _scopes():
            for sel in selectors:
                try:
                    loc = scope.locator(sel)
                    n = loc.count()
                except Exception:  # noqa: BLE001
                    continue
                for i in range(n):
                    try:
                        el = loc.nth(i)
                        if not el.is_visible():
                            continue
                        el.click(timeout=2000)
                        el.fill("")
                        el.fill(email_addr)
                        filled = True
                        logger.info("Portal e-posta yazıldı (%s)", sel)
                        break
                    except Exception:  # noqa: BLE001
                        continue
                if filled:
                    break
            if filled:
                break
        if not filled:
            try:
                tb = page.get_by_role("textbox", name=re.compile(r"e-?mail", re.I))
                if tb.count() > 0 and tb.first.is_visible():
                    tb.first.click(timeout=2000)
                    tb.first.fill(email_addr)
                    filled = True
                    logger.info("Portal e-posta yazıldı (role=textbox)")
            except Exception:  # noqa: BLE001
                pass
        if not filled:
            page.wait_for_timeout(700)

    if not filled:
        if shots_dir:
            try:
                shot(page, shots_dir, "portal_email_not_found")
            except Exception:  # noqa: BLE001
                pass
        raise RuntimeError(
            "Portal e-posta kutusu bulunamadı "
            "(Cloudflare/Privy yüklenmemiş olabilir — headed pencerede sayfayı kontrol et)."
        )

    # Gönder / devam
    for scope in _scopes():
        for name in (
            "Continue",
            "Continue with Email",
            "Submit",
            "Send magic link",
            "Sign in",
            "Log in",
            "Devam",
            "Giriş",
            "Gönder",
        ):
            try:
                btn = scope.get_by_role("button", name=re.compile(name, re.I))
                if btn.count() > 0 and btn.first.is_visible():
                    btn.first.click()
                    logger.info("Portal e-posta gönderildi (button=%s)", name)
                    return
            except Exception:  # noqa: BLE001
                continue
        try:
            sub = scope.locator('button[type="submit"], input[type="submit"]')
            if sub.count() > 0 and sub.first.is_visible():
                sub.first.click()
                logger.info("Portal e-posta gönderildi (submit)")
                return
        except Exception:  # noqa: BLE001
            continue
    page.keyboard.press("Enter")
    logger.info("Portal e-posta: Enter ile gönderildi")


def fill_portal_email_with_retry(
    page: Any,
    email_addr: str,
    *,
    retries: int = 4,
    log: Any | None = None,
    shots_dir: Path | None = None,
) -> None:
    """Cloudflare/Privy gecikmesi için portal e-posta doldurmayı yeniden dene."""
    out = log or (lambda _m: None)
    last_err: Exception | None = None
    for attempt in range(max(1, retries)):
        try:
            if attempt > 0:
                out(f"  → Portal yeniden deneme ({attempt + 1}/{retries})…")
                page.goto(
                    DEFAULT_PORTAL_URL,
                    wait_until="domcontentloaded",
                    timeout=60_000,
                )
                page.wait_for_timeout(1500)
            fill_portal_email(page, email_addr, shots_dir=shots_dir)
            return
        except RuntimeError as exc:
            last_err = exc
            page.wait_for_timeout(2000)
    raise last_err or RuntimeError("Portal e-posta yazılamadı")


# Privy / Breakout: ekranda sayı gösterilir → kullanıcı mailde aynı sayıyı işaretler.
_CONFIRM_PAGE_HINTS = (
    "check your email",
    "confirm",
    "approve",
    "waiting",
    "e-posta",
    "email",
    "doğrula",
    "onayla",
    "mail",
)
_CONFIRM_NUM_RE = re.compile(r"\b(\d{1,4})\b")


def page_looks_like_email_confirm(page: Any) -> bool:
    try:
        body = (page.inner_text("body") or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return any(h in body for h in _CONFIRM_PAGE_HINTS)


def page_looks_like_auth_popup(page: Any) -> bool:
    """Mail linki sonrası 'You're authenticated, close this window' popup sekmesi."""
    try:
        body = (page.inner_text("body") or "").lower()
    except Exception:  # noqa: BLE001
        return False
    return (
        "authenticated" in body and "close this window" in body
    ) or "you're authenticated" in body


def dismiss_auth_popup_pages(context: Any, *, keep_page: Any | None = None) -> int:
    """Auth tamam popup sekmelerini kapat."""
    closed = 0
    for p in list(context.pages):
        if keep_page is not None and p is keep_page:
            continue
        try:
            if page_looks_like_auth_popup(p):
                logger.info("Auth popup kapatılıyor: %s", p.url or "")
                p.close()
                closed += 1
        except Exception:  # noqa: BLE001
            continue
    return closed


def _navigate_main_to_dashboard(page: Any, *, log: Any | None = None) -> None:
    """Onay sonrası ana sekmeyi dashboard'a götür."""
    out = log or (lambda _m: None)
    if page_looks_like_dashboard(page) or page_looks_like_terminal(page):
        return
    out("  → Dashboard açılıyor…")
    page.goto(DEFAULT_DASHBOARD_URL, wait_until="domcontentloaded", timeout=60_000)
    wait_through_cloudflare(page, timeout_ms=60_000)
    page.wait_for_timeout(2000)


def open_confirm_link_in_side_tab(
    context: Any,
    link: str,
    *,
    timeout_s: float = 60.0,
    log: Any | None = None,
) -> bool:
    """
    Yedek: onay linkini ayrı sekmede aç.
    Returns True = authenticated veya dashboard görüldü.
    """
    out = log or (lambda _m: None)
    popup = context.new_page()
    try:
        logger.info("Onay linki ayrı sekmede açılıyor: %s…", link[:80])
        popup.goto(link, wait_until="domcontentloaded")
        popup.wait_for_timeout(1200)
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            if page_looks_like_auth_popup(popup):
                logger.info("Onay sekmesi authenticated — kapatılıyor")
                popup.close()
                return True
            if page_looks_like_dashboard(popup) or page_looks_like_terminal(popup):
                logger.info("Onay sekmesi dashboard/terminal — kapatılıyor")
                popup.close()
                return True
            if page_looks_like_sign_in(popup):
                out(f"  → Yedek sekme sign-in'e düştü: {popup.url or ''}")
                popup.close()
                return False
            if popup.is_closed():
                return False
            popup.wait_for_timeout(500)
        final_url = popup.url or ""
        popup.close()
        return "sign-in" not in final_url.lower() and "/login" not in final_url.lower()
    except Exception:  # noqa: BLE001
        try:
            if not popup.is_closed():
                popup.close()
        except Exception:  # noqa: BLE001
            pass
        raise


def open_confirm_link_for_login(
    page: Any,
    context: Any,
    link: str,
    *,
    timeout_s: float = 90.0,
    log: Any | None = None,
) -> None:
    """
    Privy onay: ana sekme mail bekler, link AYRI sekmede açılır.
    Auth popup kapanınca ana sekme dashboard'a geçer.
    """
    out = log or (lambda _m: None)
    link = (link or "").strip()
    if not link:
        raise ValueError("onay linki boş")

    out("  → Mail onay linki ayrı sekmede açılıyor (ana sekme bekliyor)…")
    logger.info("Onay linki side-tab: %s…", link[:80])
    open_confirm_link_in_side_tab(context, link, timeout_s=min(45.0, timeout_s), log=out)
    dismiss_auth_popup_pages(context, keep_page=page)
    try:
        page.bring_to_front()
    except Exception:  # noqa: BLE001
        pass

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        dismiss_auth_popup_pages(context, keep_page=page)
        if page_looks_like_dashboard(page) or page_looks_like_terminal(page):
            return
        for p in list(context.pages):
            try:
                if p.is_closed() or p is page:
                    continue
                if page_looks_like_dashboard(p) or page_looks_like_terminal(p):
                    try:
                        page.goto(p.url, wait_until="domcontentloaded", timeout=30_000)
                    except Exception:  # noqa: BLE001
                        pass
                    if page_looks_like_dashboard(page) or page_looks_like_terminal(page):
                        return
            except Exception:  # noqa: BLE001
                continue
        page.wait_for_timeout(800)

    _navigate_main_to_dashboard(page, log=out)
    if page_looks_like_sign_in(page):
        raise RuntimeError(
            "Mail onayı sonrası giriş tamamlanmadı — hâlâ sign-in. "
            f"URL: {page.url or '?'}"
        )


def extract_confirm_number(page: Any) -> str | None:
    """
    Giriş sonrası ekranda görünen onay sayısı (mailde işaretlenecek).
    Privy tarzı: büyük 1–4 haneli sayı.
    """
    # 1) Belirgin code / number alanları
    selectors = (
        '[class*="otp" i]',
        '[class*="code" i]',
        '[class*="Code" i]',
        '[class*="confirm" i] [class*="number" i]',
        '[data-testid*="code" i]',
        '[data-testid*="number" i]',
        'h1',
        'h2',
        'h3',
    )
    candidates: list[str] = []
    for sel in selectors:
        try:
            loc = page.locator(sel)
            n = min(loc.count(), 12)
            for i in range(n):
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                txt = (el.inner_text() or "").strip()
                if re.fullmatch(r"\d{1,4}", txt):
                    candidates.append(txt)
        except Exception:  # noqa: BLE001
            continue

    # 2) "exact" görünen tek başına sayı metinleri
    try:
        alone = page.get_by_text(re.compile(r"^\d{1,4}$"))
        for i in range(min(alone.count(), 10)):
            el = alone.nth(i)
            if el.is_visible():
                t = (el.inner_text() or "").strip()
                if re.fullmatch(r"\d{1,4}", t):
                    candidates.append(t)
    except Exception:  # noqa: BLE001
        pass

    # 3) Body'den: onay ipuçlarına yakın 2–3 haneli sayılar tercih
    try:
        body = page.inner_text("body") or ""
    except Exception:  # noqa: BLE001
        body = ""
    for m in _CONFIRM_NUM_RE.finditer(body):
        num = m.group(1)
        # Yıl / port gibi gürültüyü ele
        if num in ("2024", "2025", "2026", "2027", "443", "993", "80", "443"):
            continue
        if len(num) <= 4:
            candidates.append(num)

    if not candidates:
        return None

    # En sık görülen; eşitlikte 2 haneli tercih
    from collections import Counter

    counts = Counter(candidates)
    ranked = sorted(
        counts.items(),
        key=lambda kv: (kv[1], 1 if len(kv[0]) == 2 else 0, -len(kv[0])),
        reverse=True,
    )
    best = ranked[0][0]
    logger.info("Ekran onay sayısı adayı: %s (adaylar=%s)", best, ranked[:5])
    return best


def wait_for_confirm_number(page: Any, *, timeout_ms: int = 90_000) -> str:
    """E-posta gönderildikten sonra ekrandaki onay sayısını bekle."""
    deadline = time.time() + timeout_ms / 1000.0
    last: str | None = None
    while time.time() < deadline:
        if page_looks_like_terminal(page) or page_looks_like_dashboard(page):
            raise RuntimeError("Onay sayısı beklenirken zaten giriş yapılmış.")
        num = extract_confirm_number(page)
        if num:
            # Kısa süre aynı sayı kalsın (yanlış okuma azalt)
            if last == num:
                return num
            last = num
            page.wait_for_timeout(600)
            continue
        page.wait_for_timeout(500)
    raise TimeoutError(
        "Ekranda onay sayısı görünmedi. Portal UI değişmiş olabilir — screenshot bak."
    )


def login_email_confirm_flow(
    page: Any,
    context: Any,
    *,
    email_addr: str,
    portal_url: str = DEFAULT_PORTAL_URL,
    on_number: Any | None = None,
    timeout_ms: int = 600_000,
    shots_dir: Path | None = None,
) -> str:
    """
    Manuel mail onayı (Privy tarzı):
      1) E-posta yaz → gönder
      2) Ekrandaki sayıyı oku → on_number(sayı) (Telegram)
      3) Kullanıcı mailden aynı sayıyı işaretler
      4) Dashboard/terminal gelince dön

    Returns: wait_for_login_success sonucu ("dashboard"|"terminal")
    """
    page.goto(portal_url, wait_until="domcontentloaded")
    wait_through_cloudflare(page, timeout_ms=90_000)
    if shots_dir:
        shot(page, shots_dir, "confirm_01_portal")
    fill_portal_email(page, email_addr)
    page.wait_for_timeout(1500)
    if shots_dir:
        shot(page, shots_dir, "confirm_02_email_sent")

    number = wait_for_confirm_number(page, timeout_ms=90_000)
    if shots_dir:
        shot(page, shots_dir, "confirm_03_number")
    logger.info("Mailde işaretlenecek sayı: %s", number)
    if on_number:
        try:
            on_number(number)
        except Exception as exc:  # noqa: BLE001
            logger.warning("on_number callback hata: %s", exc)

    state = wait_for_login_success(page, timeout_ms=timeout_ms, context=context)
    if shots_dir:
        shot(page, shots_dir, "confirm_04_logged_in")
    return state


def login_imap_email_confirm_flow(
    page: Any,
    context: Any,
    *,
    email_addr: str,
    inbox: Any,
    portal_url: str = DEFAULT_PORTAL_URL,
    mail_timeout_sec: float = 180.0,
    timeout_ms: int = 600_000,
    shots_dir: Path | None = None,
    log: Any | None = None,
) -> str:
    """
    Tam otomatik Privy onayı:
      1) E-posta yaz → gönder
      2) Ekrandaki sayıyı oku
      3) IMAP ile mailde aynı sayının linkine tıkla (ayrı sekme)
      4) Dashboard/terminal gelince dön
    """
    import time as _time

    from indicator_bot.infrastructure.fund.email_inbox import find_confirm_link

    out = log or (lambda _m: None)

    page.goto(portal_url, wait_until="domcontentloaded")
    wait_through_cloudflare(page, timeout_ms=90_000)
    if shots_dir:
        shot(page, shots_dir, "imap_01_portal")
    t0 = _time.time()
    out("  → Portal e-posta alanı dolduruluyor…")
    fill_portal_email_with_retry(page, email_addr, log=out, shots_dir=shots_dir)
    page.wait_for_timeout(1500)
    if shots_dir:
        shot(page, shots_dir, "imap_02_email_sent")

    number = wait_for_confirm_number(page, timeout_ms=90_000)
    logger.info("IMAP otomatik onay — ekran sayısı: %s", number)
    out(f"  → Ekran sayısı: {number} — Gmail/IMAP mail bekleniyor…")
    if shots_dir:
        shot(page, shots_dir, "imap_03_number")

    magic = inbox.wait_for_confirm_mail(
        screen_number=number,
        after_epoch=t0,
        timeout_sec=mail_timeout_sec,
    )
    body = magic.raw_preview
    link = find_confirm_link(body, number) or magic.best_link
    code = magic.best_code if magic.best_code == number else None
    out(f"  → Mail bulundu — onay linki açılıyor (sayı={number})…")
    if link:
        logger.info("Onay linki (sayı=%s): ana sekme…", number)
        open_confirm_link_for_login(page, context, link, log=out)
        dismiss_auth_popup_pages(context, keep_page=page)
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        page.wait_for_timeout(1500)
        if shots_dir:
            shot(page, shots_dir, "imap_04_confirm_link")
    elif code:
        if not try_fill_otp(page, code):
            raise RuntimeError(
                f"Mailde kod {code} var ama sayfada OTP kutusu yok."
            )
        if shots_dir:
            shot(page, shots_dir, "imap_04_otp")
    else:
        raise RuntimeError(
            f"Mailde sayı {number} için link/kod bulunamadı. "
            f"Konu: {magic.subject!r}"
        )

    state = wait_for_login_success(page, timeout_ms=timeout_ms, context=context)
    if shots_dir:
        shot(page, shots_dir, "imap_05_logged_in")
    return state


def try_fill_otp(page: Any, code: str) -> bool:
    """Sayfada OTP kutusu varsa kodu yaz."""
    code = (code or "").strip()
    if not code:
        return False
    for sel in (
        'input[autocomplete="one-time-code"]',
        'input[name*="code" i]',
        'input[placeholder*="code" i]',
        'input[inputmode="numeric"]',
        'input[type="tel"]',
        'input[type="text"]',
    ):
        loc = page.locator(sel)
        if loc.count() > 0 and loc.first.is_visible():
            loc.first.fill(code)
            logger.info("OTP kodu yazıldı")
            for name in ("Submit", "Verify", "Continue", "Confirm", "Doğrula", "Devam"):
                btn = page.get_by_role("button", name=re.compile(name, re.I))
                if btn.count() > 0:
                    btn.first.click()
                    break
            return True
    return False


def auto_login_via_imap(
    page: Any,
    context: Any,
    *,
    email_addr: str,
    inbox: Any,
    portal_url: str = DEFAULT_PORTAL_URL,
    mail_timeout_sec: float = 180.0,
    shots_dir: Path | None = None,
) -> Any:
    """
    E-posta yaz → IMAP'ten magic mail bekle → linke git veya OTP yaz.

    Returns: bulunan MagicMail
    """
    import time as _time

    page.goto(portal_url, wait_until="domcontentloaded")
    if shots_dir:
        shot(page, shots_dir, "auto_01_portal")
    t0 = _time.time()
    fill_portal_email(page, email_addr)
    if shots_dir:
        shot(page, shots_dir, "auto_02_email_sent")

    magic = inbox.wait_for_magic_mail(after_epoch=t0, timeout_sec=mail_timeout_sec)
    link = magic.best_link
    code = magic.best_code

    if link:
        logger.info("Magic link ana sekmede açılıyor: %s…", link[:80])
        open_confirm_link_for_login(page, context, link)
        dismiss_auth_popup_pages(context, keep_page=page)
        try:
            page.bring_to_front()
        except Exception:  # noqa: BLE001
            pass
        if shots_dir:
            shot(page, shots_dir, "auto_03_magic_link")
    elif code:
        if not try_fill_otp(page, code):
            raise RuntimeError(
                f"OTP kodu var ({code}) ama sayfada kutu bulunamadı. "
                "Maildeki linki elle açman gerekebilir."
            )
        if shots_dir:
            shot(page, shots_dir, "auto_03_otp")
    else:
        raise RuntimeError("Mailde ne link ne kod bulundu.")

    return magic


def session_status(storage_path: Path) -> dict[str, Any]:
    """Panel/health için özet (secret yok)."""
    ok = storage_exists(storage_path)
    return {
        "storage_path": str(storage_path),
        "session_saved": ok,
        "note": (
            "Oturum dosyası var — Playwright ile Terminal denenebilir."
            if ok
            else "Oturum yok — scripts/breakout_session_login.py çalıştır."
        ),
    }


# ─────────────────────────────────────────────────────────────────────────────
# 34b — Terminal LIMIT emir (manuel test)
# ─────────────────────────────────────────────────────────────────────────────
def ensure_terminal_open(page: Any, context: Any, *, shots_dir: Path | None = None) -> Any:
    """
    Dashboard'daysa Open Terminal (yeni sekme); zaten Terminal'deyse o sayfa.
    Returns: trade page (trade.breakoutprop.com)
    """
    # Zaten trade host'unda mı?
    try:
        url = (page.url or "").lower()
        if "trade.breakoutprop.com" in url or page_looks_like_terminal(page):
            wait_for_terminal_trade_ui(page, timeout_ms=5_000)
            return page
    except Exception:  # noqa: BLE001
        pass

    # Başka sekmede terminal açık mı?
    for p in context.pages:
        try:
            u = (p.url or "").lower()
            if "trade.breakoutprop.com" in u:
                p.bring_to_front()
                wait_for_terminal_trade_ui(p, timeout_ms=30_000)
                if shots_dir:
                    shot(p, shots_dir, "term_existing_tab")
                return p
        except Exception:  # noqa: BLE001
            continue

    # Dashboard yüklenmesini bekle (Session Failed / boş TERMINAL DETAILS)
    wait_dashboard_ready(page, timeout_ms=90_000)
    if shots_dir:
        shot(page, shots_dir, "dash_ready")

    try:
        trade = click_open_terminal(page, context)
        trade.wait_for_timeout(2000)
        wait_for_terminal_trade_ui(trade, timeout_ms=90_000)
        if shots_dir:
            shot(trade, shots_dir, "term_open")
        return trade
    except Exception as exc:  # noqa: BLE001
        logger.warning("Open Terminal başarısız (%s) — wallet URL denenecek", exc)
        trade = _goto_trade_from_wallet_id(page, context)
        if trade is None:
            raise RuntimeError(
                "Terminal açılamadı. Dashboard'da 'Session Failed' varsa "
                "Retry'e basıp tekrar dene; veya .env'e BREAKOUT_WALLET_ID=W8SF-SV3T-R2K7-6A77 ekle."
            ) from exc
        wait_for_terminal_trade_ui(trade, timeout_ms=90_000)
        if shots_dir:
            shot(trade, shots_dir, "term_wallet_url")
        return trade


def _pair_already_selected(page: Any, symbol: str) -> bool:
    slug = to_trade_pair_slug(symbol)
    needle = (symbol or "").upper().replace(".P", "").replace("USDT", "").strip()
    url = (page.url or "").lower()
    if slug in url:
        return True
    # Üst seçicide "DOGE 2x" / emir butonu "Uzun … DOGE"
    try:
        top = page.get_by_role(
            "button", name=re.compile(rf"^{re.escape(needle)}\s+\d+x", re.I)
        )
        if top.count() > 0 and top.first.is_visible():
            return True
    except Exception:  # noqa: BLE001
        pass
    return False


def click_favorite_symbol(page: Any, symbol: str = "DOGE") -> bool:
    """
    Sol alttaki Favoriler çubuğundan pair tıkla (DOGE / XRP).
    Returns: tıklandı mı
    """
    needle = (symbol or "DOGE").upper().replace(".P", "").replace("USDT", "").strip()
    # "DOGE -1.99%" / "XRP -0.97%" — Favoriler satırı
    patterns = (
        re.compile(rf"^{re.escape(needle)}\s*[+\-]?\d", re.I),
        re.compile(rf"^{re.escape(needle)}\b", re.I),
    )
    scopes = [
        page.locator("text=Favoriler").locator("xpath=ancestor::*[1]"),
        page.locator("text=Favorites").locator("xpath=ancestor::*[1]"),
        page.locator("[class*='favorite' i], [class*='Favorite' i]"),
        page.locator("footer, [class*='bottom' i], [class*='status' i]"),
        page,  # global yedek
    ]
    for scope in scopes:
        try:
            if scope.count() == 0:
                continue
            root = scope.first
            for pat in patterns:
                loc = root.get_by_text(pat)
                if loc.count() == 0:
                    continue
                for i in range(min(loc.count(), 6)):
                    el = loc.nth(i)
                    try:
                        if not el.is_visible():
                            continue
                        el.click(force=True)
                        page.wait_for_timeout(1200)
                        logger.info("Favoriler'den tıklandı: %s", needle)
                        return True
                    except Exception:  # noqa: BLE001
                        continue
        except Exception:  # noqa: BLE001
            continue
    return False


def select_symbol(page: Any, symbol: str = "DOGE") -> None:
    """
    Pair seç sırası:
      1) URL (.../trade/doge-usd)
      2) Sol alt Favoriler (DOGE / XRP)
      3) Üst coin seçici + ara
    """
    needle = (symbol or "DOGE").upper().replace(".P", "").replace("USDT", "").strip()
    slug = to_trade_pair_slug(symbol)

    # 1) URL
    try:
        goto_trade_pair(page, symbol)
        if _pair_already_selected(page, symbol):
            logger.info("Sembol URL ile seçildi: %s (%s)", needle, slug)
            return
    except Exception as exc:  # noqa: BLE001
        logger.warning("Pair URL başarısız (%s)", exc)

    # 2) Favoriler (sol alt: DOGE / XRP)
    if click_favorite_symbol(page, symbol):
        if slug in (page.url or "").lower() or _pair_already_selected(page, symbol):
            logger.info("Sembol Favoriler ile seçildi: %s", needle)
            return
        # URL henüz güncellenmemiş olabilir — kısa bekle
        page.wait_for_timeout(1500)
        if _pair_already_selected(page, symbol):
            logger.info("Sembol Favoriler ile seçildi: %s", needle)
            return
        logger.warning("Favoriler tıklandı ama pair doğrulanamadı — üst seçici denenecek")

    # 3) Üst bar 'BTC 5x' → ara → DOGE
    candidates = [
        page.get_by_role("button", name=re.compile(r"(BTC|ETH|DOGE|XRP|SOL).*\d", re.I)),
        page.locator("header button").filter(has_text=re.compile(r"USD|\dx", re.I)),
        page.locator("button").filter(has_text=re.compile(r"^\s*[A-Z0-9]+\s+\d+x", re.I)),
    ]
    opened = False
    for loc in candidates:
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click()
                opened = True
                break
        except Exception:  # noqa: BLE001
            continue
    if not opened:
        t = page.get_by_text(re.compile(r"BTC|DOGE|XRP"), exact=False)
        if t.count() > 0:
            t.first.click()
            opened = True
    if not opened:
        raise RuntimeError(
            f"Sembol seçilemedi ({needle}). "
            f"URL / Favoriler / üst seçici başarısız (/trade/{slug})."
        )

    page.wait_for_timeout(500)
    search = page.locator(
        'input[placeholder*="Search" i], input[placeholder*="Ara" i], '
        'input[type="search"], input[placeholder*="symbol" i]'
    )
    if search.count() > 0:
        search.first.fill(needle)
        page.wait_for_timeout(600)
    row = page.get_by_text(re.compile(rf"\b{re.escape(needle)}\b", re.I))
    if row.count() == 0:
        raise RuntimeError(f"Sembol listesinde {needle} bulunamadı.")
    row.first.click()
    page.wait_for_timeout(800)
    logger.info("Sembol UI ile seçildi: %s", needle)


def set_side(page: Any, side: str = "LONG") -> None:
    """
    Yön seçimi — Breakout TR arayüzü: Uzun / Kısa.
    (Eski Al/Sat/Long/Short etiketleri de denenir.)

    Not: Emir CTA'sı 'Uzun (alış) DOGE' gibi uzun metinlidir; burada yalnızca
    kısa yön sekmesi/toggle tıklanır (parens içeren butonlar atlanır).
    """
    dismiss_blocking_overlays(page)
    side_u = (side or "LONG").strip().upper()
    is_long = side_u in ("LONG", "BUY", "AL", "UZUN")

    # Önce tam etiket (TR Breakout), sonra EN / klasik.
    if is_long:
        exact_labels = ("Uzun", "Long", "Al", "Buy", "Alış", "Alis")
        role_pats = (
            re.compile(r"^Uzun$", re.I),
            re.compile(r"^Long$", re.I),
            re.compile(r"^Al$", re.I),
            re.compile(r"^Al[ıi]ş$", re.I),
            re.compile(r"^Buy$", re.I),
            re.compile(r"^Uzun\b(?!\s*\()", re.I),
            re.compile(r"^Long\b(?!\s*\()", re.I),
        )
        contain_re = re.compile(r"^\s*(Uzun|Long|Al|Al[ıi]ş|Buy)\s*$", re.I)
    else:
        exact_labels = ("Kısa", "Kisa", "Short", "Sat", "Sell", "Satış", "Satis")
        role_pats = (
            re.compile(r"^K[ıiI]sa$", re.I),
            re.compile(r"^Short$", re.I),
            re.compile(r"^Sat$", re.I),
            re.compile(r"^Sat[ıi]ş$", re.I),
            re.compile(r"^Sell$", re.I),
            re.compile(r"^K[ıiI]sa\b(?!\s*\()", re.I),
            re.compile(r"^Short\b(?!\s*\()", re.I),
        )
        contain_re = re.compile(r"^\s*(K[ıi]sa|Short|Sat|Sat[ıi]ş|Sell)\s*$", re.I)

    def _click_first(loc: Any) -> bool:
        try:
            n = loc.count()
        except Exception:  # noqa: BLE001
            return False
        for i in range(n):
            try:
                el = loc.nth(i)
                if not el.is_visible():
                    continue
                try:
                    label = (el.inner_text() or "").strip()
                except Exception:  # noqa: BLE001
                    label = ""
                # CTA: "Uzun (alış) …" — yön toggle değil
                if "(" in label or ")" in label:
                    continue
                if len(label) > 20:
                    continue
                try:
                    el.click(timeout=4000)
                except Exception:  # noqa: BLE001
                    el.click(force=True, timeout=4000)
                page.wait_for_timeout(250)
                logger.info("Yön seçildi: %s → '%s'", side_u, label or exact_labels[0])
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    for role in ("tab", "radio", "button"):
        for pat in role_pats:
            loc = page.get_by_role(role, name=pat)
            if _click_first(loc):
                return

    for label in exact_labels:
        if _click_first(page.get_by_text(label, exact=True)):
            return
        if _click_first(page.get_by_text(re.compile(rf"^{re.escape(label)}$", re.I))):
            return

    # Segment / span tıklanabilir ama role yok
    if _click_first(page.get_by_text(contain_re)):
        return
    xpath = (
        "//*[self::button or self::div or self::span or self::label]"
        "[normalize-space()="
        + ("'Uzun' or normalize-space()='Long' or normalize-space()='Al'"
           if is_long else
           "'Kısa' or normalize-space()='Kisa' or normalize-space()='Short' "
           "or normalize-space()='Sat'")
        + "]"
    )
    if _click_first(page.locator(f"xpath={xpath}")):
        return

    raise RuntimeError(
        f"Yön sekmesi bulunamadı: {side} "
        f"(aranan: {', '.join(exact_labels)})"
    )


def set_order_type_limit(page: Any) -> None:
    """Emir tipi = Limit. Overlay varken tıklama; Market'e rastgele basma."""
    dismiss_blocking_overlays(page)

    # Zaten Limit seçiliyse bırak
    try:
        selected = page.locator(
            "[aria-selected='true'], [data-state='checked'], [data-state='on'], "
            "[class*='selected' i], [class*='active' i]"
        ).filter(has_text=re.compile(r"^Limit$", re.I))
        if selected.count() > 0 and selected.first.is_visible():
            logger.info("Emir tipi zaten Limit")
            return
    except Exception:  # noqa: BLE001
        pass

    # Dropdown tetikleyici (Emir tipi) — Market'e basma
    for label in ("Emir tipi", "Order type", "Order Type"):
        loc = page.get_by_text(label, exact=False)
        try:
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click(timeout=3000)
                page.wait_for_timeout(300)
                break
        except Exception:  # noqa: BLE001
            continue

    dismiss_blocking_overlays(page)
    lim = page.get_by_text("Limit", exact=True)
    if lim.count() > 0:
        try:
            lim.first.click(timeout=5000)
        except Exception:  # noqa: BLE001
            dismiss_blocking_overlays(page)
            lim.first.click(force=True, timeout=5000)
        logger.info("Emir tipi Limit")
        return

    # Combobox option
    opt = page.get_by_role("option", name=re.compile(r"^Limit$", re.I))
    if opt.count() > 0:
        opt.first.click(force=True)
        logger.info("Emir tipi Limit (option)")
        return

    logger.info("Limit seçimi atlandı (muhtemelen zaten Limit)")


def _fill_labeled_number(page: Any, labels: tuple[str, ...], value: str) -> bool:
    for lab in labels:
        # label yakınındaki input
        try:
            lab_el = page.get_by_text(lab, exact=False)
            if lab_el.count() == 0:
                continue
            # Aynı form grubundaki input
            inp = page.locator(
                f'xpath=//*[contains(normalize-space(.), "{lab}")]/following::input[1]'
            )
            if inp.count() > 0:
                inp.first.fill("")
                inp.first.fill(str(value))
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def fill_limit_price_qty(page: Any, *, price: str, qty: str) -> None:
    """Limit fiyatı + miktar."""
    ok_p = _fill_labeled_number(
        page, ("Limit fiyatı", "Limit price", "Fiyat", "Price"), price
    )
    ok_q = _fill_labeled_number(
        page, ("Miktar", "Amount", "Size", "Quantity"), qty
    )
    if not ok_p or not ok_q:
        # Fallback: form içindeki number/text inputlar (fiyat, miktar sırası)
        inputs = page.locator(
            'form input[type="text"], form input[type="number"], '
            '[class*="order"] input, [class*="Order"] input'
        )
        n = inputs.count()
        if n >= 2:
            if not ok_p:
                inputs.nth(0).fill(str(price))
            if not ok_q:
                inputs.nth(1).fill(str(qty))
        else:
            raise RuntimeError(
                f"Fiyat/miktar kutusu bulunamadı (price_ok={ok_p} qty_ok={ok_q})."
            )
    logger.info("Limit dolduruldu price=%s qty=%s", price, qty)


def read_available_to_trade_usd(page: Any) -> float | None:
    """Emir formu 'Available to trade' / 'İşlem için kullanılabilir' bakiyesi."""
    try:
        body = page.inner_text("body") or ""
    except Exception:  # noqa: BLE001
        return None
    for pat in (
        r"Available to trade[^\d$]*\$?\s*([\d,]+(?:\.\d+)?)",
        r"İşlem için kullanılabilir[^\d$]*\$?\s*([\d,]+(?:\.\d+)?)",
        r"Available to trade[^\d]*([\d,]+(?:\.\d+)?)\s*USD",
    ):
        m = re.search(pat, body, re.I)
        if m:
            try:
                return float(m.group(1).replace(",", ""))
            except ValueError:
                pass
    return None


def cap_qty_by_available_margin(
    qty: float,
    entry: float,
    available_usd: float | None,
    *,
    leverage: float = 2.0,
) -> tuple[float, str | None]:
    """
    Breakout ~2x: marj ≈ notional / kaldıraç.
    Yetersiz marj varsa qty kırp veya None + hata döndür.
    """
    if qty <= 0 or entry <= 0:
        return qty, None
    if available_usd is None or available_usd <= 0:
        return qty, "Breakout kullanılabilir marj 0 — yeni emir sığmaz"
    max_notional = available_usd * max(leverage, 1.0) * 0.95
    notional = qty * entry
    if notional <= max_notional:
        return qty, None
    capped = max_notional / entry
    if capped <= 0:
        return qty, f"Yetersiz marj (available≈{available_usd:.2f} USD)"
    logger.info(
        "Qty marja göre kırpıldı %.4f → %.4f (available=%.2f max_notional≈%.2f)",
        qty,
        capped,
        available_usd,
        max_notional,
    )
    return capped, None


def fill_complete_limit_form(
    page: Any,
    *,
    price: str,
    qty: str,
    side: str,
    stop: float | None = None,
    tp: float | None = None,
) -> None:
    """
    Limit emir formu: fiyat+miktar → TP/SL → fiyat+miktar tekrar (TP/SL kutusu bozabilir).
    """
    fill_limit_price_qty(page, price=price, qty=qty)
    if stop is not None or tp is not None:
        fill_order_form_tpsl(page, stop=stop, tp=tp)
        page.wait_for_timeout(350)
        fill_limit_price_qty(page, price=price, qty=qty)
    assert_limit_form_ready(page, price=price, qty=qty)
    logger.info("Limit form hazır %s price=%s qty=%s tp=%s sl=%s", side, price, qty, tp, stop)


def _fmt_price(value: float | str) -> str:
    f = float(value)
    if abs(f - int(f)) < 1e-12:
        return str(int(f))
    s = f"{f:.10f}".rstrip("0").rstrip(".")
    return s or "0"


def fill_order_form_tpsl(
    page: Any,
    *,
    stop: float | None,
    tp: float | None,
) -> bool:
    """
    Emir formunda TP/SL kutusunu işaretle ve Take profit / Stop loss doldur.
    Breakout EN: TP/SL checkbox + Take profit + Stop loss alanları.
    """
    if stop is None and tp is None:
        return False
    dismiss_blocking_overlays(page)

    # TP/SL checkbox — label veya yakın input
    enabled = False
    for label in ("TP/SL", "TP / SL"):
        try:
            loc = page.get_by_text(label, exact=False)
            if loc.count() == 0:
                continue
            el = loc.first
            if el.is_visible():
                el.click(force=True, timeout=3000)
                page.wait_for_timeout(300)
                enabled = True
                logger.info("TP/SL checkbox tıklandı (%s)", label)
                break
        except Exception:  # noqa: BLE001
            continue
    if not enabled:
        try:
            cb = page.locator('input[type="checkbox"]').filter(
                has=page.get_by_text(re.compile(r"TP\s*/\s*SL", re.I))
            )
            if cb.count() > 0:
                cb.first.check(force=True)
                enabled = True
        except Exception:  # noqa: BLE001
            pass

    ok_tp = ok_sl = True
    if tp is not None:
        ok_tp = _fill_labeled_number(
            page,
            ("Take profit", "Kar al", "Take Profit", "TP"),
            _fmt_price(tp),
        )
    if stop is not None:
        ok_sl = _fill_labeled_number(
            page,
            ("Stop loss", "Zarar kes", "Stop Loss", "SL"),
            _fmt_price(stop),
        )
    if not ok_tp or not ok_sl:
        # Fallback: TP/SL açıldıktan sonra görünen number inputları (sıra: TP, SL)
        try:
            inputs = page.locator(
                '[class*="order"] input[type="text"], [class*="order"] input[type="number"], '
                'form input[type="text"], form input[type="number"]'
            )
            visible = []
            for i in range(min(inputs.count(), 12)):
                inp = inputs.nth(i)
                if inp.is_visible():
                    visible.append(inp)
            if tp is not None and len(visible) >= 3:
                visible[-2].fill(_fmt_price(tp))
                ok_tp = True
            if stop is not None and len(visible) >= 4:
                visible[-1].fill(_fmt_price(stop))
                ok_sl = True
        except Exception:  # noqa: BLE001
            pass

    logger.info(
        "Emir formu TP/SL tp=%s sl=%s (ok_tp=%s ok_sl=%s)",
        tp,
        stop,
        ok_tp,
        ok_sl,
    )
    return ok_tp or ok_sl


def confirm_order_dialog(page: Any, *, skip_future: bool = True) -> bool:
    """
    'Limit uzun' / onay modalında Onayla'ya bas.
    Returns: modal görüldü ve onaylandı mı
    """
    # Modal kısa süre sonra gelebilir
    page.wait_for_timeout(400)
    onay = page.get_by_role("button", name=re.compile(r"^Onayla$|^Confirm$", re.I))
    if onay.count() == 0:
        onay = page.get_by_text(re.compile(r"^Onayla$|^Confirm$", re.I))
    if onay.count() == 0:
        # Dialog içi yedek
        dlg = page.locator(
            "[role='dialog'], [class*='modal' i], [class*='Modal' i], "
            "[class*='dialog' i], [class*='Dialog' i]"
        )
        if dlg.count() > 0:
            onay = dlg.first.get_by_role(
                "button", name=re.compile(r"Onayla|Confirm", re.I)
            )
    if onay.count() == 0:
        return False

    if skip_future:
        for label in (
            "Bu onayı tekrar göstermeyin",
            "Don't show this again",
            "Don't show again",
        ):
            try:
                cb = page.get_by_text(label, exact=False)
                if cb.count() > 0 and cb.first.is_visible():
                    cb.first.click(force=True)
                    page.wait_for_timeout(200)
                    break
            except Exception:  # noqa: BLE001
                continue

    try:
        onay.first.click(force=True)
        logger.info("Onay modalı: Onayla tıklandı")
        page.wait_for_timeout(1500)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Onayla tıklanamadı: %s", exc)
        return False


def submit_order(page: Any, side: str = "LONG") -> None:
    """
    Emir onay: yeşil/kırmızı CTA — örn. 'Uzun (alış) DOGE' / 'Kısa (satış) DOGE'.
    Ardından 'Onayla' modalı varsa tıkla.
    """
    side_u = side.upper()
    if side_u in ("LONG", "BUY", "AL"):
        patterns = (
            re.compile(r"Uzun\s*\(.*\)\s*\w+", re.I),  # Uzun (alış) DOGE
            re.compile(r"Uzun\s*\(alış\)", re.I),
            re.compile(r"Long\s*\(buy\)", re.I),
            re.compile(r"Long\s*\(buy\)\s*\w+", re.I),
            re.compile(r"^Uzun\b", re.I),
            re.compile(r"^Long\b", re.I),
        )
        role_names = (r"Uzun", r"Long", r"Buy", r"alış")
    else:
        patterns = (
            re.compile(r"Kısa\s*\(.*\)\s*\w+", re.I),
            re.compile(r"Kısa\s*\(satış\)", re.I),
            re.compile(r"Short\s*\(sell\)", re.I),
            re.compile(r"Short\s*\(sell\)\s*\w+", re.I),
            re.compile(r"^Kısa\b", re.I),
            re.compile(r"^Short\b", re.I),
        )
        role_names = (r"Kısa", r"Short", r"Sell", r"satış")

    candidates: list[Any] = []
    for rn in role_names:
        candidates.append(page.get_by_role("button", name=re.compile(rn, re.I)))
    for pat in patterns:
        candidates.append(page.get_by_role("button", name=pat))
        candidates.append(page.get_by_text(pat))
        candidates.append(page.locator("button, [role='button'], a").filter(has_text=pat))

    candidates.append(
        page.locator(
            "xpath=//*[self::button or @role='button' or self::div or self::a]"
            "[contains(normalize-space(.), 'Uzun') or contains(normalize-space(.), 'Kısa') "
            "or contains(normalize-space(.), 'Long') or contains(normalize-space(.), 'Short')]"
        )
    )

    clicked = False
    for loc in candidates:
        try:
            if loc.count() == 0:
                continue
            for i in range(min(loc.count(), 8)):
                el = loc.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    txt = (el.inner_text() or "").strip()
                    low = txt.lower()
                    if side_u in ("LONG", "BUY", "AL"):
                        if not any(k in low for k in ("uzun", "long", "alış", "buy")):
                            continue
                        if "kısa" in low or "short" in low:
                            continue
                    else:
                        if not any(k in low for k in ("kısa", "short", "satış", "sell")):
                            continue
                    # Onay modalındaki İptal/Onayla'yı emir CTA sanma
                    if low in ("onayla", "confirm", "iptal", "cancel"):
                        continue
                    el.scroll_into_view_if_needed()
                    el.click(force=True)
                    logger.info("Emir gönderildi: %r", txt[:60])
                    clicked = True
                    break
                except Exception:  # noqa: BLE001
                    continue
            if clicked:
                break
        except Exception:  # noqa: BLE001
            continue
    if not clicked:
        raise RuntimeError("Emir onay butonu (Uzun/Kısa) bulunamadı.")

    # Limit uzun → Onayla
    if not confirm_order_dialog(page, skip_future=True):
        # Modal gecikmeli açılabilir
        page.wait_for_timeout(800)
        if not confirm_order_dialog(page, skip_future=True):
            err = form_validation_error(page)
            if err:
                raise RuntimeError(f"Emir onaylanmadı — form hatası: {err}")


def _click_open_orders_tab(page: Any) -> bool:
    for name in ("Açık emirler", "Open orders", "Open Orders"):
        tab = page.get_by_text(name, exact=False)
        if tab.count() > 0:
            try:
                tab.first.click()
                page.wait_for_timeout(700)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def form_validation_error(page: Any) -> str | None:
    """Emir formu / sayfa üzerinde görünür doğrulama hatası."""
    patterns = (
        r"Must be a positive number",
        r"pozitif bir sayı",
        r"required field",
        r"zorunlu",
        r"insufficient",
        r"yetersiz",
        r"exceed",
        r"maximum",
        r"minimum",
        r"invalid",
        r"geçersiz",
    )
    for pat in patterns:
        loc = page.get_by_text(re.compile(pat, re.I))
        try:
            if loc.count() > 0 and loc.first.is_visible():
                return (loc.first.inner_text() or pat).strip()[:200]
        except Exception:  # noqa: BLE001
            return pat
    return None


def assert_limit_form_ready(page: Any, *, price: str, qty: str) -> None:
    """Limit göndermeden önce form hatası var mı kontrol et."""
    del price, qty  # ileride input değeri okuma eklenebilir
    err = form_validation_error(page)
    if err:
        raise RuntimeError(f"Emir formu doğrulanmadı: {err}")


def verify_open_limit_order(
    page: Any,
    *,
    symbol: str,
    side: str,
    price: float,
    qty: float,
    timeout_s: float = 10.0,
) -> bool:
    """
    Open orders sekmesinde limit emrinin göründüğünü doğrula.
    Worker hızlı-limit modunda yanlış pozitif 'done' önler.
    """
    from indicator_bot.infrastructure.fund.tpsl_ui import symbol_needle

    needle = symbol_needle(symbol).lower()
    side_u = side.upper()
    deadline = time.time() + timeout_s
    empty_re = re.compile(
        r"no open orders|start trading|açık emir yok|henüz açık emir",
        re.I,
    )

    while time.time() < deadline:
        _click_open_orders_tab(page)
        page.wait_for_timeout(500)
        try:
            body = page.inner_text("body") or ""
        except Exception:  # noqa: BLE001
            body = ""
        low = body.lower()

        if empty_re.search(body) and needle not in low:
            time.sleep(0.4)
            continue
        if needle not in low:
            time.sleep(0.4)
            continue

        nums: list[float] = []
        for m in re.finditer(r"[\d,]+\.?\d*", body.replace(",", "")):
            try:
                nums.append(float(m.group()))
            except ValueError:
                pass

        price_ok = any(
            abs(n - price) / max(abs(price), 1e-12) < 0.02 for n in nums
        )
        qty_ok = any(
            abs(n - qty) / max(abs(qty), 1e-12) < 0.08 for n in nums if n > 0.5
        )
        if side_u in ("SHORT", "SELL"):
            side_ok = any(k in low for k in ("short", "sell", "satış", "kısa"))
        else:
            side_ok = any(k in low for k in ("long", "buy", "alış", "uzun"))

        if price_ok and qty_ok and side_ok:
            logger.info("Açık limit doğrulandı: %s %s", symbol, side)
            return True
        if needle in low and re.search(r"cancel|iptal", body, re.I):
            logger.info("Açık emir satırı (sembol+iptal): %s", symbol)
            return True
        time.sleep(0.5)

    return False


def cancel_open_orders(page: Any) -> int:
    """
    'Açık emirler' sekmesinde İptal / Cancel tıkla.
    Returns: tıklanan iptal sayısı (tahmini).
    """
    _click_open_orders_tab(page)
    n = 0
    for _ in range(5):
        btn = page.get_by_role(
            "button", name=re.compile(r"İptal|Cancel|X", re.I)
        )
        if btn.count() == 0:
            # ikon buton
            btn = page.locator('button[aria-label*="cancel" i], button[title*="Cancel" i]')
        if btn.count() == 0:
            break
        try:
            btn.first.click()
            n += 1
            page.wait_for_timeout(800)
            # Onay dialog
            conf = page.get_by_role(
                "button", name=re.compile(r"Confirm|Onay|Evet|Yes|İptal et", re.I)
            )
            if conf.count() > 0:
                conf.first.click()
                page.wait_for_timeout(500)
        except Exception:  # noqa: BLE001
            break
    logger.info("İptal edilen açık emir ~%s", n)
    return n


def place_test_limit(
    page: Any,
    *,
    symbol: str = "DOGE",
    side: str = "LONG",
    price: str,
    qty: str = "10",
    shots_dir: Path | None = None,
    cancel_after: bool = True,
) -> None:
    """Mini LIMIT test: sembol → Limit → fiyat/qty → gönder → isteğe bağlı iptal."""
    select_symbol(page, symbol)
    if shots_dir:
        shot(page, shots_dir, "test_01_symbol")
    set_side(page, side)
    set_order_type_limit(page)
    fill_limit_price_qty(page, price=price, qty=qty)
    if shots_dir:
        shot(page, shots_dir, "test_02_filled")
    submit_order(page, side)
    if shots_dir:
        shot(page, shots_dir, "test_03_submitted")
    if cancel_after:
        page.wait_for_timeout(1000)
        cancel_open_orders(page)
        if shots_dir:
            shot(page, shots_dir, "test_04_cancelled")
