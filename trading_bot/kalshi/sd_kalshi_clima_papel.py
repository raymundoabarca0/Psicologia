# -*- coding: utf-8 -*-
"""
SD Kalshi CLIMA — bot en PAPEL (simulado, sin dinero, no usa tu cuenta ni llaves).

Mercados: temperatura MÁXIMA del día en 16 ciudades de EE. UU. (series KXHIGH...).
Kalshi resuelve con el reporte climatológico (CLI) de una estación fija, en °F enteros, día de
medianoche a medianoche en hora ESTÁNDAR local.

Modelo (cada ciclo, por ciudad y día):
  1. Centro: pronóstico oficial del Servicio Meteorológico de EE. UU. (api.weather.gov, ya ajustado a cada lugar).
     Dispersión: ensamble de Open-Meteo GFS (31 miembros) + ECMWF (51 miembros), por hora, en °F
     (el ensamble crudo puede estar 3-7 °F lejos de la estación, por eso solo se usa su forma).
  2. Observaciones reales de la estación oficial (api.weather.gov): máximo observado en el día hasta ahora
     y la temperatura más reciente.
  3. Cada miembro se corrige con el error actual (observado − pronóstico) que se va desvaneciendo en ~6 h.
     Máximo del día = máx(lo ya observado, lo que falta del miembro + ruido).
  4. Miles de simulaciones → probabilidad de cada rango (53-54°, 55° o más, etc.).
  5. Aprende el sesgo de cada ciudad: guarda la máxima real de cada día (de Kalshi) y la compara con el
     pronóstico oficial. NO opera una ciudad hasta tener 5 días de calibración; mientras, solo registra.

Operación en papel:
  · Compra SÍ o NO de un rango si (probabilidad del modelo − precio del libro − comisión) ≥ VENTAJA_MIN.
  · Compra tomando el libro real (como orden inmediata), 2 % del saldo virtual, mínimo 1 contrato.
  · Máximo 1 posición por mercado y 2 por ciudad y día. Solo se opera entre 30 h y 13 h antes del cierre del
    día climático (el día anterior o el mismo día antes de las 11:00 locales). Después de eso el mercado ve
    datos de la estación más precisos que los públicos: probado el 2026-12-20 (Dallas: datos públicos 66 °F,
    el mercado ya sabía 67-68 °F).
  · Cuando Kalshi liquida el mercado, se cobra el resultado real.

Registros (en esta carpeta):
  kalshi_clima_operaciones.csv   operaciones simuladas y su resultado
  kalshi_clima_predicciones.csv  cada hora: probabilidad del modelo vs precio de Kalshi en TODOS los rangos
                                 (sirve para medir si el modelo le gana al mercado sin necesidad de operar)
  kalshi_clima_estado.json       saldo virtual y posiciones abiertas

Uso:
  python sd_kalshi_clima_papel.py                 corre cada 10 min (crea DETENER_CLIMA.txt para pararlo)
  python sd_kalshi_clima_papel.py --una-vez       un solo ciclo
  python sd_kalshi_clima_papel.py --evaluar       resumen: operaciones y modelo vs mercado (puntaje de error)
  python sd_kalshi_clima_papel.py --saldo 100 --reiniciar
  --sin-telegram   no manda avisos
  --sin-navegador  no abre la página sola
  --red            también se puede ver desde el celular (misma wifi)

Página con los datos: se abre sola en http://localhost:8094 (se actualiza cada 15 s).

Telegram: usa el mismo kalshi_config.json del bot de BTC (TG_TOKEN y TG_CHAT) en esta carpeta.
Avisa cada compra simulada, cada resultado y un resumen diario a las 08:00 de México.

Nada de esto está probado. El mercado también usa estos pronósticos. Primero hay que medir.
"""
import csv
import datetime as dt
import json
import math
import os
import random
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

AQUI = os.path.dirname(os.path.abspath(__file__))
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
ENSEMBLE = "https://ensemble-api.open-meteo.com/v1/ensemble"
NWS = "https://api.weather.gov"
UA = {"User-Agent": "bot-clima-papel/1.0", "Accept": "application/geo+json"}

F_OPS = os.path.join(AQUI, "kalshi_clima_operaciones.csv")
F_PRED = os.path.join(AQUI, "kalshi_clima_predicciones.csv")
F_EST = os.path.join(AQUI, "kalshi_clima_estado.json")
F_STOP = os.path.join(AQUI, "DETENER_CLIMA.txt")

F_CFG = os.path.join(AQUI, "kalshi_config.json")   # el mismo del bot de BTC: TG_TOKEN y TG_CHAT

CICLO_MIN = 10
HORA_RESUMEN_UTC = 14       # resumen diario a las 14 UTC (08:00 de México)
VENTAJA_MIN = 0.08          # 8 ¢ por contrato: alto a propósito porque el modelo no está calibrado
PRECIO_MIN, PRECIO_MAX = 0.05, 0.95
STAKE_PCT = 0.02
MAX_POR_CIUDAD_DIA = 2
HORAS_MAX = 30              # solo días cuyo cierre climático está a ≤ 30 h
HORAS_MIN = 13              # y a ≥ 13 h (antes de las 11:00 locales): después el pico ya pasó y otros ven
                            # datos de la estación más precisos que los públicos (lecturas cada 5 min en °C enteros)
N_SIM = 4000
DIAS_CALIBRACION = 5        # no opera una ciudad hasta tener 5 días con resultado real para medir su sesgo
FEE_RATE = 0.07

# serie, nombre, estación (ICAO), lat, lon, horas respecto a UTC en hora estándar
CIUDADES = [
    ("KXHIGHNY", "Nueva York", "KNYC", 40.7790, -73.9693, -5),
    ("KXHIGHLAX", "Los Ángeles", "KLAX", 33.9382, -118.3866, -8),
    ("KXHIGHMIA", "Miami", "KMIA", 25.7881, -80.3169, -5),
    ("KXHIGHAUS", "Austin", "KAUS", 30.1831, -97.6799, -6),
    ("KXHIGHDEN", "Denver", "KDEN", 39.8466, -104.6562, -7),
    ("KXHIGHCHI", "Chicago", "KMDW", 41.7860, -87.7524, -6),
    ("KXHIGHPHIL", "Filadelfia", "KPHL", 39.8733, -75.2268, -5),
    ("KXHIGHTSFO", "San Francisco", "KSFO", 37.6197, -122.3656, -8),
    ("KXHIGHTMIN", "Minneapolis", "KMSP", 44.8831, -93.2289, -6),
    ("KXHIGHTATL", "Atlanta", "KATL", 33.6301, -84.4418, -5),
    ("KXHIGHTDC", "Washington", "KDCA", 38.8472, -77.0345, -5),
    ("KXHIGHTBOS", "Boston", "KBOS", 42.3606, -71.0097, -5),
    ("KXHIGHTLV", "Las Vegas", "KLAS", 36.0719, -115.1634, -8),
    ("KXHIGHTOKC", "Oklahoma City", "KOKC", 35.3889, -97.6006, -6),
    ("KXHIGHTSATX", "San Antonio", "KSAT", 29.5443, -98.4839, -6),
    ("KXHIGHTDAL", "Dallas", "KDFW", 32.8998, -97.0403, -6),
]

