#!/usr/bin/env python3
"""
Alertas BTC long/short por Telegram. SOLO AVISA, NO OPERA.
Lógica: swings (Elliott aproximado) + Fibonacci + barridos de liquidez + RSI/divergencias + funding.
Uso:
  pip install requests
  export TELEGRAM_TOKEN="el_token_de_tu_bot"      (Windows: set TELEGRAM_TOKEN=...)
  python btc_alertas.py --test     # comprueba datos + Telegram y sale
  python btc_alertas.py            # bucle 24/7 (PC o VPS)
  python btc_alertas.py --once     # una sola pasada (GitHub Actions)
"""
import os, sys, time, datetime as dt
import requests

# ===================== PARÁMETROS (edítalos) =====================
SYMBOL = "BTCUSDT"
INTERVAL = "60"            # minutos: "15", "60" (1h) o "240" (4h)
LEVERAGE = 5
CAPITAL = float(os.getenv("CAPITAL", "1000"))  # tu capital en USDT
RISK_PCT = 2.0             # % del capital que aceptas perder si salta el SL
SL_MAX_PCT = 4.0           # si el SL queda más lejos de esto, no avisa
PIVOT_N = 5                # velas a cada lado para confirmar un swing
FIB_TOL_PCT = 0.5          # tolerancia al tocar un nivel Fibonacci
FIB_RATIOS = (0.236, 0.382, 0.5, 0.618)
R_MULTS = (1.5, 3.0, 5.0)  # TP1/TP2/TP3 en múltiplos del riesgo
CHECK_SECONDS = 300
COOLDOWN_H = 6             # horas mínimas entre avisos del mismo lado
EVENT_DATES = ["2026-12-09"]   # FOMC: sin avisos ese día (añade más fechas)
TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
# =================================================================


def m(x):
    """Dinero: sin decimales si >= 1000, con 2 si no."""
    return f"${x:,.0f}" if abs(x) >= 1000 else f"${x:,.2f}"


