# -*- coding: utf-8 -*-
"""
SD Kalshi BTC 15M — PANEL EN VIVO (solo lectura: no manda órdenes, no toca tu cuenta).

Se abre solo en http://localhost:8093 y se actualiza cada 2 s. Muestra:
  · DIRECCIÓN: hacia dónde es más probable que cierre BTC (SUBE / BAJA) y con qué probabilidad
    (mitad precio real del libro de Kalshi + mitad tu modelo).
  · COMBOS: 4 grupos de mediciones; cada uno vota ▲ / ▼ y se ve cuántos coinciden.
        Tendencia (EMA 9/21/50 · momentum 15m · BTC vs objetivo)
        Impulso   (momentum 5m · compras agresivas 5m · RSI 1m)
        Dinero    (flujo de la ronda · ballenas Binance · apuestas grandes en Kalshi)
        Mercado   (probabilidad de Kalshi subiendo/bajando · libro SÍ vs NO · modelo vs mercado)
  · GRÁFICA tipo Kalshi (línea, sin velas) de TODA la ronda (15 min) o de la última hora, con:
        ● ballenas de Binance (≥ 3 BTC; verde compra, rojo vende)
        ▼ FAKE DOWN: bajó del objetivo o barrió un mínimo y regresó en el mismo minuto/siguiente
        ▲ FAKE UP:   lo mismo hacia arriba
  · Gráfica de la probabilidad de Kalshi en la ronda con las apuestas grandes (≥ 2,000 USD) marcadas.

  · ENTRADA estilo scalping a favor de la tendencia: no persigue el precio; espera un REBOTE en contra
    y avisa cuando el rebote termina y el precio retoma la tendencia (con el precio del libro y la ventaja).
  · Zonas de LIQUIDACIÓN ESTIMADAS (imanes): donde quedarían los stops forzados de apalancados a 25x/50x/100x
    según el volumen de las últimas 4 horas. Es una estimación: los datos reales de futuros de Binance
    están bloqueados desde los servidores de EE. UU.
  · LIQUIDACIONES REALES de BTC perpetuo (Binance en vivo y OKX si tu red lo permite; Deribit siempre) marcadas en la gráfica,
    BARRIDAS (⚡ cuando el precio cruza una zona estimada) y aviso cuando el precio está CERCA de una zona.
  · Cono de rango probable al cierre (1σ y 2σ), EMA 21 de 1 min, máximo y mínimo de la ronda, cruz al pasar el dedo.

Nada de esto es una ventaja probada: es para VER el mercado. Los umbrales del rebote no están validados.
Necesita sd_kalshi_btc15m_real.py en la misma carpeta.

Para las liquidaciones de Binance:  pip install websocket-client   (una sola vez)

Uso:  python sd_kalshi_panel.py            (solo en esta compu)
      python sd_kalshi_panel.py --red      (también desde tu celular en la misma red wifi: http://IP-DE-TU-PC:8093)
"""
import json
import math
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)
_f_real = os.path.join(AQUI, "kalshi_real.json")
if not os.path.exists(_f_real):            # el bot real lo exige al importarse; aquí no se usa
    with open(_f_real, "w", encoding="utf-8") as _f:
        json.dump({"MODO": "demo", "CONFIRMO_DINERO_REAL": False, "KEY_ID": "", "KEY_FILE": "kalshi_llave.key",
                   "BASE_URL": "", "TOPE_POR_OPERACION": 25.0}, _f, indent=1)

import sd_kalshi_btc15m_real as bot  # noqa: E402


def _blocked(*a, **k):
    raise RuntimeError("PANEL: solo lectura, no toca tu cuenta")


bot.k_post = bot.k_get = _blocked

PORT = 8093
BALLENA_BTC = 3.0           # operación de Binance ≥ 3 BTC
BALLENA_KALSHI_USD = 2000   # apuesta en Kalshi ≥ 2,000 USD
PESO_MODELO = 0.5           # probabilidad mostrada = 50 % libro de Kalshi + 50 % tu modelo

V = {"estado": "Iniciando…"}
R = {"tk": None}            # datos de la ronda actual
LENTO = {"t": 0.0, "tk_t": 0.0}
REB_MIN = 0.8      # rebote mínimo en contra de la tendencia, en σ de 1 min
REB_GIRO = 0.4     # cuánto debe retomar la tendencia desde el extremo del rebote, en σ
ENT_VIGENCIA = 90  # segundos que dura vigente un aviso de entrada
LIQ_REAL_MIN = 50_000   # liquidación real que se lista como evento (USD)
# liquidaciones REALES (no estimadas), de toda la última hora
LIQ = {"real": [], "der_ts": 0, "okx_ts": 0, "okx_fallas": 0, "barridas": [], "zonas_prev": [], "t_prev": 0.0,
       "bin_nuevos": [], "bin_estado": "apagado"}
BIN_LOCK = threading.Lock()


def binance_liquidaciones():
    """Liquidaciones reales de Binance Futuros en vivo (WebSocket btcusdt@forceOrder).
    Necesita: pip install websocket-client. Binance manda como máximo 1 liquidación por segundo (la última).
    Desde servidores de EE. UU. está bloqueado; desde México debería funcionar."""
    try:
        import websocket  # paquete websocket-client
    except ImportError:
        LIQ["bin_estado"] = "falta instalar: pip install websocket-client"
        print("Liquidaciones de Binance apagadas: falta instalar websocket-client (pip install websocket-client)")
        return

    def al_mensaje(ws, msg):
        try:
            o = json.loads(msg)["o"]
            q = float(o.get("z") or o.get("q") or 0)
            px = float(o.get("ap") or o.get("p") or 0)
            ev = {"t": int(o["T"]) / 1000, "px": px, "usd": round(q * px),
                  "lado": "largos" if o["S"] == "SELL" else "cortos", "fuente": "Binance"}
            with BIN_LOCK:
                LIQ["bin_nuevos"].append(ev)
            LIQ["bin_estado"] = "conectado"
        except Exception:
            pass

    def al_abrir(ws):
        LIQ["bin_estado"] = "conectado"
        print("Liquidaciones de Binance: conectado")

    fallas = 0
    while fallas < 5:
        t0 = time.time()
        try:
            ws = websocket.WebSocketApp("wss://fstream.binance.com/ws/btcusdt@forceOrder",
                                        on_message=al_mensaje, on_open=al_abrir)
            ws.run_forever(ping_interval=60, ping_timeout=20)
        except Exception as e:
            print("Binance liquidaciones:", str(e)[:80])
        LIQ["bin_estado"] = "reconectando"
        fallas = 0 if time.time() - t0 > 300 else fallas + 1
        time.sleep(5 * (fallas + 1))
    LIQ["bin_estado"] = "no disponible desde esta red"
    print("Liquidaciones de Binance no disponibles desde esta red; se usan Deribit y OKX.")


def rsi(c, n=14):
    if len(c) <= n:
        return None
    g = l_ = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        g, l_ = g + max(d, 0), l_ + max(-d, 0)
    g, l_ = g / n, l_ / n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l_ = (l_ * (n - 1) + max(-d, 0)) / n
    return 100.0 if l_ == 0 else 100 - 100 / (1 + g / l_)


def sgn(x, th):
    return 1 if x > th else -1 if x < -th else 0


# ───────────────────────────── datos de la ronda ─────────────────────────────
def nueva_ronda(m):
    t_close = bot.parse_ts(m["close_time"])
    t_open = bot.parse_ts(m.get("open_time")) or (t_close - bot.dt.timedelta(minutes=15))
    R.clear()
    R.update({"tk": m["ticker"], "open": t_open.timestamp(), "close": t_close.timestamp(),
              "strike": bot.fnum(m.get("floor_strike")), "btc": [], "prob": [], "ballenas": [], "kalshi_big": [],
              "agg_last": None, "entrada": None, "entradas": [], "k_last_ts": int(t_open.timestamp()), "k_seen": set(), "k_yes": 0.0, "k_no": 0.0})
    # probabilidad de Kalshi minuto a minuto desde que abrió la ronda
    try:
        js = bot.get(f"{bot.KALSHI}/series/{bot.SERIES}/markets/{m['ticker']}/candlesticks",
                     {"start_ts": int(R["open"]), "end_ts": int(time.time()), "period_interval": 1}, tries=2)
        for c in js.get("candlesticks", []):
            p = bot.fnum((c.get("price") or {}).get("close_dollars"))
            if p is None:
                yb = bot.fnum((c.get("yes_bid") or {}).get("close_dollars"))
                ya = bot.fnum((c.get("yes_ask") or {}).get("close_dollars"))
                p = (ya + yb) / 2 if ya and yb else None
            if p is not None:
                R["prob"].append([int(c["end_period_ts"]), round(p, 4)])
    except Exception as e:
        print("Sin historial de Kalshi:", e)