CACHE_ENS = {}   # estación -> (t, datos)
CACHE_NWS = {}   # estación -> (t, datos)
PUNTOS_NWS = {}  # estación -> URL de la cuadrícula del pronóstico oficial
OPS_CAMPOS = ["hora_utc", "ciudad", "fecha", "ticker", "rango", "lado", "contratos", "precio_listado", "precio_prom",
              "comision", "costo",
              "p_modelo", "p_mercado", "ventaja", "horas_restantes", "obs_max", "ens_media", "ens_sd",
              "estado", "resultado", "pnl", "saldo"]
PRED_CAMPOS = ["hora_utc", "ciudad", "fecha", "ticker", "tipo", "piso", "techo", "horas_restantes",
               "p_modelo", "yes_bid", "yes_ask", "mid", "obs_max", "ens_media", "ens_sd", "nws_max"]


# ───────────────────────────── utilidades ─────────────────────────────
def get(url, params=None, headers=None, tries=3):
    err = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=headers, timeout=25)
            if r.status_code == 200:
                return r.json()
            err = f"HTTP {r.status_code}: {r.text[:120]}"
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(2 + 3 * i)
                continue
            break
        except Exception as e:
            err = str(e)
            time.sleep(2)
    raise RuntimeError(f"{url} → {err}")


def fnum(x):
    try:
        return None if x is None or x == "" else float(x)
    except Exception:
        return None


def fee(p):
    return FEE_RATE * p * (1 - p)


def fee_orden(n, p):
    return math.ceil(FEE_RATE * n * p * (1 - p) * 100 - 1e-9) / 100


def ahora():
    return dt.datetime.now(dt.timezone.utc)


def append_csv(path, campos, fila):
    nuevo = not os.path.exists(path)
    if not nuevo:                       # archivo de una versión anterior con otras columnas: se migra
        with open(path, encoding="utf-8", newline="") as f:
            viejo = list(csv.DictReader(f))
            cab = viejo and list(viejo[0].keys())
        if cab and cab != campos:
            with open(path, "w", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=campos)
                w.writeheader()
                for r in viejo:
                    w.writerow({k: r.get(k, "") for k in campos})
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=campos)
        if nuevo:
            w.writeheader()
        w.writerow({k: fila.get(k, "") for k in campos})


def _cfg_telegram():
    tok, chat = os.getenv("TG_TOKEN", ""), os.getenv("TG_CHAT", "")
    if os.path.exists(F_CFG):
        try:
            with open(F_CFG, encoding="utf-8") as fh:
                c = json.load(fh)
            tok = str(c.get("TG_TOKEN") or tok).strip()
            chat = str(c.get("TG_CHAT") or chat).strip()
        except Exception as ex:
            print("No pude leer kalshi_config.json:", ex)
    if "pon-aqui" in tok or "pon-aqui" in chat:
        tok = chat = ""
    return tok, chat


TG_TOKEN, TG_CHAT = _cfg_telegram()
TG_ACTIVO = bool(TG_TOKEN and TG_CHAT) and "--sin-telegram" not in sys.argv


def tg(msg):
    """Manda el mensaje a Telegram (si hay token y chat en kalshi_config.json). Nunca detiene el bot."""
    if not TG_ACTIVO:
        return
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                          data={"chat_id": TG_CHAT, "text": "🌡️ CLIMA (papel)\n" + msg}, timeout=10)
        if r.status_code != 200:
            print("Telegram no aceptó el mensaje:", r.text[:120])
    except Exception as ex:
        print("Telegram no disponible:", str(ex)[:80])


def leer_estado(saldo_ini=100.0, reiniciar=False):
    if os.path.exists(F_EST) and not reiniciar:
        with open(F_EST, encoding="utf-8") as f:
            return json.load(f)
    return {"saldo": saldo_ini, "saldo_inicial": saldo_ini, "abiertas": {}, "ult_pred": {}, "reales": {}}


def actualizar_reales(e):
    """Guarda la máxima real de cada día ya liquidado (de Kalshi) para medir el sesgo del pronóstico."""
    if not os.path.exists(F_PRED):
        return
    hoy = ahora().date()
    pend = set()
    for r in csv.DictReader(open(F_PRED, encoding="utf-8")):
        if dt.date.fromisoformat(r["fecha"]) < hoy:
            serie = r["ticker"].split("-")[0]
            if f"{serie}|{r['fecha']}" not in e["reales"]:
                pend.add((serie, r["fecha"], r["ticker"].rsplit("-", 1)[0]))
    for serie, fecha, evento in sorted(pend)[:40]:
        try:
            ms = get(f"{KALSHI}/markets", {"event_ticker": evento, "limit": 20}, tries=2).get("markets", [])
        except Exception:
            continue
        vals = [fnum(m.get("expiration_value")) for m in ms if m.get("result") in ("yes", "no")]
        vals = [v for v in vals if v is not None]
        if vals:
            e["reales"][f"{serie}|{fecha}"] = vals[0]
        time.sleep(0.1)


def sesgos(e):
    """Sesgo por ciudad = promedio(real − pronóstico oficial hecho 13-30 h antes), encogido hacia 0
    cuando hay pocos días. Devuelve {serie: (sesgo, n_días, error típico)}."""
    if not os.path.exists(F_PRED):
        return {}
    pron = {}
    for r in csv.DictReader(open(F_PRED, encoding="utf-8")):
        if r.get("nws_max") in ("", None) or not (13 <= float(r["horas_restantes"]) <= 30):
            continue
        serie = r["ticker"].split("-")[0]
        pron.setdefault((serie, r["fecha"]), []).append(float(r["nws_max"]))
    difs = {}
    for (serie, fecha), v in pron.items():
        real = e["reales"].get(f"{serie}|{fecha}")
        if real is not None:
            difs.setdefault(serie, []).append(real - sum(v) / len(v))
    out = {}
    for serie, d in difs.items():
        n = len(d)
        mu = sum(d) / n
        sd = math.sqrt(sum((x - mu) ** 2 for x in d) / (n - 1)) if n > 1 else None
        out[serie] = (mu * n / (n + 3), n, sd)
    return out


def resumen_diario(e):
    """Una vez al día: saldo, operaciones, calibración por ciudad y sesgo del pronóstico."""
    hoy = ahora().strftime("%Y-%m-%d")
    if ahora().hour < HORA_RESUMEN_UTC or e.get("ult_resumen") == hoy:
        return
    e["ult_resumen"] = hoy
    cerradas = []
    if os.path.exists(F_OPS):
        cerradas = [r for r in csv.DictReader(open(F_OPS, encoding="utf-8")) if r["estado"] == "cerrada"]
    pnl = sum(float(r["pnl"]) for r in cerradas)
    gan = sum(1 for r in cerradas if float(r["pnl"]) > 0)
    ses = sesgos(e)
    listas = sum(1 for _, n, _ in ses.values() if n >= DIAS_CALIBRACION)
    nombres = {c[0]: c[1] for c in CIUDADES}
    top = sorted(ses.items(), key=lambda kv: -abs(kv[1][0]))[:4]
    txt = (f"📋 Resumen del día\nSaldo virtual {e['saldo']:.2f} USD (inicio {e['saldo_inicial']:.2f})\n"
           f"Abiertas {len(e['abiertas'])} · cerradas {len(cerradas)}"
           + (f" · ganadas {gan} ({gan / len(cerradas):.0%}) · P&L {pnl:+.2f}" if cerradas else "") + "\n"
           f"Ciudades calibradas {listas}/{len(CIUDADES)} (necesita {DIAS_CALIBRACION} días cada una)")
    if top:
        txt += "\nSesgo del pronóstico oficial: " + ", ".join(
            f"{nombres.get(k, k)} {v[0]:+.1f}° ({v[1]} d)" for k, v in top)
    if listas == 0:
        txt += "\nTodavía solo registra predicciones; no opera."
    print("  " + txt.replace("\n", " | "))
    tg(txt)


