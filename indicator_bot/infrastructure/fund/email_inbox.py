"""
Breakout magic-link mailleri — Gmail IMAP okuyucu (Faz 34e).

stdlib imaplib + email. Playwright login sırasında:
  1) Portal'a e-posta yazılır
  2) Bu modül gelen kutuda Breakout mailini bekler
  3) Link (tercihen) veya OTP kodu çıkarılır

Gmail: 2FA + Uygulama şifresi gerekir (BREAKOUT_IMAP_PASSWORD).
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
import time
from dataclasses import dataclass
from datetime import timezone
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime

logger = logging.getLogger(__name__)

# Breakout / portal linkleri
_LINK_RE = re.compile(
    r"https?://[^\s<>\"']+",
    re.IGNORECASE,
)
_CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")

_FROM_HINTS = (
    "breakoutprop.com",
    "breakout",
    "noreply",
)
_SUBJECT_HINTS = (
    "breakout",
    "login",
    "sign in",
    "sign-in",
    "magic",
    "verify",
    "verification",
    "code",
    "link",
    "giriş",
    "dogrula",
    "doğrula",
)


@dataclass(frozen=True)
class MagicMail:
    """IMAP'ten okunan tek magic-link / OTP maili."""

    uid: str
    subject: str
    from_addr: str
    links: tuple[str, ...] = ()
    codes: tuple[str, ...] = ()
    raw_preview: str = ""

    @property
    def best_link(self) -> str | None:
        """Önce breakoutprop.com, yoksa ilk https link."""
        for link in self.links:
            if "breakoutprop.com" in link.lower():
                return link.rstrip(").,;\"'")
        return self.links[0].rstrip(").,;\"'") if self.links else None

    @property
    def best_code(self) -> str | None:
        return self.codes[0] if self.codes else None

    def confirm_link_for(self, screen_number: str) -> str | None:
        """Privy tarzı mailde ekran sayısına karşılık gelen link."""
        return find_confirm_link(self.raw_preview, screen_number)


@dataclass
class ImapInboxConfig:
    host: str = "imap.gmail.com"
    port: int = 993
    user: str = ""
    password: str = ""
    mailbox: str = "INBOX"


def decode_mime_header(value: str | None) -> str:
    if not value:
        return ""
    parts: list[str] = []
    for chunk, enc in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts)


def _walk_text(msg: Message) -> str:
    """HTML/plain gövdeyi birleştir (link çıkarmak için)."""
    chunks: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            if ctype not in ("text/plain", "text/html"):
                continue
            try:
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                chunks.append(payload.decode(charset, errors="replace"))
            except Exception:  # noqa: BLE001
                continue
    else:
        try:
            payload = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            chunks.append(payload.decode(charset, errors="replace"))
        except Exception:  # noqa: BLE001
            chunks.append(str(msg.get_payload() or ""))
    return "\n".join(chunks)


def extract_links_and_codes(body: str) -> tuple[list[str], list[str]]:
    """Gövdeden URL + OTP adayları."""
    links: list[str] = []
    for m in _LINK_RE.finditer(body or ""):
        url = m.group(0).rstrip(").,;\"'")
        # HTML entity / tracking kırp
        if url not in links:
            links.append(url)
    # breakout linklerini öne al
    links.sort(key=lambda u: (0 if "breakoutprop.com" in u.lower() else 1, u))

    codes: list[str] = []
    for m in _CODE_RE.finditer(body or ""):
        c = m.group(1)
        # Yıl / uzun id ele: 4–8 hane; 19xx/20xx yıllarını atla
        if c.startswith(("19", "20")) and len(c) == 4:
            continue
        if c not in codes:
            codes.append(c)
    return links, codes


def looks_like_breakout_mail(*, subject: str, from_addr: str, body: str) -> bool:
    blob = f"{subject} {from_addr} {body[:500]}".lower()
    if any(h in from_addr.lower() for h in _FROM_HINTS):
        return True
    if any(h in subject.lower() for h in _SUBJECT_HINTS):
        return True
    if "breakoutprop.com" in blob:
        return True
    return False


