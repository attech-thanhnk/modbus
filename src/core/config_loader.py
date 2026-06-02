"""
Configuration loader for Smart Shelter.

Loads the tracked base config, overlays config.local.yaml, then applies selected
environment variables for secrets and deployment-specific values.
"""
from __future__ import annotations

import copy
import os
from typing import Any

import yaml


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
DEFAULT_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config", "config.yaml")
LOCAL_CONFIG_PATH = os.path.join(PROJECT_ROOT, "config", "config.local.yaml")


def _read_yaml(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return data if isinstance(data, dict) else {}


def deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _set_if_env(cfg: dict[str, Any], env_name: str, path: tuple[str, ...]) -> None:
    value = os.getenv(env_name)
    if value is None or value == "":
        return
    node = cfg
    for part in path[:-1]:
        node = node.setdefault(part, {})
    node[path[-1]] = value


def _set_first_camera_rtsp_if_env(cfg: dict[str, Any], env_name: str) -> None:
    value = os.getenv(env_name)
    if value is None or value == "":
        return
    cameras = cfg.get("cameras")
    if isinstance(cameras, list) and cameras and isinstance(cameras[0], dict):
        cameras[0]["rtsp"] = value
        return
    cfg.setdefault("camera", {})["rtsp"] = value


def _apply_env(cfg: dict[str, Any]) -> dict[str, Any]:
    _set_if_env(cfg, "SHELTER_ID", ("mqtt", "shelter_id"))
    _set_if_env(cfg, "SHELTER_MQTT_HOST", ("mqtt", "host"))
    _set_if_env(cfg, "SHELTER_MQTT_USERNAME", ("mqtt", "username"))
    _set_if_env(cfg, "SHELTER_MQTT_PASSWORD", ("mqtt", "password"))
    _set_if_env(cfg, "SHELTER_POSTGRES_PASSWORD", ("postgres", "password"))
    _set_if_env(cfg, "SHELTER_CAMERA_RTSP", ("camera", "rtsp"))
    _set_if_env(cfg, "SHELTER_TELEGRAM_TOKEN", ("alerts", "telegram", "token"))
    _set_if_env(cfg, "SHELTER_TELEGRAM_CHAT_ID", ("alerts", "telegram", "chat_id"))
    _set_if_env(cfg, "SHELTER_EMAIL_RECIPIENT", ("alerts", "email", "recipient"))
    _set_if_env(cfg, "SHELTER_EMAIL_SMTP_HOST", ("alerts", "email", "smtp_host"))
    _set_if_env(cfg, "SHELTER_AUTH_SECRET", ("auth", "session_secret"))
    _set_if_env(cfg, "SHELTER_VIEWER_PASSWORD_HASH", ("auth", "accounts", "viewer", "password_hash"))
    _set_if_env(cfg, "SHELTER_TECHNICIAN_PASSWORD_HASH", ("auth", "accounts", "technician", "password_hash"))
    _set_if_env(cfg, "SHELTER_ADMIN_PASSWORD_HASH", ("auth", "accounts", "admin", "password_hash"))
    _set_if_env(cfg, "SHELTER_ADMIN_PIN", ("auth", "users", "admin", "pin"))
    _set_if_env(cfg, "SHELTER_TECHNICIAN_PIN", ("auth", "users", "technician", "pin"))
    _set_first_camera_rtsp_if_env(cfg, "SHELTER_CAMERA_RTSP")
    _set_first_camera_rtsp_if_env(cfg, "SHELTER_CAMERA_CAM01_RTSP")
    return cfg


def load_config(path: str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    base = _read_yaml(path)
    local_path = LOCAL_CONFIG_PATH
    if os.path.abspath(path) != os.path.abspath(DEFAULT_CONFIG_PATH):
        local_path = os.path.splitext(path)[0] + ".local.yaml"
    cfg = deep_merge(base, _read_yaml(local_path))
    return _apply_env(cfg)


def save_config_overlay(update: dict[str, Any], path: str = LOCAL_CONFIG_PATH) -> None:
    current = _read_yaml(path)
    merged = deep_merge(current, update)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(merged, f, allow_unicode=True, sort_keys=False)