def ballenas_binance():
    """Operaciones grandes de Binance spot desde que abrió la ronda."""
    for _ in range(8):
        p = {"symbol": bot.SYMBOL, "limit": 1000}
        if R["agg_last"] is None:
            p["startTime"] = int(max(R["open"], time.time() - 3000) * 1000)
        else:
            p["fromId"] = R["agg_last"] + 1
        tr = bot.get(f"{bot.BINANCE}/aggTrades", p, tries=1)
        if not tr:
            return
        R["agg_last"] = tr[-1]["a"]
        for x in tr:
            q = float(x["q"])
            if q >= BALLENA_BTC:
                R["ballenas"].append({"t": x["T"] / 1000, "q": round(q, 2), "px": float(x["p"]),
                                      "lado": "vende" if x["m"] else "compra"})
        if len(tr) < 1000:
            return


def ballenas_kalshi():
    """Apuestas grandes en el mercado de Kalshi de esta ronda (lado SÍ = apuesta a que sube)."""
    cursor, pages = None, 0
    nuevas = []
    while pages < 3:
        p = {"ticker": R["tk"], "limit": 1000, "min_ts": R["k_last_ts"]}
        if cursor:
            p["cursor"] = cursor
        js = bot.get(f"{bot.KALSHI}/markets/trades", p, tries=1)
        for x in js.get("trades", []):
            if x["trade_id"] in R["k_seen"]:
                continue
            R["k_seen"].add(x["trade_id"])
            n = float(x.get("count_fp") or x.get("count") or 0)
            lado = x.get("taker_side") or x.get("taker_outcome_side")
            px = bot.fnum(x.get("yes_price_dollars")) if lado == "yes" else bot.fnum(x.get("no_price_dollars"))
            usd = n * (px or 0)
            t = bot.parse_ts(x["created_time"]).timestamp()
            if lado == "yes":
                R["k_yes"] += usd
            else:
                R["k_no"] += usd
            if usd >= BALLENA_KALSHI_USD:
                nuevas.append({"t": t, "usd": round(usd), "lado": "SÍ" if lado == "yes" else "NO",
                               "p": bot.fnum(x.get("yes_price_dollars"))})
        cursor = js.get("cursor")
        pages += 1
        if not cursor:
            break
    if nuevas:
        R["kalshi_big"].extend(nuevas)
        R["k_last_ts"] = int(max(x["t"] for x in nuevas)) - 1


def detectar_fakes(velas, strike, sigma):
    """Velas de 1 min [t, apertura, máx, mín, cierre] de la ronda → fake downs / fake ups."""
    tol = max(5.0, 0.15 * sigma)
    ev = []
    for i, (t, o, h, l_, c) in enumerate(velas):
        # 1) mecha que rompe el objetivo y cierra del otro lado
        if min(o, c) > strike and l_ < strike - tol:
            ev.append({"t": t + 30, "px": l_, "tipo": "FAKE DOWN", "d": f"bajó a {l_:,.0f} bajo el objetivo y regresó"})
        if max(o, c) < strike and h > strike + tol:
            ev.append({"t": t + 30, "px": h, "tipo": "FAKE UP", "d": f"subió a {h:,.0f} sobre el objetivo y regresó"})
        # 2) cierre que cruza el objetivo y el siguiente lo recupera
        if 0 < i < len(velas) - 1:
            pc, nc = velas[i - 1][4], velas[i + 1][4]
            if pc > strike and c < strike - tol and nc > strike:
                ev.append({"t": t + 30, "px": c, "tipo": "FAKE DOWN", "d": "cerró bajo el objetivo y al minuto regresó"})
            if pc < strike and c > strike + tol and nc < strike:
                ev.append({"t": t + 30, "px": c, "tipo": "FAKE UP", "d": "cerró sobre el objetivo y al minuto regresó"})
        # 3) barrida: rompe el mínimo/máximo de los 5 min anteriores y cierra adentro
        if i >= 5:
            lo5 = min(v[3] for v in velas[i - 5:i])
            hi5 = max(v[2] for v in velas[i - 5:i])
            if l_ < lo5 - tol and c > lo5:
                ev.append({"t": t + 30, "px": l_, "tipo": "FAKE DOWN", "d": f"barrió el mínimo de 5 min ({lo5:,.0f}) y regresó"})
            if h > hi5 + tol and c < hi5:
                ev.append({"t": t + 30, "px": h, "tipo": "FAKE UP", "d": f"barrió el máximo de 5 min ({hi5:,.0f}) y regresó"})
    out, last = [], {}
    for e in sorted(ev, key=lambda x: x["t"]):          # uno por tipo por minuto
        if last.get(e["tipo"]) == e["t"]:
            continue
        last[e["tipo"]] = e["t"]
        out.append(e)
    return out


def mapa_liquidaciones(k, precio, paso=25.0):
    """ESTIMACIÓN: cada vela de 1 min de las últimas 4 h abre posiciones apalancadas a 100x/50x/25x.
    Los largos se liquidan ~1/L debajo y los cortos ~1/L arriba. Si el precio ya pasó por ese nivel,
    se cuentan como liquidados. Devuelve las zonas más cargadas arriba y abajo del precio."""
    hi = [float(x[2]) for x in k]
    lo = [float(x[3]) for x in k]
    n = len(k)
    suf_hi, suf_lo = [0.0] * n, [0.0] * n
    mh, ml = precio, precio
    for i in range(n - 1, -1, -1):
        suf_hi[i], suf_lo[i] = mh, ml
        mh, ml = max(mh, hi[i]), min(ml, lo[i])
    zonas = {}
    for i, x in enumerate(k):
        c, vol = float(x[4]), float(x[5])
        for lev, w in ((100, 0.5), (50, 0.3), (25, 0.2)):
            pl, ps = c * (1 - 1 / lev), c * (1 + 1 / lev)
            if suf_lo[i] > pl:
                key = ("largos", round(pl / paso) * paso)
                zonas[key] = zonas.get(key, 0.0) + vol * w
            if suf_hi[i] < ps:
                key = ("cortos", round(ps / paso) * paso)
                zonas[key] = zonas.get(key, 0.0) + vol * w
    arriba = sorted([(px, v) for (lado, px), v in zonas.items() if lado == "cortos" and px > precio], key=lambda z: -z[1])[:4]
    abajo = sorted([(px, v) for (lado, px), v in zonas.items() if lado == "largos" and px < precio], key=lambda z: -z[1])[:4]
    tot = max([v for _, v in arriba + abajo] or [1.0])
    out = [{"px": px, "btc": round(v), "fuerza": round(v / tot, 2), "lado": "cortos"} for px, v in arriba]
    out += [{"px": px, "btc": round(v), "fuerza": round(v / tot, 2), "lado": "largos"} for px, v in abajo]
    return sorted(out, key=lambda z: abs(z["px"] - precio))


def liquidaciones_reales():
    """Liquidaciones reales de BTC perpetuo: Deribit (siempre) y OKX (si tu red lo permite; si falla 3 veces
    se apaga). Cada evento: hora, precio, USD y qué lado fue liquidado (largos = forzados a vender)."""
    nuevos = []
    try:
        js = bot.get("https://www.deribit.com/api/v2/public/get_last_trades_by_instrument",
                     {"instrument_name": "BTC-PERPETUAL", "count": 1000, "include_old": "true"}, tries=1)
        for t in js["result"]["trades"]:
            if t["timestamp"] <= LIQ["der_ts"] or not t.get("liquidation"):
                continue
            liq = t["liquidation"]          # quién fue liquidado: T = el que tomó, M = el que estaba en el libro
            vende = t["direction"] == "sell"
            lados = []
            if "T" in liq:
                lados.append("largos" if vende else "cortos")
            if "M" in liq:
                lados.append("cortos" if vende else "largos")
            for lado in lados:
                nuevos.append({"t": t["timestamp"] / 1000, "px": t["price"], "usd": round(t["amount"]),
                               "lado": lado, "fuente": "Deribit"})
        if js["result"]["trades"]:
            LIQ["der_ts"] = max(LIQ["der_ts"], max(t["timestamp"] for t in js["result"]["trades"]))
    except Exception as e:
        print("Liquidaciones Deribit no disponibles:", str(e)[:80])
    if LIQ["okx_fallas"] < 3:
        try:
            js = bot.get("https://www.okx.com/api/v5/public/liquidation-orders",
                         {"instType": "SWAP", "instFamily": "BTC-USDT", "state": "filled", "limit": 100}, tries=1)
            for blk in js.get("data", []):
                for d in blk.get("details", []):
                    ts = int(d["ts"])
                    if ts <= LIQ["okx_ts"]:
                        continue
                    px = float(d["bkPx"])
                    lado = "largos" if d.get("posSide") == "long" or (d.get("posSide") in ("", "net", None) and d.get("side") == "sell") else "cortos"
                    nuevos.append({"t": ts / 1000, "px": px, "usd": round(float(d["sz"]) * 0.01 * px),
                                   "lado": lado, "fuente": "OKX"})
                    LIQ["okx_ts"] = max(LIQ["okx_ts"], ts)
            LIQ["okx_fallas"] = 0
        except Exception as e:
            LIQ["okx_fallas"] += 1
            if LIQ["okx_fallas"] == 3:
                print("OKX no disponible desde esta red; se usan solo las liquidaciones de Deribit.", str(e)[:60])
    with BIN_LOCK:
        nuevos += LIQ["bin_nuevos"]
        LIQ["bin_nuevos"] = []
    LIQ["real"] = [x for x in LIQ["real"] + nuevos if x["t"] >= time.time() - 3600]