def find_confirm_link(body: str, screen_number: str) -> str | None:
    """
    Privy / Breakout onay mailinde ekran sayısına karşılık gelen tıklama linki.

    Örnek: <a href="https://auth.privy.io/...">42</a>
    """
    num = (screen_number or "").strip()
    if not num or not body:
        return None

    # 1) Anchor metni tam sayı
    anchor_pat = re.compile(
        rf'<a[^>]+href=["\']([^"\']+)["\'][^>]*>\s*{re.escape(num)}\s*</a>',
        re.I | re.S,
    )
    m = anchor_pat.search(body)
    if m:
        return m.group(1).rstrip(").,;\"'")

    # 2) Ters sıra: <a ...>42</a> gevşek (arada span vb.)
    loose_pat = re.compile(
        rf'<a[^>]+href=["\']([^"\']+)["\'][^>]*>[\s\S]{{0,80}}?{re.escape(num)}[\s\S]{{0,80}}?</a>',
        re.I,
    )
    m = loose_pat.search(body)
    if m:
        return m.group(1).rstrip(").,;\"'")

    # 3) Sayıya yakın breakout/privy linki (düz metin / HTML)
    links, _ = extract_links_and_codes(body)
    for link in links:
        low = link.lower()
        if num in link and (
            "breakoutprop.com" in low or "privy.io" in low or "auth." in low
        ):
            return link.rstrip(").,;\"'")

    # 4) Mailde tek magic link varsa ve gövdede sayı geçiyorsa
    if num in body and links:
        for link in links:
            if "breakoutprop.com" in link.lower() or "privy.io" in link.lower():
                return link.rstrip(").,;\"'")
        if len(links) == 1:
            return links[0].rstrip(").,;\"'")

    return None


def parse_magic_mail(uid: str, raw_bytes: bytes) -> MagicMail | None:
    msg = email.message_from_bytes(raw_bytes)
    subject = decode_mime_header(msg.get("Subject"))
    from_addr = decode_mime_header(msg.get("From"))
    body = _walk_text(msg)
    if not looks_like_breakout_mail(subject=subject, from_addr=from_addr, body=body):
        return None
    links, codes = extract_links_and_codes(body)
    if not links and not codes:
        return None
    return MagicMail(
        uid=str(uid),
        subject=subject,
        from_addr=from_addr,
        links=tuple(links),
        codes=tuple(codes),
        raw_preview=body[:8000],
    )


