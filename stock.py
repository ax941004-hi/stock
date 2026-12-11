"""台股個人與團隊收益統計網頁 (Streamlit 主程式 - 支援手機瀏覽 / 深色與白天主題 / 台新稅費計算)。"""

from __future__ import annotations

from datetime import datetime
import html
import math
from typing import Any

import pandas as pd
import streamlit as st

from gas_client import (
    GasConnectionError,
    add_holding,
    clear_gas_caches,
    delete_holding,
    list_holdings,
    list_users,
    login_user,
    ping_connection,
    update_holding,
    update_nickname,
    update_password,
)
from tw_market import (
    PERIOD_OPTIONS,
    build_multi_stock_compare_chart,
    build_single_stock_chart,
    fetch_tw_histories_batch,
    fetch_tw_history,
    fetch_tw_intraday,
    fetch_tw_intraday_batch,
    fetch_tw_quote,
    fetch_tw_quotes_batch,
    normalize_tw_code,
)

st.set_page_config(
    page_title="台股收益統計",
    page_icon="📈",
    layout="centered",
    initial_sidebar_state="auto",
)

FONT_SIZE_PRESETS: dict[str, int] = {
    "字體：小 (14px)": 14,
    "字體：標準 (16px)": 16,
    "字體：大 (18px)": 18,
    "字體：特大 (21px)": 21,
}

CHART_HEIGHT_PRESETS: dict[str, int] = {
    "精簡（手機推薦）": 180,
    "標準": 230,
    "較大": 285,
}

TAISHIN_DISCOUNT_PRESETS: dict[str, float] = {
    "台新 2.8折 (一般戶預設)": 0.28,
    "台新 2折": 0.20,
    "台新 1.8折": 0.18,
    "台新 1折": 0.10,
    "無折扣 (原價)": 1.00,
}


def _is_tw_etf(code: str) -> bool:
    """判斷是否為台股 ETF（00 開頭，如 0050、00878、006208，證交稅為 0.1%）。"""
    clean = normalize_tw_code(code)
    return clean.startswith("00")


def _calc_taishin_net_metrics(
    code: str,
    shares: float,
    avg_cost: float,
    cur_price: float | None,
    fee_discount: float = 0.28,
) -> dict[str, float]:
    """依台新證券電子下單規則計算含手續費總成本、預估賣出淨市值（扣手續費與證交稅）及淨損益。"""
    raw_buy = shares * avg_cost
    min_fee = 1.0 if shares < 1000 else 20.0
    buy_fee = float(max(min_fee, math.floor(raw_buy * 0.001425 * fee_discount))) if raw_buy > 0 else 0.0
    total_cost = raw_buy + buy_fee

    if cur_price is None or cur_price <= 0:
        return {
            "buy_fee": buy_fee,
            "sell_fee": 0.0,
            "sell_tax": 0.0,
            "total_fees": buy_fee,
            "total_cost": total_cost,
            "net_market_value": total_cost,
            "net_pnl": 0.0,
            "net_ret_pct": 0.0,
        }

    raw_sell = shares * cur_price
    sell_fee = float(max(min_fee, math.floor(raw_sell * 0.001425 * fee_discount)))
    tax_rate = 0.001 if _is_tw_etf(code) else 0.003
    sell_tax = float(math.floor(raw_sell * tax_rate))

    net_market_value = raw_sell - sell_fee - sell_tax
    net_pnl = net_market_value - total_cost
    net_ret_pct = (net_pnl / total_cost * 100.0) if total_cost > 0 else 0.0

    return {
        "buy_fee": buy_fee,
        "sell_fee": sell_fee,
        "sell_tax": sell_tax,
        "total_fees": buy_fee + sell_fee + sell_tax,
        "total_cost": total_cost,
        "net_market_value": net_market_value,
        "net_pnl": net_pnl,
        "net_ret_pct": net_ret_pct,
    }


