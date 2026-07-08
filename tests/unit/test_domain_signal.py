"""
Domain katmanı testleri — `parse_signal_from_webhook_dict` ve `_normalize_tradingview_symbol`.

Domain saf iş kurallarını içerir; bu testler hiçbir HTTP / dosya / Binance bağımlılığı
kullanmaz — yalnızca dict alıp Signal nesnesi veya DomainValidationError döndürür.

Test grupları:
    1. Sembol normalize (BINANCE: öneki, .P perpet eki)
    2. islem doğrulama (LONG/SHORT/yanlış değer)
    3. sembol doğrulama (boş, eksik)
    4. Sabit hacim modu (hacim zorunluluğu, tipi, pozitiflik)
    5. Risk modu — stop_loss
    6. Risk modu — stop_yuzde
    7. risk_yuzde sınırları
    8. tp_r sınırları
    9. stop_loss ve stop_yuzde aynı anda → stop_loss kazanır
    10. uses_risk_sizing() davranışı
"""

from __future__ import annotations

import pytest

from indicator_bot.domain.errors import DomainValidationError
from indicator_bot.domain.signal import (
    TradeSide,
    _normalize_tradingview_symbol,
    parse_signal_from_webhook_dict,
)


# ─────────────────────────────────────────────────────────────────────────────
# 1. Sembol normalize — TradingView'ın türlü formatları
# ─────────────────────────────────────────────────────────────────────────────
class TestNormalizeSymbol:
    """TradingView sembolünü Binance'e yakın forma dönüştürme."""

    def test_strips_exchange_prefix(self):
        """'BINANCE:BTCUSDT' → 'BTCUSDT'"""
        assert _normalize_tradingview_symbol("BINANCE:BTCUSDT") == "BTCUSDT"

    def test_strips_perpetual_dot_p(self):
        """'.P' perpet eki temizlenmeli — TV future sembolü için."""
        assert _normalize_tradingview_symbol("BTCUSDT.P") == "BTCUSDT"

    def test_strips_both_prefix_and_suffix(self):
        """Önek + son ek beraber temizlenmeli."""
        assert _normalize_tradingview_symbol("BINANCE:BTCUSDT.P") == "BTCUSDT"

    def test_uppercases(self):
        """Küçük harf sembol büyük harfe."""
        assert _normalize_tradingview_symbol("btcusdt") == "BTCUSDT"

    def test_strips_whitespace(self):
        assert _normalize_tradingview_symbol("  BTCUSDT  ") == "BTCUSDT"

    def test_no_prefix_no_suffix_returns_uppercase(self):
        """Önek/son ek yoksa olduğu gibi (büyük harfle)."""
        assert _normalize_tradingview_symbol("ETHUSDT") == "ETHUSDT"


# ─────────────────────────────────────────────────────────────────────────────
# 2. islem alanı doğrulaması
# ─────────────────────────────────────────────────────────────────────────────
class TestIslemValidation:
    def test_long_accepted(self):
        s = parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01})
        assert s.side == TradeSide.LONG

    def test_short_accepted(self):
        s = parse_signal_from_webhook_dict({"islem": "SHORT", "sembol": "BTCUSDT", "hacim": 0.01})
        assert s.side == TradeSide.SHORT

    def test_lowercase_normalized_to_upper(self):
        """'long' → LONG; küçük harf de kabul edilmeli."""
        s = parse_signal_from_webhook_dict({"islem": "long", "sembol": "BTCUSDT", "hacim": 0.01})
        assert s.side == TradeSide.LONG

    def test_unknown_side_rejected(self):
        """LONG/SHORT dışı değer → hata."""
        with pytest.raises(DomainValidationError, match="LONG veya SHORT"):
            parse_signal_from_webhook_dict({"islem": "BUY", "sembol": "BTCUSDT", "hacim": 0.01})

    def test_missing_islem_rejected(self):
        """islem alanı yoksa hata; "islem ve sembol gerekli" mesajı."""
        with pytest.raises(DomainValidationError, match="islem ve sembol"):
            parse_signal_from_webhook_dict({"sembol": "BTCUSDT", "hacim": 0.01})

    def test_empty_islem_rejected(self):
        """Boş islem → hata."""
        with pytest.raises(DomainValidationError, match="boş olamaz"):
            parse_signal_from_webhook_dict({"islem": "", "sembol": "BTCUSDT", "hacim": 0.01})


