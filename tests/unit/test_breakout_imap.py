"""IMAP magic-mail parse birim testleri (ağ yok)."""

from __future__ import annotations

from indicator_bot.infrastructure.fund.email_inbox import (
    extract_links_and_codes,
    find_confirm_link,
    looks_like_breakout_mail,
    parse_magic_mail,
)


class TestExtract:
    def test_prefers_breakout_link(self):
        body = (
            "Click https://example.com/x and "
            "https://portal.breakoutprop.com/auth/magic?token=abc123 to sign in. "
            "Code 482913"
        )
        links, codes = extract_links_and_codes(body)
        assert links[0].startswith("https://portal.breakoutprop.com")
        assert "482913" in codes

    def test_skips_year_like_code(self):
        _, codes = extract_links_and_codes("Year 2026 code 551122")
        assert "2026" not in codes
        assert "551122" in codes


class TestParse:
    def test_parse_raw_email(self):
        raw = (
            b"From: noreply@breakoutprop.com\r\n"
            b"Subject: Sign in to Breakout\r\n"
            b"Date: Sat, 11 Jul 2026 07:00:00 +0000\r\n"
            b"\r\n"
            b"Open https://portal.breakoutprop.com/verify?t=xyz\r\n"
        )
        m = parse_magic_mail("1", raw)
        assert m is not None
        assert m.best_link and "breakoutprop.com" in m.best_link

    def test_rejects_unrelated(self):
        raw = (
            b"From: news@newsletter.com\r\n"
            b"Subject: Weekly digest\r\n\r\n"
            b"Hello https://example.com\r\n"
        )
        assert parse_magic_mail("2", raw) is None

    def test_looks_like(self):
        assert looks_like_breakout_mail(
            subject="Login", from_addr="x@breakoutprop.com", body=""
        )


class TestConfirmLink:
    def test_anchor_text_match(self):
        body = (
            '<a href="https://auth.privy.io/api/v1/passwordless/confirm?token=abc">42</a>'
            " other numbers 17 99"
        )
        assert find_confirm_link(body, "42") == (
            "https://auth.privy.io/api/v1/passwordless/confirm?token=abc"
        )

    def test_href_contains_number(self):
        body = "Click https://portal.breakoutprop.com/verify?code=77&x=1 for login"
        assert find_confirm_link(body, "77") is not None

    def test_wrong_number_returns_none(self):
        body = '<a href="https://auth.privy.io/x">17</a>'
        assert find_confirm_link(body, "42") is None
