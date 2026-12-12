"""每周打孔卡筛选：对股票池逐一体检，符合标准的加入打孔卡（最多 20 个孔，一旦打孔永不卖出）。

用法: python scripts/screen.py [--limit N]
"""
import math
import sys
import time

import yfinance as yf

from common import (PORTFOLIO_FILE, RULES, SCREEN_FILE, clean, iv_multiple, load,
                    norm_ccy, now_iso, save, today, usd_rate)
from universe import UNIVERSE
import refresh


def row(df, *names):
    for n in names:
        if df is not None and n in df.index:
            return [v for v in df.loc[n].values]
    return None


def num(v):
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def fetch(t):
    k = yf.Ticker(t)
    info = k.info or {}
    inc, bs, cf = k.income_stmt, k.balance_sheet, k.cashflow
    est = None
    try:
        ge = k.growth_estimates
        if ge is not None and "stockTrend" in ge.columns:
            vals = [num(ge.loc[i, "stockTrend"]) for i in ("+1y", "LTG") if i in ge.index]
            vals = [v for v in vals if v is not None]
            if vals:
                est = min(vals)
    except Exception:
        pass
    return info, inc, bs, cf, est


def analyse(t, name, mkt, moat, hard):
    s = {"t": t, "n": name, "m": mkt, "moat": moat}
    if hard:
        s.update(status="hard", reason=hard)
        return s
    info = inc = bs = cf = est = None
    err = "unknown"
    for attempt in range(3):
        try:
            info, inc, bs, cf, est = fetch(t)
            break
        except Exception as e:  # rate limits etc.
            time.sleep(5 * (attempt + 1))
            err = str(e)
    if info is None:
        s.update(status="nodata", reason=f"数据获取失败: {err[:80]}")
        return s

    industry = info.get("industry") or ""
    s["industry"] = industry
    if "Bank" in industry or "Insurance" in industry:
        s.update(status="excluded", reason="银行/保险：资产负债表看不透，能力圈外")
        return s

    ccy_raw = info.get("currency")
    price_raw = num(info.get("currentPrice")) or num(info.get("regularMarketPrice"))
    ccy, price = norm_ccy(ccy_raw, price_raw)
    fin_ccy, _ = norm_ccy(info.get("financialCurrency") or ccy)
    mcap = num(info.get("marketCap"))
    if not (price and mcap and inc is not None and len(inc.columns) >= 3):
        s.update(status="nodata", reason="财务数据不足（少于 3 年）")
        return s

    ebit = row(inc, "EBIT", "Operating Income")
    tax = row(inc, "Tax Rate For Calcs")
    rev = row(inc, "Total Revenue", "Operating Revenue")
    gp = row(inc, "Gross Profit")
    ebitda = row(inc, "EBITDA", "Normalized EBITDA")
    ic = row(bs, "Invested Capital")
    debt = row(bs, "Total Debt")
    cash = row(bs, "Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents")
    fcf = row(cf, "Free Cash Flow")
    da = row(cf, "Depreciation And Amortization", "Depreciation Amortization Depletion")

    n = min(4, len(inc.columns))
    roics = []
    for i in range(n):
        e = num(ebit[i]) if ebit else None
        c = num(ic[i]) if ic and i < len(ic) else None
        tr = num(tax[i]) if tax else None
        if tr is None or not (0 <= tr <= 0.5):
            tr = 0.25
        if e is not None and c and c > 0:
            roics.append(e * (1 - tr) / c)
    fcfs = [num(v) for v in (fcf or [])[:n] if num(v) is not None]
    revs = [num(v) for v in (rev or [])[:n] if num(v) is not None]

    if len(roics) < 3 or len(fcfs) < 3 or len(revs) < 3:
        s.update(status="nodata", reason="财务数据不足（少于 3 年）")
        return s

    gm = (num(gp[0]) / revs[0]) if gp and num(gp[0]) is not None and revs[0] else None
    om = (num(ebit[0]) / revs[0]) if ebit and num(ebit[0]) is not None and revs[0] else None
    e0 = num(ebitda[0]) if ebitda else None
    if e0 is None and ebit and da and num(ebit[0]) is not None and num(da[0]) is not None:
        e0 = num(ebit[0]) + num(da[0])
    nd = None
    c0 = num(cash[0]) if cash else None
    if debt and num(debt[0]) is not None:
        nd = num(debt[0]) - (c0 or 0)
    elif c0 is not None:
        nd = -c0  # 无有息负债
    nd_ebitda = (nd / e0) if (nd is not None and e0 and e0 > 0) else None

    years = len(revs) - 1
    cagr = (revs[0] / revs[-1]) ** (1 / years) - 1 if revs[-1] > 0 and revs[0] > 0 else 0.0
    g = min(est, cagr) if est is not None else cagr
    g = max(0.0, min(RULES["max_growth"], g))

    avg3 = sum(fcfs[:3]) / 3
    fcf_base = fcfs[0] if fcfs[0] <= 1.5 * avg3 else 1.2 * avg3   # 防一次性暴增

    fx_fin = usd_rate(fin_ccy)
    fx_trade = usd_rate(ccy)
    mcap_usd = mcap * fx_trade
    fcf_usd = fcf_base * fx_fin
    iv_usd = fcf_usd * iv_multiple(g) if fcf_usd > 0 else None
    mos = 1 - mcap_usd / iv_usd if iv_usd else None

    s.update(
        price=clean(price), ccy=ccy, fx=clean(fx_trade), mcap_usd=clean(mcap_usd),
        roic_avg=clean(sum(roics) / len(roics)), roic_min=clean(min(roics)),
        roic_hist=[clean(r) for r in roics], gm=clean(gm), om=clean(om),
        nd_ebitda=clean(nd_ebitda), fcf_yield=clean(fcf_usd / mcap_usd),
        fcf_all_pos=all(f > 0 for f in fcfs), g=clean(g), g_est=clean(est), rev_cagr=clean(cagr),
        iv_usd=clean(iv_usd), mos=clean(mos),
    )

    fails = []
    if s["roic_avg"] < RULES["min_roic_avg"]:
        fails.append(f"平均 ROIC {s['roic_avg']:.0%} < 15%")
    elif s["roic_min"] < RULES["min_roic_floor"]:
        fails.append(f"ROIC 曾低至 {s['roic_min']:.0%}")
    if gm is not None and gm < RULES["min_gross_margin"]:
        fails.append(f"毛利率 {gm:.0%} < 35%")
    if gm is None and (om is None or om < 0.15):
        fails.append("无毛利数据且营业利润率 < 15%")
    if nd_ebitda is not None and nd_ebitda > RULES["max_net_debt_ebitda"]:
        fails.append(f"净负债/EBITDA {nd_ebitda:.1f} > 2.5")
    if not s["fcf_all_pos"]:
        fails.append("自由现金流曾为负")
    s["fails"] = fails
    if fails:
        s["status"] = "fail"
        return s

    suspect = (s["fcf_yield"] or 0) > 0.25 or (mos or 0) > 0.85
    if mos is not None and mos >= RULES["min_mos"] and not suspect:
        s.update(status="punch", distance=0.0)
    else:
        s["status"] = "candidate"
        if suspect:
            s["note"] = "数据异常（FCF 收益率过高），需人工核实"
        s["distance"] = clean(max(0.0, 1 - (1 - RULES["min_mos"]) * iv_usd / mcap_usd)) if iv_usd else None
    return s


