"""
config.py içindeki _parse_symbol_map_string ve _load_symbol_map testleri.

Saf JSON parse + env okuma; HTTP yok.
"""

from __future__ import annotations

from indicator_bot.infrastructure.config import (
    _load_symbol_map,
    _parse_symbol_map_string,
)


# ─────────────────────────────────────────────────────────────────────────────
# _parse_symbol_map_string — JSON metnini dict'e
# ─────────────────────────────────────────────────────────────────────────────
class TestParseSymbolMapString:
    def test_valid_json_object(self):
        result = _parse_symbol_map_string(
            '{"XBTUSDT":"BTCUSDT","ETHUSDT":"ETHUSDT"}', source="test"
        )
        assert result == {"XBTUSDT": "BTCUSDT", "ETHUSDT": "ETHUSDT"}

    def test_keys_and_values_uppercased(self):
        result = _parse_symbol_map_string(
            '{"xbtusdt":"btcusdt"}', source="test"
        )
        assert result == {"XBTUSDT": "BTCUSDT"}

    def test_invalid_json_returns_none(self):
        """Hatalı JSON → None (log var, exception yok)."""
        result = _parse_symbol_map_string("{not valid}", source="test")
        assert result is None

    def test_json_array_returns_none(self):
        """Array geldi → None; sözlük bekliyoruz."""
        result = _parse_symbol_map_string("[1, 2, 3]", source="test")
        assert result is None

    def test_json_string_returns_none(self):
        result = _parse_symbol_map_string('"just a string"', source="test")
        assert result is None

    def test_empty_object_returns_empty_dict(self):
        result = _parse_symbol_map_string("{}", source="test")
        assert result == {}

    def test_non_string_values_skipped(self):
        """Anahtar/değer string değilse o eşleşme atlanır; diğerleri kalır."""
        result = _parse_symbol_map_string(
            '{"XBTUSDT":"BTCUSDT","ETH":123,"BNB":null}', source="test"
        )
        assert result == {"XBTUSDT": "BTCUSDT"}


# ─────────────────────────────────────────────────────────────────────────────
# _load_symbol_map — env değişkenlerinden okuma
# ─────────────────────────────────────────────────────────────────────────────
class TestLoadSymbolMap:
    def test_inline_json_env_used_first(self, monkeypatch):
        """SYMBOL_MAP_JSON varsa o öncelikli."""
        monkeypatch.setenv("SYMBOL_MAP_JSON", '{"X":"Y"}')
        monkeypatch.delenv("SYMBOL_MAP_PATH", raising=False)
        assert _load_symbol_map() == {"X": "Y"}

    def test_file_path_used_when_no_inline(self, monkeypatch, tmp_path):
        """SYMBOL_MAP_JSON yoksa SYMBOL_MAP_PATH okunur."""
        f = tmp_path / "symbols.json"
        f.write_text('{"A":"B","C":"D"}', encoding="utf-8")
        monkeypatch.delenv("SYMBOL_MAP_JSON", raising=False)
        monkeypatch.setenv("SYMBOL_MAP_PATH", str(f))
        assert _load_symbol_map() == {"A": "B", "C": "D"}

    def test_no_env_returns_empty(self, monkeypatch):
        """Hiçbir env yok → boş dict."""
        monkeypatch.delenv("SYMBOL_MAP_JSON", raising=False)
        monkeypatch.delenv("SYMBOL_MAP_PATH", raising=False)
        assert _load_symbol_map() == {}

    def test_missing_file_path_returns_empty(self, monkeypatch):
        """Path dolu ama dosya yok → boş dict (log warn)."""
        monkeypatch.delenv("SYMBOL_MAP_JSON", raising=False)
        monkeypatch.setenv("SYMBOL_MAP_PATH", "/nonexistent/path/symbols.json")
        assert _load_symbol_map() == {}

    def test_invalid_inline_falls_through_to_path(self, monkeypatch, tmp_path):
        """Inline JSON bozuksa path'e geçer — fallback davranışı."""
        f = tmp_path / "symbols.json"
        f.write_text('{"Z":"W"}', encoding="utf-8")
        monkeypatch.setenv("SYMBOL_MAP_JSON", "{not valid}")
        monkeypatch.setenv("SYMBOL_MAP_PATH", str(f))
        assert _load_symbol_map() == {"Z": "W"}
