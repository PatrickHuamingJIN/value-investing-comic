"""每日刷新：更新打孔卡持仓市值（美元）与候选股的最新价格、安全边际和"离打孔卡的距离"。"""
from common import (PORTFOLIO_FILE, RULES, SCREEN_FILE, clean, last_closes, load, norm_ccy,
                    now_iso, save, today, usd_rate)


def main():
    pf = load(PORTFOLIO_FILE, {"base": "USD", "capital_per_hole": RULES["capital_per_hole"],
                               "holes": [], "history": []})
    sc = load(SCREEN_FILE, {"stocks": []})
    live = [s for s in sc["stocks"] if s.get("status") in ("punch", "candidate")]
    tickers = [h["t"] for h in pf["holes"]] + [s["t"] for s in live]
    closes = last_closes(tickers)

    # ---- 持仓 ----
    total, by = 0.0, {}
    for h in pf["holes"]:
        raw = closes.get(h["t"])
        if raw is not None:
            # yf.download 对伦敦股返回便士价，与 info 的 currency 一致
            _, px = norm_ccy("GBp", raw) if h["t"].endswith(".L") else (None, raw)
            h["last"] = clean(px)
            h["last_fx"] = clean(usd_rate(h["ccy"]))
        px, fx = h.get("last", h["price"]), h.get("last_fx", h["fx"])
        v = h["shares"] * px * fx
        h["value"] = clean(v)
        by[h["t"]] = round(v, 2)
        total += v
    invested = RULES["capital_per_hole"] * len(pf["holes"])
    pf["invested"] = invested
    pf["value"] = round(total, 2)
    if pf["holes"]:
        d = today()
        hist = [x for x in pf["history"] if x["d"] != d]
        hist.append({"d": d, "v": round(total, 2), "inv": invested, "by": by})
        pf["history"] = hist[-3650:]
    pf["updated"] = now_iso()
    save(PORTFOLIO_FILE, pf)

    # ---- 候选股：按最新价格重算安全边际与距离 ----
    for s in live:
        raw = closes.get(s["t"])
        if raw is None or not s.get("price") or not s.get("iv_usd"):
            continue
        _, px = norm_ccy("GBp", raw) if s["t"].endswith(".L") else (None, raw)
        ratio = px / s["price"]
        mcap = s["mcap_usd"] * ratio
        s["live_price"] = clean(px)
        s["live_mos"] = clean(1 - mcap / s["iv_usd"])
        s["live_distance"] = clean(max(0.0, 1 - (1 - RULES["min_mos"]) * s["iv_usd"] / mcap))
    sc["refreshed"] = now_iso()
    save(SCREEN_FILE, sc)
    print(f"refreshed {len(pf['holes'])} holes, value ${total:,.0f}; {len(live)} candidates")


if __name__ == "__main__":
    main()
