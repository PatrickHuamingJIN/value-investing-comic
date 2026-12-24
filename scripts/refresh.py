"""每日刷新：更新打孔卡持仓市值（美元）与候选股的最新价格、安全边际和"离打孔卡的距离"。"""
from common import (PORTFOLIO_FILE, RULES, SCREEN_FILE, clean, corporate_actions, last_closes,
                    load, norm_ccy, now_iso, save, today, usd_rate)

MAX_DIV_YIELD = 0.15  # 单次股息超过股价 15% 视为数据可疑（如便士/英镑混淆），不自动计入


def apply_actions(h, divs, splits):
    """把打孔日之后除权除息的拆股与股息记入持仓。按除权日去重，重复运行结果不变。"""
    day = today()
    done = {x["d"] for x in h.setdefault("splits", [])}
    for d, ratio in splits:  # 先拆股：雅虎的历史股息已按拆股后的股数调整
        if h["date"] < d <= day and d not in done:
            h["shares"] = clean(h["shares"] * ratio)
            h["price"] = clean(h["price"] / ratio)
            if h.get("last"):
                h["last"] = clean(h["last"] / ratio)
            h["splits"].append({"d": d, "ratio": ratio})

    seen = {x["d"] for x in h.setdefault("dividends", [])}
    review = []
    for d, amt, ccy in divs:
        if not (h["date"] < d <= day) or d in seen:
            continue
        # 未注明币种时按报价币种；伦敦股报价为便士
        ccy, per = norm_ccy(ccy or ("GBp" if h["t"].endswith(".L") else h["ccy"]), amt)
        fx = usd_rate(ccy)
        px_usd = h.get("last", h["price"]) * h.get("last_fx", h["fx"])
        if per * fx > MAX_DIV_YIELD * px_usd:
            review.append({"d": d, "ps": clean(per), "ccy": ccy})
            print(f"CHECK dividend {h['t']} {d} {per} {ccy}")
            continue
        h["dividends"].append({"d": d, "ps": clean(per), "ccy": ccy, "fx": clean(fx),
                               "usd": round(h["shares"] * per * fx, 2)})
        print(f"DIVIDEND {h['t']} {d} {per} {ccy}")
    h["div_review"] = review


def main():
    pf = load(PORTFOLIO_FILE, {"base": "USD", "capital_per_hole": RULES["capital_per_hole"],
                               "holes": [], "history": []})
    sc = load(SCREEN_FILE, {"stocks": []})
    live = [s for s in sc["stocks"] if s.get("status") in ("punch", "candidate")]
    tickers = [h["t"] for h in pf["holes"]] + [s["t"] for s in live]
    closes = last_closes(tickers)

    # ---- 持仓 ----
    total, div_total, by = 0.0, 0.0, {}
    for h in pf["holes"]:
        try:
            apply_actions(h, *corporate_actions(h["t"]))
        except Exception as e:  # 本次失败不影响市值刷新，下次运行会补记
            print(f"actions failed {h['t']}: {str(e)[:80]}")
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
        h["div_usd"] = round(sum(x["usd"] for x in h.get("dividends", [])), 2)
        div_total += h["div_usd"]
    invested = RULES["capital_per_hole"] * len(pf["holes"])
    pf["invested"] = invested
    pf["value"] = round(total, 2)
    pf["dividends"] = round(div_total, 2)
    if pf["holes"]:
        d = today()
        hist = [x for x in pf["history"] if x["d"] != d]
        hist.append({"d": d, "v": round(total, 2), "div": round(div_total, 2), "inv": invested, "by": by})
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
    print(f"refreshed {len(pf['holes'])} holes, value ${total:,.0f}, dividends ${div_total:,.0f}; {len(live)} candidates")


if __name__ == "__main__":
    main()