def guardar_estado(e):
    tmp = F_EST + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(e, f, indent=1)
    os.replace(tmp, F_EST)


# ───────────────────────────── datos ─────────────────────────────
def ensamble(c):
    """Miembros del ensamble por hora (°F). Se pide 1 vez por hora por ciudad (los modelos salen cada 6 h)."""
    est, lat, lon = c[2], c[3], c[4]
    t, d = CACHE_ENS.get(est, (0, None))
    if d is not None and time.time() - t < 3600:
        return d
    js = get(ENSEMBLE, {"latitude": lat, "longitude": lon, "hourly": "temperature_2m",
                        "models": "gfs025,ecmwf_ifs025", "temperature_unit": "fahrenheit",
                        "timezone": "GMT", "past_days": 1, "forecast_days": 3})
    h = js["hourly"]
    horas = [dt.datetime.fromisoformat(x).replace(tzinfo=dt.timezone.utc).timestamp() for x in h["time"]]
    miembros = []
    for k, v in h.items():
        if k.startswith("temperature_2m") and v and sum(x is not None for x in v) > len(v) * 0.6:
            miembros.append(v)
    d = {"t": horas, "m": miembros}
    CACHE_ENS[est] = (time.time(), d)
    return d


def c_a_f(c):
    return c * 9 / 5 + 32


def observaciones(est):
    """Observaciones de las últimas ~36 h de la estación oficial.
    Devuelve [(ts, °F mínimo seguro, °F central, máx 6 h o None)].
    · El METAR horario trae la temperatura exacta en décimas (grupo T) y a las 00/06/12/18 UTC el máximo
      de las últimas 6 h (grupo 1snnn). Esas son precisas.
    · Las lecturas de cada 5 min vienen en °C enteros: el valor real puede estar ±0.5 °C (±0.9 °F)."""
    js = get(f"{NWS}/stations/{est}/observations", {"limit": 150}, headers=UA)
    out = []
    for f in js.get("features", []):
        p = f["properties"]
        v = (p.get("temperature") or {}).get("value")
        raw = p.get("rawMessage") or ""
        ts = dt.datetime.fromisoformat(p["timestamp"]).timestamp()
        mx6 = None
        rmk = raw.split(" RMK ", 1)[1] if " RMK " in raw else ""
        mt = re.search(r"\bT([01])(\d{3})([01])(\d{3})\b", rmk)
        if mt:
            v = (-1 if mt.group(1) == "1" else 1) * int(mt.group(2)) / 10
            seguro = centro = c_a_f(v)
        elif v is not None:
            centro = c_a_f(v)
            seguro = c_a_f(v - 0.5) if abs(v - round(v)) < 1e-6 else centro
        else:
            continue
        m6 = re.search(r"\b1([01])(\d{3})\b", rmk)
        if m6 and dt.datetime.fromtimestamp(ts, dt.timezone.utc).hour in (23, 0, 5, 6, 11, 12, 17, 18):
            mx6 = c_a_f((-1 if m6.group(1) == "1" else 1) * int(m6.group(2)) / 10)
        out.append((ts, seguro, centro, mx6))
    return sorted(out)


