import subprocess
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.routes import repos
from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token
from app.db.models import Conversation, Document, Repository
from app.db.session import get_db


@pytest.fixture
def projects(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'projects.db'}")
    for model in (Repository, Conversation, Document):
        model.__table__.create(engine)
    with Session(engine) as db:
        first = Repository(owner="acme", name="alpha", full_name="acme/alpha", github_id=1,
                           clone_url="https://origin-secret@github.com/acme/alpha.git",
                           github_token_encrypted=encrypt_token("old-token", settings.token_encryption_key))
        second = Repository(owner="acme", name="beta", full_name="acme/beta")
        db.add_all([first, second])
        db.flush()
        db.add(Conversation(repo_id=first.id, title="Original conversation"))
        db.add(Document(repo_id=first.id, source_type="note", source_id=uuid4(), title="Original note", content="Keep this"))
        db.commit()
        first_id, second_id = first.id, second.id

    def database():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.include_router(repos.router, prefix="/api/repos")
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        yield client, engine, first_id, second_id
    engine.dispose()


def checkout(tmp_path, name, origin):
    path = tmp_path / name
    subprocess.run(["git", "init", "--quiet", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "remote", "add", "origin", origin], check=True)
    return path


def test_updates_only_selected_project_and_preserves_data(projects, tmp_path, monkeypatch):
    client, engine, first_id, second_id = projects
    endpoint = f"/api/repos/{first_id}/settings"
    path = checkout(tmp_path, "alpha", "https://github.com/ACME/ALPHA.git")

    saved = client.get(endpoint)
    assert saved.json()["clone_url"] == "https://github.com/acme/alpha.git"
    assert saved.json()["has_access_token"] is True
    assert "old-token" not in saved.text
    assert "origin-secret" not in saved.text

    response = client.patch(endpoint, json={"local_path": str(path), "token": ""})
    assert response.status_code == 200
    assert response.json()["checkout_mode"] == "local"
    assert response.json()["id"] == str(first_id)

    async def get_repo(self, owner, repo):
        assert (owner, repo, self.token) == ("acme", "alpha", "new-token")
        return {"id": 1}

    monkeypatch.setattr(repos.GitHubClient, "get_repo", get_repo)
    response = client.patch(endpoint, json={"token": "new-token"})
    assert response.status_code == 200
    assert response.json()["local_path"] == str(path.resolve())
    assert "new-token" not in response.text
    with Session(engine) as db:
        assert decrypt_token(db.get(Repository, first_id).github_token_encrypted, settings.token_encryption_key) == "new-token"
        assert db.get(Repository, second_id).local_path is None
        assert db.get(Repository, second_id).github_token_encrypted is None
        assert db.scalars(select(Conversation).where(Conversation.repo_id == first_id)).one().title == "Original conversation"
        assert db.scalars(select(Document).where(Document.repo_id == first_id)).one().title == "Original note"

    response = client.patch(endpoint, json={"local_path": None})
    assert response.json()["checkout_mode"] == "managed"
    assert response.json()["local_path"] is None
    assert (path / ".git").is_dir()


@pytest.mark.parametrize("origin", ["https://github.com/acme/beta.git", "https://elsewhere.example/acme/alpha.git"])
def test_rejects_checkout_of_another_project(projects, tmp_path, origin):
    client, _, first_id, _ = projects
    endpoint = f"/api/repos/{first_id}/settings"
    path = checkout(tmp_path, "other", origin)
    response = client.patch(endpoint, json={"local_path": str(path)})
    assert response.status_code == 400
    assert client.get(endpoint).json()["local_path"] is None
    assert client.patch(endpoint, json={"clone_url": origin}).status_code == 422


def test_invalid_token_does_not_save_path_or_replace_existing_token(projects, tmp_path, monkeypatch):
    client, engine, first_id, _ = projects
    path = checkout(tmp_path, "alpha", "https://github.com/acme/alpha.git")

    async def get_repo(self, owner, repo):
        request = httpx.Request("GET", "https://api.github.com/repos/acme/alpha")
        raise httpx.HTTPStatusError("denied", request=request, response=httpx.Response(404, request=request))

    monkeypatch.setattr(repos.GitHubClient, "get_repo", get_repo)
    response = client.patch(f"/api/repos/{first_id}/settings", json={"local_path": str(path), "token": "bad-token"})
    assert response.status_code == 400
    assert "bad-token" not in response.text
    with Session(engine) as db:
        row = db.get(Repository, first_id)
        assert row.local_path is None
        assert decrypt_token(row.github_token_encrypted, settings.token_encryption_key) == "old-token"
