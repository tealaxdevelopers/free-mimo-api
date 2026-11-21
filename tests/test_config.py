from config import parse_cookie_input


def test_json_export_filters_domains_and_strips_quotes():
    raw = """[
      {"domain": ".xiaomimimo.com", "name": "xiaomichatbot_serviceToken", "value": "\\"abc\\""},
      {"domain": ".xiaomimimo.com", "name": "userId", "value": "42"},
      {"domain": "account.xiaomi.com", "name": "passToken", "value": "other"}
    ]"""
    header = parse_cookie_input(raw)
    assert "xiaomichatbot_serviceToken=abc" in header
    assert "userId=42" in header
    assert "passToken" not in header
    assert '"' not in header


def test_raw_header_is_normalized():
    raw = 'Cookie: a="1"; b = 2\nc=3'
    header = parse_cookie_input(raw)
    assert "a=1" in header
    assert "b=2" in header
    assert "c=3" in header


def test_netscape_export():
    raw = ".xiaomimimo.com\tTRUE\t/\tFALSE\t0\tuserId\t42"
    assert parse_cookie_input(raw) == "userId=42"