def _init_session_state() -> None:
    defaults: dict[str, Any] = {
        "current_user": None,
        "gas_status": None,
        "gas_checked_at": "",
        "selected_codes": None,
        "selected_members": None,
        "dark_mode": False,
        "font_label": "字體：標準 (16px)",
        "chart_height_label": "精簡（手機推薦）",
        "fee_preset_label": "台新 2.8折 (一般戶預設)",
        "include_fees": True,
        "trend_code_input": "0050",
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _inject_theme_css(dark_mode: bool, font_px: int) -> None:
    if dark_mode:
        bg = "#0b0f19"
        surface = "#111827"
        surface_alt = "#1e293b"
        border = "#334155"
        text = "#f1f5f9"
        muted = "#94a3b8"
        input_bg = "#1e293b"
        btn_bg = "#1e293b"
        btn_hover = "#334155"
        table_hover = "rgba(148, 163, 184, 0.12)"
    else:
        bg = "#ffffff"
        surface = "#f8fafc"
        surface_alt = "#f1f5f9"
        border = "#e2e8f0"
        text = "#0f172a"
        muted = "#475569"
        input_bg = "#ffffff"
        btn_bg = "#f8fafc"
        btn_hover = "#e2e8f0"
        table_hover = "rgba(15, 23, 42, 0.04)"

    h1_px = int(round(font_px * 1.45))
    h2_px = int(round(font_px * 1.2))
    kpi_val_px = int(round(font_px * 1.3))
    small_px = max(12, int(round(font_px * 0.85)))

    st.markdown(
        f"""
        <style>
        html, body, .stApp,
        [data-testid="stAppViewContainer"],
        [data-testid="stMain"],
        [data-testid="stMainBlockContainer"] {{
            background-color: {bg} !important;
            color: {text} !important;
            font-size: {font_px}px !important;
            overflow-x: hidden !important;
        }}
        [data-testid="stHeader"],
        [data-testid="stToolbar"],
        [data-testid="stDecoration"] {{
            background-color: {bg} !important;
            color: {text} !important;
        }}
        [data-testid="stSidebar"], [data-testid="stSidebarContent"] {{
            background-color: {surface} !important;
            color: {text} !important;
            border-right: 1px solid {border};
        }}
        .block-container {{
            max-width: 900px !important;
            padding-top: 0.85rem !important;
            padding-bottom: 2.2rem !important;
            padding-left: 0.8rem !important;
            padding-right: 0.8rem !important;
        }}
        /* 讓頂部第一排（深色/白天切換 + 字體大小 + 刷新/登出）在手機上保持清晰並排 */
        [data-testid="stHorizontalBlock"]:first-of-type {{
            flex-wrap: nowrap !important;
            gap: 6px !important;
            align-items: center !important;
        }}
        [data-testid="stHorizontalBlock"]:first-of-type > [data-testid="column"] {{
            min-width: 0 !important;
            padding: 0 !important;
        }}
        [data-testid="stHorizontalBlock"]:first-of-type button,
        [data-testid="stHorizontalBlock"]:first-of-type [data-baseweb="select"] > div {{
            min-height: 38px !important;
            height: 38px !important;
            padding-left: 8px !important;
            padding-right: 8px !important;
            font-size: 13px !important;
        }}
        /* 防止手機上 Altair 圖表超出螢幕產生右側空白 */
        [data-testid="stArrowVegaLiteChart"],
        .vega-embed {{
            width: 100% !important;
            max-width: 100% !important;
            overflow-x: hidden !important;
        }}
        .stApp h1 {{
            font-size: {h1_px}px !important;
            color: {text} !important;
            margin: 0.3rem 0 0.4rem 0 !important;
        }}
        .stApp h2, .stApp h3 {{
            font-size: {h2_px}px !important;
            color: {text} !important;
        }}
        .stApp p, .stApp label, .stApp span, .stApp div {{
            color: inherit;
        }}
        .stMarkdown p, .stCaption, [data-testid="stCaptionContainer"] {{
            font-size: {small_px}px !important;
            color: {muted} !important;
        }}
        [data-testid="stWidgetLabel"] p {{
            font-size: {small_px}px !important;
            color: {text} !important;
            font-weight: 600 !important;
        }}
        [data-testid="stVerticalBlockBorderWrapper"],
        [data-testid="stExpander"] {{
            background-color: {surface} !important;
            border-color: {border} !important;
            border-radius: 12px !important;
        }}
        [data-testid="stExpander"] summary,
        [data-testid="stExpander"] summary p {{
            color: {text} !important;
            font-size: {font_px}px !important;
        }}
        input, textarea,
        [data-baseweb="input"] > div,
        [data-baseweb="select"] > div {{
            background-color: {input_bg} !important;
            color: {text} !important;
            border-color: {border} !important;
            font-size: {font_px}px !important;
        }}
        [data-baseweb="select"] span,
        [data-baseweb="select"] input {{
            color: {text} !important;
        }}
        [data-baseweb="popover"] ul,
        [data-baseweb="menu"],
        [role="listbox"] {{
            background-color: {surface} !important;
            color: {text} !important;
        }}
        [role="option"] {{
            background-color: {surface} !important;
            color: {text} !important;
        }}
        [role="option"]:hover {{
            background-color: {surface_alt} !important;
        }}
        button[kind="secondary"], button[data-testid="stBaseButton-secondary"] {{
            background-color: {btn_bg} !important;
            color: {text} !important;
            border: 1px solid {border} !important;
            font-size: {small_px}px !important;
        }}
        button[kind="secondary"]:hover, button[data-testid="stBaseButton-secondary"]:hover {{
            background-color: {btn_hover} !important;
        }}
        .kpi-grid {{
            display: grid;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 8px;
            margin: 8px 0 12px 0;
        }}
        .kpi-card {{
            padding: 10px 12px;
            border-radius: 12px;
            border: 1px solid {border};
            background-color: {surface};
        }}
        .kpi-label {{
            font-size: {small_px}px;
            color: {muted};
            margin-bottom: 3px;
        }}
        .kpi-value {{
            font-size: {kpi_val_px}px;
            font-weight: 700;
            line-height: 1.2;
            word-break: break-word;
        }}
        .kpi-sub {{
            font-size: 11px;
            color: {muted};
            margin-top: 3px;
        }}
        .tw-up {{ color: #ef4444 !important; font-weight: 700; }}
        .tw-down {{ color: #22c55e !important; font-weight: 700; }}
        .tw-flat {{ color: {text} !important; }}
        .status-pill {{
            display: inline-block;
            padding: 4px 10px;
            border-radius: 999px;
            font-size: {small_px}px;
            font-weight: 600;
        }}
        .status-ok {{
            background: rgba(34, 197, 94, 0.14);
            color: #16a34a !important;
            border: 1px solid rgba(34, 197, 94, 0.35);
        }}
        .status-err {{
            background: rgba(239, 68, 68, 0.14);
            color: #ef4444 !important;
            border: 1px solid rgba(239, 68, 68, 0.35);
        }}
        .table-wrap {{
            width: 100%;
            overflow-x: auto;
            -webkit-overflow-scrolling: touch;
            border: 1px solid {border};
            border-radius: 12px;
            background-color: {surface};
            margin-bottom: 12px;
        }}
        table.stock-table {{
            width: 100%;
            border-collapse: collapse;
            font-size: {small_px}px;
            color: {text};
            white-space: nowrap;
        }}
        table.stock-table th {{
            background-color: {surface_alt};
            color: {muted};
            font-weight: 700;
            text-align: right;
            padding: 9px 10px;
            border-bottom: 1px solid {border};
        }}
        table.stock-table th.left, table.stock-table td.left {{
            text-align: left;
        }}
        table.stock-table td {{
            text-align: right;
            padding: 8px 10px;
            border-bottom: 1px solid {border};
        }}
        table.stock-table tr:last-child td {{
            border-bottom: none;
        }}
        table.stock-table tr:hover td {{
            background-color: {table_hover};
        }}
        @media (max-width: 768px) {{
            .block-container {{
                padding-top: 0.65rem !important;
                padding-left: 0.65rem !important;
                padding-right: 0.65rem !important;
            }}
            .kpi-grid {{
                grid-template-columns: repeat(2, minmax(0, 1fr));
                gap: 7px;
            }}
            .kpi-card {{
                padding: 9px 10px;
            }}
            table.stock-table th, table.stock-table td {{
                padding: 7px 8px;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def _toggle_theme_cb() -> None:
    st.session_state.dark_mode = not st.session_state.dark_mode


def _clear_all_caches() -> None:
    clear_gas_caches()
    fetch_tw_quote.clear()
    fetch_tw_quotes_batch.clear()
    fetch_tw_history.clear()
    fetch_tw_histories_batch.clear()
    fetch_tw_intraday.clear()
    fetch_tw_intraday_batch.clear()


def _render_unified_top_bar(is_logged_in: bool) -> tuple[bool, int]:
    """頂部工具列：清楚顯示「深色/白天切換」與「字體大小」，登入後並排「刷新」與「登出」。"""
    if is_logged_in:
        c_theme, c_font, c_refresh, c_logout = st.columns([1.15, 1.45, 0.85, 0.85], gap="small")
    else:
        c_theme, c_font = st.columns([1.0, 1.3], gap="small")
        c_refresh = None
        c_logout = None

    with c_theme:
        btn_label = "☀️ 白天模式" if st.session_state.dark_mode else "🌙 深色模式"
        st.button(btn_label, use_container_width=True, key="btn_toggle_theme", on_click=_toggle_theme_cb)

    with c_font:
        font_keys = list(FONT_SIZE_PRESETS.keys())
        if st.session_state.font_label not in font_keys:
            st.session_state.font_label = font_keys[1]
        font_idx = font_keys.index(st.session_state.font_label)
        st.session_state.font_label = st.selectbox(
            "字體大小",
            font_keys,
            index=font_idx,
            label_visibility="collapsed",
            key="sel_font_size",
        )

    if is_logged_in and c_refresh is not None and c_logout is not None:
        with c_refresh:
            if st.button("🔄 刷新", use_container_width=True, key="btn_top_refresh"):
                _clear_all_caches()
                st.rerun()
        with c_logout:
            if st.button("🚪 登出", use_container_width=True, key="btn_top_logout"):
                st.session_state.current_user = None
                st.session_state.selected_codes = None
                st.session_state.selected_members = None
                st.rerun()

    dark_mode = bool(st.session_state.dark_mode)
    font_px = FONT_SIZE_PRESETS.get(st.session_state.font_label, 16)
    return dark_mode, font_px


def _refresh_gas_status() -> dict[str, Any]:
    status = ping_connection()
    st.session_state.gas_status = status
    st.session_state.gas_checked_at = datetime.now().strftime("%H:%M:%S")
    return status


def _render_connection_status(container: Any) -> dict[str, Any]:
    status = st.session_state.gas_status
    if status is None:
        with st.spinner("正在檢查 Google 試算表連線..."):
            status = _refresh_gas_status()

    checked_at = st.session_state.gas_checked_at
    with container:
        if status.get("connected"):
            st.markdown(
                '<span class="status-pill status-ok">● Google 試算表已連線</span>',
                unsafe_allow_html=True,
            )
            st.caption(
                f"試算表：**{status.get('spreadsheet_name')}**  \n"
                f"延遲：{status.get('latency_ms')} ms ｜ 檢查：{checked_at}"
            )
        else:
            st.markdown(
                '<span class="status-pill status-err">● Google 試算表未連線</span>',
                unsafe_allow_html=True,
            )
            st.error(status.get("error") or "連線失敗")
            with st.expander("查看連線排查步驟"):
                st.markdown(
                    """
                    1. 開啟 Google 試算表 →「擴充功能」→「Apps Script」。
                    2. 貼上專案內的 `Code.js` 內容並儲存。
                    3. 在 Apps Script 左側「專案設定」→「指令碼屬性」新增 `API_KEY`（值須與 `.streamlit/secrets.toml` 相同）。
                    4. 點選「部署」→「新增部署作業（或管理部署作業）」→ 類型選「網頁應用程式」。
                    5. 「執行身分」選 **我**，「誰可以存取」務必選 **所有人 (Anyone)**，並確認 `.streamlit/secrets.toml` 的 `GAS_WEB_APP_URL` 正確。
                    """
                )

        if st.button("🔄 重新測試試算表連線", use_container_width=True, key="btn_retest_gas"):
            _refresh_gas_status()
            st.rerun()

    return status


def _profit_css_class(val: float) -> str:
    if val > 0:
        return "tw-up"
    if val < 0:
        return "tw-down"
    return "tw-flat"


def _render_kpi_cards(
    total_cost: float,
    total_value: float,
    total_pnl: float,
    total_ret_pct: float,
    total_fees: float,
    include_fees: bool,
) -> None:
    pnl_cls = _profit_css_class(total_pnl)
    sign = "+" if total_pnl > 0 else ""
    pct_sign = "+" if total_ret_pct > 0 else ""
    fee_note = f"含買入手續費（總稅費約 {total_fees:,.0f} 元）" if include_fees else "未計手續費與證交稅"
    val_note = "已扣賣出手續費與證交稅" if include_fees else "未扣賣出稅費"

    st.markdown(
        f"""
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">總投入成本</div>
                <div class="kpi-value">NT$ {total_cost:,.0f}</div>
                <div class="kpi-sub">{fee_note}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">目前淨市值</div>
                <div class="kpi-value">NT$ {total_value:,.0f}</div>
                <div class="kpi-sub">{val_note}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">目前淨收益（損益）</div>
                <div class="kpi-value {pnl_cls}">{sign}{total_pnl:,.0f} 元</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">淨報酬率</div>
                <div class="kpi-value {pnl_cls}">{pct_sign}{total_ret_pct:.2f}%</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_html_table(headers: list[tuple[str, bool]], rows_html: list[str]) -> None:
    """輸出跟隨深色/白天主題與字體大小、在手機可左右滑動的表格。"""
    th_cells = "".join(
        f'<th class="{"left" if is_left else ""}">{html.escape(title)}</th>'
        for title, is_left in headers
    )
    body = "".join(rows_html)
    st.markdown(
        f"""
        <div class="table-wrap">
            <table class="stock-table">
                <thead><tr>{th_cells}</tr></thead>
                <tbody>{body}</tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_login_page(gas_status: dict[str, Any]) -> None:
    st.title("📈 台股收益統計網頁")
    st.caption("選擇你的使用者暱稱登入查看個人持股收益與走勢；選擇 ALL 可查看所有成員總覽。")

    if not gas_status.get("connected"):
        st.warning("請先完成下方 Google 試算表連線，才能讀取使用者帳號與持股資料。")
        with st.container(border=True):
            _render_connection_status(st.container())
        return

    try:
        users = list_users()
    except GasConnectionError as exc:
        st.error(f"讀取使用者清單失敗：{exc}")
        return

    if not users:
        st.error("試算表 Users 工作表尚未初始化任何使用者。")
        return

    labels = []
    user_by_label: dict[str, dict[str, Any]] = {}
    for u in users:
        tag = "需密碼" if u.get("need_password") else "免密碼"
        if u["user_id"] == "ALL":
            label = f"🌐 {u['nickname']}（總覽・{tag}）"
        else:
            label = f"👤 {u['nickname']}（{tag}）"
        labels.append(label)
        user_by_label[label] = u

    with st.container(border=True):
        st.subheader("登入看板")
        selected_label = st.selectbox("選擇登入帳號 / 暱稱", labels)
        selected_user = user_by_label[selected_label]

        password = ""
        if selected_user.get("need_password"):
            password = st.text_input("請輸入密碼", type="password", placeholder="請輸入登入密碼")
        else:
            st.info(f"「{selected_user['nickname']}」目前設定為免密碼登入，登入後可自由修改暱稱。")

        if st.button("進入收益看板", type="primary", use_container_width=True):
            try:
                logged_in = login_user(selected_user["user_id"], password)
                st.session_state.current_user = logged_in
                st.session_state.selected_codes = None
                st.session_state.selected_members = None
                st.rerun()
            except GasConnectionError as exc:
                st.error(str(exc))

        with st.expander("首次使用預設密碼說明"):
            st.markdown(
                """
                - **H** 帳號預設密碼：`1234`
                - **ALL** 總覽帳號預設密碼：`all1234`
                - 其餘兩位成員免密碼直接登入；所有個人暱稱與密碼皆可在登入後自行修改。
                """
            )

    with st.expander("Google 試算表連線狀態", expanded=False):
        _render_connection_status(st.container())


def _render_sidebar(current_user: dict[str, Any]) -> None:
    with st.sidebar:
        is_all = current_user["user_id"] == "ALL"
        role_text = "全部總覽 (ALL)" if is_all else "個人帳號"
        st.markdown(f"### 👋 {current_user['nickname']}")
        st.caption(f"身份：{role_text}")

        st.divider()
        st.markdown("#### 🏦 台新證券稅費設定")
        st.session_state.include_fees = st.checkbox(
            "扣除台新手續費與證交稅",
            value=bool(st.session_state.include_fees),
        )
        preset_keys = list(TAISHIN_DISCOUNT_PRESETS.keys())
        preset_idx = (
            preset_keys.index(st.session_state.fee_preset_label)
            if st.session_state.fee_preset_label in preset_keys
            else 0
        )
        st.session_state.fee_preset_label = st.selectbox(
            "手續費折數",
            preset_keys,
            index=preset_idx,
            disabled=not st.session_state.include_fees,
        )
        st.caption("零股低消 1 元、整股低消 20 元；ETF 證交稅 0.1%、一般股票 0.3%。")

        st.divider()
        _render_connection_status(st.container())
        st.divider()

        with st.expander("✏️ 修改暱稱 / 密碼", expanded=False):
            if not is_all:
                with st.form("form_nickname", clear_on_submit=False):
                    new_nick = st.text_input("個人顯示暱稱", value=current_user["nickname"])
                    if st.form_submit_button("儲存新暱稱", use_container_width=True):
                        try:
                            updated = update_nickname(current_user["user_id"], new_nick)
                            st.session_state.current_user = updated
                            st.success(f"暱稱已更新為「{updated['nickname']}」")
                            st.rerun()
                        except GasConnectionError as exc:
                            st.error(str(exc))
            else:
                st.caption("ALL 為總覽系統帳號，名稱固定為 ALL。")

            if current_user.get("need_password"):
                st.markdown("---")
                with st.form("form_password", clear_on_submit=True):
                    old_pw = st.text_input("目前密碼", type="password")
                    new_pw = st.text_input("新密碼（至少 4 碼）", type="password")
                    confirm_pw = st.text_input("確認新密碼", type="password")
                    if st.form_submit_button("更新密碼", use_container_width=True):
                        if new_pw != confirm_pw:
                            st.error("兩次輸入的新密碼不一致")
                        else:
                            try:
                                update_password(current_user["user_id"], old_pw, new_pw)
                                st.success("密碼更新成功！")
                            except GasConnectionError as exc:
                                st.error(str(exc))


def _render_add_holding_section(
    current_user: dict[str, Any],
    all_users: list[dict[str, Any]],
    expanded_default: bool = False,
) -> None:
    """在主畫面提供手機也能直接點擊的新增持股區。"""
    is_all = current_user["user_id"] == "ALL"
    with st.expander("➕ 新增持股紀錄", expanded=expanded_default):
        member_users = [u for u in all_users if u["user_id"] != "ALL"]
        target_user_id = current_user["user_id"]
        if is_all and member_users:
            member_map = {f"{u['nickname']} ({u['user_id']})": u["user_id"] for u in member_users}
            chosen_member = st.selectbox("歸屬成員", list(member_map.keys()), key="add_member")
            target_user_id = member_map[chosen_member]

        raw_code = st.text_input("台股代號", placeholder="例如：0050、2330", key="add_code")
        norm_code = normalize_tw_code(raw_code)
        auto_name = ""
        if norm_code:
            q_preview = fetch_tw_quote(norm_code)
            if q_preview.get("ok"):
                auto_name = q_preview["name"]
                st.caption(
                    f"查詢結果：**{norm_code} {auto_name}** ｜ "
                    f"最新參考價：{q_preview['price']:,.2f} 元"
                )
            else:
                st.caption("尚未查到自動股名，可直接手動填寫或確認代號。")

        with st.form("form_add_holding", clear_on_submit=True):
            fc1, fc2 = st.columns(2)
            with fc1:
                stock_name = st.text_input("股票名稱（可留空自動帶入）", value=auto_name)
                shares = st.number_input("持有股數（1張=1000股）", min_value=1.0, value=1000.0, step=100.0)
            with fc2:
                avg_cost = st.number_input("買入均價（每股元）", min_value=0.01, value=100.0, step=0.5, format="%.2f")
                note = st.text_input("備註（選填）", placeholder="例如：定期定額")

            if st.form_submit_button("新增並同步至 Google 試算表", type="primary", use_container_width=True):
                if not norm_code:
                    st.error("請先在上方輸入台股代號")
                else:
                    final_name = stock_name.strip() or auto_name or norm_code
                    try:
                        add_holding(
                            user_id=target_user_id,
                            stock_code=norm_code,
                            stock_name=final_name,
                            shares=shares,
                            avg_cost=avg_cost,
                            note=note,
                        )
                        st.session_state.selected_codes = None
                        st.success(f"已新增 {norm_code} {final_name}！")
                        st.rerun()
                    except GasConnectionError as exc:
                        st.error(str(exc))


def _enrich_holdings(
    holdings: list[dict[str, Any]],
    nick_by_uid: dict[str, str],
    include_fees: bool = True,
    fee_discount: float = 0.28,
) -> pd.DataFrame:
    records: list[dict[str, Any]] = []
    unique_codes = tuple(sorted({normalize_tw_code(h["stock_code"]) for h in holdings if h.get("stock_code")}))
    quotes = fetch_tw_quotes_batch(unique_codes)

    for h in holdings:
        code = normalize_tw_code(h["stock_code"])
        q = quotes.get(code, {})
        shares = float(h.get("shares") or 0)
        avg_cost = float(h.get("avg_cost") or 0)
        raw_cost_total = shares * avg_cost

        cur_price = q.get("price") if q.get("ok") else None
        display_name = (h.get("stock_name") or "").strip() or (q.get("name") or code)
        day_pct = float(q.get("change_pct") or 0.0) if cur_price is not None else 0.0

        if include_fees:
            metrics = _calc_taishin_net_metrics(
                code=code,
                shares=shares,
                avg_cost=avg_cost,
                cur_price=cur_price,
                fee_discount=fee_discount,
            )
            cost_total = metrics["total_cost"]
            market_value = metrics["net_market_value"]
            pnl = metrics["net_pnl"]
            ret_pct = metrics["net_ret_pct"]
            total_fees = metrics["total_fees"]
        else:
            cost_total = raw_cost_total
            if cur_price is not None:
                market_value = shares * cur_price
                pnl = market_value - cost_total
                ret_pct = (pnl / cost_total * 100.0) if cost_total > 0 else 0.0
            else:
                market_value = cost_total
                pnl = 0.0
                ret_pct = 0.0
            total_fees = 0.0

        uid = h["user_id"]
        records.append(
            {
                "id": h["id"],
                "user_id": uid,
                "成員": nick_by_uid.get(uid, uid),
                "代號": code,
                "名稱": display_name,
                "股票標籤": f"{code} {display_name}" if display_name != code else code,
                "股數": shares,
                "買入均價": avg_cost,
                "目前市價": cur_price,
                "日漲跌%": day_pct,
                "預估稅費": total_fees,
                "投入成本": cost_total,
                "目前市值": market_value,
                "未實現損益": pnl,
                "報酬率%": ret_pct,
                "備註": h.get("note", ""),
                "ticker": q.get("ticker", f"{code}.TW"),
                "報價成功": bool(q.get("ok")),
            }
        )

    return pd.DataFrame(records)


def _render_trend_section(
    selected_df: pd.DataFrame | None,
    dark_mode: bool,
    font_px: int,
    fallback_code: str = "0050",
) -> None:
    st.subheader("📉 股票走勢查詢")

    grouped = pd.DataFrame()
    holding_map: dict[str, dict[str, Any]] = {}
    if selected_df is not None and not selected_df.empty:
        grouped = (
            selected_df.groupby(["代號", "名稱", "股票標籤", "ticker"], as_index=False)
            .agg(總股數=("股數", "sum"), 總成本=("投入成本", "sum"))
        )
        grouped["加權均價"] = grouped["總成本"] / grouped["總股數"].replace(0, 1)
        for _, row in grouped.iterrows():
            holding_map[str(row["代號"])] = row.to_dict()

    col_in, col_pick = st.columns([1.25, 1.35], gap="small")
    with col_pick:
        quick_options = ["🔎 自訂輸入代號"] + (grouped["股票標籤"].tolist() if not grouped.empty else [])
        picked_label = st.selectbox("持股快選", quick_options, index=0, key="trend_quick_pick")
        if picked_label != "🔎 自訂輸入代號" and not grouped.empty:
            picked_code = str(grouped[grouped["股票標籤"] == picked_label].iloc[0]["代號"])
            if st.session_state.get("trend_last_picked") != picked_code:
                st.session_state.trend_code_input = picked_code
                st.session_state.trend_last_picked = picked_code
        else:
            st.session_state.trend_last_picked = None

    with col_in:
        default_val = st.session_state.get("trend_code_input") or (
            str(grouped.iloc[0]["代號"]) if not grouped.empty else fallback_code
        )
        raw_input = st.text_input(
            "輸入任何台股代號（如 2330、00878）",
            value=default_val,
            key="trend_code_input",
        )

    focus_code = normalize_tw_code(raw_input) or fallback_code
    if focus_code in holding_map:
        h_info = holding_map[focus_code]
        focus_name = str(h_info["名稱"])
        focus_ticker = str(h_info["ticker"])
        focus_avg_cost = float(h_info["加權均價"])
    else:
        q = fetch_tw_quote(focus_code)
        focus_name = q.get("name", focus_code) if q.get("ok") else focus_code
        focus_ticker = q.get("ticker", f"{focus_code}.TW")
        focus_avg_cost = None

    col_period, col_style, col_height = st.columns([1.1, 1.0, 1.1], gap="small")
    with col_period:
        period_label = st.selectbox("走勢區間", list(PERIOD_OPTIONS.keys()), index=0, key="trend_period")
        period_code = PERIOD_OPTIONS[period_label]
        is_intraday = period_code == "1d"

    with col_style:
        chart_style_label = st.selectbox("圖表類型", ["折線走勢", "K線圖"], index=0, key="trend_style")
        chart_style = "candlestick" if chart_style_label == "K線圖" else "line"

    with col_height:
        chart_keys = list(CHART_HEIGHT_PRESETS.keys())
        chart_idx = (
            chart_keys.index(st.session_state.chart_height_label)
            if st.session_state.chart_height_label in chart_keys
            else 0
        )
        st.session_state.chart_height_label = st.selectbox(
            "走勢圖高度",
            chart_keys,
            index=chart_idx,
            key="sel_chart_height",
        )
    chart_height = CHART_HEIGHT_PRESETS.get(st.session_state.chart_height_label, 180)

    with st.spinner(f"載入 {focus_code} {focus_name} 走勢中..."):
        if is_intraday:
            intraday_interval = "5m" if chart_style == "candlestick" else "1m"
            hist_df = fetch_tw_intraday(focus_code, interval=intraday_interval, ticker_hint=focus_ticker)
        else:
            hist_df = fetch_tw_history(focus_code, period=period_code, ticker_hint=focus_ticker)

    if hist_df.empty:
        st.warning(f"暫時無法取得 {focus_code} 的走勢資料，請確認代號是否正確或稍後再試。")
    else:
        fig = build_single_stock_chart(
            hist_df=hist_df,
            code=focus_code,
            name=focus_name,
            avg_cost=focus_avg_cost,
            chart_type=chart_style,
            dark_mode=dark_mode,
            font_px=font_px,
            chart_height=chart_height,
            is_intraday=is_intraday,
        )
        st.altair_chart(fig, use_container_width=True)

    if not grouped.empty and len(grouped) > 1:
        batch_items = tuple(
            (str(row["代號"]), str(row["ticker"]))
            for _, row in grouped.iterrows()
        )
        name_by_code = {str(row["代號"]): str(row["名稱"]) for _, row in grouped.iterrows()}
        if is_intraday:
            batch_dfs = fetch_tw_intraday_batch(batch_items, interval="1m")
        else:
            batch_dfs = fetch_tw_histories_batch(batch_items, period=period_code)
        histories = {
            code: (name_by_code.get(code, code), df_h)
            for code, df_h in batch_dfs.items()
            if not df_h.empty
        }
        if len(histories) > 1:
            st.altair_chart(
                build_multi_stock_compare_chart(
                    histories,
                    dark_mode=dark_mode,
                    font_px=font_px,
                    chart_height=chart_height,
                    is_intraday=is_intraday,
                ),
                use_container_width=True,
            )


def _render_holdings_table(view_df: pd.DataFrame, is_all: bool, include_fees: bool) -> None:
    headers: list[tuple[str, bool]] = []
    if is_all:
        headers.append(("成員", True))
    headers.extend(
        [
            ("股票", True),
            ("股數", False),
            ("均價", False),
            ("現價", False),
            ("日漲跌", False),
            ("總成本", False),
            ("淨市值" if include_fees else "市值", False),
        ]
    )
    if include_fees:
        headers.append(("稅費", False))
    headers.extend(
        [
            ("淨收益" if include_fees else "收益", False),
            ("報酬率", False),
            ("備註", True),
        ]
    )

    rows_html: list[str] = []
    for _, r in view_df.iterrows():
        stock_disp = f"{r['代號']} {r['名稱']}" if r["名稱"] != r["代號"] else str(r["代號"])
        cur_p = f"{r['目前市價']:,.2f}" if pd.notna(r["目前市價"]) else "—"
        day_cls = _profit_css_class(float(r["日漲跌%"]))
        pnl_cls = _profit_css_class(float(r["未實現損益"]))
        member_td = f'<td class="left">{html.escape(str(r["成員"]))}</td>' if is_all else ""
        fee_td = f"<td>{r['預估稅費']:,.0f}</td>" if include_fees else ""
        note_str = html.escape(str(r.get("備註") or ""))
        rows_html.append(
            "<tr>"
            f"{member_td}"
            f'<td class="left"><strong>{html.escape(stock_disp)}</strong></td>'
            f"<td>{r['股數']:,.0f}</td>"
            f"<td>{r['買入均價']:,.2f}</td>"
            f"<td>{cur_p}</td>"
            f'<td class="{day_cls}">{r["日漲跌%"]:+.2f}%</td>'
            f"<td>{r['投入成本']:,.0f}</td>"
            f"<td>{r['目前市值']:,.0f}</td>"
            f"{fee_td}"
            f'<td class="{pnl_cls}">{r["未實現損益"]:+,.0f}</td>'
            f'<td class="{pnl_cls}">{r["報酬率%"]:+.2f}%</td>'
            f'<td class="left">{note_str}</td>'
            "</tr>"
        )
    _render_html_table(headers, rows_html)


def _render_member_summary_table(view_df: pd.DataFrame) -> None:
    summary = (
        view_df.groupby("成員", as_index=False)
        .agg(
            檔數=("代號", "nunique"),
            投入成本=("投入成本", "sum"),
            目前市值=("目前市值", "sum"),
            未實現損益=("未實現損益", "sum"),
        )
    )
    summary["報酬率%"] = summary.apply(
        lambda r: (r["未實現損益"] / r["投入成本"] * 100.0) if r["投入成本"] > 0 else 0.0,
        axis=1,
    )
    headers = [
        ("成員", True),
        ("檔數", False),
        ("總成本", False),
        ("淨市值", False),
        ("淨收益", False),
        ("報酬率", False),
    ]
    rows_html: list[str] = []
    for _, r in summary.iterrows():
        cls = _profit_css_class(float(r["未實現損益"]))
        rows_html.append(
            "<tr>"
            f'<td class="left"><strong>{html.escape(str(r["成員"]))}</strong></td>'
            f"<td>{int(r['檔數'])}</td>"
            f"<td>{r['投入成本']:,.0f}</td>"
            f"<td>{r['目前市值']:,.0f}</td>"
            f'<td class="{cls}">{r["未實現損益"]:+,.0f}</td>'
            f'<td class="{cls}">{r["報酬率%"]:+.2f}%</td>'
            "</tr>"
        )
    _render_html_table(headers, rows_html)


def _render_dashboard(
    current_user: dict[str, Any],
    dark_mode: bool,
    font_px: int,
) -> None:
    is_all = current_user["user_id"] == "ALL"

    try:
        holdings, all_users = list_holdings(current_user["user_id"])
    except GasConnectionError as exc:
        _render_sidebar(current_user)
        st.error(f"讀取 Google 試算表持股資料失敗：{exc}")
        return

    _render_sidebar(current_user)
    nick_by_uid = {u["user_id"]: u["nickname"] for u in all_users}

    title_txt = "📊 所有成員總覽 (ALL)" if is_all else f"📊 {current_user['nickname']} 的收益"
    st.title(title_txt)

    if not holdings:
        _render_trend_section(
            None,
            dark_mode=dark_mode,
            font_px=font_px,
            fallback_code="0050",
        )
        st.divider()
        st.info("目前還沒有持股紀錄，可在下方新增你的第一筆台股（例如 `0050`）。")
        _render_add_holding_section(current_user, all_users, expanded_default=True)
        return

    include_fees = bool(st.session_state.get("include_fees", True))
    fee_discount = TAISHIN_DISCOUNT_PRESETS.get(st.session_state.get("fee_preset_label", ""), 0.28)
    df = _enrich_holdings(holdings, nick_by_uid, include_fees=include_fees, fee_discount=fee_discount)

    filtered_df = df.copy()
    if is_all:
        member_names = sorted(filtered_df["成員"].unique().tolist())
        selected_members = st.multiselect(
            "👥 選擇要觀看的成員（可單選或複選）",
            options=member_names,
            default=member_names,
        )
        if not selected_members:
            st.warning("請至少選擇一位成員。")
            return
        filtered_df = filtered_df[filtered_df["成員"].isin(selected_members)]

    available_labels = filtered_df["股票標籤"].drop_duplicates().tolist()
    if (
        st.session_state.selected_codes is None
        or not any(lbl in available_labels for lbl in st.session_state.selected_codes)
    ):
        st.session_state.selected_codes = list(available_labels)

    selected_labels = st.multiselect(
        "🎯 選擇要計算收益的持股（可選 1 檔或多檔）",
        options=available_labels,
        default=[lbl for lbl in st.session_state.selected_codes if lbl in available_labels],
    )
    st.session_state.selected_codes = selected_labels

    def _select_all_cb() -> None:
        st.session_state.selected_codes = list(available_labels)

    def _select_first_cb() -> None:
        st.session_state.selected_codes = [available_labels[0]]

    q_btn1, q_btn2 = st.columns(2)
    with q_btn1:
        st.button("✅ 全部勾選", use_container_width=True, on_click=_select_all_cb)
    with q_btn2:
        st.button("1️⃣ 只看第一檔", use_container_width=True, on_click=_select_first_cb)

    if not selected_labels:
        st.warning("請至少選擇一檔持股以計算收益。")
        return

    view_df = filtered_df[filtered_df["股票標籤"].isin(selected_labels)].copy()

    total_cost = float(view_df["投入成本"].sum())
    total_value = float(view_df["目前市值"].sum())
    total_pnl = float(view_df["未實現損益"].sum())
    total_fees = float(view_df["預估稅費"].sum())
    total_ret_pct = (total_pnl / total_cost * 100.0) if total_cost > 0 else 0.0
    _render_kpi_cards(total_cost, total_value, total_pnl, total_ret_pct, total_fees, include_fees)

    _render_trend_section(
        view_df,
        dark_mode=dark_mode,
        font_px=font_px,
    )

    if is_all and view_df["成員"].nunique() > 1:
        with st.expander("👥 各成員目前收益小計", expanded=True):
            _render_member_summary_table(view_df)

    st.subheader("📋 持股收益明細")
    _render_holdings_table(view_df, is_all=is_all, include_fees=include_fees)

    _render_add_holding_section(current_user, all_users, expanded_default=False)

    with st.expander("🛠️ 修改或刪除持股紀錄", expanded=False):
        edit_options: dict[str, dict[str, Any]] = {}
        for _, r in view_df.iterrows():
            prefix = f"[{r['成員']}] " if is_all else ""
            label = f"{prefix}{r['代號']} {r['名稱']}｜{r['股數']:,.0f} 股 @ {r['買入均價']:,.2f} 元"
            if label in edit_options:
                label = f"{label} ({r['id'][:6]})"
            edit_options[label] = r.to_dict()

        chosen_edit_label = st.selectbox("選擇要編修的持股紀錄", list(edit_options.keys()), key="edit_select")
        target_row = edit_options[chosen_edit_label]

        with st.form("form_edit_holding"):
            ec1, ec2, ec3 = st.columns(3)
            with ec1:
                edit_code = st.text_input("股票代號", value=target_row["代號"])
            with ec2:
                edit_name = st.text_input("股票名稱", value=target_row["名稱"])
            with ec3:
                edit_shares = st.number_input("持有股數", min_value=1.0, value=float(target_row["股數"]), step=100.0)

            ec4, ec5 = st.columns(2)
            with ec4:
                edit_cost = st.number_input(
                    "買入均價",
                    min_value=0.01,
                    value=float(target_row["買入均價"]),
                    step=0.5,
                    format="%.2f",
                )
            with ec5:
                edit_note = st.text_input("備註", value=str(target_row.get("備註") or ""))

            btn_save, btn_del = st.columns(2)
            with btn_save:
                submitted_save = st.form_submit_button("💾 儲存修改", type="primary", use_container_width=True)
            with btn_del:
                submitted_del = st.form_submit_button("🗑️ 刪除此筆持股", use_container_width=True)

            if submitted_save:
                norm_edit_code = normalize_tw_code(edit_code)
                if not norm_edit_code:
                    st.error("股票代號不可為空白")
                else:
                    try:
                        update_holding(
                            holding_id=str(target_row["id"]),
                            requester_id=current_user["user_id"],
                            stock_code=norm_edit_code,
                            stock_name=edit_name.strip() or norm_edit_code,
                            shares=edit_shares,
                            avg_cost=edit_cost,
                            note=edit_note,
                        )
                        st.session_state.selected_codes = None
                        st.success("持股紀錄已更新並同步至 Google 試算表！")
                        st.rerun()
                    except GasConnectionError as exc:
                        st.error(str(exc))

            if submitted_del:
                try:
                    delete_holding(
                        holding_id=str(target_row["id"]),
                        requester_id=current_user["user_id"],
                    )
                    st.session_state.selected_codes = None
                    st.success("已從 Google 試算表刪除此筆持股。")
                    st.rerun()
                except GasConnectionError as exc:
                    st.error(str(exc))


def main() -> None:
    _init_session_state()
    is_logged_in = st.session_state.current_user is not None
    dark_mode, font_px = _render_unified_top_bar(is_logged_in=is_logged_in)
    _inject_theme_css(dark_mode=dark_mode, font_px=font_px)

    if not is_logged_in:
        status = st.session_state.gas_status or _refresh_gas_status()
        _render_login_page(status)
    else:
        _render_dashboard(
            st.session_state.current_user,
            dark_mode=dark_mode,
            font_px=font_px,
        )


if __name__ == "__main__":
    main()
