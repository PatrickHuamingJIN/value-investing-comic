"""Shared helpers for the punch-card screen and daily refresh."""
import json
import math
import os
import time
from datetime import datetime, timezone

import yfinance as yf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
SCREEN_FILE = os.path.join(DATA, "screen.json")
PORTFOLIO_FILE = os.path.join(DATA, "portfolio.json")

# ---- 打孔卡规则（与网站"内在价值计算器"同一模型）----
RULES = {
    "discount_rate": 0.10,      # 折现率
    "terminal_growth": 0.025,   # 永续增长
    "max_growth": 0.10,         # 10 年增长率上限
    "min_mos": 0.30,            # 安全边际 ≥ 30%
    "min_roic_avg": 0.15,       # 近年平均 ROIC ≥ 15%
    "min_roic_floor": 0.10,     # 任何一年 ROIC 不低于 10%
    "min_gross_margin": 0.35,   # 毛利率 ≥ 35%（定价权代理）
    "max_net_debt_ebitda": 2.5, # 净负债 / EBITDA ≤ 2.5
    "max_holes": 20,            # 一生 20 个孔
    "capital_per_hole": 1_000_000,  # 每个孔投入 100 万美元
}


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1, allow_nan=False)
    os.replace(tmp, path)


def iv_multiple(g, r=RULES["discount_rate"], g2=RULES["terminal_growth"]):
    """Present value of 1 unit of owner earnings growing at g for 10 years, then g2 forever."""
    pv, cf = 0.0, 1.0
    for t in range(1, 11):
        cf *= 1 + g
        pv += cf / (1 + r) ** t
    return pv + cf * (1 + g2) / (r - g2) / (1 + r) ** 10


def norm_ccy(ccy, price=None):
    """Yahoo quotes London stocks in pence (GBp) and Israeli in agorot (ILA)."""
    if ccy == "GBp":
        return "GBP", (price / 100 if price is not None else None)
    if ccy == "ILA":
        return "ILS", (price / 100 if price is not None else None)
    return ccy, price


_fx_cache = {}


def usd_rate(ccy):
    """How many USD one unit of `ccy` buys."""
    ccy, _ = norm_ccy(ccy)
    if not ccy or ccy == "USD":
        return 1.0
    if ccy in _fx_cache:
        return _fx_cache[ccy]
    rate = None
    for attempt in range(3):
        try:
            h = yf.Ticker(f"{ccy}USD=X").history(period="5d")
            if len(h):
                rate = float(h["Close"].dropna().iloc[-1])
                break
        except Exception:
            time.sleep(2 * (attempt + 1))
    if rate is None or not math.isfinite(rate) or rate <= 0:
        raise RuntimeError(f"no FX rate for {ccy}")
    _fx_cache[ccy] = rate
    return rate


def clean(x):
    """Make values JSON-safe (no NaN/inf, plain floats)."""
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return x
    if not math.isfinite(f):
        return None
    return round(f, 6)


def corporate_actions(ticker, period="1y"):
    """Recent dividends [(date, per_share, ccy or None)] and splits [(date, ratio)].

    Raises if the data cannot be fetched, so callers can retry on the next run.
    """
    for attempt in range(3):
        try:
            df = yf.Ticker(ticker).get_actions(period=period)
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    divs, splits = [], []
    if df is None or not len(df):
        return divs, splits
    for ts, r in df.iterrows():
        d = ts.strftime("%Y-%m-%d")
        amt, ratio = clean(r.get("Dividends")), clean(r.get("Stock Splits"))
        if amt:
            fx = r.get("Dividends FX")
            divs.append((d, amt, fx if isinstance(fx, str) and fx else None))
        if ratio and ratio != 1:
            splits.append((d, ratio))
    return divs, splits


def last_closes(tickers):
    """Latest close price (trading currency, pence-normalised) for each ticker."""
    out = {}
    if not tickers:
        return out
    for attempt in range(3):
        try:
            df = yf.download(sorted(set(tickers)), period="7d", progress=False,
                             auto_adjust=False, group_by="column", threads=False)
            closes = df["Close"]
            if hasattr(closes, "columns"):
                for t in closes.columns:
                    s = closes[t].dropna()
                    if len(s):
                        out[t] = float(s.iloc[-1])
            else:  # single ticker
                s = closes.dropna()
                if len(s):
                    out[tickers[0]] = float(s.iloc[-1])
            break
        except Exception:
            time.sleep(5 * (attempt + 1))
    return out