# ─────────────────────────────────────────────────────────────────────────────
# 3. sembol alanı doğrulaması
# ─────────────────────────────────────────────────────────────────────────────
class TestSembolValidation:
    def test_missing_sembol_rejected(self):
        with pytest.raises(DomainValidationError, match="islem ve sembol"):
            parse_signal_from_webhook_dict({"islem": "LONG", "hacim": 0.01})

    def test_empty_sembol_rejected(self):
        with pytest.raises(DomainValidationError, match="boş olamaz"):
            parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "", "hacim": 0.01})

    def test_sembol_normalized_in_signal(self):
        """Domain Signal nesnesinin symbol_tv'si normalize edilmiş hâlde olmalı."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BINANCE:BTCUSDT.P", "hacim": 0.01}
        )
        assert s.symbol_tv == "BTCUSDT"


# ─────────────────────────────────────────────────────────────────────────────
# 4. Sabit hacim modu — hacim zorunlu ve > 0
# ─────────────────────────────────────────────────────────────────────────────
class TestFixedVolumeMode:
    def test_valid_volume_accepted(self):
        s = parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.001})
        assert s.volume == 0.001
        assert s.uses_risk_sizing() is False

    def test_missing_hacim_rejected_when_no_risk(self):
        """Risk modu yoksa hacim zorunlu."""
        with pytest.raises(DomainValidationError, match="hacim"):
            parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT"})

    def test_zero_hacim_rejected(self):
        """hacim 0 → hata (pozitif olmalı)."""
        with pytest.raises(DomainValidationError, match=">"):
            parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0})

    def test_negative_hacim_rejected(self):
        with pytest.raises(DomainValidationError, match=">"):
            parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": -1})

    def test_non_numeric_hacim_rejected(self):
        with pytest.raises(DomainValidationError, match="sayı"):
            parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": "abc"})

    def test_string_numeric_hacim_accepted(self):
        """'0.01' → 0.01 (TV bazen string gönderir)."""
        s = parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": "0.01"})
        assert s.volume == 0.01


# ─────────────────────────────────────────────────────────────────────────────
# 5. Risk modu — stop_loss (mutlak fiyat)
# ─────────────────────────────────────────────────────────────────────────────
class TestRiskModeStopLoss:
    def test_stop_loss_sets_risk_mode(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 60000}
        )
        assert s.stop_loss == 60000.0
        assert s.uses_risk_sizing() is True

    def test_stop_loss_zero_rejected(self):
        with pytest.raises(DomainValidationError, match="stop_loss > 0"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 0}
            )

    def test_stop_loss_non_numeric_rejected(self):
        with pytest.raises(DomainValidationError, match="stop_loss sayı"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": "abc"}
            )

    def test_risk_mode_hacim_optional(self):
        """Risk modu varsa hacim 0 / yokluk kabul (executor risk_yuzde'den boyut hesaplar)."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 60000}
        )
        assert s.volume == 0.0  # yedek varsayılan


# ─────────────────────────────────────────────────────────────────────────────
# 6. Risk modu — stop_yuzde
# ─────────────────────────────────────────────────────────────────────────────
class TestRiskModeStopPercent:
    def test_stop_yuzde_valid(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1.5}
        )
        assert s.stop_yuzde == 1.5
        assert s.uses_risk_sizing() is True

    def test_stop_yuzde_at_lower_bound_rejected(self):
        """0 < stop_yuzde < 100; 0 hariç tutulmalı."""
        with pytest.raises(DomainValidationError, match="0 ile 100"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 0}
            )

    def test_stop_yuzde_at_upper_bound_rejected(self):
        with pytest.raises(DomainValidationError, match="0 ile 100"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 100}
            )

    def test_stop_yuzde_negative_rejected(self):
        with pytest.raises(DomainValidationError, match="0 ile 100"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": -5}
            )


# ─────────────────────────────────────────────────────────────────────────────
# 7. risk_yuzde
# ─────────────────────────────────────────────────────────────────────────────
class TestRiskYuzde:
    def test_default_is_one(self):
        """risk_yuzde verilmediğinde 1.0 varsayılan."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1}
        )
        assert s.risk_yuzde == 1.0

    def test_custom_value_accepted(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 0.5}
        )
        assert s.risk_yuzde == 0.5

    def test_out_of_range_rejected(self):
        with pytest.raises(DomainValidationError, match="0 ile 100"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 0}
            )
        with pytest.raises(DomainValidationError, match="0 ile 100"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "risk_yuzde": 200}
            )


# ─────────────────────────────────────────────────────────────────────────────
# 8. tp_r
# ─────────────────────────────────────────────────────────────────────────────
class TestTpR:
    def test_default_is_two(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1}
        )
        assert s.tp_r == 2.0

    def test_zero_accepted_means_no_tp(self):
        """tp_r=0: kullanıcı TP istemiyor — domain bunu kabul etmeli."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "tp_r": 0}
        )
        assert s.tp_r == 0.0

    def test_negative_rejected(self):
        with pytest.raises(DomainValidationError, match="negatif"):
            parse_signal_from_webhook_dict(
                {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1, "tp_r": -1}
            )