def detectar_barridas(zonas_nuevas, velas, idx):
    """Una zona estimada de liquidación se 'barre' cuando el precio la cruza. Compara las zonas del ciclo
    anterior con el rango de precios desde entonces."""
    now = time.time()
    t_prev = LIQ["t_prev"] or now
    pxs = [p for t, p in R.get("btc", []) if t >= t_prev - 5] + [idx]
    pxs += [v[3] for v in velas if v[0] + 60 >= t_prev] + [v[2] for v in velas if v[0] + 60 >= t_prev]
    lo, hi = min(pxs), max(pxs)
    for z in LIQ["zonas_prev"]:
        barrida = (z["lado"] == "largos" and lo <= z["px"]) or (z["lado"] == "cortos" and hi >= z["px"])
        if barrida and z["fuerza"] >= 0.25:
            reales = sum(x["usd"] for x in LIQ["real"] if x["lado"] == z["lado"] and x["t"] >= now - 120)
            LIQ["barridas"].append({"t": now, "px": z["px"], "lado": z["lado"], "fuerza": z["fuerza"],
                                    "reales": reales})
    LIQ["barridas"] = [b for b in LIQ["barridas"] if b["t"] >= now - 3600]
    LIQ["zonas_prev"] = zonas_nuevas
    LIQ["t_prev"] = now


def cercania(liq, idx, sigma):
    """Zona más cercana arriba y abajo y si está 'cerca' (a menos de 1σ de 5 minutos)."""
    s5 = sigma * math.sqrt(5)
    out = {}
    for lado, sg in (("cortos", 1), ("largos", -1)):
        zs = [z for z in liq if z["lado"] == lado and (z["px"] - idx) * sg > 0]
        if zs:
            z = min(zs, key=lambda z: abs(z["px"] - idx))
            d = z["px"] - idx
            out[lado] = {"px": z["px"], "dist": round(d), "s5": round(abs(d) / s5, 2), "fuerza": z["fuerza"],
                         "cerca": abs(d) <= s5}
    return out


def ema_serie(c, n):
    out, e, a = [], None, 2 / (n + 1)
    for v in c:
        e = v if e is None else a * v + (1 - a) * e
        out.append(e)
    return out


def senal_rebote(tdir, velas, idx, sigma, left, now):
    """Scalping a favor de la tendencia: no perseguir; esperar el rebote en contra y entrar cuando se acaba."""
    ult = [v for v in velas if v[0] >= now - 660][-10:]
    if tdir == 0 or len(ult) < 4:
        R["entrada"] = None
        return {"e": "SIN TENDENCIA", "c": "mut", "d": "Los combos de tendencia no coinciden. No hay a favor de qué entrar."}
    s = tdir
    # extremo a favor de la tendencia y el rebote posterior
    if s < 0:
        j = min(range(len(ult)), key=lambda i: ult[i][3])
        ext = ult[j][3]
        reb = max([v[2] for v in ult[j:]] + [idx])
        tam, vuelta, lejos_ext = (reb - ext) / sigma, (reb - idx) / sigma, (idx - ext) / sigma
    else:
        j = max(range(len(ult)), key=lambda i: ult[i][2])
        ext = ult[j][2]
        reb = min([v[3] for v in ult[j:]] + [idx])
        tam, vuelta, lejos_ext = (ext - reb) / sigma, (idx - reb) / sigma, (ext - idx) / sigma
    dirw = "BAJA" if s < 0 else "SUBE"
    lado = "NO" if s < 0 else "SÍ"
    ent = R.get("entrada")
    if ent and ent["dir"] == s:
        edad = now - ent["t"]
        if (s < 0 and idx <= ent["ext"]) or (s > 0 and idx >= ent["ext"]):
            R["entrada"] = None
            return {"e": "ENTRADA VENCIDA", "c": "mut", "d": f"El precio ya llegó al extremo ({ent['ext']:,.0f}). Ya no compres; espera otro rebote."}
        if edad <= ENT_VIGENCIA:
            return {"e": f"ENTRAR · {dirw}", "c": "gr" if s > 0 else "rd", "lado": lado, "vig": ENT_VIGENCIA - edad,
                    "d": f"Terminó el rebote ({ent['tam']:.1f}σ) y retoma la tendencia. Compra {lado} solo si el precio del libro tiene ventaja."}
        R["entrada"] = None
    if left < 3 or left > 11:
        return {"e": "FUERA DE VENTANA", "c": "mut", "d": f"Tendencia {dirw}. Solo se busca entrada con 3 a 11 min para el cierre."}
    if tam < REB_MIN:
        if lejos_ext < 0.4:
            return {"e": f"NO PERSIGAS · {dirw}", "c": "yl", "d": f"Tendencia {dirw} pero el precio está en el extremo ({ext:,.0f}). Espera un rebote de ≥{REB_MIN}σ (~{REB_MIN * sigma:,.0f} USD)."}
        return {"e": f"ESPERA REBOTE · {dirw}", "c": "yl", "d": f"Rebote de {tam:.1f}σ, todavía chico. Falta llegar a {REB_MIN}σ (~{REB_MIN * sigma:,.0f} USD desde {ext:,.0f})."}
    if tam > 3.0:
        R["entrada"] = None
        return {"e": "REBOTE MUY FUERTE", "c": "mut", "d": f"El rebote ({tam:.1f}σ) ya parece un giro. No entres a favor de la tendencia vieja."}
    if vuelta < REB_GIRO:
        return {"e": f"REBOTE EN CURSO · {dirw}", "c": "yl", "d": f"Rebote de {tam:.1f}σ hasta {reb:,.0f}. Prepárate: entra cuando regrese ~{REB_GIRO * sigma:,.0f} USD a favor."}
    R["entrada"] = {"t": now, "dir": s, "ext": ext, "tam": tam, "px": idx}
    R["entradas"].append({"t": now, "px": idx, "dir": s})
    return {"e": f"ENTRAR · {dirw}", "c": "gr" if s > 0 else "rd", "lado": lado, "vig": ENT_VIGENCIA,
            "d": f"Terminó el rebote ({tam:.1f}σ) y retoma la tendencia. Compra {lado} solo si el precio del libro tiene ventaja."}


def datos_lentos(tk, idx, strike, price):
    md = bot.market_data(price)
    try:
        bot.update_flow(tk)
    except Exception:
        pass
    der = bot.derivs()
    lv = bot.levels(idx, md["sigma"])
    sens, _ = bot.build_sensors(md, der, bot.zone_sensor(idx, strike, lv))
    k = bot.get(f"{bot.BINANCE}/klines", {"symbol": bot.SYMBOL, "interval": "1m", "limit": 240})
    c1 = [float(x[4]) for x in k]
    liq = mapa_liquidaciones(k, idx)
    try:
        velas = bot.chart_candles()             # Coinbase 1 min, USD: [t, apertura, máx, mín, cierre]
    except Exception:
        velas = []
    liquidaciones_reales()
    detectar_barridas(liq, velas, idx)
    try:
        ballenas_binance()
    except Exception as e:
        print("Ballenas Binance no disponibles:", e)
    if time.time() - LENTO["tk_t"] > 20:        # Kalshi limita las peticiones
        LENTO["tk_t"] = time.time()
        try:
            ballenas_kalshi()
        except Exception as e:
            print("Operaciones de Kalshi no disponibles:", str(e)[:90])
    LENTO.update({"t": time.time(), "md": md, "sens": sens, "rsi1": rsi(c1), "velas": velas, "liq": liq})


