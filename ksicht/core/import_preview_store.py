import json
import os
import tempfile
import time
import uuid

PREVIEW_TTL_SECONDS = 24 * 60 * 60  # 24 hours


def _preview_path(token: str) -> str:
    parsed = uuid.UUID(str(token))
    return os.path.join(tempfile.gettempdir(), f"ksicht_school_import_{parsed.hex}.json")


def _write_private_json(path: str, data: dict):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


def _cleanup_stale_previews():
    cutoff = time.time() - PREVIEW_TTL_SECONDS
    tmp_dir = tempfile.gettempdir()
    try:
        for name in os.listdir(tmp_dir):
            if not (name.startswith("ksicht_school_import_") and name.endswith(".json")):
                continue
            path = os.path.join(tmp_dir, name)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
            except OSError:
                continue
    except OSError:
        pass


def save_import_preview(user_id: int, payload: dict) -> str:
    _cleanup_stale_previews()
    token = str(uuid.uuid4())
    data = {"user_id": user_id, **payload}
    _write_private_json(_preview_path(token), data)
    return token


def load_import_preview(token: str, user_id: int) -> dict | None:
    try:
        path = _preview_path(token)
    except ValueError:
        return None
    try:
        if os.path.getmtime(path) < time.time() - PREVIEW_TTL_SECONDS:
            delete_import_preview(token)
            return None
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("user_id") != user_id:
        return None
    return data


def update_import_preview(token: str, user_id: int, updates: dict) -> bool:
    data = load_import_preview(token, user_id)
    if data is None:
        return False
    _write_private_json(_preview_path(token), {**data, **updates})
    return True


def delete_import_preview(token: str):
    try:
        path = _preview_path(token)
    except ValueError:
        return
    try:
        os.remove(path)
    except OSError:
        pass
