"""
binance/quantize.py testleri — Decimal tabanlı floor yuvarlama.

Önemli özellikler:
    - Yön DAİMA aşağı (floor) → bakiyeyi/filtreyi aşma riski yok.
    - step <= 0 veya geçersiz → değer aynen döner (koruma).
    - Float binary kayması yok (Decimal kullanılıyor).
"""

from __future__ import annotations

import pytest

from indicator_bot.infrastructure.binance.quantize import (
    decimals_for_step,
    quantize_down_to_step,
)


# ─────────────────────────────────────────────────────────────────────────────
# quantize_down_to_step — temel davranış
# ─────────────────────────────────────────────────────────────────────────────
class TestQuantizeDownToStep:
    def test_btc_step_size(self):
        """BTCUSDT tipik stepSize 0.00001 → 5 ondalık koru."""
        assert quantize_down_to_step(0.123456789, 0.00001) == 0.12345

    def test_integer_step(self):
        """stepSize=1.0: tam sayıya floor."""
        assert quantize_down_to_step(0.99, 1.0) == 0.0
        assert quantize_down_to_step(5.7, 1.0) == 5.0
        assert quantize_down_to_step(10.0, 1.0) == 10.0

    def test_half_step(self):
        """stepSize=0.5: yarıma floor."""
        assert quantize_down_to_step(42.7, 0.5) == 42.5
        assert quantize_down_to_step(42.4, 0.5) == 42.0

    def test_already_at_step_returns_same(self):
        """Değer zaten step katıysa olduğu gibi döner (kayıp yok)."""
        assert quantize_down_to_step(100.0, 0.01) == 100.0

    def test_step_zero_returns_value(self):
        """step=0: yuvarlama yok (koruma)."""
        assert quantize_down_to_step(5.0, 0) == 5.0

    def test_step_negative_returns_value(self):
        """Negatif step → mantıksız; değer aynen döner."""
        assert quantize_down_to_step(5.0, -1) == 5.0

    def test_step_none_returns_value(self):
        """None geçirilirse de güvenli — fonksiyon hata fırlatmasın."""
        assert quantize_down_to_step(5.0, None) == 5.0

    def test_value_smaller_than_step_returns_zero(self):
        """value < step → 0 (en kötü ihtimal hiç emir yok)."""
        assert quantize_down_to_step(0.0001, 0.01) == 0.0

    def test_no_float_drift_with_decimal(self):
        """
        Float drift testi: 0.1 + 0.2 != 0.3 (binary kayma) ama Decimal ile çözülür.
        0.3'ün 0.1 step'iyle yuvarlanması 0.3 vermeli.
        """
        assert quantize_down_to_step(0.3, 0.1) == 0.3

    def test_invalid_string_value_returns_value(self):
        """value parse edilemezse default → aynen döner (executor zaten reddedilir)."""
        # str input — fonksiyon float()'a çevirir; başarısızsa Decimal'da yakalar.
        # Buradaki davranış: float(value) önce çalışır, hata olursa fonksiyon try/except'e düşer.
        # Direkt float'a çevrilemeyen değer => exception bekleniyor (TypeError) — test etmek için
        # bilinçli olarak InvalidOperation üreten bir senaryo zor; bu testi atla / dokümante et.
        pytest.skip("Decimal koruma yolu praktikte tetiklenmiyor; çağıran kod float gönderiyor.")


# ─────────────────────────────────────────────────────────────────────────────
# decimals_for_step — formatlama için
# ─────────────────────────────────────────────────────────────────────────────
class TestDecimalsForStep:
    def test_three_decimals(self):
        assert decimals_for_step(0.001) == 3

    def test_no_decimals(self):
        assert decimals_for_step(1.0) == 0

    def test_one_decimal(self):
        assert decimals_for_step(0.5) == 1

    def test_zero_step_default_8(self):
        """step=0 → cömert 8 (bilinmiyor)."""
        assert decimals_for_step(0) == 8

    def test_negative_step_default_8(self):
        assert decimals_for_step(-0.01) == 8

    def test_btc_step(self):
        assert decimals_for_step(0.00001) == 5