class BreakoutImapInbox:
    """Gmail IMAP üzerinden Breakout magic mail bekle."""

    def __init__(self, cfg: ImapInboxConfig) -> None:
        if not cfg.user or not cfg.password:
            raise ValueError(
                "IMAP user/password eksik — BREAKOUT_EMAIL + BREAKOUT_IMAP_PASSWORD"
            )
        self.cfg = cfg

    def _connect(self) -> imaplib.IMAP4_SSL:
        client = imaplib.IMAP4_SSL(self.cfg.host, self.cfg.port)
        client.login(self.cfg.user, self.cfg.password)
        client.select(self.cfg.mailbox)
        return client

    def test_connection(self) -> dict:
        """Bağlantı smoke test (şifre sızdırmaz)."""
        try:
            c = self._connect()
            typ, data = c.search(None, "ALL")
            n = len((data[0] or b"").split()) if typ == "OK" and data else 0
            c.logout()
            return {"ok": True, "mailbox": self.cfg.mailbox, "approx_messages": n}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def wait_for_magic_mail(
        self,
        *,
        after_epoch: float,
        timeout_sec: float = 180.0,
        poll_sec: float = 4.0,
        seen_uids: set[str] | None = None,
    ) -> MagicMail:
        """
        after_epoch'tan sonra gelen Breakout mailini bekle.

        Gmail SINCE gün bazlı olduğu için UID taraması + Date header kontrolü yapılır.
        """
        seen = set(seen_uids or ())
        deadline = time.time() + timeout_sec
        last_err: Exception | None = None

        while time.time() < deadline:
            try:
                found = self._scan_recent(after_epoch=after_epoch, seen=seen)
                if found:
                    return found
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning("IMAP tarama hatası: %s", exc)
            time.sleep(poll_sec)

        msg = "Breakout magic mail gelmedi (timeout)."
        if last_err:
            msg += f" Son hata: {last_err}"
        raise TimeoutError(msg)

    def wait_for_confirm_mail(
        self,
        *,
        screen_number: str,
        after_epoch: float,
        timeout_sec: float = 180.0,
        poll_sec: float = 4.0,
    ) -> MagicMail:
        """
        Ekran sayısı ile eşleşen Breakout onay mailini bekle.

        Mail gövdesinde sayı + tıklanabilir link bulunmalı.
        """
        num = (screen_number or "").strip()
        if not num:
            raise ValueError("screen_number boş")

        deadline = time.time() + timeout_sec
        seen: set[str] = set()
        last_err: Exception | None = None

        while time.time() < deadline:
            try:
                magic = self._scan_recent(
                    after_epoch=after_epoch,
                    seen=seen,
                    must_contain=num,
                )
                if magic:
                    link = find_confirm_link(magic.raw_preview, num)
                    if link or magic.best_link:
                        if not link:
                            link = magic.best_link
                        logger.info(
                            "Onay maili uid=%s sayı=%s link=%s…",
                            magic.uid,
                            num,
                            (link or "")[:80],
                        )
                        return magic
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                logger.warning("IMAP confirm tarama: %s", exc)
            time.sleep(poll_sec)

        msg = f"Breakout onay maili gelmedi (sayı={num}, timeout)."
        if last_err:
            msg += f" Son hata: {last_err}"
        raise TimeoutError(msg)

    def _scan_recent(
        self,
        *,
        after_epoch: float,
        seen: set[str],
        must_contain: str | None = None,
    ) -> MagicMail | None:
        client = self._connect()
        try:
            # Son 30 mesaj yeterli (login anı).
            typ, data = client.search(None, "ALL")
            if typ != "OK" or not data or not data[0]:
                return None
            uids = data[0].split()
            for uid in reversed(uids[-40:]):
                uid_s = uid.decode() if isinstance(uid, bytes) else str(uid)
                if uid_s in seen:
                    continue
                typ2, msg_data = client.fetch(uid, "(RFC822)")
                if typ2 != "OK" or not msg_data or not msg_data[0]:
                    continue
                raw = msg_data[0][1]
                if not isinstance(raw, (bytes, bytearray)):
                    continue
                parsed = email.message_from_bytes(raw)
                date_hdr = parsed.get("Date")
                if date_hdr:
                    try:
                        dt = parsedate_to_datetime(date_hdr)
                        if dt.tzinfo is None:
                            dt = dt.replace(tzinfo=timezone.utc)
                        if dt.timestamp() < after_epoch - 30:
                            # Eski mail — atla ama seen'e ekleme (yeniden bakılabilir)
                            continue
                    except Exception:  # noqa: BLE001
                        pass
                magic = parse_magic_mail(uid_s, bytes(raw))
                seen.add(uid_s)
                if magic:
                    if must_contain and must_contain not in magic.raw_preview:
                        continue
                    logger.info(
                        "Breakout mail bulundu uid=%s subject=%r links=%s codes=%s",
                        uid_s,
                        magic.subject,
                        len(magic.links),
                        len(magic.codes),
                    )
                    return magic
            return None
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass


def imap_config_from_settings(settings: object) -> ImapInboxConfig:
    """Settings dataclass → ImapInboxConfig."""
    email_addr = getattr(settings, "breakout_email", None) or ""
    user = getattr(settings, "breakout_imap_user", None) or email_addr
    return ImapInboxConfig(
        host=getattr(settings, "breakout_imap_host", None) or "imap.gmail.com",
        port=int(getattr(settings, "breakout_imap_port", None) or 993),
        user=(user or "").strip(),
        password=(getattr(settings, "breakout_imap_password", None) or "").strip(),
    )


def imap_configured(settings: object) -> bool:
    """IMAP tam otomatik oturum için yeterli mi?"""
    cfg = imap_config_from_settings(settings)
    return bool(cfg.user and cfg.password)