def get(url, params=None):
    r = requests.get(url, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


OKX_BAR = {"15": "15m", "60": "1H", "240": "4H"}
STD_BAR = {"15": "15m", "60": "1h", "240": "4h"}


def _okx():
    inst = SYMBOL[:-4] + "-USDT-SWAP"
    d = get("https://www.okx.com/api/v5/market/candles",
            dict(instId=inst, bar=OKX_BAR[INTERVAL], limit=300))["data"]
    rows = sorted((x for x in d if x[8] == "1"), key=lambda x: int(x[0]))  # solo velas cerradas
    cs = [dict(t=int(x[0]), o=float(x[1]), h=float(x[2]), l=float(x[3]), c=float(x[4])) for x in rows]
    try:
        f = float(get("https://www.okx.com/api/v5/public/funding-rate", dict(instId=inst))["data"][0]["fundingRate"]) * 100
    except Exception:
        f = None
    return cs, f


def _gate():
    ct = SYMBOL[:-4] + "_USDT"
    d = get("https://api.gateio.ws/api/v4/futures/usdt/candlesticks",
            dict(contract=ct, interval=STD_BAR[INTERVAL], limit=300))
    cs = [dict(t=int(x["t"]) * 1000, o=float(x["o"]), h=float(x["h"]), l=float(x["l"]), c=float(x["c"])) for x in d][:-1]
    try:
        f = float(get(f"https://api.gateio.ws/api/v4/futures/usdt/contracts/{ct}")["funding_rate"]) * 100
    except Exception:
        f = None
    return cs, f


def _bybit():
    d = get("https://api.bybit.com/v5/market/kline",
            dict(category="linear", symbol=SYMBOL, interval=INTERVAL, limit=300))
    rows = sorted(d["result"]["list"], key=lambda x: int(x[0]))
    cs = [dict(t=int(x[0]), o=float(x[1]), h=float(x[2]), l=float(x[3]), c=float(x[4])) for x in rows][:-1]
    try:
        t = get("https://api.bybit.com/v5/market/tickers", dict(category="linear", symbol=SYMBOL))
        f = float(t["result"]["list"][0]["fundingRate"]) * 100
    except Exception:
        f = None
    return cs, f


def _binance():
    d = get("https://fapi.binance.com/fapi/v1/klines", dict(symbol=SYMBOL, interval=STD_BAR[INTERVAL], limit=300))
    cs = [dict(t=x[0], o=float(x[1]), h=float(x[2]), l=float(x[3]), c=float(x[4])) for x in d][:-1]
    try:
        f = float(get("https://fapi.binance.com/fapi/v1/premiumIndex", dict(symbol=SYMBOL))["lastFundingRate"]) * 100
    except Exception:
        f = None
    return cs, f


def market():
    """Prueba fuentes en orden. OKX y Gate no bloquean IPs de servidores en EE.UU.;
    Binance (451) y Bybit (403) sí suelen bloquearlas."""
    for name, fn in (("OKX", _okx), ("Gate", _gate), ("Bybit", _bybit), ("Binance", _binance)):
        try:
            cs, f = fn()
            if len(cs) >= 220:
                print("Fuente de datos:", name)
                return cs, f, name
            print(name, "devolvió pocas velas:", len(cs))
        except Exception as e:
            print(name, "falló:", e)
    raise RuntimeError("Ninguna fuente de datos respondió")


def ema(v, n):
    k = 2 / (n + 1)
    e, out = v[0], []
    for x in v:
        e = x * k + e * (1 - k)
        out.append(e)
    return out


def rsi(cl, n=14):
    out, g, l = [50.0] * len(cl), 0.0, 0.0
    for i in range(1, len(cl)):
        d = cl[i] - cl[i - 1]
        gain, loss = max(d, 0), max(-d, 0)
        if i <= n:
            g += gain / n
            l += loss / n
        else:
            g = (g * (n - 1) + gain) / n
            l = (l * (n - 1) + loss) / n
        if i >= n:
            out[i] = 100.0 if l == 0 else 100 - 100 / (1 + g / l)
    return out


def atr(cs, n=14):
    tr = [max(c["h"] - c["l"], abs(c["h"] - p["c"]), abs(c["l"] - p["c"])) for p, c in zip(cs, cs[1:])]
    return sum(tr[-n:]) / n


def pivots(cs, n):
    hi, lo = [], []
    for i in range(n, len(cs) - n):
        w = cs[i - n:i + n + 1]
        if cs[i]["h"] == max(x["h"] for x in w):
            hi.append(i)
        if cs[i]["l"] == min(x["l"] for x in w):
            lo.append(i)
    return hi, lo


def sizing(entry, sl):
    sl_pct = abs(sl - entry) / entry * 100
    margin = min(CAPITAL, CAPITAL * RISK_PCT / 100 / (sl_pct / 100 * LEVERAGE))
    return sl_pct, margin, margin * LEVERAGE


def analyze(cs, fund):
    cl = [c["c"] for c in cs]
    r, a = rsi(cl), atr(cs)
    e50, e200 = ema(cl, 50)[-1], ema(cl, 200)[-1]
    hi, lo = pivots(cs, PIVOT_N)
    info = dict(px=cl[-1], rsi=r[-1], fund=fund, e50=e50, e200=e200, signal=None)
    if len(hi) < 2 or len(lo) < 2:
        return info
    last = cs[-1]
    info["swing_low"] = cs[lo[-1]]["l"]
    body = abs(last["c"] - last["o"]) or 1e-9
    up_w = last["h"] - max(last["o"], last["c"])
    dn_w = min(last["o"], last["c"]) - last["l"]
    bear_div = cs[hi[-1]]["h"] > cs[hi[-2]]["h"] and r[hi[-1]] < r[hi[-2]]
    bull_div = cs[lo[-1]]["l"] < cs[lo[-2]]["l"] and r[lo[-1]] > r[lo[-2]]

    # ---------- SHORT: rebote contra Fibonacci de la última pata bajista ----------
    top = cs[hi[-1]]["h"]
    bottom = min(c["l"] for c in cs[hi[-1]:])
    levels = {x: bottom + (top - bottom) * x for x in FIB_RATIOS}
    info["fib"] = levels
    for ratio, lvl in levels.items():
        touched = last["h"] >= lvl * (1 - FIB_TOL_PCT / 100)
        if touched and last["c"] < lvl and up_w >= body:       # rechazo
            why = [f"Rechazo en Fib {ratio} ({m(lvl)}) con mecha superior"]
            conf = 0
            if r[-1] > 55: conf += 1; why.append(f"RSI {r[-1]:.0f} (alto)")
            if bear_div: conf += 1; why.append("Divergencia bajista RSI")
            if fund is not None and fund > 0.01: conf += 1; why.append(f"Funding {fund:.3f}% (longs apretados)")
            if e50 < e200: conf += 1; why.append("Tendencia bajista (EMA50<EMA200)")
            lower_highs = cs[hi[-1]]["h"] < cs[hi[-2]]["h"]
            if lower_highs: conf += 1; why.append("Máximos decrecientes")
            if conf >= 2:
                entry = last["c"]
                sl = max(last["h"], lvl) + 0.3 * a
                risk = sl - entry
                if 0 < risk and risk / entry * 100 <= SL_MAX_PCT:
                    info["signal"] = dict(side="SHORT", entry=entry, sl=sl, why=why,
                                          tps=[entry - m * risk for m in R_MULTS], ref=bottom)
                    return info

    # ---------- LONG: barrido de mínimo (liquidez) + recuperación ----------
    swing_low = cs[lo[-1]]["l"]
    if last["l"] < swing_low and last["c"] > swing_low and dn_w >= body:
        why = [f"Barrido de mínimo {m(swing_low)} y recuperación"]
        conf = 0
        if r[-1] < 40: conf += 1; why.append(f"RSI {r[-1]:.0f} (bajo)")
        if bull_div: conf += 1; why.append("Divergencia alcista RSI")
        if fund is not None and fund < 0: conf += 1; why.append(f"Funding {fund:.3f}% (shorts apretados)")
        if conf >= 2:
            entry = last["c"]
            sl = last["l"] - 0.3 * a
            risk = entry - sl
            if 0 < risk and risk / entry * 100 <= SL_MAX_PCT:
                info["signal"] = dict(side="LONG", entry=entry, sl=sl, why=why,
                                      tps=[entry + m * risk for m in R_MULTS], ref=top)
    return info


def build_msg(s):
    sl_pct, margin, notional = sizing(s["entry"], s["sl"])
    perdida = notional * sl_pct / 100
    liq = 100 / LEVERAGE * 0.9
    short = s["side"] == "SHORT"
    icon = "🔴" if short else "🟢"
    accion = "VENDER (SHORT)" if short else "COMPRAR (LONG)"
    t1, t2, t3 = (f"{m(t)}" for t in s["tps"])
    txt = (f"{icon} AVISO: {accion} {SYMBOL} x{LEVERAGE}\n\n"
           "QUÉ HACER:\n"
           f"1) Abre un {s['side']} en {SYMBOL}, x{LEVERAGE}, margen aislado.\n"
           f"2) Entrada: cerca de {m(s['entry'])}\n"
           f"3) STOP LOSS (obligatorio): {m(s['sl'])} ({sl_pct:.1f}% en contra)\n"
           f"4) Objetivos: {t1} -> cierra la mitad y mueve el stop a la entrada; "
           f"{t2} y {t3} -> cierra el resto\n"
           f"5) Margen a usar: {m(margin)} (posición de {m(notional)})\n\n"
           f"Si salta el stop pierdes unos {m(perdida)} (~{RISK_PCT:.0f}% de tu capital).\n\n"
           "POR QUÉ AHORA:\n- " + "\n- ".join(s["why"]) +
           "\n\nReglas: no muevas el stop en contra, no añadas más posición, y si no lo ves claro, no entres. "
           "Es solo un aviso, decides tú.")
    if sl_pct > liq * 0.5:
        txt += "\n⚠️ El stop queda cerca de la liquidación con este apalancamiento: reduce el margen."
    return txt


def tg(msg):
    global CHAT_ID
    if not CHAT_ID:
        u = get(f"https://api.telegram.org/bot{TOKEN}/getUpdates")["result"]
        if not u:
            print("Escríbele /start a tu bot en Telegram y reintenta.")
            return
        m = u[-1].get("message") or u[-1].get("channel_post")
        CHAT_ID = str(m["chat"]["id"])
        print("CHAT_ID detectado:", CHAT_ID)
    requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                  data=dict(chat_id=CHAT_ID, text=msg), timeout=15)


