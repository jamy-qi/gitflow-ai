"""Local, application-wide overrides for the chat and evaluation clients."""

import hashlib
import json
import logging
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, SecretStr

from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token


_CONFIG_PATH = Path(__file__).resolve().parents[3] / ".data" / "model-settings.enc"
_LOCK = Lock()
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_FIELDS = ("llm_base_url", "llm_model", "llm_api_key",
           "ragas_judge_base_url", "ragas_judge_model", "ragas_judge_api_key")
_DEFAULTS = {key: getattr(settings, key) for key in _FIELDS}


def require_local(request: Request) -> None:
    # The rest of this demo has no login. Only the local UI can manage credentials.
    origin = request.headers.get("origin")
    allowed = {value.strip() for value in settings.cors_origins.split(",")}
    if (not request.client or request.client.host not in _LOOPBACK
            or request.url.hostname not in _LOOPBACK
            or (origin and (origin not in allowed or urlsplit(origin).hostname not in _LOOPBACK))):
        raise HTTPException(403, "模型设置仅允许从本机的受信任前端访问。")


router = APIRouter(dependencies=[Depends(require_local)])


class ModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    base_url: str
    model: str
    api_key: SecretStr | None = None


class ModelUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: str
    chat: ModelInput
    judge: ModelInput | None = None


def _read() -> tuple[str, dict]:
    try:
        encrypted = _CONFIG_PATH.read_bytes()
    except FileNotFoundError:
        return "default", _DEFAULTS
    try:
        data = decrypt_token(encrypted.decode("ascii"), settings.token_encryption_key)
        values = json.loads(data or "")
        if not isinstance(values, dict) or values.keys() != _DEFAULTS.keys():
            raise ValueError
    except ValueError:
        raise HTTPException(500, "无法读取模型设置，请检查后端 TOKEN_ENCRYPTION_KEY 和配置文件。") from None
    return hashlib.sha256(encrypted).hexdigest(), values


def load_model_settings() -> None:
    if not _CONFIG_PATH.exists():
        return
    try:
        _, values = _read()
    except (HTTPException, OSError):
        logging.getLogger(__name__).error("无法加载模型设置，使用后端默认配置。")
        return
    # Existing clients import this shared Settings instance. Publish all fields together.
    settings.__dict__.update(values)


def _public(revision: str, values: dict) -> dict:
    return {
        "revision": revision,
        "chat": {
            "base_url": values["llm_base_url"],
            "model": values["llm_model"],
            "has_key": bool(values["llm_api_key"]),
        },
        "judge": {
            "base_url": values["ragas_judge_base_url"] or values["llm_base_url"],
            "model": values["ragas_judge_model"] or values["llm_model"],
            "has_key": bool(values["ragas_judge_api_key"]),
        } if any(values[key] for key in _FIELDS if key.startswith("ragas_")) else None,
    }


def _resolve(model: ModelInput, prefix: str, previous: dict) -> dict:
    url = model.base_url.rstrip("/")
    try:
        parts = urlsplit(url)
        if parts.port == 0:
            raise ValueError
    except ValueError:
        raise HTTPException(400, "请检查 API 地址和端口。") from None
    if (not parts.hostname or parts.username is not None or "?" in url or "#" in url
            or any(char.isspace() or char == "\\" for char in url)
            or not (parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOOPBACK))):
        raise HTTPException(400, "请填写 HTTPS API 基础地址，本机服务可使用 HTTP。")
    if not model.model or len(model.model) > 200:
        raise HTTPException(400, "请填写有效的模型名称。")

    key = model.api_key.get_secret_value().strip() if model.api_key else ""
    old_url = previous[f"{prefix}_base_url"] or previous["llm_base_url"]
    # Never forward an existing credential to a replacement endpoint.
    if not key and old_url.rstrip("/") == url:
        key = previous[f"{prefix}_api_key"]
    if not key or not key.isascii() or any(c.isspace() or not c.isprintable() for c in key):
        raise HTTPException(400, "请填写有效的 API Key。更换 API 地址时需重新输入密钥。")
    return {f"{prefix}_base_url": url, f"{prefix}_model": model.model, f"{prefix}_api_key": key}


@router.get("")
def get_models() -> dict:
    with _LOCK:
        return _public(*_read())


@router.post("")
def save_models(body: ModelUpdate) -> dict:
    with _LOCK:
        revision, previous = _read()
        if revision != body.revision:
            raise HTTPException(409, "设置已更新，请刷新页面后重新编辑。")
        values = _resolve(body.chat, "llm", previous)
        if body.judge:
            values.update(_resolve(body.judge, "ragas_judge", previous))
        else:
            values.update(ragas_judge_base_url=None, ragas_judge_model=None, ragas_judge_api_key=None)

        encrypted = encrypt_token(json.dumps(values), settings.token_encryption_key).encode("ascii")
        _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        temp = NamedTemporaryFile(dir=_CONFIG_PATH.parent, delete=False)
        try:
            with temp:
                temp.write(encrypted)
            os.replace(temp.name, _CONFIG_PATH)
        finally:
            Path(temp.name).unlink(missing_ok=True)
        settings.__dict__.update(values)
        return _public(hashlib.sha256(encrypted).hexdigest(), values)


@router.delete("")
def restore_defaults(revision: str) -> dict:
    with _LOCK:
        current, _ = _read()
        if revision != current:
            raise HTTPException(409, "设置已更新，请刷新页面后重新编辑。")
        _CONFIG_PATH.unlink(missing_ok=True)
        settings.__dict__.update(_DEFAULTS)
        return _public("default", _DEFAULTS)
