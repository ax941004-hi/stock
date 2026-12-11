"""台股即時/收盤報價、中文股名與代號雙向查詢與歷史走勢圖表模組。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import re
from typing import Any

import altair as alt
import pandas as pd
import requests
import streamlit as st


PERIOD_OPTIONS: dict[str, str] = {
    "當日即時": "1d",
    "近 1 個月": "1mo",
    "近 3 個月": "3mo",
    "近 6 個月": "6mo",
    "近 1 年": "1y",
    "今年以來": "ytd",
}

_TWSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://mis.twse.com.tw/stock/fibest.jsp",
}

_YF_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
}

_TZ_TW = timezone(timedelta(hours=8))

# 常見台股與 ETF 簡稱快速對照（加速常用關鍵字命中）
_COMMON_NAME_TO_CODE: dict[str, str] = {
    "元大台灣50": "0050",
    "台灣50": "0050",
    "元大高股息": "0056",
    "國泰永續高股息": "00878",
    "群益台灣精選高息": "00919",
    "復華台灣科技優息": "00929",
    "富邦台50": "006208",
    "元大台灣高息低波": "00713",
    "統一台灣高息動能": "00939",
    "元大台灣價值高息": "00940",
    "台積電": "2330",
    "鴻海": "2317",
    "聯發科": "2454",
    "廣達": "2382",
    "台達電": "2308",
    "富邦金": "2881",
    "國泰金": "2882",
    "中信金": "2891",
    "玉山金": "2884",
    "兆豐金": "2886",
    "第一金": "2892",
    "合庫金": "5880",
    "中華電": "2412",
    "長榮": "2603",
    "陽明": "2609",
    "萬海": "2615",
    "華航": "2610",
    "長榮航": "2618",
    "緯創": "3231",
    "技嘉": "2376",
    "華碩": "2357",
    "聯電": "2303",
    "日月光": "3711",
    "環球晶": "6488",
    "中鋼": "2002",
    "統一": "1216",
    "台塑": "1301",
    "南亞": "1303",
    "台化": "1326",
}


def normalize_tw_code(raw_code: str) -> str:
    """正規化台股代號（去除空白與 .TW/.TWO 後綴並轉大寫）。"""
    code = str(raw_code or "").strip().upper()
    if code.endswith(".TWO"):
        code = code[:-4]
    elif code.endswith(".TW"):
        code = code[:-3]
    return code


@st.cache_data(ttl=86400, show_spinner=False)
def _load_twse_directory() -> list[tuple[str, str]]:
    """從證交所公開名單載入全體上市/上櫃「(代號, 公司名稱)」對照表（快取 24 小時）。"""
    entries: list[tuple[str, str]] = []
    seen: set[str] = set()
    urls = (
        "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2",  # 上市
        "https://isin.twse.com.tw/isin/C_public.jsp?strMode=4",  # 上櫃
    )
    pattern = re.compile(r"<td[^>]*>([0-9A-Z]{4,6})\u3000([^<]+)</td>")
    for url in urls:
        try:
            resp = requests.get(url, headers=_TWSE_HEADERS, timeout=8)
            if resp.status_code != 200:
                continue
            html_text = resp.content.decode("cp950", errors="ignore")
            for code, name in pattern.findall(html_text):
                c = code.strip().upper()
                n = name.strip()
                if c and n and c not in seen:
                    seen.add(c)
                    entries.append((c, n))
        except Exception:
            continue
    return entries


def resolve_tw_stock_input(raw_query: str) -> str:
    """支援輸入「代號（如 2330）」或「公司名稱（如 台積電、台灣50）」自動轉為正規台股代號。"""
    q = str(raw_query or "").strip()
    if not q:
        return ""

    # 1. 若輸入包含「代號 名稱」（例如 "2330 台積電"），優先擷取代號
    first_token = normalize_tw_code(q.split()[0])
    if re.fullmatch(r"[0-9]{4,6}[A-Z]?", first_token):
        return first_token

    # 2. 比對內建常用簡稱
    q_upper = q.upper()
    if q_upper in _COMMON_NAME_TO_CODE:
        return _COMMON_NAME_TO_CODE[q_upper]
    for k, v in _COMMON_NAME_TO_CODE.items():
        if q_upper in k.upper() or k.upper() in q_upper:
            return v

    # 3. 查詢證交所全市場上市/上櫃公司名稱總表（先找完全相符，再找部分包含）
    directory = _load_twse_directory()
    for code, name in directory:
        if name.upper() == q_upper:
            return code
    for code, name in directory:
        if q_upper in name.upper():
            return code

    return normalize_tw_code(q)


def _safe_float(val: Any) -> float | None:
    try:
        if val is None:
            return None
        s = str(val).strip().replace(",", "")
        if not s or s == "-":
            return None
        f = float(s)
        return f if f > 0 else None
    except (ValueError, TypeError):
        return None


def _query_twse_mis_batch(codes: list[str]) -> dict[str, dict[str, Any]]:
    """一次向證交所 MIS 批次查詢多檔上市/上櫃報價與中文名稱。"""
    clean_codes = [normalize_tw_code(c) for c in codes if normalize_tw_code(c)]
    if not clean_codes:
        return {}

    ex_parts: list[str] = []
    for c in clean_codes:
        ex_parts.append(f"tse_{c}.tw")
        ex_parts.append(f"otc_{c}.tw")
    ex_ch = "|".join(ex_parts)
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch={ex_ch}&json=1&delay=0"
    results: dict[str, dict[str, Any]] = {}
    try:
        resp = requests.get(url, headers=_TWSE_HEADERS, timeout=6)
        if resp.status_code != 200:
            return results
        payload = resp.json()
        for item in payload.get("msgArray") or []:
            code = str(item.get("c", "")).strip().upper()
            if not code:
                continue
            name = str(item.get("n", "")).strip()
            ex = str(item.get("ex", "")).strip().lower()
            prev_close = _safe_float(item.get("y"))
            price = _safe_float(item.get("z")) or _safe_float(item.get("pz"))
            if price is None:
                bids = str(item.get("b", "")).split("_")
                asks = str(item.get("a", "")).split("_")
                price = _safe_float(bids[0]) or _safe_float(asks[0]) or prev_close
            suffix = ".TWO" if ex == "otc" else ".TW"
            results[code] = {
                "code": code,
                "name": name,
                "price": price,
                "prev_close": prev_close,
                "ticker": f"{code}{suffix}",
                "market": "上櫃" if ex == "otc" else "上市",
                "source": "TWSE/TPEx",
            }
    except Exception:
        return results
    return results


def _resolve_single_quote(code: str, mis_info: dict[str, Any] | None) -> dict[str, Any]:
    """整合 MIS 與 Yahoo Finance 單檔報價，無資料時明確回傳錯誤欄位。"""
    name = mis_info["name"] if mis_info and mis_info.get("name") else ""
    price = mis_info["price"] if mis_info else None
    prev_close = mis_info["prev_close"] if mis_info else None
    ticker_used = mis_info["ticker"] if mis_info else ""
    source = mis_info["source"] if mis_info else ""

    if price is None or prev_close is None or not ticker_used:
        candidates = [ticker_used] if ticker_used else [f"{code}.TW", f"{code}.TWO"]
        for sym in candidates:
            if not sym:
                continue
            result = _fetch_yf_chart_json(sym, range_str="5d")
            if not result:
                continue
            meta = result.get("meta") or {}
            quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
            raw_closes = [c for c in (quote_block.get("close") or []) if c is not None]
            yf_price = _safe_float(meta.get("regularMarketPrice")) or (
                float(raw_closes[-1]) if raw_closes else None
            )
            yf_prev = (
                float(raw_closes[-2])
                if len(raw_closes) >= 2
                else _safe_float(meta.get("chartPreviousClose"))
            )
            if yf_price is not None:
                if price is None:
                    price = yf_price
                    source = source or "Yahoo Finance"
                if prev_close is None:
                    prev_close = yf_prev or yf_price
                ticker_used = sym
                if not name:
                    name = str(meta.get("shortName") or "").strip()
                break

    if price is None:
        return {
            "ok": False,
            "code": code,
            "name": name or code,
            "price": None,
            "prev_close": None,
            "change": 0.0,
            "change_pct": 0.0,
            "ticker": ticker_used,
            "source": source,
            "error": f"查無台股 {code} 的報價資料",
        }

    prev = prev_close if prev_close and prev_close > 0 else price
    change = price - prev
    change_pct = (change / prev * 100.0) if prev > 0 else 0.0

    return {
        "ok": True,
        "code": code,
        "name": name or code,
        "price": round(float(price), 2),
        "prev_close": round(float(prev), 2),
        "change": round(float(change), 2),
        "change_pct": round(float(change_pct), 2),
        "ticker": ticker_used or f"{code}.TW",
        "source": source or "Yahoo Finance",
        "error": "",
    }


def _fetch_yf_chart_json(symbol: str, range_str: str = "5d", interval: str = "1d") -> dict[str, Any] | None:
    """直接讀取 Yahoo Finance v8 Chart JSON API。"""
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{symbol}?range={range_str}&interval={interval}"
        try:
            resp = requests.get(url, headers=_YF_HEADERS, timeout=8)
            if resp.status_code != 200:
                continue
            data = resp.json()
            results = (data.get("chart") or {}).get("result") or []
            if results:
                return results[0]
        except Exception:
            continue
    return None


@st.cache_data(ttl=60, show_spinner=False)
def fetch_tw_quote(raw_code: str) -> dict[str, Any]:
    """取得單檔台股最新報價與中文名稱（支援代號或公司名稱）。"""
    code = resolve_tw_stock_input(raw_code)
    if not code:
        return {
            "ok": False,
            "code": "",
            "name": "",
            "price": None,
            "prev_close": None,
            "change": 0.0,
            "change_pct": 0.0,
            "ticker": "",
            "source": "",
            "error": "請輸入股票代號或名稱",
        }
    mis_map = _query_twse_mis_batch([code])
    return _resolve_single_quote(code, mis_map.get(code))


@st.cache_data(ttl=60, show_spinner=False)
def fetch_tw_quotes_batch(raw_codes: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """批次取得多檔台股最新報價。"""
    codes = sorted({normalize_tw_code(c) for c in raw_codes if normalize_tw_code(c)})
    if not codes:
        return {}

    mis_map = _query_twse_mis_batch(codes)
    need_fallback = [
        c for c in codes
        if not mis_map.get(c) or mis_map[c].get("price") is None or mis_map[c].get("prev_close") is None
    ]

    quotes: dict[str, dict[str, Any]] = {}
    for c in codes:
        if c not in need_fallback:
            quotes[c] = _resolve_single_quote(c, mis_map.get(c))

    if need_fallback:
        with ThreadPoolExecutor(max_workers=min(6, len(need_fallback))) as pool:
            futs = {pool.submit(_resolve_single_quote, c, mis_map.get(c)): c for c in need_fallback}
            for fut, c in futs.items():
                try:
                    quotes[c] = fut.result()
                except Exception:
                    quotes[c] = _resolve_single_quote(c, None)

    return quotes


def _fetch_tw_history_uncached(
    raw_code: str,
    period: str = "3mo",
    ticker_hint: str = "",
    interval: str = "1d",
) -> pd.DataFrame:
    """抓取台股歷史日線或當日分鐘線 OHLCV 資料。"""
    code = resolve_tw_stock_input(raw_code)
    if not code:
        return pd.DataFrame()

    is_intraday = period == "1d"
    candidates: list[str] = []
    if ticker_hint:
        candidates.append(ticker_hint)
    for suffix in (".TW", ".TWO"):
        sym = f"{code}{suffix}"
        if sym not in candidates:
            candidates.append(sym)

    for sym in candidates:
        result = _fetch_yf_chart_json(sym, range_str=period, interval=interval)
        if not result:
            continue
        meta = result.get("meta") or {}
        prev_close = _safe_float(meta.get("chartPreviousClose")) or _safe_float(meta.get("previousClose"))
        timestamps = result.get("timestamp") or []
        quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        if not timestamps or not quote_block:
            continue

        fmt = "%Y-%m-%d %H:%M:%S" if is_intraday else "%Y-%m-%d"
        dates = [datetime.fromtimestamp(ts, tz=_TZ_TW).strftime(fmt) for ts in timestamps]
        df = pd.DataFrame(
            {
                "Date": pd.to_datetime(dates),
                "Open": quote_block.get("open"),
                "High": quote_block.get("high"),
                "Low": quote_block.get("low"),
                "Close": quote_block.get("close"),
                "Volume": quote_block.get("volume"),
            }
        )
        df = df.dropna(subset=["Close"]).copy()
        if df.empty:
            continue
        for col in ("Open", "High", "Low"):
            df[col] = df[col].fillna(df["Close"])
        df["Volume"] = df["Volume"].fillna(0)
        df["PrevClose"] = prev_close if prev_close is not None else float(df["Close"].iloc[0])
        df = df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
        return df

    return pd.DataFrame()


@st.cache_data(ttl=30, show_spinner=False)
def fetch_tw_intraday(raw_code: str, interval: str = "1m", ticker_hint: str = "") -> pd.DataFrame:
    return _fetch_tw_history_uncached(raw_code, period="1d", ticker_hint=ticker_hint, interval=interval)


@st.cache_data(ttl=30, show_spinner=False)
def fetch_tw_intraday_batch(
    items: tuple[tuple[str, str], ...],
    interval: str = "1m",
) -> dict[str, pd.DataFrame]:
    clean_items = [(normalize_tw_code(c), tk) for c, tk in items if normalize_tw_code(c)]
    if not clean_items:
        return {}
    out: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(clean_items))) as pool:
        futs = {
            pool.submit(_fetch_tw_history_uncached, code, "1d", tk, interval): code
            for code, tk in clean_items
        }
        for fut, code in futs.items():
            try:
                df = fut.result()
                if not df.empty:
                    out[code] = df
            except Exception:
                continue
    return out


@st.cache_data(ttl=300, show_spinner=False)
def fetch_tw_history(raw_code: str, period: str = "3mo", ticker_hint: str = "") -> pd.DataFrame:
    return _fetch_tw_history_uncached(raw_code, period=period, ticker_hint=ticker_hint, interval="1d")


@st.cache_data(ttl=300, show_spinner=False)
def fetch_tw_histories_batch(
    items: tuple[tuple[str, str], ...],
    period: str = "3mo",
) -> dict[str, pd.DataFrame]:
    clean_items = [(normalize_tw_code(c), tk) for c, tk in items if normalize_tw_code(c)]
    if not clean_items:
        return {}
    out: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(max_workers=min(6, len(clean_items))) as pool:
        futs = {
            pool.submit(_fetch_tw_history_uncached, code, period, tk, "1d"): code
            for code, tk in clean_items
        }
        for fut, code in futs.items():
            try:
                df = fut.result()
                if not df.empty:
                    out[code] = df
            except Exception:
                continue
    return out


def _apply_chart_theme(
    chart: alt.TopLevelMixin,
    dark_mode: bool = False,
    font_px: int = 16,
) -> alt.TopLevelMixin:
    bg_color = "#111827" if dark_mode else "#ffffff"
    fg_color = "#f1f5f9" if dark_mode else "#0f172a"
    grid_color = "rgba(148, 163, 184, 0.20)" if dark_mode else "rgba(148, 163, 184, 0.25)"
    axis_font = max(10, min(14, int(font_px * 0.72)))
    title_font = max(12, min(16, int(font_px * 0.85)))

    return (
        chart.configure(background=bg_color, autosize=alt.AutoSizeParams(type="fit-x", contains="padding"))
        .configure_view(stroke=None, fill=bg_color)
        .configure_axis(
            labelColor=fg_color,
            titleColor=fg_color,
            gridColor=grid_color,
            domainColor=grid_color,
            tickColor=grid_color,
            labelFontSize=axis_font,
            titleFontSize=axis_font,
        )
        .configure_title(color=fg_color, fontSize=title_font, anchor="start")
        .configure_legend(
            labelColor=fg_color,
            titleColor=fg_color,
            labelFontSize=axis_font,
            titleFontSize=axis_font,
        )
    )


def build_single_stock_chart(
    hist_df: pd.DataFrame,
    code: str,
    name: str,
    avg_cost: float | None = None,
    chart_type: str = "line",
    dark_mode: bool = False,
    font_px: int = 16,
    chart_height: int = 165,
    is_intraday: bool = False,
) -> alt.VConcatChart:
    df = hist_df.copy()
    df["MA5"] = df["Close"].rolling(5).mean().round(2)
    df["MA20"] = df["Close"].rolling(20).mean().round(2)
    df["Lots"] = (df["Volume"] / 1000.0).round(0)
    df["TrendColor"] = ["上漲/平盤" if c >= o else "下跌" for o, c in zip(df["Open"], df["Close"])]

    first_close = float(df["Close"].iloc[0])
    last_close = float(df["Close"].iloc[-1])
    prev_close = (
        float(df["PrevClose"].iloc[0])
        if "PrevClose" in df.columns and pd.notna(df["PrevClose"].iloc[0]) and float(df["PrevClose"].iloc[0]) > 0
        else first_close
    )
    ref_close = prev_close if is_intraday else first_close
    main_color = "#ef4444" if last_close >= ref_close else "#22c55e"

    y_min_raw = float(df["Low"].min())
    y_max_raw = float(df["High"].max())
    y_min_val = min(y_min_raw, prev_close) if is_intraday else y_min_raw
    y_max_val = max(y_max_raw, prev_close) if is_intraday else y_max_raw

    show_cost_line = False
    if avg_cost is not None and avg_cost > 0:
        if not is_intraday or (y_min_raw * 0.85 <= avg_cost <= y_max_raw * 1.15):
            show_cost_line = True
            y_min_val = min(y_min_val, float(avg_cost))
            y_max_val = max(y_max_val, float(avg_cost))

    pad = max((y_max_val - y_min_val) * 0.08, 0.2 if is_intraday else 0.5)
    y_domain = [round(y_min_val - pad, 2), round(y_max_val + pad, 2)]
    df["Baseline"] = y_domain[0]

    x_fmt = "%H:%M" if is_intraday else "%m/%d"
    tip_fmt = "%Y-%m-%d %H:%M" if is_intraday else "%Y-%m-%d"
    tip_label = "時間" if is_intraday else "日期"

    base = alt.Chart(df).encode(
        x=alt.X("Date:T", title=None, axis=alt.Axis(format=x_fmt, labelAngle=0, tickCount=5))
    )

    tooltips = [
        alt.Tooltip("Date:T", title=tip_label, format=tip_fmt),
        alt.Tooltip("Open:Q", title="開盤", format=",.2f"),
        alt.Tooltip("High:Q", title="最高", format=",.2f"),
        alt.Tooltip("Low:Q", title="最低", format=",.2f"),
        alt.Tooltip("Close:Q", title="成交" if is_intraday else "收盤", format=",.2f"),
        alt.Tooltip("Lots:Q", title="成交量(張)", format=",.0f"),
    ]
    if not is_intraday:
        tooltips.insert(5, alt.Tooltip("MA5:Q", title="5日線", format=",.2f"))
        tooltips.insert(6, alt.Tooltip("MA20:Q", title="20日線", format=",.2f"))

    layers: list[alt.Chart] = []

    if chart_type == "candlestick":
        color_scale = alt.Scale(domain=["上漲/平盤", "下跌"], range=["#ef4444", "#22c55e"])
        wick = base.mark_rule(clip=True).encode(
            y=alt.Y("Low:Q", title="股價", scale=alt.Scale(domain=y_domain, zero=False)),
            y2="High:Q",
            color=alt.Color("TrendColor:N", scale=color_scale, legend=None),
            tooltip=tooltips,
        )
        body = base.mark_bar(size=4 if is_intraday else 5, clip=True).encode(
            y=alt.Y("Open:Q", scale=alt.Scale(domain=y_domain, zero=False)),
            y2="Close:Q",
            color=alt.Color("TrendColor:N", scale=color_scale, legend=None),
            tooltip=tooltips,
        )
        layers.extend([wick, body])
    else:
        area = base.mark_area(opacity=0.16, color=main_color, clip=True).encode(
            y=alt.Y("Close:Q", title="股價", scale=alt.Scale(domain=y_domain, zero=False)),
            y2="Baseline:Q",
        )
        line = base.mark_line(color=main_color, strokeWidth=2.2, clip=True).encode(
            y=alt.Y("Close:Q", title="股價", scale=alt.Scale(domain=y_domain, zero=False)),
            tooltip=tooltips,
        )
        layers.extend([area, line])

    max_date = df["Date"].max()
    min_date = df["Date"].min()

    if is_intraday:
        prev_df = pd.DataFrame({"prev": [prev_close], "dt": [max_date], "label": [f"昨收 {prev_close:,.2f}"]})
        prev_rule = alt.Chart(prev_df).mark_rule(
            color="#94a3b8", strokeDash=[4, 4], strokeWidth=1.5
        ).encode(y="prev:Q")
        prev_text = alt.Chart(prev_df).mark_text(
            align="right", dx=-4, dy=-7, color="#94a3b8", fontWeight="bold"
        ).encode(
            x="dt:T",
            y="prev:Q",
            text="label:N",
        )
        layers.extend([prev_rule, prev_text])
    else:
        ma5_line = base.mark_line(color="#f59e0b", strokeWidth=1.2, strokeDash=[3, 3], clip=True).encode(
            y=alt.Y("MA5:Q", scale=alt.Scale(domain=y_domain, zero=False)),
        )
        ma20_line = base.mark_line(color="#3b82f6", strokeWidth=1.4, clip=True).encode(
            y=alt.Y("MA20:Q", scale=alt.Scale(domain=y_domain, zero=False)),
        )
        layers.extend([ma5_line, ma20_line])

    if show_cost_line and avg_cost is not None:
        cost_df = pd.DataFrame({"cost": [avg_cost], "dt": [min_date], "label": [f"均價 {avg_cost:,.2f}"]})
        cost_rule = alt.Chart(cost_df).mark_rule(
            color="#a855f7", strokeDash=[6, 4], strokeWidth=1.8
        ).encode(y="cost:Q")
        cost_text = alt.Chart(cost_df).mark_text(
            align="left", dx=4, dy=-7, color="#a855f7", fontWeight="bold"
        ).encode(
            x="dt:T",
            y="cost:Q",
            text="label:N",
        )
        layers.extend([cost_rule, cost_text])

    display_title = f"{code} {name}".strip() if name and name != code else code
    if is_intraday:
        cost_hint = f"｜均價 {avg_cost:,.2f}" if (avg_cost and avg_cost > 0) else ""
        title_str = f"{display_title} 當日走勢（昨收 {prev_close:,.2f}{cost_hint}）"
    else:
        title_str = f"{display_title} 走勢（橘MA5｜藍MA20｜紫均價）"

    price_chart = alt.layer(*layers).properties(title=title_str, width=340, height=chart_height)

    vol_chart = (
        alt.Chart(df)
        .mark_bar(opacity=0.7)
        .encode(
            x=alt.X("Date:T", title=None, axis=alt.Axis(format=x_fmt, labelAngle=0, tickCount=5)),
            y=alt.Y("Lots:Q", title="張數"),
            color=alt.Color(
                "TrendColor:N",
                scale=alt.Scale(domain=["上漲/平盤", "下跌"], range=["#ef4444", "#22c55e"]),
                legend=None,
            ),
            tooltip=[
                alt.Tooltip("Date:T", title=tip_label, format=tip_fmt),
                alt.Tooltip("Lots:Q", title="成交量(張)", format=",.0f"),
            ],
        )
        .properties(width=340, height=48)
    )

    combined = alt.vconcat(price_chart, vol_chart, spacing=4).resolve_scale(x="shared")
    return _apply_chart_theme(combined, dark_mode=dark_mode, font_px=font_px)


def build_multi_stock_compare_chart(
    histories: dict[str, tuple[str, pd.DataFrame]],
    dark_mode: bool = False,
    font_px: int = 16,
    chart_height: int = 165,
    is_intraday: bool = False,
) -> alt.Chart:
    frames: list[pd.DataFrame] = []
    for code, (name, df) in histories.items():
        if df.empty:
            continue
        first_close = float(df["Close"].iloc[0])
        prev_close = (
            float(df["PrevClose"].iloc[0])
            if "PrevClose" in df.columns and pd.notna(df["PrevClose"].iloc[0]) and float(df["PrevClose"].iloc[0]) > 0
            else first_close
        )
        base = prev_close if is_intraday else first_close
        if base <= 0:
            continue
        label = f"{code} {name}" if name and name != code else code
        sub = pd.DataFrame(
            {
                "Date": df["Date"],
                "Stock": label,
                "ReturnPct": ((df["Close"] / base - 1.0) * 100.0).round(2),
            }
        )
        frames.append(sub)

    if not frames:
        return alt.Chart(pd.DataFrame({"Date": [], "ReturnPct": []})).mark_line()

    merged = pd.concat(frames, ignore_index=True)
    zero_line = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        strokeDash=[4, 4], color="#94a3b8"
    ).encode(y="y:Q")

    x_fmt = "%H:%M" if is_intraday else "%m/%d"
    tip_fmt = "%Y-%m-%d %H:%M" if is_intraday else "%Y-%m-%d"
    tip_label = "時間" if is_intraday else "日期"
    title_str = "多檔持股當日即時漲跌幅比較 (%)" if is_intraday else "多檔持股同期漲跌幅比較 (%)"

    lines = (
        alt.Chart(merged)
        .mark_line(strokeWidth=2.1)
        .encode(
            x=alt.X("Date:T", title=None, axis=alt.Axis(format=x_fmt, labelAngle=0, tickCount=5)),
            y=alt.Y("ReturnPct:Q", title="漲跌幅 (%)"),
            color=alt.Color("Stock:N", title="股票", legend=alt.Legend(orient="top")),
            tooltip=[
                alt.Tooltip("Date:T", title=tip_label, format=tip_fmt),
                alt.Tooltip("Stock:N", title="股票"),
                alt.Tooltip("ReturnPct:Q", title="漲跌幅(%)", format="+.2f"),
            ],
        )
    )

    chart = (
        alt.layer(zero_line, lines)
        .properties(title=title_str, width=340, height=chart_height)
        .interactive()
    )
    return _apply_chart_theme(chart, dark_mode=dark_mode, font_px=font_px)
