import json
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pandas as pd
import yfinance as yf
import firebase_admin
from firebase_admin import credentials, firestore

TZ_TW = timezone(timedelta(hours=8))
DATA_DIR = Path("data")


def load_first_json(candidates):
    for name in candidates:
        p = DATA_DIR / name
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception as e:
                print(f"[warn] 讀取 {p} 失敗: {e}")
    return None


def load_tw_prices():
    """從 data/prices.csv 讀取各台股最新收盤價與日期，並計算基礎均線與 ATR14。"""
    p = DATA_DIR / "prices.csv"
    if not p.exists():
        return {}
    df = pd.read_csv(p, dtype=str)
    cols = {c.lower(): c for c in df.columns}
    c_code = cols.get("code") or cols.get("ticker") or cols.get("symbol")
    c_date = cols.get("date")
    c_close = cols.get("adj_close") or cols.get("close")
    c_raw_close = cols.get("close") or c_close
    c_high = cols.get("high")
    c_low = cols.get("low")
    if not (c_code and c_date and c_close):
        print("[warn] prices.csv 欄位無法辨識:", list(df.columns))
        return {}

    for col in [c_close, c_raw_close, c_high, c_low]:
        if col and col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    out = {}
    for code, g in df.groupby(c_code):
        g = g.dropna(subset=[c_close]).sort_values(c_date)
        if g.empty:
            continue
        last = g.iloc[-1]
        close_s = g[c_close].astype(float)
        raw_close = float(last[c_raw_close]) if pd.notna(last[c_raw_close]) else float(last[c_close])
        adj_close = float(last[c_close])

        # 計算 ATR(14)
        atr14 = None
        if c_high and c_low and len(g) >= 15:
            hi = g[c_high].astype(float)
            lo = g[c_low].astype(float)
            prev_c = close_s.shift(1)
            tr = pd.concat([(hi - lo), (hi - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
            atr14 = float(tr.tail(14).mean())

        ret5 = float((close_s.iloc[-1] / close_s.iloc[-6] - 1) * 100) if len(close_s) >= 6 else None
        out[str(code).strip()] = {
            "price": round(raw_close, 2),
            "close": round(adj_close, 2),
            "date": str(last[c_date])[:10],
            "ma5": round(float(close_s.tail(5).mean()), 4) if len(close_s) >= 5 else None,
            "ma10": round(float(close_s.tail(10).mean()), 4) if len(close_s) >= 10 else None,
            "ma20": round(float(close_s.tail(20).mean()), 4) if len(close_s) >= 20 else None,
            "ma60": round(float(close_s.tail(60).mean()), 4) if len(close_s) >= 60 else None,
            "atr14": round(atr14, 4) if atr14 else None,
            "atr14Pct": round(atr14 / adj_close * 100, 2) if (atr14 and adj_close) else None,
            "ret5Pct": round(ret5, 2) if ret5 is not None else None,
            "bars": int(len(g)),
        }
    return out


def fetch_us_and_taiex(us_tickers):
    """用 yfinance 補抓美股、匯率 USDTWD 與台灣加權指數 ^TWII。"""
    res = {"fx": None, "taiex": None, "us": {}}
    try:
        fx_hist = yf.Ticker("TWD=X").history(period="5d")
        if not fx_hist.empty:
            res["fx"] = float(fx_hist["Close"].dropna().iloc[-1])
    except Exception as e:
        print(f"[warn] 匯率抓取失敗: {e}")

    try:
        tw = yf.Ticker("^TWII").history(period="5d")
        if len(tw) >= 2:
            cur, prev = tw.iloc[-1], tw.iloc[-2]
            c, p = float(cur["Close"]), float(prev["Close"])
            h, l = float(cur["High"]), float(cur["Low"])
            res["taiex"] = {
                "date": str(tw.index[-1])[:10],
                "close": round(c, 2),
                "changePct": round((c - p) / p, 4) if p else None,
                "high": round(h, 2),
                "low": round(l, 2),
                "amplitudePct": round((h - l) / p, 4) if p else None,
            }
    except Exception as e:
        print(f"[warn] 加權指數抓取失敗: {e}")

    for tk in us_tickers:
        try:
            hist = yf.Ticker(tk).history(period="4mo")
            if hist.empty:
                continue
            close_s = hist["Close"].dropna()
            c = float(close_s.iloc[-1])
            hi, lo = hist["High"].astype(float), hist["Low"].astype(float)
            prev_c = close_s.shift(1)
            tr = pd.concat([(hi - lo), (hi - prev_c).abs(), (lo - prev_c).abs()], axis=1).max(axis=1)
            atr14 = float(tr.tail(14).mean()) if len(tr) >= 14 else None
            ret5 = float((close_s.iloc[-1] / close_s.iloc[-6] - 1) * 100) if len(close_s) >= 6 else None
            res["us"][tk] = {
                "close": round(c, 2),
                "date": str(close_s.index[-1])[:10],
                "ma5": round(float(close_s.tail(5).mean()), 4) if len(close_s) >= 5 else None,
                "ma10": round(float(close_s.tail(10).mean()), 4) if len(close_s) >= 10 else None,
                "ma20": round(float(close_s.tail(20).mean()), 4) if len(close_s) >= 20 else None,
                "ma60": round(float(close_s.tail(60).mean()), 4) if len(close_s) >= 60 else None,
                "atr14": round(atr14, 4) if atr14 else None,
                "atr14Pct": round(atr14 / c * 100, 2) if (atr14 and c) else None,
                "ret5Pct": round(ret5, 2) if ret5 is not None else None,
                "bars": int(len(close_s)),
            }
        except Exception as e:
            print(f"[warn] 美股 {tk} 抓取失敗: {e}")
    return res


def main():
    sa_raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    uid = os.environ.get("FIREBASE_USER_UID", "").strip()
    if not sa_raw or not uid:
        print("[skip] 尚未設定 FIREBASE_SERVICE_ACCOUNT 或 FIREBASE_USER_UID")
        return

    cred = credentials.Certificate(json.loads(sa_raw))
    firebase_admin.initialize_app(cred)
    db = firestore.client()
    wealth = db.collection("users").document(uid).collection("wealth")
    now_iso = datetime.now(TZ_TW).isoformat(timespec="seconds")
    today_tw = datetime.now(TZ_TW).strftime("%Y-%m-%d")

    # 1. 推送大盤狀態 (market)
    market_doc = load_first_json(["market_status.json", "market.json"])
    if isinstance(market_doc, dict):
        market_doc["updatedAt"] = now_iso
        wealth.document("market").set(market_doc)
        print("[ok] 已更新 market")

    # 2. 推送盤後選股訊號 (signals)
    sig_doc = load_first_json(["signals.json", "signals_latest.json", "screen.json", "screen_latest.json"])
    if isinstance(sig_doc, dict):
        if "flags" not in sig_doc and "持股警示" in sig_doc:
            sig_doc["flags"] = sig_doc["持股警示"]
        # 保留既有 holdIndustry（若新檔沒帶）
        old_sig = wealth.document("signals").get()
        if old_sig.exists and "holdIndustry" not in sig_doc:
            hi = (old_sig.to_dict() or {}).get("holdIndustry")
            if hi:
                sig_doc["holdIndustry"] = hi
        sig_doc["updatedAt"] = now_iso
        wealth.document("signals").set(sig_doc)
        print("[ok] 已更新 signals")

    # 3. 更新持股最新收盤價與市值 (holdings) & 技術指標 (tech)
    tw_map = load_tw_prices()
    h_snap = wealth.document("holdings").get()
    t_snap = wealth.document("tech").get()
    holdings = (h_snap.to_dict() or {}).get("items", []) if h_snap.exists else []
    tech_list = (t_snap.to_dict() or {}).get("items", []) if t_snap.exists else []

    us_tickers = [h["ticker"] for h in holdings if str(h.get("category", "")).startswith("美股") and h.get("ticker")]
    yf_data = fetch_us_and_taiex(us_tickers)
    fx = yf_data["fx"]

    if holdings:
        for h in holdings:
            tk = h.get("ticker")
            cat = str(h.get("category", ""))
            shares = h.get("shares")
            if cat.startswith("台股") and tk in tw_map:
                h["price"] = tw_map[tk]["price"]
                h["priceDate"] = tw_map[tk]["date"]
                if shares is not None:
                    h["marketValue"] = round(float(h["price"]) * float(shares), 2)
            elif cat.startswith("美股") and tk in yf_data["us"] and fx:
                twd_price = round(yf_data["us"][tk]["close"] * fx, 2)
                h["price"] = twd_price
                h["priceDate"] = yf_data["us"][tk]["date"]
                if shares is not None:
                    h["marketValue"] = round(twd_price * float(shares), 2)
        wealth.document("holdings").set({"items": holdings, "updatedAt": now_iso})
        print(f"[ok] 已更新 holdings ({len(holdings)} 檔)")

    if tech_list:
        ref50_ret5 = tw_map.get("0050", {}).get("ret5Pct")
        for t in tech_list:
            tk = t.get("ticker")
            src = tw_map.get(tk) or yf_data["us"].get(tk)
            if not src:
                continue
            ind = t.get("ind") or {}
            ind.update({
                "close": src["close"],
                "dataDate": src["date"],
                "ma5": src["ma5"],
                "ma10": src["ma10"],
                "ma20": src["ma20"],
                "ma60": src["ma60"],
                "atr14": src["atr14"],
                "atr14Pct": src["atr14Pct"],
                "ret5Pct": src["ret5Pct"],
                "bars": src["bars"],
                "status": "ok" if src["ma60"] is not None else "insufficient_data",
            })
            if tk in tw_map and ref50_ret5 is not None and src["ret5Pct"] is not None:
                ind["rs5Pct"] = round(src["ret5Pct"] - ref50_ret5, 2)
                ind["rs5Aligned"] = True
            t["ind"] = ind
            t["generatedAt"] = now_iso
        wealth.document("tech").set({"items": tech_list, "updatedAt": now_iso})
        print(f"[ok] 已更新 tech ({len(tech_list)} 檔)")

    # 4. 更新每日筆記的當日淨值與大盤快照 (log)
    if holdings:
        total_cost = round(sum(float(h.get("costTotal") or 0) for h in holdings), 2)
        total_val = round(sum(float(h.get("marketValue") or 0) for h in holdings), 2)
        log_snap = wealth.document("log").get()
        entries = (log_snap.to_dict() or {}).get("entries", []) if log_snap.exists else []
        taiex = yf_data["taiex"]
        snap_date = (taiex or {}).get("date") or tw_map.get("0050", {}).get("date") or today_tw

        prev_val = next((e.get("totalValue") for e in entries if e.get("date") and e["date"] < snap_date and e.get("totalValue")), None)
        port_chg = round((total_val - prev_val) / prev_val, 4) if prev_val else None

        existing = next((e for e in entries if e.get("date") == snap_date), None)
        if existing:
            existing["totalCost"] = total_cost
            existing["totalValue"] = total_val
            if port_chg is not None:
                existing["portfolioChangePct"] = port_chg
            if taiex:
                existing["taiex"] = {k: v for k, v in taiex.items() if k != "date"}
        else:
            entries.insert(0, {
                "date": snap_date,
                "totalCost": total_cost,
                "totalValue": total_val,
                "portfolioChangePct": port_chg,
                "taiex": {k: v for k, v in taiex.items() if k != "date"} if taiex else None,
                "macro": [],
                "items": [],
            })
        entries = sorted(entries, key=lambda x: x.get("date", ""), reverse=True)[:30]
        wealth.document("log").set({"entries": entries, "updatedAt": now_iso})
        print(f"[ok] 已更新 log ({snap_date} 總市值 NT$ {total_val:,.0f})")


if __name__ == "__main__":
    main()