def ciclo():
    m = bot.kalshi_current_market()
    if not m:
        V.update({"estado": "Sin ronda abierta en Kalshi"})
        return
    if R.get("tk") != m["ticker"]:
        nueva_ronda(m)
        LENTO["t"] = 0.0
    if not R["strike"]:
        R["strike"] = bot.fnum(m.get("floor_strike"))
        if not R["strike"]:
            V.update({"estado": "Esperando el objetivo de la ronda"})
            return
    tk, strike = R["tk"], R["strike"]
    now = time.time()
    left = (R["close"] - now) / 60.0
    idx, srcs = bot.index_price()
    price = srcs.get("Coinbase", idx)
    if now - LENTO["t"] > 8:
        datos_lentos(tk, idx, strike, price)
    md, sens = LENTO["md"], LENTO["sens"]

    # libro real de Kalshi
    lv = bot.book_levels(bot.get(f"{bot.KALSHI}/markets/{tk}/orderbook", {"depth": 10}, tries=2))
    yb = lv["SI"][0][0] if lv["SI"] else None
    nb = lv["NO"][0][0] if lv["NO"] else None
    ya = round(1 - nb, 4) if nb is not None else None
    mid = (ya + yb) / 2 if ya is not None and yb is not None else None
    q_si, q_no = sum(q for _, q in lv["SI"]), sum(q for _, q in lv["NO"])

    R["btc"].append([round(now, 1), round(idx, 2)])
    R["btc"] = R["btc"][-900:]
    if mid is not None:
        R["prob"].append([int(now), round(mid, 4)])
        R["prob"] = R["prob"][-1200:]

    pm = bot.model_prob(price, strike, left, md["sigma"], md["scoreA"])
    p = PESO_MODELO * pm + (1 - PESO_MODELO) * mid if mid is not None else pm

    # ── combos ──
    e9, e21, e50 = md["ema"]
    ema_v = 1 if e9 > e21 > e50 else -1 if e9 < e21 < e50 else 0
    r1 = LENTO["rsi1"]
    pr = [x[1] for x in R["prob"] if x[0] >= now - 180]
    dprob = (pr[-1] - pr[0]) if len(pr) >= 2 else 0.0
    wb = sum(x["q"] for x in R["ballenas"] if x["lado"] == "compra")
    ws = sum(x["q"] for x in R["ballenas"] if x["lado"] == "vende")
    kt = R["k_yes"] + R["k_no"]
    flujo = sens["flujo"]["v"]
    combos = [
        {"n": "Tendencia", "m": [
            ("EMA 9/21/50", ema_v, "alineadas al alza" if ema_v > 0 else "alineadas a la baja" if ema_v < 0 else "cruzadas"),
            ("Momentum 15 min", sgn(md["mom15"], 0.3), f"{md['mom15']:+.2f} σ"),
            ("BTC vs objetivo", sgn(idx - strike, 0.1 * md["sigma"]), f"{idx - strike:+,.0f} USD")]},
        {"n": "Impulso", "m": [
            ("Momentum 5 min", sgn(md["mom5"], 0.3), f"{md['mom5']:+.2f} σ"),
            ("Compras agresivas 5 min", sgn(md["buy_pct"] - 50, 5), f"{md['buy_pct']:.0f} %"),
            ("RSI 1 min", sgn((r1 or 50) - 50, 5), f"{r1:.0f}" if r1 is not None else "—")]},
        {"n": "Dinero", "m": [
            ("Flujo de la ronda (Binance)", sgn(flujo, 0.15), f"{flujo:+.2f}"),
            ("Ballenas Binance", sgn(wb - ws, 1.5), f"compran {wb:.0f} · venden {ws:.0f} BTC"),
            ("Apuestas en Kalshi", sgn((R["k_yes"] - R["k_no"]) / kt if kt else 0, 0.1),
             f"SÍ ${R['k_yes']:,.0f} · NO ${R['k_no']:,.0f}")]},
        {"n": "Mercado", "m": [
            ("Probabilidad Kalshi 3 min", sgn(dprob, 0.03), f"{dprob * 100:+.0f} pts"),
            ("Libro SÍ vs NO", sgn((q_si - q_no) / (q_si + q_no) if q_si + q_no else 0, 0.15),
             f"SÍ {q_si:,.0f} · NO {q_no:,.0f}"),
            ("Tu modelo vs mercado", sgn(pm - (mid or pm), 0.03), f"{pm * 100:.0f}% vs {(mid or 0) * 100:.0f}%")]},
    ]
    for c in combos:
        s = sum(v for _, v, _ in c["m"])
        c["v"] = 1 if s >= 2 else -1 if s <= -2 else 0
        c["txt"] = f"{sum(v > 0 for _, v, _ in c['m'])}▲ {sum(v < 0 for _, v, _ in c['m'])}▼"
        c["m"] = [{"n": n, "v": v, "d": d} for n, v, d in c["m"]]
    up_c = sum(c["v"] > 0 for c in combos)
    dn_c = sum(c["v"] < 0 for c in combos)

    velas = [v for v in LENTO["velas"] if v[0] >= R["open"] - 60]
    fakes = detectar_fakes([v for v in velas if v[0] >= R["open"]], strike, md["sigma"])
    tdir = combos[0]["v"] or (ema_v if ema_v == sgn(md["mom15"], 0.3) else 0)
    sen = senal_rebote(tdir, velas, idx, md["sigma"], left, now)
    p_lado = (1 - p) if tdir < 0 else p
    ask = (round(1 - yb, 4) if yb is not None else None) if tdir < 0 else ya
    if ask is not None and tdir != 0:
        sen["ask"], sen["justo"] = ask, round(p_lado, 3)
        sen["ventaja"] = round(p_lado - ask - bot.fee(ask), 3)
    liq = LENTO["liq"]
    obj_liq = next((z for z in liq if (z["px"] - idx) * tdir > 0), None) if tdir else None
    if obj_liq:
        dz = (obj_liq["px"] - idx) / (md["sigma"] * math.sqrt(max(left, 0.25)))
        sen["obj"] = {"px": obj_liq["px"], "lado": obj_liq["lado"], "dist": round(obj_liq["px"] - idx), "z": round(abs(dz), 1),
                      "cruza": (obj_liq["px"] - strike) * tdir > 0}
    ema21 = ema_serie([v[4] for v in LENTO["velas"]], 21)
    s_ema = [[v[0] + 59, round(e, 2)] for v, e in zip(LENTO["velas"], ema21)][20:]
    ronda = [v for v in velas if v[0] >= R["open"]]
    hi_r = max([v[2] for v in ronda] + [idx])
    lo_r = min([v[3] for v in ronda] + [idx])
    cerca = cercania(liq, idx, md["sigma"])
    reales_r = [x for x in LIQ["real"] if x["t"] >= R["open"]]
    rl = sum(x["usd"] for x in reales_r if x["lado"] == "largos")
    rc = sum(x["usd"] for x in reales_r if x["lado"] == "cortos")
    avisos = []
    for lado, z in cerca.items():
        if z["cerca"]:
            avisos.append(f"⚠️ CERCA de liquidaciones de {lado} en {z['px']:,.0f} ({z['dist']:+,} USD). "
                          f"Si la rompe puede {'acelerar la caída' if lado == 'largos' else 'acelerar la subida'} "
                          f"(barrida) y luego rebotar.")
    ult_b = LIQ["barridas"][-1] if LIQ["barridas"] else None
    if ult_b and now - ult_b["t"] < 300:
        avisos.append(f"⚡ BARRIDA de {ult_b['lado']} en {ult_b['px']:,.0f} hace {int((now - ult_b['t']) / 60)} min"
                      + (f" (reales: ${ult_b['reales']:,.0f})" if ult_b["reales"] else "")
                      + ". Después de una barrida suele haber rebote o aceleración: no persigas.")
    if tdir and sen.get("e", "").startswith("ENTRAR"):
        z = cerca.get("largos" if tdir < 0 else "cortos")
        if z and z["s5"] < 0.5:
            sen["d"] += f" Ojo: zona de liquidaciones a {z['dist']:+,} USD; puede barrer y regresar."
    V.clear()
    V.update({
        "cerca": cerca, "avisos": avisos, "liq_real": LIQ["real"][-200:], "barridas": LIQ["barridas"][-30:],
        "liq_ronda": {"largos": rl, "cortos": rc}, "okx": LIQ["okx_fallas"] < 3, "bin": LIQ["bin_estado"],
        "sen": sen, "liq": liq, "ema21": s_ema, "hi_r": hi_r, "lo_r": lo_r, "left": left,
        "entradas": [e for e in R["entradas"]][-20:],
        "necesita": round(strike - idx), "z_obj": round((idx - strike) / (md["sigma"] * math.sqrt(max(left, 0.25))), 2),
        "estado": "En vivo", "hora": bot.now_utc().strftime("%H:%M:%S UTC"), "ticker": tk,
        "open": R["open"], "close": R["close"], "now": now, "strike": strike, "btc": idx, "srcs": srcs,
        "dir": "SUBE" if p >= 0.5 else "BAJA", "p": p, "p_mkt": mid, "p_mod": pm,
        "combos": combos, "up_c": up_c, "dn_c": dn_c,
        "serie_btc": R["btc"], "velas": velas, "velas_1h": LENTO["velas"], "serie_prob": R["prob"],
        "ballenas": R["ballenas"][-80:], "kalshi_big": R["kalshi_big"][-60:], "fakes": fakes,
        "ya": ya, "yb": yb, "sigma": md["sigma"],
    })