def main():
    if not TOKEN:
        raise SystemExit("Falta la variable TELEGRAM_TOKEN")
    mode = "test" if "--test" in sys.argv else "once" if "--once" in sys.argv else "loop"
    last_sent, last_candle = {}, None
    while True:
        try:
            cs, f, src = market()
            info = analyze(cs, f)
            today = dt.datetime.now(dt.timezone.utc).date().isoformat()
            if mode == "test":
                fund_txt = "n/d" if f is None else f"{f:.4f}%"
                tg(f"✅ Conexión OK ({src}). BTC {m(info['px'])} | RSI {info['rsi']:.0f} | funding {fund_txt}")
                print({k: v for k, v in info.items() if k != "signal"})
                return
            s = info["signal"]
            if mode == "once":  # una pasada por vela cerrada (GitHub Actions); evita repetir la señal de la vela anterior
                prev = analyze(cs[:-1], f)["signal"]
                dup = bool(prev and s and prev["side"] == s["side"])
                print("señal:", s["side"] if s else None, "| duplicada:", dup)
                if s and not dup and today not in EVENT_DATES:
                    tg(build_msg(s))
                return
            if s and cs[-1]["t"] != last_candle and today not in EVENT_DATES:
                if time.time() - last_sent.get(s["side"], 0) > COOLDOWN_H * 3600:
                    tg(build_msg(s))
                    last_sent[s["side"]] = time.time()
                    last_candle = cs[-1]["t"]
        except Exception as e:
            print("Error:", e)
            if mode != "loop":
                raise
        time.sleep(CHECK_SECONDS)


if __name__ == "__main__":
    main()