def _intervalo(vt):
    """'2026-12-20T12:00:00+00:00/PT13H' → (inicio, fin) en segundos."""
    a, d = vt.split("/")
    t0 = dt.datetime.fromisoformat(a).timestamp()
    m = re.match(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", d)
    dur = int(m.group(1) or 0) * 86400 + int(m.group(2) or 0) * 3600 + int(m.group(3) or 0) * 60
    return t0, t0 + max(dur, 3600)


def pronostico_nws(c):
    """Pronóstico oficial del Servicio Meteorológico de EE. UU. (ajustado a cada lugar): temperatura por hora
    y máxima diurna, en °F. Se pide 1 vez por hora."""
    est = c[2]
    t, d = CACHE_NWS.get(est, (0, None))
    if d is not None and time.time() - t < 3600:
        return d
    if est not in PUNTOS_NWS:
        PUNTOS_NWS[est] = get(f"{NWS}/points/{c[3]:.4f},{c[4]:.4f}", headers=UA)["properties"]["forecastGridData"]
    g = get(PUNTOS_NWS[est], headers=UA)["properties"]
    horas = []
    for v in g["temperature"]["values"]:
        if v["value"] is None:
            continue
        a, b = _intervalo(v["validTime"])
        x = a
        while x < b:
            horas.append((x, c_a_f(v["value"])))
            x += 3600
    maximas = [(*_intervalo(v["validTime"]), c_a_f(v["value"])) for v in g["maxTemperature"]["values"] if v["value"] is not None]
    d = {"horas": horas, "max": maximas}
    CACHE_NWS[est] = (time.time(), d)
    return d


def max_nws(nws, ini, fin):
    """Máxima del día climático según el pronóstico oficial (o None si no lo cubre completo)."""
    if not nws:
        return None
    hs = [v for t, v in nws["horas"] if ini <= t < fin]
    if len(hs) < 20:
        return None
    mx = max(hs)
    for a, b, v in nws["max"]:
        if a >= ini and b <= fin + 3600:
            mx = max(mx, v)
    return mx


def mercados_abiertos(serie):
    js = get(f"{KALSHI}/markets", {"series_ticker": serie, "status": "open", "limit": 100})
    return js.get("markets", [])


def libro(tk):
    js = get(f"{KALSHI}/markets/{tk}/orderbook", {"depth": 20}, tries=2)
    ob = js.get("orderbook_fp") or {}
    if ob:
        si = [(float(p), float(q)) for p, q in (ob.get("yes_dollars") or [])]
        no = [(float(p), float(q)) for p, q in (ob.get("no_dollars") or [])]
    else:
        ob = js.get("orderbook") or {}
        si = [(p / 100, float(q)) for p, q in (ob.get("yes") or [])]
        no = [(p / 100, float(q)) for p, q in (ob.get("no") or [])]
    si.sort(key=lambda x: -x[0])
    no.sort(key=lambda x: -x[0])
    # comprar SÍ = cruzar ofertas de NO (precio 1 − p); comprar NO = cruzar ofertas de SÍ
    return {"SI": [(round(1 - p, 4), q) for p, q in no], "NO": [(round(1 - p, 4), q) for p, q in si],
            "yb": si[0][0] if si else None, "nb": no[0][0] if no else None}


def fecha_de(m):
    return dt.datetime.strptime(m["event_ticker"].split("-")[-1], "%y%b%d").date()


def rango_txt(m):
    lo, hi, tp = fnum(m.get("floor_strike")), fnum(m.get("cap_strike")), m.get("strike_type")
    if tp == "greater":
        return f"{lo + 1:.0f}° o más"
    if tp == "less":
        return f"{hi - 1:.0f}° o menos"
    return f"{lo:.0f}-{hi:.0f}°"


def en_rango(x, m):
    """x = máximo simulado continuo; el CLI publica °F enteros (redondeo)."""
    lo, hi, tp = fnum(m.get("floor_strike")), fnum(m.get("cap_strike")), m.get("strike_type")
    if tp == "greater":
        return x >= lo + 0.5
    if tp == "less":
        return x < hi - 0.5
    return lo - 0.5 <= x < hi + 0.5


# ───────────────────────────── modelo ─────────────────────────────
def interp(ts, xs, ys):
    if ts <= xs[0]:
        return ys[0]
    for i in range(1, len(xs)):
        if xs[i] >= ts:
            a, b = ys[i - 1], ys[i]
            if a is None or b is None:
                return a if b is None else b
            return a + (b - a) * (ts - xs[i - 1]) / (xs[i] - xs[i - 1])
    return ys[-1]


def simular(c, fecha, ens, obs, rng, nws=None, sesgo=0.0):
    """Devuelve (lista de máximos simulados, info) para el día climático `fecha` de la ciudad."""
    off = c[5]
    ini = dt.datetime(fecha.year, fecha.month, fecha.day, tzinfo=dt.timezone.utc).timestamp() - off * 3600
    fin = ini + 86400
    now = time.time()
    horas_rest = (fin - now) / 3600
    obs_dia = [o for o in obs if ini <= o[0] < fin]
    cand = [o[1] for o in obs_dia]
    # máximo de 6 h: solo si su ventana completa cae dentro del día climático
    cand += [o[3] for o in obs_dia if o[3] is not None and o[0] - 6 * 3600 >= ini - 600]
    obs_max = max(cand, default=None)
    t_obs, v_obs = (obs[-1][0], obs[-1][2]) if obs and now - obs[-1][0] < 3 * 3600 else (None, None)
    idx = [i for i, t in enumerate(ens["t"]) if ini <= t < fin]
    # el ensamble crudo (cuadrícula de 25 km) suele estar varios grados lejos de la estación:
    # se centra en la máxima del pronóstico oficial y del ensamble solo se usa la dispersión
    mx_full = [max(m[i] for i in idx if m[i] is not None) for m in ens["m"] if any(m[i] is not None for i in idx)]
    nws_max = max_nws(nws, ini, fin)
    if nws_max is not None:
        nws_max += sesgo
    delta = (nws_max - sum(mx_full) / len(mx_full)) if nws_max is not None and mx_full else 0.0
    maxs_m = []
    for m in ens["m"]:
        err = 0.0
        if t_obs is not None:
            mv = interp(t_obs, ens["t"], m)
            err = (v_obs - mv) if mv is not None else 0.0
        rest = []
        for i in idx:
            t = ens["t"][i]
            if m[i] is None or (t_obs is not None and t <= t_obs):
                continue
            w = math.exp(-(t - t_obs) / (6 * 3600)) if t_obs is not None else 0.0
            rest.append(m[i] + w * err + (1 - w) * delta)
        maxs_m.append(max(rest) if rest else None)
    # ruido: el ensamble suele estar demasiado seguro y por hora no ve el pico exacto
    s = 0.5 + 1.0 * min(1.0, max(horas_rest, 0) / 24)
    sims = []
    validos = [x for x in maxs_m if x is not None]
    for _ in range(N_SIM):
        x = None
        if validos:
            x = rng.choice(validos) + rng.gauss(0.0, s)
        if obs_max is not None:
            o = obs_max + abs(rng.gauss(0, 0.4))   # las observaciones por hora pueden perder el pico
            x = o if x is None else max(x, o)
        if x is not None:
            sims.append(x)
    media = sum(validos) / len(validos) if validos else None
    sd = math.sqrt(sum((v - media) ** 2 for v in validos) / len(validos)) if validos else None
    return sims, {"horas_rest": horas_rest, "obs_max": obs_max, "ens_media": media, "ens_sd": sd,
                  "nws_max": nws_max, "delta": delta}


# ───────────────────────────── operación en papel ─────────────────────────────
def comprar(lv, lado, presupuesto, lim):
    """Recorre el libro real hasta gastar el presupuesto, sin pasar de `lim`. Devuelve (n, costo, precio_prom)."""
    n, costo = 0, 0.0
    for px, q in lv[lado]:
        if px > lim:
            break
        tomar = int(min(q, (presupuesto - costo) // px))
        if tomar <= 0:
            break
        n += tomar
        costo += tomar * px
    if n == 0 and lv[lado] and lv[lado][0][0] <= lim:
        n, costo = 1, lv[lado][0][0]     # mínimo 1 contrato
    return n, costo, (costo / n if n else None)


def ciclo(e, rng):
    now = ahora()
    hora_pred = now.strftime("%Y-%m-%d %H")
    log_pred = e["ult_pred"].get("h") != hora_pred
    resumen = []
    vivo = []
    SES = sesgos(e)
    for c in CIUDADES:
        serie, nombre = c[0], c[1]
        try:
            ms = mercados_abiertos(serie)
            if not ms:
                continue
            ens = ensamble(c)
            obs = observaciones(c[2])
            try:
                nws = pronostico_nws(c)
            except Exception as ex:
                nws = None
                print(f"  {nombre}: sin pronóstico oficial, no se opera ({str(ex)[:60]})")
        except Exception as ex:
            print(f"  {nombre}: sin datos ({str(ex)[:90]})")
            continue
        por_fecha = {}
        for m in ms:
            por_fecha.setdefault(fecha_de(m), []).append(m)
        ses, n_dias, _ = SES.get(serie, (0.0, 0, None))
        for fecha, mm in sorted(por_fecha.items()):
            sims, info = simular(c, fecha, ens, obs, rng, nws, ses)
            if not sims or info["horas_rest"] <= 0:
                continue
            for m in mm:
                p = sum(en_rango(x, m) for x in sims) / len(sims)
                p = min(0.99, max(0.01, p))
                m["_p"] = p
                yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
                mid = (yb + ya) / 2 if yb is not None and ya is not None else None
                vivo.append({"ciudad": nombre, "fecha": fecha.isoformat(), "rango": rango_txt(m), "p": round(p, 3),
                             "mid": mid, "ya": ya, "yb": yb, "h": round(info["horas_rest"], 1),
                             "nws": round(info["nws_max"], 1) if info["nws_max"] is not None else None,
                             "obs": round(info["obs_max"], 1) if info["obs_max"] is not None else None,
                             "calib": n_dias, "lo": fnum(m.get("floor_strike")) or -999})
                if log_pred:
                    append_csv(F_PRED, PRED_CAMPOS, {
                        "hora_utc": now.strftime("%Y-%m-%d %H:%M"), "ciudad": nombre, "fecha": fecha.isoformat(),
                        "ticker": m["ticker"], "tipo": m.get("strike_type"), "piso": m.get("floor_strike"),
                        "techo": m.get("cap_strike"), "horas_restantes": round(info["horas_rest"], 1),
                        "p_modelo": round(p, 4), "yes_bid": yb, "yes_ask": ya, "mid": mid,
                        "obs_max": round(info["obs_max"], 1) if info["obs_max"] is not None else "",
                        "ens_media": round(info["ens_media"], 1) if info["ens_media"] is not None else "",
                        "ens_sd": round(info["ens_sd"], 2) if info["ens_sd"] is not None else "",
                        "nws_max": round(info["nws_max"], 1) if info["nws_max"] is not None else ""})
            hoy = [m for m in mm if "_p" in m]
            if hoy and info["ens_media"] is not None:
                top = max(hoy, key=lambda m: m["_p"])
                resumen.append(f"{nombre[:13]:13} {fecha.strftime('%d-%b')} faltan {info['horas_rest']:4.0f} h "
                               f"obs máx {info['obs_max'] if info['obs_max'] is None else round(info['obs_max'])}°  "
                               f"oficial{'' if n_dias >= DIAS_CALIBRACION else f' (calibrando {n_dias}/{DIAS_CALIBRACION})'} {'—' if info['nws_max'] is None else round(info['nws_max'])}° ens ±{info['ens_sd']:.1f}°  más prob.: {rango_txt(top)} "
                               f"{top['_p']:.0%} (Kalshi {fnum(top.get('yes_ask_dollars')) or 0:.2f})")
            if not (HORAS_MIN <= info["horas_rest"] <= HORAS_MAX) or info["nws_max"] is None:
                continue
            if n_dias < DIAS_CALIBRACION:
                continue                     # todavía calibrando esta ciudad: solo se registran predicciones
            clave_cd = f"{serie}|{fecha}"
            n_pos = sum(1 for a in e["abiertas"].values() if a["clave_cd"] == clave_cd)
            mejor = []
            for m in mm:
                if m["ticker"] in e["abiertas"]:
                    continue
                p = m["_p"]
                yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
                # filtro rápido con el listado; la decisión final es con el libro
                cand = []
                if ya is not None and p - ya - fee(ya) >= VENTAJA_MIN - 0.03:
                    cand.append("SI")
                if yb is not None and (1 - p) - (1 - yb) - fee(1 - yb) >= VENTAJA_MIN - 0.03:
                    cand.append("NO")
                for lado in cand:
                    mejor.append((m, lado))
            for m, lado in mejor:
                if n_pos >= MAX_POR_CIUDAD_DIA:
                    break
                try:
                    lv = libro(m["ticker"])
                except Exception:
                    continue
                if not lv[lado]:
                    continue
                ask = lv[lado][0][0]
                pl = m["_p"] if lado == "SI" else 1 - m["_p"]
                ventaja = pl - ask - fee(ask)
                if ventaja < VENTAJA_MIN or not (PRECIO_MIN <= ask <= PRECIO_MAX):
                    continue
                lim = round(pl - VENTAJA_MIN - fee(ask), 2)      # no pagar de más al recorrer el libro
                presupuesto = max(e["saldo"] * STAKE_PCT, ask)
                n, costo, prom = comprar(lv, lado, presupuesto, lim)
                if not n:
                    continue
                com = fee_orden(n, prom)
                if costo + com > e["saldo"]:
                    continue
                e["saldo"] = round(e["saldo"] - costo - com, 4)
                yb, ya = fnum(m.get("yes_bid_dollars")), fnum(m.get("yes_ask_dollars"))
                mid = (yb + ya) / 2 if yb is not None and ya is not None else None
                op = {"hora_utc": now.strftime("%Y-%m-%d %H:%M"), "ciudad": nombre, "fecha": fecha.isoformat(),
                      "ticker": m["ticker"], "rango": rango_txt(m), "lado": lado, "contratos": n,
                      "precio_listado": (ya if lado == "SI" else (round(1 - yb, 4) if yb is not None else "")) if ya is not None or yb is not None else "",
                      "precio_prom": round(prom, 4), "comision": com, "costo": round(costo + com, 4),
                      "p_modelo": round(pl, 4), "p_mercado": round(mid if lado == "SI" else 1 - mid, 4) if mid is not None else "",
                      "ventaja": round(pl - prom - fee(prom), 4), "horas_restantes": round(info["horas_rest"], 1),
                      "obs_max": round(info["obs_max"], 1) if info["obs_max"] is not None else "",
                      "ens_media": round(info["ens_media"], 1) if info["ens_media"] is not None else "",
                      "ens_sd": round(info["ens_sd"], 2) if info["ens_sd"] is not None else "",
                      "estado": "abierta", "saldo": round(e["saldo"], 2), "clave_cd": clave_cd}
                e["abiertas"][m["ticker"]] = op
                append_csv(F_OPS, OPS_CAMPOS, op)
                n_pos += 1
                print(f"  🟢 COMPRA (papel) {nombre} {fecha} {rango_txt(m)} {lado} ×{n} a {prom:.2f} · "
                      f"modelo {pl:.0%} · ventaja {op['ventaja'] * 100:+.0f}¢ · faltan {info['horas_rest']:.0f} h")
                tg(f"🟢 COMPRA simulada\n{nombre} {fecha.strftime('%d-%b')}: máxima {rango_txt(m)} → {lado}\n"
                   f"{n} contratos a {prom:.2f} (costo {costo + com:.2f} USD)\n"
                   f"Modelo {pl:.0%} vs Kalshi {op['p_mercado'] if op['p_mercado'] != '' else '?'} · ventaja {op['ventaja'] * 100:+.0f}¢\n"
                   f"Pronóstico oficial {info['nws_max']:.0f}°F · faltan {info['horas_rest']:.0f} h\n"
                   f"Saldo virtual {e['saldo']:.2f}")
        time.sleep(0.3)
    if log_pred:
        e["ult_pred"]["h"] = hora_pred
    VIVO["filas"] = vivo
    VIVO["hora"] = now.strftime("%Y-%m-%d %H:%M UTC")
    return resumen


def liquidar(e):
    for tk, op in list(e["abiertas"].items()):
        try:
            m = get(f"{KALSHI}/markets/{tk}", tries=2)["market"]
        except Exception:
            continue
        res = m.get("result")
        if m.get("status") not in ("settled", "finalized") or res not in ("yes", "no"):
            continue
        gana = (res == "yes") == (op["lado"] == "SI")
        cobro = op["contratos"] * 1.0 if gana else 0.0
        e["saldo"] = round(e["saldo"] + cobro, 4)
        pnl = round(cobro - op["costo"], 4)
        fila = dict(op, estado="cerrada", resultado=("gana" if gana else "pierde") + f" (máx {m.get('expiration_value', '?')}°)",
                    pnl=pnl, saldo=round(e["saldo"], 2), hora_utc=ahora().strftime("%Y-%m-%d %H:%M"))
        append_csv(F_OPS, OPS_CAMPOS, fila)
        del e["abiertas"][tk]
        print(f"  {'✅' if gana else '❌'} {op['ciudad']} {op['fecha']} {op['rango']} {op['lado']}: "
              f"{'+' if pnl >= 0 else ''}{pnl:.2f} USD · saldo {e['saldo']:.2f}")
        tg(f"{'✅ GANÓ' if gana else '❌ PERDIÓ'} (simulado)\n{op['ciudad']} {op['fecha']}: {op['rango']} {op['lado']}\n"
           f"Máxima real {m.get('expiration_value', '?')}°F\n"
           f"Resultado {'+' if pnl >= 0 else ''}{pnl:.2f} USD · saldo virtual {e['saldo']:.2f}")


# ───────────────────────────── evaluación ─────────────────────────────
def evaluar():
    print("═══ CLIMA en papel · evaluación ═══")
    if os.path.exists(F_OPS):
        cerr = [r for r in csv.DictReader(open(F_OPS, encoding="utf-8")) if r["estado"] == "cerrada"]
        if cerr:
            pnl = [float(r["pnl"]) for r in cerr]
            pc = [float(r["pnl"]) / float(r["contratos"]) for r in cerr]
            mu = sum(pc) / len(pc)
            sd = math.sqrt(sum((x - mu) ** 2 for x in pc) / max(1, len(pc) - 1))
            gan = sum(1 for x in pnl if x > 0)
            print(f"Operaciones cerradas: {len(cerr)} · ganadas {gan} ({gan / len(cerr):.0%}) · P&L {sum(pnl):+.2f} USD")
            print(f"Por contrato: {mu * 100:+.1f}¢ ± {1.96 * sd / math.sqrt(len(pc)) * 100:.1f}¢ (95 %)"
                  f" → {'hay ventaja' if mu - 1.96 * sd / math.sqrt(len(pc)) > 0 else 'todavía no se puede decir'}")
        else:
            print("Sin operaciones cerradas todavía.")
    if not os.path.exists(F_PRED):
        print("Sin predicciones todavía.")
        return
    filas = list(csv.DictReader(open(F_PRED, encoding="utf-8")))
    res = {}
    for tk in sorted({r["ticker"] for r in filas}):
        try:
            m = get(f"{KALSHI}/markets/{tk}", tries=2)["market"]
            if m.get("result") in ("yes", "no"):
                res[tk] = 1.0 if m["result"] == "yes" else 0.0
        except Exception:
            pass
        time.sleep(0.05)
    grupos = {"todo": [], "> 24 h": [], "12-24 h": [], "6-12 h": [], "< 6 h": []}
    for r in filas:
        if r["ticker"] not in res or r["mid"] in ("", None):
            continue
        y, pm, pk, h = res[r["ticker"]], float(r["p_modelo"]), float(r["mid"]), float(r["horas_restantes"])
        g = "> 24 h" if h > 24 else "12-24 h" if h > 12 else "6-12 h" if h > 6 else "< 6 h"
        for k in ("todo", g):
            grupos[k].append(((pm - y) ** 2, (pk - y) ** 2))
    print("\nPuntaje de error (Brier, menor es mejor) en rangos ya liquidados:")
    print(f"{'horas para el cierre':22} {'n':>6} {'modelo':>8} {'Kalshi':>8}  quién gana")
    for k, v in grupos.items():
        if not v:
            continue
        bm, bk = sum(a for a, _ in v) / len(v), sum(b for _, b in v) / len(v)
        print(f"{k:22} {len(v):6d} {bm:8.4f} {bk:8.4f}  {'MODELO' if bm < bk else 'Kalshi'}")
    e = leer_estado()
    actualizar_reales(e)
    guardar_estado(e)
    print("\nSesgo del pronóstico oficial por ciudad (real − pronóstico, °F):")
    nombres = {c[0]: c[1] for c in CIUDADES}
    for serie, (mu, n, sd) in sorted(sesgos(e).items()):
        print(f"  {nombres.get(serie, serie):14} {mu:+.1f}° en {n} días" + (f" (error típico {sd:.1f}°)" if sd else ""))
    print("\nOjo: las filas de un mismo día no son independientes; hacen falta varias semanas para concluir.")


# ───────────────────────────── página web ─────────────────────────────
WEB_PORT = 8094
VIVO = {"filas": [], "hora": None}
ESTADO_REF = {}


def _leer(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _resultado(real, tipo, piso, techo):
    piso, techo = fnum(piso), fnum(techo)
    if tipo == "greater":
        return real > piso
    if tipo == "less":
        return real < techo
    return piso <= real <= techo


def datos_pagina():
    e = ESTADO_REF.get("e") or leer_estado()
    ops = _leer(F_OPS)
    cerr = [r for r in ops if r["estado"] == "cerrada"]
    n = len(cerr)
    pnl = sum(float(r["pnl"]) for r in cerr)
    costo = sum(float(r["costo"]) for r in cerr)
    pc = [float(r["pnl"]) / max(1, int(r["contratos"])) for r in cerr]
    mu = sum(pc) / n if n else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in pc) / (n - 1)) if n > 1 else 0.0
    dif = sorted(float(r["precio_prom"]) - float(r["precio_listado"]) for r in ops
                 if r["estado"] == "abierta" and r.get("precio_listado") not in ("", None))
    curva, acc = [], 0.0
    for r in cerr:
        acc += float(r["pnl"])
        curva.append(round(acc, 2))
    # modelo vs Kalshi con las máximas reales ya guardadas
    grupos = {"todo": [0, 0.0, 0.0], "12-30 h": [0, 0.0, 0.0], "< 12 h": [0, 0.0, 0.0], "> 30 h": [0, 0.0, 0.0]}
    for r in _leer(F_PRED):
        real = e.get("reales", {}).get(f"{r['ticker'].split('-')[0]}|{r['fecha']}")
        if real is None or r["mid"] in ("", None):
            continue
        y = 1.0 if _resultado(real, r["tipo"], r["piso"], r["techo"]) else 0.0
        h = float(r["horas_restantes"])
        g = "> 30 h" if h > 30 else "12-30 h" if h >= 12 else "< 12 h"
        for k in ("todo", g):
            grupos[k][0] += 1
            grupos[k][1] += (float(r["p_modelo"]) - y) ** 2
            grupos[k][2] += (float(r["mid"]) - y) ** 2
    brier = [{"g": k, "n": v[0], "modelo": round(v[1] / v[0], 4), "kalshi": round(v[2] / v[0], 4)}
             for k, v in grupos.items() if v[0]]
    nombres = {c[0]: c[1] for c in CIUDADES}
    ses = sesgos(e)
    calib = [{"ciudad": nombres[c[0]], "n": ses.get(c[0], (0, 0, None))[1],
              "sesgo": round(ses[c[0]][0], 1) if c[0] in ses else None,
              "sd": round(ses[c[0]][2], 1) if c[0] in ses and ses[c[0]][2] else None} for c in CIUDADES]
    # ahora: el rango más probable de cada ciudad y día, y las mayores diferencias con Kalshi
    filas = VIVO["filas"]
    top = {}
    for x in filas:
        k = (x["ciudad"], x["fecha"])
        if k not in top or x["p"] > top[k]["p"]:
            top[k] = x
    difs = sorted([x for x in filas if x["mid"] is not None], key=lambda x: -abs(x["p"] - x["mid"]))[:12]
    return {"hora": ahora().strftime("%Y-%m-%d %H:%M:%S UTC"), "ciclo": VIVO["hora"],
            "saldo": round(e["saldo"], 2), "saldo_ini": e.get("saldo_inicial", 100.0),
            "n": n, "gan": sum(1 for x in pc if x > 0), "pnl": round(pnl, 2),
            "roi": round(pnl / costo * 100, 1) if costo else 0.0, "pc": round(mu * 100, 1),
            "err": round(1.96 * sd / math.sqrt(n) * 100, 1) if n > 1 else None,
            "dif": round(dif[len(dif) // 2] * 100, 1) if dif else None, "curva": curva,
            "abiertas": list(e["abiertas"].values()), "ultimas": cerr[-40:][::-1],
            "brier": brier, "calib": calib, "dias_calib": DIAS_CALIBRACION,
            "top": sorted(top.values(), key=lambda x: (x["fecha"], x["ciudad"])), "difs": difs,
            "ventaja_min": VENTAJA_MIN, "dias_reales": len(e.get("reales", {}))}


PAGINA = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clima · papel</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--tx:#1b1f24;--mut:#667085;--line:#e4e7ec;--up:#12805c;--dn:#c0362c;--ac:#3b6fd8;--k:#b8541f}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#171a21;--tx:#e6e8eb;--mut:#98a2b3;--line:#262b35;--up:#3fbf8a;--dn:#ef6b5f;--ac:#6f9bff;--k:#e08a4f}}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:0 0 2px}.mut{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.k{font-size:13px;font-weight:600}
.big{font-size:26px;font-weight:700;margin:6px 0 2px;font-variant-numeric:tabular-nums}
.row{display:flex;justify-content:space-between;gap:8px;font-size:13px;padding:2px 0}
.up{color:var(--up)}.dn{color:var(--dn)}
table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2),th:nth-child(3),td:nth-child(3){text-align:left}
th{color:var(--mut);font-weight:600}
.scroll{overflow-x:auto}
h2{font-size:15px;margin:18px 0 8px}
svg{width:100%;height:200px;display:block}
.note{font-size:12px;color:var(--mut);margin-top:6px}
.bar{height:6px;border-radius:3px;background:var(--line);overflow:hidden;margin-top:3px}.bar i{display:block;height:100%;background:var(--ac)}
</style></head><body><main>
<h1>Clima · apuestas simuladas en Kalshi</h1>
<div class="mut">Temperatura máxima en 16 ciudades. Compra al precio real del libro de Kalshi, con comisión. Sin dinero real. <span id="hora"></span></div>
<div class="grid" id="tarjetas"></div>
<div class="card"><div class="k">Ganancia acumulada (USD)</div><svg id="graf" viewBox="0 0 1000 200" preserveAspectRatio="none"></svg>
<div class="note">Con pocas operaciones el resultado puede ser suerte: mira el margen (±) de la ganancia por contrato.</div></div>
<h2>¿Quién acierta más: el modelo o Kalshi?</h2>
<div class="card scroll"><table id="brier"></table><div class="note">Puntaje de error (Brier): menor es mejor. Usa las máximas reales ya publicadas. Si Kalshi gana, el modelo no tiene ventaja.</div></div>
<h2>Ahora: rango más probable por ciudad</h2><div class="card scroll"><table id="top"></table></div>
<h2>Mayores diferencias modelo vs Kalshi</h2><div class="card scroll"><table id="difs"></table>
<div class="note">Una diferencia grande casi siempre es error del modelo (Kalshi ve datos más nuevos). Solo se apuesta si la ciudad ya está calibrada, faltan 13-30 h y la ventaja con el precio del libro es ≥ <span id="vm"></span>¢.</div></div>
<h2>Calibración por ciudad</h2><div class="card scroll"><table id="calib"></table>
<div class="note">Sesgo = máxima real − pronóstico oficial. No opera una ciudad hasta tener los días necesarios.</div></div>
<h2>Abiertas</h2><div class="card scroll"><table id="ab"></table></div>
<h2>Últimas 40 cerradas</h2><div class="card scroll"><table id="ult"></table></div>
</main><script>
const $=id=>document.getElementById(id);
const f=(v,d=2)=>v==null||v===''?'—':(+v).toFixed(d);
const sg=v=>v==null?'':(v>0?'up':v<0?'dn':'');
const pct=v=>v==null||v===''?'—':Math.round(v*100)+'%';
const tabla=(id,H,filas,vacio)=>{$(id).innerHTML='<tr>'+H.map(h=>`<th>${h}</th>`).join('')+'</tr>'+(filas.length?filas.join(''):`<tr><td colspan="${H.length}" class="mut">${vacio}</td></tr>`)};
async function load(){
 let j;try{j=await (await fetch('/api')).json()}catch(e){return}
 $('hora').textContent='· actualizado '+j.hora+(j.ciclo?' · último ciclo '+j.ciclo:'');$('vm').textContent=Math.round(j.ventaja_min*100);
 const listas=j.calib.filter(c=>c.n>=j.dias_calib).length;
 $('tarjetas').innerHTML=`
 <div class="card"><div class="k">Resultado</div><div class="big ${sg(j.pnl)}">${j.pnl>0?'+':''}${f(j.pnl)} USD</div>
  <div class="row"><span class="mut">Saldo virtual</span><span>${f(j.saldo)} USD (inicio ${f(j.saldo_ini)})</span></div>
  <div class="row"><span class="mut">Sobre lo invertido</span><span class="${sg(j.roi)}">${f(j.roi,1)}%</span></div></div>
 <div class="card"><div class="k">Operaciones</div><div class="big">${j.n}</div>
  <div class="row"><span class="mut">Ganadas</span><span>${j.gan} (${j.n?Math.round(j.gan/j.n*100):0}%)</span></div>
  <div class="row"><span class="mut">Abiertas</span><span>${j.abiertas.length}</span></div></div>
 <div class="card"><div class="k">Por contrato</div><div class="big ${sg(j.pc)}">${j.pc>0?'+':''}${f(j.pc,1)}¢</div>
  <div class="row"><span class="mut">Margen 95 %</span><span>${j.err!=null?'±'+f(j.err,1)+'¢':'—'}</span></div>
  <div class="row"><span class="mut">Pagó vs listado (mediana)</span><span>${j.dif==null?'—':(j.dif>0?'+':'')+f(j.dif,1)+'¢'}</span></div></div>
 <div class="card"><div class="k">Calibración</div><div class="big">${listas}/${j.calib.length}</div>
  <div class="row"><span class="mut">Ciudades listas para operar</span><span>${j.dias_calib} días c/u</span></div>
  <div class="row"><span class="mut">Días con resultado real</span><span>${j.dias_reales}</span></div></div>`;
 const c=[0,...j.curva],mx=Math.max(...c),mn=Math.min(...c),r=(mx-mn)||1,L=Math.max(2,c.length-1),y=v=>190-(v-mn)/r*180;
 $('graf').innerHTML=`<line x1="0" x2="1000" y1="${y(0)}" y2="${y(0)}" stroke="var(--line)" stroke-width="1.5"/>`+
  (c.length>1?`<polyline fill="none" stroke="var(--ac)" stroke-width="2.5" vector-effect="non-scaling-stroke" points="${c.map((v,i)=>(i/L*1000).toFixed(1)+','+y(v).toFixed(1)).join(' ')}"/>`:`<text x="500" y="105" text-anchor="middle" fill="currentColor" opacity=".5" font-size="14">Todavía sin operaciones cerradas</text>`);
 tabla('brier',['Horas para el cierre','Predicciones','Modelo','Kalshi','Gana'],j.brier.map(b=>`<tr><td>${b.g}</td><td>${b.n}</td><td></td><td>${f(b.modelo,4)}</td><td>${f(b.kalshi,4)}</td><td class="${b.modelo<b.kalshi?'up':'dn'}">${b.modelo<b.kalshi?'Modelo':'Kalshi'}</td></tr>`.replace('<td></td>','')),'Faltan días con resultado real (se llena solo)');
 tabla('top',['Ciudad','Día','Más probable','Faltan','Oficial','Obs. máx','Modelo','Kalshi'],j.top.map(x=>`<tr><td>${x.ciudad}</td><td>${x.fecha.slice(5)}</td><td>${x.rango}</td><td>${f(x.h,0)} h</td><td>${f(x.nws,0)}°</td><td>${f(x.obs,0)}°</td><td>${pct(x.p)}</td><td>${pct(x.mid)}</td></tr>`),'Esperando el primer ciclo');
 tabla('difs',['Ciudad','Día','Rango','Faltan','Modelo','Kalshi','Diferencia','Calibrada'],j.difs.map(x=>`<tr><td>${x.ciudad}</td><td>${x.fecha.slice(5)}</td><td>${x.rango}</td><td>${f(x.h,0)} h</td><td>${pct(x.p)}</td><td>${pct(x.mid)}</td><td class="${sg(x.p-x.mid)}">${x.p-x.mid>0?'+':''}${Math.round((x.p-x.mid)*100)} pts</td><td>${x.calib>=j.dias_calib?'sí':x.calib+'/'+j.dias_calib}</td></tr>`),'Esperando el primer ciclo');
 tabla('calib',['Ciudad','Días','Progreso','Sesgo','Error típico'],j.calib.map(x=>`<tr><td>${x.ciudad}</td><td>${x.n}</td><td style="min-width:90px"><div class="bar"><i style="width:${Math.min(100,x.n/j.dias_calib*100)}%"></i></div></td><td>${x.sesgo==null?'—':(x.sesgo>0?'+':'')+f(x.sesgo,1)+'°'}</td><td>${x.sd==null?'—':f(x.sd,1)+'°'}</td></tr>`),'');
 tabla('ab',['Ciudad','Día','Rango','Lado','Listado','Pagado','Contr.','Costo','Modelo','Ventaja'],j.abiertas.map(o=>`<tr><td>${o.ciudad}</td><td>${o.fecha.slice(5)}</td><td>${o.rango}</td><td>${o.lado}</td><td>${f(o.precio_listado,2)}</td><td>${f(o.precio_prom,3)}</td><td>${o.contratos}</td><td>${f(o.costo)}</td><td>${pct(o.p_modelo)}</td><td class="${sg(o.ventaja)}">${f(o.ventaja*100,1)}¢</td></tr>`),'Ninguna');
 tabla('ult',['Ciudad','Día','Rango','Lado','Listado','Pagado','Contr.','Resultado','P&L','Saldo'],j.ultimas.map(o=>`<tr><td>${o.ciudad}</td><td>${o.fecha.slice(5)}</td><td>${o.rango}</td><td>${o.lado}</td><td>${f(o.precio_listado,2)}</td><td>${f(o.precio_prom,3)}</td><td>${o.contratos}</td><td>${o.resultado.startsWith('gana')?'✅ ':'❌ '}${o.resultado}</td><td class="${sg(+o.pnl)}">${+o.pnl>0?'+':''}${f(o.pnl)}</td><td>${f(o.saldo)}</td></tr>`),'Todavía no hay operaciones cerradas');
}
load();setInterval(load,15000);
</script></body></html>"""


class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            if self.path.startswith("/api"):
                body, ct = json.dumps(datos_pagina()).encode(), "application/json"
            else:
                body, ct = PAGINA.encode(), "text/html; charset=utf-8"
        except Exception as ex:
            body, ct = json.dumps({"error": str(ex)}).encode(), "application/json"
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


def iniciar_pagina():
    try:
        host = "0.0.0.0" if "--red" in sys.argv else "127.0.0.1"
        srv = ThreadingHTTPServer((host, WEB_PORT), Web)
    except OSError as ex:
        print(f"No pude abrir la página en el puerto {WEB_PORT}: {ex}")
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{WEB_PORT}"
    print(f"🌐 Página de datos: {url}")
    if "--red" in sys.argv:
        print(f"📱 Desde el celular (misma wifi): http://{ip_local()}:{WEB_PORT}"
              "  · si Windows pregunta por el firewall, permite 'Redes privadas'")
    else:
        print("   (para verla en el celular, corre con --red)")
    if "--sin-navegador" not in sys.argv:
        try:
            webbrowser.open(url)
        except Exception:
            pass


# ───────────────────────────── principal ─────────────────────────────
def main():
    if "--evaluar" in sys.argv:
        evaluar()
        return
    saldo = 100.0
    if "--saldo" in sys.argv:
        saldo = float(sys.argv[sys.argv.index("--saldo") + 1])
    e = leer_estado(saldo, "--reiniciar" in sys.argv)
    guardar_estado(e)
    ESTADO_REF["e"] = e
    if "--una-vez" not in sys.argv:
        iniciar_pagina()
    rng = random.Random()
    print(f"🌡️  Bot CLIMA en papel (sin dinero) · saldo virtual {e['saldo']:.2f} USD · "
          f"{len(e['abiertas'])} posiciones abiertas · ventaja mínima {VENTAJA_MIN * 100:.0f}¢")
    if TG_ACTIVO:
        print("Telegram: activo (kalshi_config.json)")
        if "--una-vez" not in sys.argv:
            tg(f"Encendido. Saldo virtual {e['saldo']:.2f} USD · {len(e['abiertas'])} abiertas.\n"
               "Avisa: compras simuladas, resultados y un resumen diario a las 08:00 de México.")
    else:
        print("Telegram: apagado (pon TG_TOKEN y TG_CHAT en kalshi_config.json, el mismo del bot de BTC)")
    while True:
        if os.path.exists(F_STOP):
            print("DETENER_CLIMA.txt encontrado: me detengo.")
            break
        t0 = time.time()
        print(f"\n── {ahora().strftime('%Y-%m-%d %H:%M UTC')} ──")
        try:
            liquidar(e)
            actualizar_reales(e)
            resumen_diario(e)
            for linea in ciclo(e, rng):
                print("  " + linea)
        except Exception as ex:
            print("Error en el ciclo:", ex)
        guardar_estado(e)
        print(f"  Saldo virtual {e['saldo']:.2f} USD · abiertas {len(e['abiertas'])}")
        if "--una-vez" in sys.argv:
            break
        time.sleep(max(30, CICLO_MIN * 60 - (time.time() - t0)))


if __name__ == "__main__":
    main()
