from __future__ import annotations

from dataclasses import fields

import pytest
from fastapi.testclient import TestClient

from app import api as api_module
from app import config as config_module


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    """Points the overrides file at a temp location and restores the real
    `settings` singleton's values after the test, so tests never touch the
    developer's real local_settings.json or leak state between tests. Also forces
    the single-tenant (no Google OAuth configured) code path, since these tests
    exercise the global settings endpoints directly."""
    monkeypatch.setattr(config_module, "_OVERRIDES_PATH", tmp_path / "local_settings.json")
    monkeypatch.setattr(api_module.app_settings, "google_client_id", "")
    original = {f.name: getattr(config_module.settings, f.name) for f in fields(config_module.settings)}
    yield config_module.settings
    for name, value in original.items():
        setattr(config_module.settings, name, value)


def test_mask_secret_short_and_long_values():
    assert config_module.mask_secret("") == ""
    assert config_module.mask_secret("short") == "*****"
    assert config_module.mask_secret("sk-abcdefghijklmnop") == "sk-a***********mnop"


def test_update_settings_applies_immediately_and_persists(isolated_settings):
    config_module.update_settings(openai_api_key="sk-new-key", openai_model="gpt-4o-mini")

    assert config_module.settings.openai_api_key == "sk-new-key"
    assert config_module.settings.openai_model == "gpt-4o-mini"
    assert config_module._OVERRIDES_PATH.exists()


def test_update_settings_ignores_blank_fields(isolated_settings):
    config_module.update_settings(openai_api_key="sk-keep-me")
    config_module.update_settings(openai_api_key="", openai_model=None)

    assert config_module.settings.openai_api_key == "sk-keep-me"


def test_settings_snapshot_masks_secrets_but_not_urls(isolated_settings):
    config_module.update_settings(openai_api_key="sk-abcdefghijklmnop", openai_base_url="https://api.openai.com/v1")

    snapshot = config_module.settings_snapshot()

    assert snapshot["openai_base_url"] == "https://api.openai.com/v1"
    assert snapshot["openai_api_key"] == "sk-a***********mnop"
    assert "sk-abcdefghijklmnop" not in str(snapshot)


def test_get_settings_endpoint_returns_masked_snapshot(isolated_settings):
    config_module.update_settings(openai_api_key="sk-abcdefghijklmnop")
    client = TestClient(api_module.app)

    resp = client.get("/api/settings")

    assert resp.status_code == 200
    data = resp.json()
    assert "sk-abcdefghijklmnop" not in str(data)
    assert "llm_configured" in data


def test_post_settings_endpoint_updates_and_applies_immediately(isolated_settings):
    client = TestClient(api_module.app)

    resp = client.post("/api/settings", data={"openai_model": "gemini-2.5-flash", "jira_base_url": "https://acme.atlassian.net"})

    assert resp.status_code == 200
    assert config_module.settings.openai_model == "gemini-2.5-flash"
    assert config_module.settings.jira_base_url == "https://acme.atlassian.net"
