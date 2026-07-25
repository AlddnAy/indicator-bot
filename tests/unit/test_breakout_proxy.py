"""BREAKOUT_PROXY_URL parse testleri."""

from indicator_bot.infrastructure.fund.playwright_terminal import parse_proxy_url


def test_parse_http_user_pass():
    p = parse_proxy_url("http://user:s3cret@proxy.example:8080")
    assert p == {
        "server": "http://proxy.example:8080",
        "username": "user",
        "password": "s3cret",
    }


def test_parse_socks5():
    p = parse_proxy_url("socks5://u:p@1.2.3.4:1080")
    assert p["server"] == "socks5://1.2.3.4:1080"
    assert p["username"] == "u"
    assert p["password"] == "p"


def test_parse_empty():
    assert parse_proxy_url("") is None
    assert parse_proxy_url(None) is None


def test_parse_host_only_defaults_http():
    p = parse_proxy_url("proxy.example:3128")
    assert p == {"server": "http://proxy.example:3128"}
