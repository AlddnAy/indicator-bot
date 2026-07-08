"""
Esnek webhook JSON çıkarımı testleri — alarm mesajı etiket önekli olabilir.
(ör. "BNB-mesdicator-bullish. {json}")
"""
from indicator_bot.delivery.http.routes import _extract_json_object


class TestExtractJsonObject:
    def test_label_prefixed_message(self):
        msg = 'BNB-mesdicator-bullish. {"islem":"LONG","sembol":"BNBUSDT"}'
        r = _extract_json_object(msg)
        assert r == {"islem": "LONG", "sembol": "BNBUSDT"}

    def test_plain_json(self):
        assert _extract_json_object('{"islem":"SHORT"}') == {"islem": "SHORT"}

    def test_no_json_returns_none(self):
        assert _extract_json_object("sadece metin") is None

    def test_trailing_text_after_json(self):
        msg = 'etiket {"a":1} son'
        assert _extract_json_object(msg) == {"a": 1}

    def test_broken_json_returns_none(self):
        assert _extract_json_object('label {bozuk json') is None
