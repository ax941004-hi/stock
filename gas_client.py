"""Google Apps Script (Google 試算表) API 連線模組。"""

from __future__ import annotations

import json
import time
from typing import Any

import requests
import streamlit as st


class GasConnectionError(Exception):
    """與 Google Apps Script 溝通失敗時拋出。"""


def get_gas_config() -> tuple[str, str]:
    """從 .streamlit/secrets.toml 讀取 GAS_WEB_APP_URL 與 API_KEY。"""
    try:
        url = str(st.secrets["GAS_WEB_APP_URL"]).strip()
        api_key = str(st.secrets["API_KEY"]).strip()
    except Exception as exc:
        raise GasConnectionError(
            "找不到 .streamlit/secrets.toml 中的 GAS_WEB_APP_URL 或 API_KEY設定。"
        ) from exc

    if not url or not api_key:
        raise GasConnectionError("GAS_WEB_APP_URL 或 API_KEY 不可為空白。")
    return url, api_key


def _post_gas(action: str, payload: dict[str, Any] | None = None, timeout: int = 15) -> dict[str, Any]:
    """統一發送 POST 請求至 Google Apps Script 並解析回傳 JSON。"""
    url, api_key = get_gas_config()
    body: dict[str, Any] = {"action": action, "api_key": api_key}
    if payload:
        body.update(payload)

    try:
        resp = requests.post(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.Timeout as exc:
        raise GasConnectionError("連線 Google 試算表逾時，請檢查網路或稍後再試。") from exc
    except requests.RequestException as exc:
        raise GasConnectionError(f"無法連線至 Google Apps Script：{exc}") from exc

    if resp.status_code in (401, 403):
        raise GasConnectionError(
            f"Google Apps Script 回傳 HTTP {resp.status_code}（未授權存取）："
            "請確認在 Apps Script 部署時，「誰可以存取」已設定為「所有人 (Anyone)」，且已部署最新版本。"
        )
    if resp.status_code >= 400:
        raise GasConnectionError(f"Google Apps Script 回傳錯誤狀態碼 HTTP {resp.status_code}。")

    text = resp.text.strip()
    if text.startswith("<!DOCTYPE") or text.startswith("<html"):
        raise GasConnectionError(
            "收到 Google 登入頁面而非資料：請確認 Apps Script 部署設定的「誰可以存取」已選擇「所有人 (Anyone)」。"
        )

    try:
        data = resp.json()
    except ValueError as exc:
        preview = text[:120].replace("\n", " ")
        raise GasConnectionError(
            f"Apps Script 回傳格式非 JSON（可能尚未部署最新 Code.js）：{preview}"
        ) from exc

    if not isinstance(data, dict) or not data.get("ok"):
        err_msg = data.get("error", "未知錯誤") if isinstance(data, dict) else "回應格式錯誤"
        raise GasConnectionError(str(err_msg))

    return data


def ping_connection() -> dict[str, Any]:
    """測試與 Google 試算表的連線狀態並回傳診斷資訊。"""
    t0 = time.perf_counter()
    try:
        data = _post_gas("ping", timeout=12)
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "connected": True,
            "latency_ms": latency_ms,
            "spreadsheet_name": data.get("spreadsheet_name", "Google 試算表"),
            "sheets": data.get("sheets", []),
            "server_time": data.get("server_time", ""),
            "error": "",
        }
    except GasConnectionError as exc:
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            "connected": False,
            "latency_ms": latency_ms,
            "spreadsheet_name": "",
            "sheets": [],
            "server_time": "",
            "error": str(exc),
        }


@st.cache_data(ttl=120, show_spinner=False)
def list_users() -> list[dict[str, Any]]:
    data = _post_gas("list_users")
    return list(data.get("users", []))


def clear_gas_caches() -> None:
    """清除試算表讀取快取，讓新增/修改/刪除後立刻取得最新資料。"""
    list_users.clear()
    list_holdings.clear()


def login_user(user_id: str, password: str = "") -> dict[str, Any]:
    data = _post_gas("login", {"user_id": user_id, "password": password})
    return dict(data["user"])


def update_nickname(user_id: str, new_nickname: str) -> dict[str, Any]:
    data = _post_gas("update_nickname", {"user_id": user_id, "new_nickname": new_nickname})
    clear_gas_caches()
    return dict(data["user"])


def update_password(user_id: str, old_password: str, new_password: str) -> None:
    _post_gas(
        "update_password",
        {"user_id": user_id, "old_password": old_password, "new_password": new_password},
    )


@st.cache_data(ttl=120, show_spinner=False)
def list_holdings(user_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    data = _post_gas("list_holdings", {"user_id": user_id})
    return list(data.get("holdings", [])), list(data.get("users", []))


def add_holding(
    user_id: str,
    stock_code: str,
    stock_name: str,
    shares: float,
    avg_cost: float,
    note: str = "",
) -> dict[str, Any]:
    data = _post_gas(
        "add_holding",
        {
            "user_id": user_id,
            "stock_code": stock_code.strip().upper(),
            "stock_name": stock_name.strip(),
            "shares": float(shares),
            "avg_cost": float(avg_cost),
            "note": note.strip(),
        },
    )
    clear_gas_caches()
    return dict(data["holding"])


def update_holding(
    holding_id: str,
    requester_id: str,
    stock_code: str,
    stock_name: str,
    shares: float,
    avg_cost: float,
    note: str = "",
    target_user_id: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "id": holding_id,
        "requester_id": requester_id,
        "stock_code": stock_code.strip().upper(),
        "stock_name": stock_name.strip(),
        "shares": float(shares),
        "avg_cost": float(avg_cost),
        "note": note.strip(),
    }
    if target_user_id:
        payload["user_id"] = target_user_id
    _post_gas("update_holding", payload)
    clear_gas_caches()


def delete_holding(holding_id: str, requester_id: str) -> None:
    _post_gas("delete_holding", {"id": holding_id, "requester_id": requester_id})
    clear_gas_caches()
