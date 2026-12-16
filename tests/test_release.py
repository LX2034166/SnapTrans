"""不依赖远端服务或本机配置的发布前回归检查。"""
import json
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from snap_trans import config, model_manager
from snap_trans.translator import DeepSeekTranslator, _chat_endpoint


def test_preferences_are_separate_and_legacy_engine_falls_back(tmp_path):
    path = tmp_path / "config.json"
    prefs = config.load_config(path)
    assert prefs.default_engine == "offline" and not prefs.smart_routing
    prefs.default_engine = "retired"
    prefs.smart_routing = True
    prefs.api_key = "synthetic"
    config.save_config(prefs, path)
    assert "api_key" not in json.loads(path.read_text(encoding="utf-8"))
    assert "synthetic" not in repr(prefs)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json", "settings.json"]
    loaded = config.load_config(path)
    assert loaded.default_engine == "offline" and not loaded.smart_routing
    assert loaded.api_key == prefs.api_key
    loaded.api_key = ""
    config.save_config(loaded, path)
    assert not config.load_config(path).api_key


def test_migration_preserves_unknown_fields_and_is_idempotent(monkeypatch):
    path = Path("demo/config.json")
    private = path.with_name("settings.json")
    initial = {"theme": {"color": "dark"}, "hotkey_capture": "Alt+Y"}
    data = {path: {**initial, "api_key": "synthetic"}, private: {"version": 1}}
    monkeypatch.setattr(config, "_read_object", lambda p: data[p].copy())
    monkeypatch.setattr(config, "_write_object", lambda p, obj: data.update({p: obj}))
    assert config.migrate_legacy_key(path)
    assert data[path] == initial
    assert data[private] == {"version": 1, "api_key": "synthetic"}
    assert not config.migrate_legacy_key(path)


def test_migration_conflict_and_failed_verification_keep_original(monkeypatch):
    path = Path("demo/config.json")
    current = {"api_key": "synthetic"}
    state = {"api_key": "different"}
    monkeypatch.setattr(config, "_read_object", lambda p: (current if p == path else state).copy())
    writes = []
    monkeypatch.setattr(config, "_write_object", lambda p, obj: writes.append(p.name))
    with pytest.raises(ValueError):
        config.migrate_legacy_key(path)
    assert not writes
    state.clear()
    with pytest.raises(OSError):
        config.migrate_legacy_key(path)
    assert writes == ["settings.json"]


def test_corrupt_settings_fail_closed(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError):
        config.save_config(config.AppConfig(), tmp_path / "config.json")
    assert settings.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("base", [
    "http://example.org", "https://user@example.org", "https://example.org?other",
    "https://example.org/#other", "http://localhost.example.org", "https://example.org:invalid",
])
def test_unsafe_endpoints_are_rejected(base):
    with pytest.raises(ValueError):
        _chat_endpoint(base)


def test_chat_uses_validated_endpoint_and_streams_without_network(monkeypatch):
    original_client = httpx.Client
    partials = []

    def handler(request):
        assert str(request.url) == "http://127.0.0.1:8080/v1/chat/completions"
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"示例"}}]}\n\ndata: [DONE]\n')

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        return original_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    output, _, _ = DeepSeekTranslator().translate_stream(
        "sample", "synthetic", base_url="http://127.0.0.1:8080/v1/", on_delta=partials.append
    )
    assert output == "示例" and partials == ["示例"]


def test_error_bodies_and_redirects_are_not_forwarded(monkeypatch):
    original_client = httpx.Client
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(307, text="private-body", headers={"Location": "https://other.invalid"})

    monkeypatch.setattr(httpx, "Client", lambda **kw: original_client(
        transport=httpx.MockTransport(handler), **kw))
    tr = DeepSeekTranslator()
    ok, message = tr.test_connection("synthetic")
    assert not ok and "307" in message and "private-body" not in message
    with pytest.raises(RuntimeError, match="307") as failure:
        tr.translate_stream("sample", "synthetic")
    assert "private-body" not in str(failure.value)
    assert calls == ["api.deepseek.com", "api.deepseek.com"]


def test_download_failure_never_installs_or_converts(tmp_path):
    with patch.object(model_manager, "snapshot_download", side_effect=OSError) as download, \
            patch.object(model_manager, "_download_and_convert_from_modelscope") as convert:
        with pytest.raises(RuntimeError):
            model_manager.ensure_nllb_model(model_dir=tmp_path)
        assert download.call_count == len(model_manager.HF_ENDPOINTS)
        assert all(call.kwargs["token"] is False for call in download.call_args_list)
        convert.assert_not_called()
