import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes import model_settings
from app.core.config import settings
from app.services.llm.client import LLMClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(model_settings, "_CONFIG_PATH", tmp_path / "settings.enc")
    monkeypatch.setattr(model_settings, "_LOOPBACK", {"127.0.0.1", "testclient"})
    for field in model_settings._FIELDS:
        monkeypatch.setattr(settings, field, getattr(settings, field))
    app = FastAPI()
    app.include_router(model_settings.router, prefix="/models")
    with TestClient(app, base_url="http://127.0.0.1") as local:
        yield local


def test_models_survive_restart_and_clear_overrides(client):
    defaults = client.get("/models").json()
    chat = {"model": "chat-test", "base_url": "https://chat.example/v1", "api_key": "test-chat-key"}
    judge = {"model": "judge-test", "base_url": "https://judge.example/v1", "api_key": "test-judge-key"}
    body = {"revision": defaults["revision"], "chat": chat, "judge": judge}
    result = client.post("/models", json=body)
    assert result.status_code == 200
    assert result.json() == client.get("/models").json()
    for model in (chat, judge):
        assert model["api_key"] not in result.text
        assert model["api_key"] not in model_settings._CONFIG_PATH.read_text()
    assert LLMClient().model == "chat-test"
    settings.llm_api_key = None
    settings.ragas_judge_api_key = None
    model_settings.load_model_settings()
    assert LLMClient().api_key == "test-chat-key"
    assert settings.ragas_judge_api_key == "test-judge-key"
    assert client.post("/models", json=body).status_code == 409

    body.update(revision=result.json()["revision"], judge=None)
    chat.update(api_key="", model="new-chat")
    saved = client.post("/models", json=body).json()
    assert saved["judge"] is None
    assert settings.ragas_judge_api_key is None
    assert LLMClient().api_key == "test-chat-key"
    assert LLMClient().model == "new-chat"
    reset = client.delete("/models", params={"revision": saved["revision"]})
    assert reset.json() == defaults
    assert not model_settings._CONFIG_PATH.exists()


def test_saved_key_cannot_be_redirected(client):
    chat = {"model": "test", "base_url": "https://chat.example", "api_key": "unit-test-secret"}
    result = client.post("/models", json={"revision": "default", "chat": chat})
    chat.update(base_url="https://other.example", api_key="")
    blocked = client.post("/models", json={"revision": result.json()["revision"], "chat": chat})
    assert blocked.status_code == 400
    assert client.get("/models").json() == result.json()
    assert LLMClient().base_url == "https://chat.example"
    assert client.get("/models", headers={"Origin": "https://external.example"}).status_code == 403
    assert client.get("/models", headers={"Host": "external.example"}).status_code == 403