def bucle():
    threading.Thread(target=bot.price_loop, daemon=True).start()
    threading.Thread(target=binance_liquidaciones, daemon=True).start()
    while True:
        t0 = time.time()
        try:
            ciclo()
        except Exception as e:
            V["estado"] = f"Error: {str(e)[:120]}"
            print("Error:", e)
        time.sleep(max(0.5, 2.0 - (time.time() - t0)))


PAGINA = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Panel Kalshi BTC 15m</title>
<style>
:root{--bg:#05070d;--card:#0b1120;--line:#1b2a44;--tx:#d9e6ff;--mut:#7f93b5;--cy:#27e1ff;--gr:#2bff9a;--rd:#ff3d6e;--yl:#ffd23f}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#0d1f3d 0,var(--bg) 60%);color:var(--tx);
font:14px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
main{max-width:1200px;margin:0 auto;padding:12px}
.top{display:flex;flex-wrap:wrap;gap:8px;align-items:baseline;justify-content:space-between}
h1{margin:0;font-size:17px;letter-spacing:.08em;color:var(--cy);text-shadow:0 0 12px #27e1ff88}
.mut{color:var(--mut)}.gr{color:var(--gr)}.rd{color:var(--rd)}.yl{color:var(--yl)}
.c{background:linear-gradient(180deg,#0d1528,#0a0f1d);border:1px solid var(--line);border-radius:12px;padding:12px;margin-top:12px;
box-shadow:0 0 18px #27e1ff10}
.t{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--cy);margin-bottom:8px;display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}
.hero{display:grid;grid-template-columns:1.2fr 1fr;gap:12px;align-items:center}
@media(max-width:760px){.hero{grid-template-columns:1fr}}
.dir{border-radius:14px;padding:16px;text-align:center;border:2px solid var(--line)}
.dir.up{border-color:var(--gr);box-shadow:0 0 30px #2bff9a44}.dir.dn{border-color:var(--rd);box-shadow:0 0 30px #ff3d6e44}
.dir .w{font-size:clamp(40px,11vw,64px);font-weight:900;letter-spacing:.06em;line-height:1}
.dir .p{font-size:clamp(22px,6vw,30px);font-weight:800;margin-top:4px}
.kv{display:flex;justify-content:space-between;gap:8px;padding:4px 0;border-bottom:1px dashed #1b2a4466}
.kv:last-child{border-bottom:0}.kv b{font-size:18px}
.combos{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
@media(max-width:900px){.combos{grid-template-columns:repeat(2,1fr)}}@media(max-width:460px){.combos{grid-template-columns:1fr}}
.cb{border:1px solid var(--line);border-radius:10px;padding:10px}
.cb.up{border-color:#2bff9a88;box-shadow:inset 0 0 18px #2bff9a1a}.cb.dn{border-color:#ff3d6e88;box-shadow:inset 0 0 18px #ff3d6e1a}
.cb h3{margin:0 0 6px;font-size:13px;display:flex;justify-content:space-between}
.m{display:flex;justify-content:space-between;gap:6px;font-size:12px;padding:2px 0}.m span:last-child{white-space:nowrap}
.btn{background:#0f1a30;border:1px solid var(--line);color:var(--tx);border-radius:8px;padding:4px 10px;font:inherit;font-size:12px;cursor:pointer}
.btn.on{border-color:var(--cy);color:var(--cy);box-shadow:0 0 10px #27e1ff55}
svg{width:100%;display:block;overflow:visible}
.ley{font-size:11.5px;color:var(--mut);display:flex;flex-wrap:wrap;gap:12px;margin-top:6px}
.lst{font-size:12px;max-height:180px;overflow:auto}.lst div{padding:3px 0;border-bottom:1px solid #1b2a4455}
.av{border:1px solid #ff9f40;border-radius:8px;padding:8px 10px;margin-bottom:8px;color:#ffd9b0;box-shadow:0 0 14px #ff9f4033}
.warn{font-size:11.5px;color:var(--mut);margin-top:10px}
</style></head><body><main>
<div class="top"><h1>◢ BTC 15 MIN · KALSHI</h1><span class="mut" id="hora">conectando…</span></div>

<div class="c"><div class="hero">
 <div class="dir" id="dirbox"><div class="mut">Lo más probable al cierre</div><div class="w" id="dir">—</div><div class="p" id="prob">—</div>
  <div class="mut" id="reloj" style="margin-top:6px;font-size:18px">--:--</div></div>
 <div>
  <div class="kv"><span class="mut">Objetivo</span><b id="obj">—</b></div>
  <div class="kv"><span class="mut">BTC ahora</span><b id="btc">—</b></div>
  <div class="kv"><span class="mut">Distancia</span><b id="dist">—</b></div>
  <div class="kv"><span class="mut">Mercado Kalshi (libro real)</span><span id="pm">—</span></div>
  <div class="kv"><span class="mut">Tu modelo</span><span id="pmod">—</span></div>
  <div class="kv"><span class="mut">Combos</span><span id="cc">—</span></div>
 </div></div></div>

<div class="c" id="sencard"><div class="t"><span>Entrada · rebote a favor de la tendencia</span><span class="mut" id="vig"></span></div>
 <div class="hero"><div><div id="sen_e" style="font-size:clamp(24px,6.5vw,34px);font-weight:900">—</div><div id="sen_d" style="margin-top:4px"></div></div>
 <div><div class="kv"><span class="mut">Precio del libro</span><b id="sen_ask">—</b></div>
  <div class="kv"><span class="mut">Precio justo (probabilidad)</span><span id="sen_j">—</span></div>
  <div class="kv"><span class="mut">Ventaja después de comisión</span><span id="sen_v">—</span></div>
  <div class="kv"><span class="mut">Imán de liquidaciones</span><span id="sen_o">—</span></div></div></div></div>

<div class="c"><div class="t"><span>Combos de mediciones</span><span class="mut">cada combo vota si 2 de 3 coinciden</span></div><div class="combos" id="combos"></div></div>

<div class="c"><div class="t"><span>BTC · <span id="vista">ronda completa</span></span>
 <span><button class="btn on" id="b_r" onclick="setV('r')">Ronda 15 min</button> <button class="btn" id="b_h" onclick="setV('h')">Última hora</button></span></div>
 <svg id="g1" viewBox="0 0 1000 320" style="height:clamp(260px,46vh,360px)"></svg>
 <div class="ley"><span><b style="color:#ffd23f">- - -</b> objetivo</span><span><b class="gr">●</b> ballena compra (≥3 BTC)</span><span><b class="rd">●</b> ballena vende</span>
 <span><b class="rd">▼</b> FAKE DOWN</span><span><b class="gr">▲</b> FAKE UP</span><span><b style="color:#b98cff">····</b> EMA 21 (1 min)</span>
 <span><b style="color:#ff9f40">━</b> liquidaciones estimadas</span><span><b style="color:#27e1ff">◣◢</b> rango probable al cierre (1σ / 2σ)</span><span><b class="yl">◆</b> aviso de entrada</span><span><b style="color:#ff9f40">⚡</b> barrida de liquidaciones</span><span><b style="color:#ff9f40">■</b> liquidación real</span></div>
 <div class="ley" id="info1"></div></div>

<div class="c"><div class="t"><span>Liquidaciones</span><span class="mut" id="liqfuente"></span></div>
 <div id="avisos"></div>
 <div class="hero" style="gap:10px">
  <div><div class="kv"><span class="mut">↑ Cortos más cerca</span><span id="cz_c">—</span></div>
   <div class="kv"><span class="mut">↓ Largos más cerca</span><span id="cz_l">—</span></div>
   <div class="kv"><span class="mut">Reales en la ronda</span><span id="lq_r">—</span></div>
   <div class="kv"><span class="mut">Reales última hora</span><span id="lq_h">—</span></div></div>
  <div><div class="mut" style="font-size:11px;margin-bottom:4px">ZONAS ESTIMADAS (25x–100x, últimas 4 h)</div><div class="lst" id="liq" style="max-height:150px"></div></div>
 </div>
 <div class="mut" style="font-size:11px;margin:8px 0 4px">BARRIDAS Y LIQUIDACIONES REALES GRANDES</div><div class="lst" id="barr"></div></div>

<div class="c"><div class="t"><span>Probabilidad de SÍ (sube) en Kalshi</span><span class="mut">● apuestas ≥ $2,000</span></div>
 <svg id="g2" viewBox="0 0 1000 200" style="height:clamp(150px,26vh,210px)"></svg></div>

<div class="c"><div class="t"><span>Eventos de la ronda</span></div><div class="lst" id="ev"><span class="mut">Sin eventos todavía</span></div>
 <div class="warn">Solo lectura. Las liquidaciones son estimadas (no son datos reales de futuros) y los umbrales del rebote no están validados. La dirección y los combos no son una ventaja probada: tus pruebas muestran que el mercado ya cobra esta información.</div></div>
</main><script>
const $=id=>document.getElementById(id);
const f=(v,d=2)=>v==null||isNaN(v)?'—':(+v).toFixed(d);
const usd=v=>v==null?'—':'$'+(+v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const hm=t=>new Date(t*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'});
let D=null,base=0,VISTA='r';
function setV(v){VISTA=v;$('b_r').className='btn'+(v=='r'?' on':'');$('b_h').className='btn'+(v=='h'?' on':'');$('vista').textContent=v=='r'?'ronda completa':'última hora';if(D)g1(D)}
window.addEventListener('resize',()=>{if(D){g1(D);g2(D)}});
setInterval(()=>{if(!D)return;const s=Math.max(0,Math.round(D.close-D.now-(Date.now()-base)/1000));$('reloj').textContent='cierra en '+String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0')},500);
function interp(s,t){if(!s.length)return null;if(t<=s[0][0])return s[0][1];for(let i=1;i<s.length;i++)if(s[i][0]>=t){const a=s[i-1],b=s[i];return a[1]+(b[1]-a[1])*(t-a[0])/((b[0]-a[0])||1)}return s[s.length-1][1]}
function g1(d){
 const sv=$('g1'),W=Math.round(sv.clientWidth)||W,H=Math.round(sv.clientHeight)||320;sv.setAttribute('viewBox',`0 0 ${W} ${H}`);
 let s,t0,t1;
 if(VISTA=='r'){t0=d.open;t1=d.close;s=d.velas.filter(v=>v[0]>=t0-60).map(v=>[v[0]+59,v[4]]);
  if(d.velas.length){const v0=d.velas.find(v=>v[0]>=t0);if(v0)s.unshift([t0,v0[1]])}
  s=s.filter(x=>x[0]<Math.min(d.now,(d.serie_btc[0]||[d.now])[0]));s=s.concat(d.serie_btc.filter(x=>x[0]>=t0))}
 else{s=d.velas_1h.map(v=>[v[0]+59,v[4]]).concat(d.serie_btc.slice(-1));t0=s.length?s[0][0]:d.now-3600;t1=d.now+60}
 s=s.filter(x=>x[0]>=t0).sort((a,b)=>a[0]-b[0]);
 const ys=s.map(x=>x[1]).concat([d.strike]);(d.fakes||[]).forEach(e=>{if(e.t>=t0)ys.push(e.px)});
 const sg=d.sigma*Math.sqrt(Math.max(d.left,0)),cone=VISTA=='r'&&d.left>0;if(cone){ys.push(d.btc+sg,d.btc-sg)}
 let mx=Math.max(...ys),mn=Math.min(...ys);const pad=(mx-mn)*.12||20;mx+=pad;mn-=pad;
 const X=t=>(t-t0)/(t1-t0)*W,Y=v=>(H-20)-(v-mn)/(mx-mn)*(H-40);
 let o=`<defs><linearGradient id="ga" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="#27e1ff" stop-opacity=".35"/><stop offset="1" stop-color="#27e1ff" stop-opacity="0"/></linearGradient></defs>`;
 for(let i=0;i<=4;i++){const v=mn+(mx-mn)*i/4;o+=`<line x1="0" x2="${W}" y1="${Y(v)}" y2="${Y(v)}" stroke="#1b2a44" stroke-width="1"/><text x="${W-4}" y="${Y(v)-3}" fill="#7f93b5" font-size="11" text-anchor="end">${(+v).toFixed(0)}</text>`}
 const nt=VISTA=='r'?3:6;for(let i=0;i<=nt;i++){const t=t0+(t1-t0)*i/nt;o+=`<text x="${Math.min((W-10),Math.max(10,X(t)))}" y="${H-4}" fill="#7f93b5" font-size="11" text-anchor="middle">${hm(t)}</text>`}
 if(cone){const x0=X(d.now),x1=X(t1);
  o+=`<polygon points="${x0},${Y(d.btc)} ${x1},${Y(Math.min(mx,d.btc+2*sg))} ${x1},${Y(Math.max(mn,d.btc-2*sg))}" fill="#27e1ff" fill-opacity=".06"/>`+
   `<polygon points="${x0},${Y(d.btc)} ${x1},${Y(d.btc+sg)} ${x1},${Y(d.btc-sg)}" fill="#27e1ff" fill-opacity=".12" stroke="#27e1ff" stroke-opacity=".35" stroke-dasharray="3 4"/>`+
   `<text x="${x1-4}" y="${Y(d.btc+sg)-4}" fill="#7f93b5" font-size="10" text-anchor="end">+1σ ${(d.btc+sg).toFixed(0)}</text><text x="${x1-4}" y="${Y(d.btc-sg)+12}" fill="#7f93b5" font-size="10" text-anchor="end">−1σ ${(d.btc-sg).toFixed(0)}</text>`}
 (d.liq||[]).forEach(z=>{const c='#ff9f40',lab=(z.lado=='cortos'?'liq. cortos ':'liq. largos ')+z.px.toFixed(0);
  if(z.px<mx&&z.px>mn)o+=`<line x1="0" x2="${W}" y1="${Y(z.px)}" y2="${Y(z.px)}" stroke="${c}" stroke-opacity="${.25+.6*z.fuerza}" stroke-width="${1+3*z.fuerza}"/><text x="6" y="${Y(z.px)-3}" fill="${c}" font-size="10">${lab}</text>`});
 const fuera=(d.liq||[]).filter(z=>z.px>=mx||z.px<=mn);const up=fuera.filter(z=>z.px>=mx).sort((a,b)=>a.px-b.px)[0],dn=fuera.filter(z=>z.px<=mn).sort((a,b)=>b.px-a.px)[0];
 if(up)o+=`<text x="${W/2}" y="12" fill="#ff9f40" font-size="11" text-anchor="middle">↑ liq. cortos ${up.px.toFixed(0)} (+${(up.px-d.btc).toFixed(0)})</text>`;
 if(dn)o+=`<text x="${W/2}" y="${H-24}" fill="#ff9f40" font-size="11" text-anchor="middle">↓ liq. largos ${dn.px.toFixed(0)} (${(dn.px-d.btc).toFixed(0)})</text>`;
 const em=(d.ema21||[]).filter(x=>x[0]>=t0&&x[1]<mx&&x[1]>mn);if(em.length>1)o+=`<polyline fill="none" stroke="#b98cff" stroke-width="1.6" stroke-dasharray="2 4" vector-effect="non-scaling-stroke" points="${em.map(x=>X(x[0]).toFixed(1)+','+Y(x[1]).toFixed(1)).join(' ')}"/>`;
 if(VISTA=='r'&&X(d.now)>160){[['máx',d.hi_r],['mín',d.lo_r]].forEach(([n,v])=>{o+=`<line x1="0" x2="${X(d.now)}" y1="${Y(v)}" y2="${Y(v)}" stroke="#7f93b5" stroke-opacity=".35" stroke-dasharray="1 5"/><text x="${Math.max(30,X(d.now)-4)}" y="${Y(v)+(n=='máx'?-3:11)}" fill="#7f93b5" font-size="10" text-anchor="end">${n} ronda ${v.toFixed(0)}</text>`})}
 o+=`<line x1="0" x2="${W}" y1="${Y(d.strike)}" y2="${Y(d.strike)}" stroke="#ffd23f" stroke-dasharray="7 6" stroke-width="1.6"/><text x="6" y="${Y(d.strike)-5}" fill="#ffd23f" font-size="12">Objetivo ${(+d.strike).toFixed(2)}</text>`;
 if(s.length>1){const pts=s.map(x=>X(x[0]).toFixed(1)+','+Y(x[1]).toFixed(1));
  o+=`<polygon fill="url(#ga)" points="${X(s[0][0])},${H-20} ${pts.join(' ')} ${X(s[s.length-1][0])},${H-20}"/>`+
  `<polyline fill="none" stroke="#27e1ff" stroke-width="2.4" vector-effect="non-scaling-stroke" style="filter:drop-shadow(0 0 4px #27e1ff)" points="${pts.join(' ')}"/>`;
  const l=s[s.length-1];o+=`<circle cx="${X(l[0])}" cy="${Y(l[1])}" r="5" fill="#27e1ff"/><text x="${Math.min(X(l[0])+8,(W-70))}" y="${Y(l[1])-8}" fill="#d9e6ff" font-size="12">${(+l[1]).toFixed(0)}</text>`}
 (d.ballenas||[]).filter(b=>b.t>=t0).forEach(b=>{const y=interp(s,b.t);if(y==null)return;const c=b.lado=='compra'?'#2bff9a':'#ff3d6e';
  o+=`<circle cx="${X(b.t)}" cy="${Y(y)}" r="${Math.min(14,3+Math.sqrt(b.q)*2)}" fill="${c}" fill-opacity=".35" stroke="${c}" stroke-width="1.5"><title>Ballena ${b.lado} ${b.q} BTC a ${b.px} · ${hm(b.t)}</title></circle>`});
 (d.fakes||[]).filter(e=>e.t>=t0).forEach(e=>{const dn=e.tipo=='FAKE DOWN',c=dn?'#ff3d6e':'#2bff9a',x=X(e.t),y=Y(e.px)+(dn?12:-12);
  o+=`<text x="${x}" y="${y}" fill="${c}" font-size="15" text-anchor="middle">${dn?'▼':'▲'}</text><text x="${x}" y="${y+(dn?14:-14)}" fill="${c}" font-size="10" text-anchor="middle">${dn?'FAKE DOWN':'FAKE UP'}<title>${e.d}</title></text>`});
 (d.barridas||[]).filter(b=>b.t>=t0).forEach(b=>{if(b.px>mx||b.px<mn)return;const x=X(b.t);
  o+=`<text x="${x}" y="${Y(b.px)+6}" fill="#ff9f40" font-size="18" text-anchor="middle" style="filter:drop-shadow(0 0 4px #ff9f40)">⚡<title>Barrida de ${b.lado} en ${b.px.toFixed(0)}</title></text><text x="${x}" y="${Y(b.px)+(b.lado=='largos'?20:-10)}" fill="#ff9f40" font-size="9" text-anchor="middle">barrida ${b.lado}</text>`});
 (d.liq_real||[]).filter(q=>q.t>=t0&&q.px<mx&&q.px>mn).forEach(q=>{const r=Math.min(9,2+Math.sqrt(q.usd/20000));
  o+=`<rect x="${X(q.t)-r}" y="${Y(q.px)-r}" width="${2*r}" height="${2*r}" fill="${q.lado=='largos'?'#ff3d6e':'#2bff9a'}" fill-opacity=".5" stroke="#ff9f40"><title>Liquidación real de ${q.lado} $${q.usd.toLocaleString()} (${q.fuente})</title></rect>`});
 (d.entradas||[]).filter(e=>e.t>=t0).forEach(e=>{o+=`<text x="${X(e.t)}" y="${Y(e.px)+5}" fill="#ffd23f" font-size="16" text-anchor="middle">◆</text>`});
 o+=`<g id="cruz" style="display:none"><line id="cx" y1="0" y2="${H-20}" stroke="#d9e6ff" stroke-opacity=".4"/><rect id="cr" width="150" height="20" rx="4" fill="#0b1120" stroke="#27e1ff"/><text id="ct" fill="#d9e6ff" font-size="12"></text></g>`;
 sv.innerHTML=o;G1={s,t0,t1,X,Y}}
let G1=null;
function cruz(ev){if(!G1||!G1.s.length)return;const g=$('g1'),r=g.getBoundingClientRect(),p=ev.touches?ev.touches[0]:ev,W=r.width,x=(p.clientX-r.left);
 const t=G1.t0+x/W*(G1.t1-G1.t0);if(t>G1.s[G1.s.length-1][0]+30||t<G1.s[0][0]){$('cruz')&&($('cruz').style.display='none');return}
 const v=interp(G1.s,t),c=$('cruz');c.style.display='';$('cx').setAttribute('x1',x);$('cx').setAttribute('x2',x);$('cx').setAttribute('y2',r.height-20);
 const bx=Math.min(W-160,Math.max(0,x-75)),by=Math.max(0,G1.Y(v)-30);$('cr').setAttribute('x',bx);$('cr').setAttribute('y',by);
 $('ct').setAttribute('x',bx+8);$('ct').setAttribute('y',by+14);$('ct').textContent=hm(t)+'  '+v.toFixed(0)+'  ('+(v-D.strike>=0?'+':'')+(v-D.strike).toFixed(0)+')'}
['mousemove','touchmove','touchstart'].forEach(e=>document.addEventListener('DOMContentLoaded',()=>{$('g1').addEventListener(e,cruz,{passive:true})}));
function g2(d){
 const sv=$('g2'),W=Math.round(sv.clientWidth)||W,H=Math.round(sv.clientHeight)||200;sv.setAttribute('viewBox',`0 0 ${W} ${H}`);
 const t0=d.open,t1=d.close,s=d.serie_prob.filter(x=>x[0]>=t0).sort((a,b)=>a[0]-b[0]);
 const X=t=>(t-t0)/(t1-t0)*W,Y=p=>(H-10)-p*(H-20);let o='';
 [0,.25,.5,.75,1].forEach(p=>{o+=`<line x1="0" x2="${W}" y1="${Y(p)}" y2="${Y(p)}" stroke="${p==.5?'#3a4a6a':'#1b2a44'}" ${p==.5?'stroke-dasharray="6 5"':''}/><text x="${W-4}" y="${Y(p)-3}" fill="#7f93b5" font-size="11" text-anchor="end">${p*100}%</text>`});
 if(s.length>1){const pts=s.map(x=>X(x[0]).toFixed(1)+','+Y(x[1]).toFixed(1)).join(' '),l=s[s.length-1],c=l[1]>=.5?'#2bff9a':'#ff3d6e';
  o+=`<polyline fill="none" stroke="${c}" stroke-width="2.4" vector-effect="non-scaling-stroke" points="${pts}"/><circle cx="${X(l[0])}" cy="${Y(l[1])}" r="5" fill="${c}"/><text x="${Math.min(X(l[0])+8,(W-70))}" y="${Y(l[1])-8}" fill="#d9e6ff" font-size="12">${Math.round(l[1]*100)}%</text>`}
 (d.kalshi_big||[]).forEach(k=>{const y=interp(s,k.t);if(y==null)return;const c=k.lado=='SÍ'?'#2bff9a':'#ff3d6e';
  o+=`<circle cx="${X(k.t)}" cy="${Y(y)}" r="${Math.min(12,3+Math.sqrt(k.usd/W)*2)}" fill="${c}" fill-opacity=".35" stroke="${c}"><title>Apuesta ${k.lado} $${k.usd} · ${hm(k.t)}</title></circle>`});
 sv.innerHTML=o}
async function load(){
 let d;try{d=await (await fetch('/api')).json()}catch(e){$('hora').textContent='sin conexión con el bot';return}
 if(d.estado!=='En vivo'){$('hora').textContent=d.estado;return}
 D=d;base=Date.now();$('hora').textContent='en vivo · '+d.hora+' · '+d.ticker;
 const up=d.dir=='SUBE';$('dirbox').className='dir '+(up?'up':'dn');
 $('dir').innerHTML=`<span class="${up?'gr':'rd'}">${up?'▲ SUBE':'▼ BAJA'}</span>`;
 $('prob').innerHTML=`<span class="${up?'gr':'rd'}">${Math.round((up?d.p:1-d.p)*100)}% probable</span>`;
 $('obj').textContent=usd(d.strike);$('btc').textContent=usd(d.btc);
 const di=d.btc-d.strike;$('dist').innerHTML=`<span class="${di>=0?'gr':'rd'}">${di>=0?'▲ +':'▼ '}${usd(di).replace('$-','-$')}</span>`;
 $('pm').innerHTML=d.p_mkt==null?'—':`sube ${Math.round(d.p_mkt*100)}% · baja ${Math.round((1-d.p_mkt)*100)}%`;
 $('pmod').innerHTML=`sube ${Math.round(d.p_mod*100)}% · baja ${Math.round((1-d.p_mod)*100)}%`;
 $('cc').innerHTML=`<span class="gr">${d.up_c}▲</span> · <span class="rd">${d.dn_c}▼</span> de 4`;
 $('combos').innerHTML=d.combos.map(c=>`<div class="cb ${c.v>0?'up':c.v<0?'dn':''}"><h3><span>${c.n}</span><span class="${c.v>0?'gr':c.v<0?'rd':'mut'}">${c.v>0?'▲ SUBE':c.v<0?'▼ BAJA':'· mixto'}</span></h3>`+
  c.m.map(m=>`<div class="m"><span class="mut">${m.v>0?'<b class=gr>▲</b>':m.v<0?'<b class=rd>▼</b>':'<b>·</b>'} ${m.n}</span><span>${m.d}</span></div>`).join('')+`</div>`).join('');
 const sn=d.sen||{};$('sen_e').innerHTML=`<span class="${sn.c||'mut'}">${sn.e||'—'}</span>`;$('sen_d').textContent=sn.d||'';
 $('sencard').style.boxShadow=sn.e&&sn.e.startsWith('ENTRAR')?'0 0 30px '+(sn.c=='gr'?'#2bff9a55':'#ff3d6e55'):'';
 $('vig').textContent=sn.vig?('vigente '+Math.round(sn.vig)+' s'):'';
 $('sen_ask').textContent=sn.ask!=null?(sn.lado||(d.dir=='SUBE'?'SÍ':'NO'))+' a '+f(sn.ask,2):'—';
 $('sen_j').textContent=sn.justo!=null?f(sn.justo,2):'—';
 $('sen_v').innerHTML=sn.ventaja!=null?`<b class="${sn.ventaja>=0.03?'gr':sn.ventaja>=0?'yl':'rd'}">${sn.ventaja>=0?'+':''}${Math.round(sn.ventaja*100)}¢ ${sn.ventaja>=0.03?'(buena)':sn.ventaja>=0?'(poca)':'(caro: no)'}</b>`:'—';
 $('sen_o').innerHTML=sn.obj?`${f(sn.obj.px,0)} (${sn.obj.dist>0?'+':''}${sn.obj.dist} USD, ${sn.obj.z}σ) ${sn.obj.cruza?'<span class=gr>cruza el objetivo</span>':'<span class=mut>no cruza el objetivo</span>'}`:'—';
 $('info1').innerHTML=`<span>Necesita moverse <b>${d.necesita>=0?'+':''}${d.necesita} USD</b> para cambiar de lado</span><span>Distancia al objetivo: <b>${d.z_obj>=0?'+':''}${d.z_obj}σ</b> ${Math.abs(d.z_obj)<0.5?'(moneda al aire)':Math.abs(d.z_obj)<1.5?'(ventaja moderada)':'(casi decidido)'}</span><span>σ 1 min: ${f(d.sigma,0)} USD</span>`;
 const k$=v=>v>=1e6?'$'+(v/1e6).toFixed(1)+'M':'$'+Math.round(v/1e3)+'k';
 $('liqfuente').textContent='reales: '+(d.bin=='conectado'?'Binance + ':'')+'Deribit'+(d.okx?' + OKX':'')+' · zonas: estimadas'+(d.bin!='conectado'?' · Binance: '+d.bin:'');
 $('avisos').innerHTML=(d.avisos||[]).map(a=>`<div class="av">${a}</div>`).join('');
 const cz=z=>z?`${f(z.px,0)} <span class="${z.cerca?'yl':'mut'}">(${z.dist>0?'+':''}${z.dist} USD · ${z.s5}σ 5m)${z.cerca?' CERCA':''}</span>`:'—';
 $('cz_c').innerHTML=cz(d.cerca.cortos);$('cz_l').innerHTML=cz(d.cerca.largos);
 $('lq_r').innerHTML=`<span class="rd">largos ${k$(d.liq_ronda.largos)}</span> · <span class="gr">cortos ${k$(d.liq_ronda.cortos)}</span>`;
 const hl=(d.liq_real||[]).reduce((a,q)=>(a[q.lado]+=q.usd,a),{largos:0,cortos:0});
 $('lq_h').innerHTML=`<span class="rd">largos ${k$(hl.largos)}</span> · <span class="gr">cortos ${k$(hl.cortos)}</span>`;
 const bev=[...(d.barridas||[]).map(b=>({t:b.t,h:`<b style="color:#ff9f40">⚡ BARRIDA de ${b.lado}</b> zona ${f(b.px,0)}${b.reales?' · reales '+k$(b.reales):''}`})),
  ...(d.liq_real||[]).filter(q=>q.usd>=50000).map(q=>({t:q.t,h:`<b class="${q.lado=='largos'?'rd':'gr'}">■ liquidaron ${q.lado}</b> ${k$(q.usd)} a ${f(q.px,0)} <span class="mut">${q.fuente}</span>`}))].sort((a,b)=>b.t-a.t).slice(0,25);
 $('barr').innerHTML=bev.length?bev.map(e=>`<div><span class="mut">${hm(e.t)}</span> ${e.h}</div>`).join(''):'<span class="mut">Ninguna en la última hora</span>';
 $('liq').innerHTML=(d.liq||[]).map(z=>`<div><b style="color:#ff9f40">${z.lado=='cortos'?'↑ cortos':'↓ largos'}</b> ${f(z.px,0)} <span class="mut">(${z.px-d.btc>=0?'+':''}${(z.px-d.btc).toFixed(0)} USD · ${(Math.abs(z.px-d.btc)/(d.sigma*Math.sqrt(Math.max(d.left,.25)))).toFixed(1)}σ de la ronda)</span> ${'▮'.repeat(Math.max(1,Math.round(z.fuerza*8)))}</div>`).join('')||'<span class="mut">—</span>';
 g1(d);g2(d);
 const ev=[...d.fakes.map(e=>({t:e.t,h:`<b class="${e.tipo=='FAKE DOWN'?'rd':'gr'}">${e.tipo}</b> · ${e.d}`})),
  ...d.ballenas.map(b=>({t:b.t,h:`<b class="${b.lado=='compra'?'gr':'rd'}">🐋 ballena ${b.lado}</b> ${b.q} BTC a ${f(b.px,0)}`})),
  ...(d.barridas||[]).map(b=>({t:b.t,h:`<b style="color:#ff9f40">⚡ barrida de ${b.lado}</b> en ${f(b.px,0)}`})),
  ...d.kalshi_big.map(k=>({t:k.t,h:`<b class="${k.lado=='SÍ'?'gr':'rd'}">💰 apuesta ${k.lado}</b> $${k.usd.toLocaleString()} en Kalshi`}))].sort((a,b)=>b.t-a.t).slice(0,40);
 $('ev').innerHTML=ev.length?ev.map(e=>`<div><span class="mut">${hm(e.t)}</span> ${e.h}</div>`).join(''):'<span class="mut">Sin eventos todavía</span>';
}
load();setInterval(load,2000);
</script></body></html>"""


class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api"):
            body, ct = json.dumps(V, default=float).encode(), "application/json"
        else:
            body, ct = PAGINA.encode(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def ip_local():
    """IP de esta compu en la red wifi (para abrir la página desde el celular)."""
    import socket
    try:
        s_ = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s_.connect(("8.8.8.8", 80))      # no manda nada; solo elige la tarjeta de red
        ip = s_.getsockname()[0]
        s_.close()
        return ip
    except Exception:
        return "IP-DE-TU-PC"


def main():
    host = "0.0.0.0" if "--red" in sys.argv else "127.0.0.1"
    srv = ThreadingHTTPServer((host, PORT), Web)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"📟 Panel Kalshi BTC 15m (solo lectura) en {url}")
    if host == "0.0.0.0":
        print(f"📱 Desde el celular (misma wifi): http://{ip_local()}:{PORT}"
              "  · si Windows pregunta por el firewall, permite 'Redes privadas'")
    else:
        print("   (para verlo en el celular, corre con --red)")
    if "--sin-navegador" not in sys.argv:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    bucle()


if __name__ == "__main__":
    main()
