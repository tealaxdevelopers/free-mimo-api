from mimo_api.config import parse_cookie_input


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


# ---------------------------------------------------------------- web search + API key
from mimo_api import config  # noqa: E402


def test_web_search_values_are_normalized():
    values = (0, 1, 2, 7, -3, "disabled", "AUTO", "enabled", True, False, "2", None)
    assert [config.parse_web_search(v) for v in values] == [0, 1, 2, 2, 0, 0, 1, 2, 1, 0, 2, None]
    assert config.parse_web_search("maybe") is None


def test_web_search_can_be_set_by_name_in_env_and_in_config_json(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("MIMO_WEB_SEARCH", raising=False)
    (tmp_path / "config.json").write_text('{"web_search_status": "enabled"}', encoding="utf-8")
    assert config.load_config().web_search_status == 2

    monkeypatch.setenv("MIMO_WEB_SEARCH", "auto")
    assert config.load_config().web_search_status == 1

    monkeypatch.setenv("MIMO_WEB_SEARCH", "bogus")  # unusable env value: keep the config.json one
    assert config.load_config().web_search_status == 2


def test_generated_api_key_is_saved_but_never_printed(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "PROJECT_ROOT", str(tmp_path))
    cfg = config.AppConfig(host="0.0.0.0")
    config._enforce_auth(cfg)

    key = (tmp_path / ".api_key").read_text(encoding="utf-8").strip()
    assert key.startswith("sk-mimo-") and cfg.api_key == key
    captured = capsys.readouterr()
    assert key not in captured.out and key not in captured.err
    assert ".api_key" in captured.err

    again = config.AppConfig(host="0.0.0.0")
    config._enforce_auth(again)  # the saved key is reused
    assert again.api_key == key


def test_loopback_bind_needs_no_api_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_ROOT", str(tmp_path))
    cfg = config.AppConfig(host="127.0.0.1")
    config._enforce_auth(cfg)
    assert cfg.api_key is None
    assert not (tmp_path / ".api_key").exists()
