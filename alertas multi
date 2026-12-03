#!/usr/bin/env python3
"""
Resumen horario + avisos de estrategia para BTC, ETH, SOL y acciones (GOOGL, MSFT, META, NVDA).
SOLO AVISA por Telegram, no opera.
  python alertas_multi.py          # resumen + avisos si hay señal (lo usa GitHub Actions cada hora)
  python alertas_multi.py --test   # solo resumen (prueba)
"""
import sys, time, datetime as dt
import requests
import btc_alertas as b

CRYPTO = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"}
STOCKS = ["GOOGL", "MSFT", "META", "NVDA"]
LEV_CRYPTO, LEV_STOCK = 5, 1      # acciones sin apalancamiento por defecto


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


def line(name, cs, info, bars, abierto, senal):
    px = info["px"]
    chg = (px / cs[-1 - bars]["c"] - 1) * 100 if len(cs) > bars else 0.0
    trend = "↘bajista" if info["e50"] < info["e200"] else "↗alcista"
    fib = info.get("fib", {})
    up = min((v for v in fib.values() if v > px), default=None)
    dn = max((v for v in fib.values() if v < px), default=None)
    txt = f"{'🟢' if chg >= 0 else '🔴'} {name} {b.m(px)} ({chg:+.1f}%) RSI {info['rsi']:.0f} {trend}"
    if up: txt += f" | Fib↑ {b.m(up)}"
    if dn: txt += f" ↓ {b.m(dn)}"
    if not abierto: txt += " | 🔒 mercado cerrado"
    if senal: txt += f" | 🚨 SEÑAL {senal}"
    return txt


def main():
    if not b.TOKEN:
        raise SystemExit("Falta la variable TELEGRAM_TOKEN")
    test = "--test" in sys.argv
    now = dt.datetime.now(dt.timezone.utc)
    lines, alerts, ok = [], [], 0
    for name in list(CRYPTO) + STOCKS:
        try:
            cs, f, bars, abierto = fetch(name)
            info = b.analyze(cs, f)
            s = info["signal"] if abierto else None
            if s:
                prev = b.analyze(cs[:-1], f)["signal"]
                if prev and prev["side"] == s["side"]:
                    s = None                      # ya se avisó en la vela anterior
            if s and not test and now.date().isoformat() not in b.EVENT_DATES:
                alerts.append(f"[{name}]\n" + b.build_msg(s))
            lines.append(line(name, cs, info, bars, abierto, s["side"] if s else None))
            ok += 1
        except Exception as e:
            print(name, "falló:", e)
            lines.append(f"⚠️ {name}: sin datos ({str(e)[:40]})")
    if ok == 0:
        raise RuntimeError("Ninguna fuente respondió")
    b.tg(f"📊 Resumen {now:%d-%m %H:%M} UTC\n" + "\n".join(lines) +
         "\n\nFib↑/↓ = resistencia/soporte Fibonacci más cercanos. Solo informativo.")
    for a in alerts:
        b.tg(a)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