# ─────────────────────────────────────────────────────────────────────────────
# 9. stop_loss ve stop_yuzde aynı anda → stop_loss kazanır (stop_yuzde sıfırlanır)
# ─────────────────────────────────────────────────────────────────────────────
class TestStopPrecedence:
    def test_stop_loss_wins_over_stop_yuzde(self):
        """İki alan da verildiyse mutlak stop_loss kullanılır; stop_yuzde silinir."""
        s = parse_signal_from_webhook_dict(
            {
                "islem": "LONG",
                "sembol": "BTCUSDT",
                "stop_loss": 60000,
                "stop_yuzde": 1.5,
            }
        )
        assert s.stop_loss == 60000.0
        assert s.stop_yuzde is None  # silinmiş olmalı


# ─────────────────────────────────────────────────────────────────────────────
# 10. uses_risk_sizing() davranışı
# ─────────────────────────────────────────────────────────────────────────────
class TestUsesRiskSizing:
    def test_false_when_only_volume(self):
        s = parse_signal_from_webhook_dict({"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01})
        assert s.uses_risk_sizing() is False

    def test_true_when_stop_loss(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_loss": 60000}
        )
        assert s.uses_risk_sizing() is True

    def test_true_when_stop_yuzde(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "stop_yuzde": 1.5}
        )
        assert s.uses_risk_sizing() is True


# ─────────────────────────────────────────────────────────────────────────────
# 11. Girdi şekli kontrolleri
# ─────────────────────────────────────────────────────────────────────────────
class TestInputShape:
    def test_none_rejected(self):
        with pytest.raises(DomainValidationError):
            parse_signal_from_webhook_dict(None)

    def test_empty_dict_rejected(self):
        with pytest.raises(DomainValidationError):
            parse_signal_from_webhook_dict({})

    def test_list_rejected(self):
        """JSON array gelirse — kabul etme."""
        with pytest.raises(DomainValidationError):
            parse_signal_from_webhook_dict([1, 2, 3])


# ─────────────────────────────────────────────────────────────────────────────
# 12. Faz B — timeframe / strategy alanları
# ─────────────────────────────────────────────────────────────────────────────
class TestTimeframeAndStrategy:
    def test_default_none(self):
        """Yokken alanlar None — geri uyumluluk."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01}
        )
        assert s.timeframe is None
        assert s.strategy is None

    def test_timeframe_parsed(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01, "timeframe": "5m"}
        )
        assert s.timeframe == "5m"

    def test_timeframe_lowercased(self):
        """TV bazen '5M' yazar — alt harfe normalize."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01, "timeframe": "1H"}
        )
        assert s.timeframe == "1h"

    def test_timeframe_empty_string_becomes_none(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01, "timeframe": "  "}
        )
        assert s.timeframe is None

    def test_strategy_parsed(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01,
             "strategy": "RSI-divergence"}
        )
        assert s.strategy == "RSI-divergence"

    def test_strategy_case_preserved(self):
        """Strateji etiketinde case korunmalı (insan okuyacak)."""
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01,
             "strategy": "EMA-Cross"}
        )
        assert s.strategy == "EMA-Cross"

    def test_strategy_empty_string_becomes_none(self):
        s = parse_signal_from_webhook_dict(
            {"islem": "LONG", "sembol": "BTCUSDT", "hacim": 0.01, "strategy": ""}
        )
        assert s.strategy is None

    def test_both_with_risk_mode(self):
        """Risk modunda da timeframe + strategy doğru parse edilmeli."""
        s = parse_signal_from_webhook_dict(
            {
                "islem": "SHORT", "sembol": "ETHUSDT",
                "stop_yuzde": 1.5, "risk_yuzde": 0.5, "tp_r": 2,
                "timeframe": "1h", "strategy": "Trend-break",
            }
        )
        assert s.timeframe == "1h"
        assert s.strategy == "Trend-break"
        assert s.uses_risk_sizing() is True
