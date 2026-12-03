#!/usr/bin/env python3
"""
Analiza BTC, ETH, SOL y acciones (GOOGL, MSFT, META, NVDA): Fibonacci + swings (Elliott aproximado)
+ barridos de liquidez + RSI/funding + sentimiento (Fear & Greed) + fundamentales (fundamentales.json).
Escribe docs/data.json (lo lee la app web) y avisa por Telegram. SOLO AVISA, NO OPERA.
  python alertas_multi.py          # datos + resumen + avisos
  python alertas_multi.py --test   # datos + resumen (sin avisos de señal)
"""
import sys, os, json, time, datetime as dt
import requests
import btc_alertas as b

CRYPTO = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"}
STOCKS = ["GOOGL", "MSFT", "META", "NVDA"]
NOMBRES = {"BTC": "Bitcoin", "ETH": "Ethereum", "SOL": "Solana", "GOOGL": "Google (Alphabet)",
           "MSFT": "Microsoft", "META": "Meta", "NVDA": "Nvidia"}
LEV_CRYPTO, LEV_STOCK = 5, 1      # acciones sin apalancamiento por defecto
OUT = "docs/data.json"


def yahoo(tk):
    """Velas de 1h de una acción (Yahoo Finance, no oficial). Solo velas ya cerradas."""
    r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{tk}",
                     params=dict(interval="60m", range="60d"),
                     headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    q, now, cs = res["indicators"]["quote"][0], time.time(), []
    for i, t in enumerate(res["timestamp"]):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c) or t + 3600 > now:
            continue
        cs.append(dict(t=t * 1000, o=o, h=h, l=l, c=c))
    return cs


def fetch(name):
    """Devuelve velas, funding, velas por día y si el mercado está abierto."""
    if name in CRYPTO:
        b.SYMBOL, b.LEVERAGE = CRYPTO[name], LEV_CRYPTO
        cs, f, _ = b.market()
        return cs, f, 24, True
    b.SYMBOL, b.LEVERAGE = name, LEV_STOCK
    cs = yahoo(name)
    if len(cs) < 220:
        raise RuntimeError(f"pocas velas ({len(cs)})")
    abierto = (time.time() - cs[-1]["t"] / 1000) / 3600 <= 2
    return cs, None, 7, abierto


def fng():
    try:
        d = b.get("https://api.alternative.me/fng/", dict(limit=1))["data"][0]
        return int(d["value"]), d["value_classification"]
    except Exception:
        return None, None


def load_fund():
    try:
        return json.load(open("fundamentales.json", encoding="utf-8"))
    except Exception:
        return {}


def sent_bias(v):
    """+1 favorece largos (miedo extremo, rebote contrario), -1 favorece cortos (euforia)."""
    return 0 if v is None else 1 if v <= 25 else -1 if v >= 75 else 0


def judge(sig, sent, fund):
    side = 1 if sig["side"] == "LONG" else -1
    score, notes = 2, []   # 2 = señal técnica con >=2 confirmaciones
    for label, bias in (("Sentimiento", sent), ("Fundamentales", fund)):
        if bias == 0:
            continue
        if bias == side:
            score += 1; notes.append(f"{label} a favor")
        else:
            score -= 1; notes.append(f"{label} en contra")
    ver = "OPERABLE" if score >= 2 else "CON CAUTELA" if score == 1 else "NO RECOMENDADO"
    return ver, notes


def line(name, d):
    txt = f"{'🟢' if d['chg'] >= 0 else '🔴'} {name} {b.m(d['price'])} ({d['chg']:+.1f}%) RSI {d['rsi']:.0f} {d['tendencia']}"
    if d.get("fib_up"): txt += f" | Fib↑ {b.m(d['fib_up'])}"
    if d.get("fib_dn"): txt += f" ↓ {b.m(d['fib_dn'])}"
    if not d["abierto"]: txt += " | 🔒 cerrado"
    if d.get("senal"): txt += f" | 🚨 {d['senal']['side']} ({d['veredicto']})"
    return txt


def main():
    if not b.TOKEN:
        raise SystemExit("Falta la variable TELEGRAM_TOKEN")
    test = "--test" in sys.argv
    now = dt.datetime.now(dt.timezone.utc)
    fg_v, fg_c = fng()
    funds = load_fund()
    assets, lines, alerts, ok = [], [], [], 0
    for name in list(CRYPTO) + STOCKS:
        try:
            cs, f, bars, abierto = fetch(name)
            info = b.analyze(cs, f)
            px = info["px"]
            fib = info.get("fib", {})
            up = min((v for v in fib.values() if v > px), default=None)
            dn = max((v for v in fib.values() if v < px), default=None)
            fd = funds.get(name, {})
            sent = sent_bias(fg_v) if name in CRYPTO else 0
            d = dict(name=name, nombre=NOMBRES[name], tipo="cripto" if name in CRYPTO else "acción",
                     price=px, chg=(px / cs[-1 - bars]["c"] - 1) * 100 if len(cs) > bars else 0.0,
                     rsi=info["rsi"], tendencia="bajista" if info["e50"] < info["e200"] else "alcista",
                     funding=f, abierto=abierto, fib_up=up, fib_dn=dn, swing_low=info.get("swing_low"),
                     fib=[dict(r=r, p=p) for r, p in fib.items()], fund_sesgo=fd.get("sesgo", 0),
                     fund_nota=fd.get("nota", ""), spark=[c["c"] for c in cs[-48:]], senal=None,
                     veredicto="ESPERAR", notas=[], lev=b.LEVERAGE)
            s = info["signal"] if abierto else None
            if s:
                prev = b.analyze(cs[:-1], f)["signal"]
                dup = bool(prev and prev["side"] == s["side"])
                ver, notes = judge(s, sent, fd.get("sesgo", 0))
                sl_pct, margin, notional = b.sizing(s["entry"], s["sl"])
                d.update(veredicto=ver, notas=notes, senal=dict(
                    side=s["side"], entry=s["entry"], sl=s["sl"], sl_pct=sl_pct, tps=s["tps"],
                    why=s["why"], margin=margin, notional=notional, ref=s["ref"]))
                if (not dup and not test and now.date().isoformat() not in b.EVENT_DATES):
                    alerts.append(f"[{name}] Veredicto: {ver}"
                                  + (f" ({', '.join(notes)})" if notes else "") + "\n" + b.build_msg(s))
            assets.append(d)
            lines.append(line(name, d))
            ok += 1
        except Exception as e:
            print(name, "falló:", e)
            lines.append(f"⚠️ {name}: sin datos ({str(e)[:40]})")
            assets.append(dict(name=name, nombre=NOMBRES[name], error=str(e)[:80]))
    if ok == 0:
        raise RuntimeError("Ninguna fuente respondió")
    os.makedirs("docs", exist_ok=True)
    json.dump(dict(actualizado=now.isoformat(), fear_greed=fg_v, fear_greed_texto=fg_c,
                   eventos=b.EVENT_DATES, activos=assets), open(OUT, "w", encoding="utf-8"), ensure_ascii=False)
    head = f"📊 Resumen {now:%d-%m %H:%M} UTC" + (f" | Miedo/Codicia {fg_v} ({fg_c})" if fg_v is not None else "")
    b.tg(head + "\n" + "\n".join(lines) + "\n\nSolo informativo.")
    for a in alerts:
        b.tg(a)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