def main():
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    uni = UNIVERSE[:limit] if limit else UNIVERSE
    if "--only" in sys.argv:  # 调试: --only BKNG,2020.HK
        only = set(sys.argv[sys.argv.index("--only") + 1].split(","))
        uni = [u for u in UNIVERSE if u[0] in only]
    prev = {x["t"]: x for x in load(SCREEN_FILE, {}).get("stocks", [])}

    stocks = []
    for i, (t, name, mkt, moat, hard) in enumerate(uni, 1):
        try:
            s = analyse(t, name, mkt, moat, hard)
        except Exception as e:
            s = {"t": t, "n": name, "m": mkt, "moat": moat, "status": "nodata", "reason": f"错误: {str(e)[:80]}"}
        if s["status"] == "nodata" and t in prev and prev[t].get("status") not in ("nodata", None):
            s = dict(prev[t], stale=True)  # 本周拉取失败，沿用上周结果
        stocks.append(s)
        print(f"[{i}/{len(uni)}] {t:<11} {s['status']:<9} "
              f"MoS={s.get('mos')} {'; '.join(s.get('fails', [])) or s.get('reason', '')}", flush=True)
        time.sleep(0.4)

    save(SCREEN_FILE, {"updated": now_iso(), "rules": RULES, "stocks": stocks})

    # ---- 打孔 ----
    pf = load(PORTFOLIO_FILE, {"base": "USD", "capital_per_hole": RULES["capital_per_hole"],
                               "holes": [], "history": []})
    held = {h["t"] for h in pf["holes"]}
    new = sorted([s for s in stocks if s["status"] == "punch" and s["t"] not in held],
                 key=lambda s: -s["mos"])
    for s in new:
        if len(pf["holes"]) >= RULES["max_holes"]:
            break
        usd_price = s["price"] * s["fx"]
        pf["holes"].append({
            "t": s["t"], "n": s["n"], "m": s["m"], "moat": s["moat"], "date": today(),
            "price": s["price"], "ccy": s["ccy"], "fx": s["fx"],
            "shares": clean(RULES["capital_per_hole"] / usd_price),
            "mos_at_entry": s["mos"], "roic_at_entry": s["roic_avg"],
        })
        print(f"PUNCH! {s['t']} {s['n']} MoS={s['mos']:.0%}")
    pf["last_screen"] = now_iso()
    save(PORTFOLIO_FILE, pf)
    refresh.main()


if __name__ == "__main__":
    main()
