# -*- coding: utf-8 -*-
"""
SD Kalshi BTC 15M — V3.1 C · DINERO REAL
Copyright © 2026 Raymundo Abarca Gómez. Todos los derechos reservados.
Prohibida su copia, modificación, distribución, reventa o uso sin autorización
expresa y por escrito del autor.

⚠️ ESTE BOT COMPRA CONTRATOS DE VERDAD EN TU CUENTA DE KALSHI.
Solo opera la estrategia C de la V3.1, sin cambios:
  · modelo de la A (colchón en σ + sensores),
  · ventaja de 10¢ o más después de comisión,
  · contrato entre 0.30 y 0.80,
  · 3 o más de 5 sensores a favor (momentum, EMA, flujo, derivados, zonas),
  · faltando de 2 a 13 min y diferencial de 6¢ o menos, una operación por ronda.

Dinero:
  · 5 % del saldo REAL de Kalshi por operación (con tope por operación).
  · TODOS los precios salen del LIBRO DE ÓRDENES real (comprar SÍ = 1 − mejor bid de NO,
    comprar NO = 1 − mejor bid de SÍ). El listado /markets va atrasado (~18 s de mediana,
    a veces 10¢ o más; medido el 2026-12-18): solo se usa para el ticker, el cierre y el objetivo.
    Justo antes de comprar vuelve a leer el libro; si ya no da 10¢ de ventaja, no compra (👻).
  · Orden límite "immediate_or_cancel" (endpoint V2 de Kalshi): paga como mucho
    1¢ más que el mejor precio del libro; lo que no se llena se cancela solo.
  · Freno diario: se pausa hasta el día siguiente (00:00 CDMX) si pierde el 20 %
    del saldo con que empezó el día o lleva 5 pérdidas seguidas.
  · Paro de emergencia: crea un archivo DETENER.txt en la carpeta, o manda
    /pausa al bot de Telegram. /reanudar lo vuelve a prender, /estado da el saldo.
  · La A se sigue calculando en papel (sin dinero) solo como referencia.

Configuración (kalshi_real.json, se crea solo la primera vez):
  MODO: "demo" (cuenta de práctica de Kalshi) o "real".
  Para dinero real también CONFIRMO_DINERO_REAL: true.
  KEY_ID: el ID de tu llave API · KEY_FILE: ruta del archivo de la llave privada.

Correr:  python sd_kalshi_btc15m_real.py      Página: http://localhost:8090
Necesita:  pip install requests cryptography
"""

import csv
import datetime as dt
import json
import math
import os
import statistics
import sys
import threading
import time
import uuid
from urllib.parse import urlparse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

# ════════════════════════════ CONFIGURACIÓN ════════════════════════════
TG_TOKEN = os.getenv("TG_TOKEN", "")
TG_CHAT = os.getenv("TG_CHAT", "")
TG_STRATS = "C"          # solo la C (dinero real) avisa por Telegram

SERIES = "KXBTC15M"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
BINANCE = "https://data-api.binance.vision/api/v3"
FUTURES = "https://fapi.binance.com"
COINBASE = "https://api.exchange.coinbase.com"
SYMBOL = "BTCUSDT"

POLL_SEC = 10
STAKE_USD = 10.0
FEE_RATE = 0.07
SNAP_AT = 10.0
DRIFT_K = 0.35

# Estrategia A (igual que la V1)
MIN_EDGE = 0.04
MIN_LEFT = 2.0
MAX_LEFT = 13.0
MAX_SPREAD = 0.06
W = {"mom5": 0.25, "mom15": 0.15, "trend": 0.20, "delta": 0.25, "book": 0.15}

# Estrategia B ("todo a favor")
B_MIN_EDGE = 0.03        # ventaja mínima (más baja porque ya filtra mucho)
B_MIN_AGREE = 4          # sensores a favor (de 5 que votan)
B_MAX_AGAINST = 1        # sensores en contra permitidos
B_PX_MIN, B_PX_MAX = 0.30, 0.80
B_MAX_SPREAD = 0.04
B_MIN_LEFT, B_MAX_LEFT = 3.0, 12.0
WB = {"mom": 0.35, "ema": 0.10, "flujo": 0.25, "derivados": 0.15, "zonas": 0.15}
VOTE = ("mom", "ema", "flujo", "derivados", "zonas")   # los que votan en el consenso
# Estrategia C: la A con los filtros que mejor funcionaron en los datos
C_MIN_EDGE = 0.10
C_MIN_AGREE = 3
C_PX_MIN, C_PX_MAX = 0.30, 0.80
# Cuenta simulada de la B
ACCOUNT_START = 150.0
KELLY_FRAC = 0.25        # ¼ de Kelly
MAX_RISK = 0.05          # nunca más del 5 % del saldo en una operación
MIN_STAKE = 1.0
SLIP = 0.01              # 1¢ de deslizamiento al comprar
# Matemáticas
T_NU = 4                 # colas gruesas: t de Student con 4 grados de libertad
IV_W = 0.20              # peso de la volatilidad implícita (DVOL) en la σ de la B
ZONE_PIV = 5             # fuerza de los pivotes para pisos/techos (velas de 1 min)
SENS_TH = 0.15           # un sensor cuenta "a favor" si pasa de ±0.15
WHALE_BTC = 3.0          # operación de ballena en Binance spot (BTC)
SPOOF_JUMP = 0.20        # salto del precio de Kalshi (20¢) sin que BTC se mueva = maniobra

SUMMARY_EVERY_H = 6
WEB_ON = True
WEB_PORT = 8090          # bot real (las de prueba usan 8080–8086)
MX = dt.timezone(dt.timedelta(hours=-6))

BASE = os.path.dirname(os.path.abspath(__file__))
F_CFG = os.path.join(BASE, "kalshi_config.json")
if os.path.exists(F_CFG):
    try:
        with open(F_CFG, encoding="utf-8") as _f:
            _c = json.load(_f)
        TG_TOKEN = str(_c.get("TG_TOKEN") or TG_TOKEN).strip()
        TG_CHAT = str(_c.get("TG_CHAT") or TG_CHAT).strip()
    except Exception as _e:
        print("No pude leer kalshi_config.json:", _e)
elif not TG_TOKEN:
    with open(F_CFG, "w", encoding="utf-8") as _f:
        json.dump({"TG_TOKEN": "pon-aqui-tu-token", "TG_CHAT": "pon-aqui-tu-chat-id"}, _f, indent=1)
    print("Creé kalshi_config.json: ábrelo con el Bloc de notas y pon tu token y Chat ID entre las comillas.")
if "pon-aqui" in TG_TOKEN:
    TG_TOKEN = ""
if "pon-aqui" in TG_CHAT:
    TG_CHAT = ""

# ── Dinero real ──
RISK_PCT = 0.05           # 5 % del saldo real por operación
MAX_STAKE = 25.0          # tope en dólares por operación (aunque el 5 % dé más)
DAY_MAX_LOSS_PCT = 0.20   # freno: pierde 20 % del saldo con que empezó el día
MAX_STREAK = 5            # freno: 5 pérdidas seguidas
REAL_SLIP = 0.01          # paga como mucho 1¢ arriba del precio visto
MAX_TRIES = 2             # intentos de compra por ronda si no se llena
F_REAL = os.path.join(BASE, "kalshi_real.json")
F_STOP = os.path.join(BASE, "DETENER.txt")
URLS = {"real": "https://external-api.kalshi.com/trade-api/v2",
        "demo": "https://external-api.demo.kalshi.co/trade-api/v2"}
RC = {"MODO": "demo", "CONFIRMO_DINERO_REAL": False, "KEY_ID": "", "KEY_FILE": "kalshi_llave.key", "BASE_URL": "",
      "TOPE_POR_OPERACION": MAX_STAKE}
if os.path.exists(F_REAL):
    try:
        with open(F_REAL, encoding="utf-8") as _f:
            RC.update(json.load(_f))
    except Exception as _e:
        print("No pude leer kalshi_real.json:", _e)
        sys.exit(1)
else:
    with open(F_REAL, "w", encoding="utf-8") as _f:
        json.dump(RC, _f, indent=1)
    print("Creé kalshi_real.json: pon tu KEY_ID y el nombre del archivo de tu llave (KEY_FILE). "
          "Empieza con MODO \"demo\".")
    sys.exit(0)
MODE = "real" if str(RC.get("MODO")).lower() == "real" else "demo"
if MODE == "real" and RC.get("CONFIRMO_DINERO_REAL") is not True:
    print("MODO es \"real\" pero falta \"CONFIRMO_DINERO_REAL\": true en kalshi_real.json. No arranco.")
    sys.exit(1)
TRADE_URL = (RC.get("BASE_URL") or URLS[MODE]).rstrip("/")
MAX_STAKE = float(RC.get("TOPE_POR_OPERACION") or MAX_STAKE)

F_PRED = os.path.join(BASE, "kalshi_real_predicciones.csv")
F_OPS = os.path.join(BASE, "kalshi_real_operaciones.csv")
F_DATA = os.path.join(BASE, "kalshi_real_datos.csv")
F_STATE = os.path.join(BASE, "kalshi_real_estado.json")

OPS_FIELDS = ["ticker", "hora_mx", "estrategia", "lado", "precio", "contratos", "costo", "prob_modelo", "ventaja",
              "btc_entrada", "objetivo", "sensores_a_favor", "resultado", "gano", "pnl", "pnl_acum", "saldo_cuenta",
              "modo", "orden_id"]
PRED_FIELDS = ["ticker", "hora_mx", "faltaban_min", "objetivo", "fuente_objetivo", "btc", "prob_modelo",
               "prob_mercado", "score", "resultado", "valor_final", "brier_modelo", "brier_mercado",
               "prob_modelo_b", "brier_modelo_b"]

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

LIVE = {"status": "Iniciando…"}
LIVE_NOTE = {"C": ""}
TICKS = deque(maxlen=1800)
CANDLES = []
MSGS = deque(maxlen=30)
STATE = {}
FLOW = {"tk": None, "last": None, "buy": 0.0, "sell": 0.0, "wb": 0.0, "ws": 0.0, "nw": 0, "px": 0.0}
KH = {}                    # historial de precios de Kalshi por ronda (para detectar maniobras)
DER = {"t": 0.0, "d": None}
LEV = {"t": 0.0, "d": None}
IV = {"t": 0.0, "v": None}

S = requests.Session()
S.headers.update({"User-Agent": "sd-kalshi-btc15m/3.1"})


# ════════════════════════════ UTILIDADES ═══════════════════════════════
def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def parse_ts(s):
    if not s:
        return None
    return dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))


def hhmm(t):
    return t.astimezone(MX).strftime("%H:%M")


def fnum(x):
    try:
        if x is None or x == "":
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def price_field(m, name):
    v = fnum(m.get(name + "_dollars"))
    if v is None:
        c = fnum(m.get(name))
        v = c / 100.0 if c is not None and c > 1 else c
    return v


def phi(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def clip(x, a, b):
    return max(a, min(b, x))


def fee(p):
    """Comisión por contrato SIN redondear (para decidir si hay ventaja)."""
    return FEE_RATE * p * (1.0 - p)


def fee_order(n, p):
    """Comisión real de Kalshi: round up(0.07 × C × P × (1 − P)) al centavo, sobre el TOTAL de la orden."""
    return math.ceil(FEE_RATE * n * p * (1.0 - p) * 100.0 - 1e-9) / 100.0


def tcdf4(t):
    """CDF exacta de la t de Student con 4 grados de libertad."""
    u = t / math.sqrt(t * t + 4.0)
    return 0.5 + 0.75 * u - 0.25 * u ** 3


def ema(vals, n):
    k = 2.0 / (n + 1.0)
    e = vals[0]
    for v in vals[1:]:
        e = v * k + e * (1.0 - k)
    return e


def get(url, params=None, tries=3):
    last = None
    for i in range(tries):
        try:
            r = S.get(url, params=params, timeout=10)
            if r.status_code == 200:
                return r.json()
            last = f"HTTP {r.status_code}: {r.text[:150]}"
        except Exception as e:
            last = str(e)
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{url} → {last}")


def tg(msg, strat=""):
    print(msg.replace("\n", " | "))
    MSGS.appendleft({"t": now_utc().isoformat(), "txt": msg})
    if strat and strat not in TG_STRATS:
        return
    if not TG_TOKEN or not TG_CHAT:
        return
    try:
        r = S.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                   data={"chat_id": TG_CHAT, "text": msg}, timeout=10)
        js = r.json() if r.content else {}
        if not js.get("ok"):
            d = str(js.get("description", r.status_code))
            hint = ("el TOKEN está mal o lo revocaste" if "nauthorized" in d or r.status_code == 404 else
                    "el CHAT ID está mal o no le diste Iniciar al bot" if "chat not found" in d else
                    "le diste bloquear al bot; desbloquéalo en Telegram" if "blocked" in d else d)
            print(f"⚠️ Telegram no envió el mensaje: {d} → {hint}")
    except Exception as e:
        print("Telegram falló (sin conexión):", e)


# ════════════════════════════ KALSHI (CUENTA) ══════════════════════════
KEY = None


def load_key():
    """Lee la llave privada (RSA o Ed25519) que descargaste de Kalshi."""
    global KEY
    from cryptography.hazmat.primitives import serialization
    path = RC.get("KEY_FILE") or ""
    if not os.path.isabs(path):
        path = os.path.join(BASE, path)
    with open(path, "rb") as f:
        KEY = serialization.load_pem_private_key(f.read(), password=None)


def k_headers(method, path):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ed25519, padding
    ts = str(int(time.time() * 1000))
    msg = (ts + method + urlparse(TRADE_URL).path + path.split("?")[0]).encode("utf-8")
    if isinstance(KEY, ed25519.Ed25519PrivateKey):
        sig = KEY.sign(msg)
    else:
        sig = KEY.sign(msg, padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
                                        salt_length=padding.PSS.DIGEST_LENGTH), hashes.SHA256())
    import base64
    return {"KALSHI-ACCESS-KEY": str(RC.get("KEY_ID", "")).strip(), "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(), "Content-Type": "application/json"}


def k_get(path):
    r = S.get(TRADE_URL + path, headers=k_headers("GET", path), timeout=10)
    if r.status_code != 200:
        raise RuntimeError(f"Kalshi {path} → HTTP {r.status_code}: {r.text[:200]}")
    return r.json()


def k_post(path, body):
    r = S.post(TRADE_URL + path, headers=k_headers("POST", path), data=json.dumps(body), timeout=10)
    js = r.json() if r.content else {}
    if r.status_code not in (200, 201):
        raise RuntimeError(f"Kalshi {path} → HTTP {r.status_code}: {r.text[:300]}")
    return js


def dollars(o, k_dol, k_cents):
    """Lee un monto de la respuesta de Kalshi: primero el campo en dólares, si no, el de centavos."""
    v = o.get(k_dol)
    if v not in (None, ""):
        return float(v)
    v = o.get(k_cents)
    return float(v) / 100.0 if v not in (None, "") else 0.0


def real_balance(st):
    js = k_get("/portfolio/balance")
    b = dollars(js, "balance_dollars", "balance")
    st["bal"] = round(b, 2)
    st["bal_t"] = time.time()
    sh = {}
    for x in js.get("balance_breakdown") or []:          # saldo de cada "exchange" (shard) de Kalshi
        try:
            sh[str(int(x.get("exchange_index", 0)))] = round(float(x.get("balance") or 0), 2)
        except (TypeError, ValueError):
            pass
    st["shards"] = sh
    return b


def fund_shard(st, idx, need):
    """Kalshi separa tu saldo por "exchange" (shard). Las órdenes por API NO mueven dinero solas:
    si al shard del mercado (BTC 15 min = exchange 2) le falta, pasa ahí todo lo que haya en los otros."""
    sh = st.get("shards") or {}
    have = sh.get(str(idx), 0.0)
    moved = 0.0
    for src, amt in sorted(sh.items(), key=lambda kv: -kv[1]):
        if src == str(idx) or amt < 0.01:
            continue
        k_post("/portfolio/intra_exchange_instance_transfer",
               {"source": "event_contract", "destination": "event_contract", "amount": int(round(amt * 10000)),
                "source_exchange_shard": int(src), "destination_exchange_shard": int(idx),
                "client_transfer_id": str(uuid.uuid4())})
        moved += amt
        if have + moved >= need:
            break
    if moved:
        tg(f"🔁 {MODE.upper()} · pasé ${moved:.2f} al exchange {idx} (donde se operan los mercados de BTC 15 min).", "C")
        time.sleep(2)
        try:
            real_balance(st)
        except Exception:
            pass
    return moved > 0


def buy_real(tk, side, px, n):
    """Compra n contratos (endpoint V2 de Kalshi) con límite px = precio máximo del lado que compra.
    En V2 todo se cotiza del lado SÍ: comprar SÍ = "bid" a px; comprar NO = "ask" (vender SÍ) a 1 − px.
    Orden immediate_or_cancel: lo que no se llena al instante se cancela solo."""
    yes_px = px if side == "SI" else round(1.0 - px, 4)
    body = {"ticker": tk, "client_order_id": str(uuid.uuid4()), "side": "bid" if side == "SI" else "ask",
            "count": f"{int(n)}.00", "price": f"{yes_px:.4f}", "time_in_force": "immediate_or_cancel",
            "self_trade_prevention_type": "taker_at_cross", "reduce_only": False}
    js = k_post("/portfolio/events/orders", body)
    o = js.get("order", js) if isinstance(js, dict) else {}
    fill = int(round(float(o.get("fill_count") or o.get("fill_count_fp") or 0)))
    paid = px
    try:
        avg_yes = float(o.get("average_fill_price"))
        paid = avg_yes if side == "SI" else 1.0 - avg_yes       # lo que costó cada contrato de MI lado
        if not 0.0 < paid < 1.0:
            paid = px
    except (TypeError, ValueError):
        pass
    try:
        fees = float(o.get("average_fee_paid")) * fill
    except (TypeError, ValueError):
        fees = fee_order(fill, paid) if fill else 0.0
    return {"fill": fill, "cost": round(fill * paid + fees, 2), "fees": round(fees, 2),
            "id": o.get("order_id", ""), "status": f"llenó {fill}, quedan {o.get('remaining_count', '?')}"}


def day_roll(st, t):
    """Día nuevo (hora CDMX): reinicia el freno diario y guarda el saldo de arranque."""
    d = t.astimezone(MX).date().isoformat()
    if st.get("day") != d:
        st["day"], st["day_pnl"], st["day0"] = d, 0.0, st.get("bal", 0.0)
        if st.get("paused", "").startswith("freno"):
            st["paused"] = ""
        if st.get("streak", 0) >= MAX_STREAK:
            st["streak"] = 0


def tg_commands(st):
    """Lee /pausa, /reanudar, /estado desde tu chat de Telegram."""
    if not TG_TOKEN or not TG_CHAT:
        return
    try:
        r = S.get(f"https://api.telegram.org/bot{TG_TOKEN}/getUpdates",
                  params={"offset": st.get("tg_off", 0), "timeout": 0}, timeout=10).json()
    except Exception:
        return
    for u in r.get("result", []):
        st["tg_off"] = u["update_id"] + 1
        m = u.get("message") or {}
        if str((m.get("chat") or {}).get("id")) != str(TG_CHAT):
            continue
        txt = (m.get("text") or "").strip().lower()
        if txt.startswith("/pausa"):
            st["paused"] = "pausa manual (/pausa)"
            tg("⏸️ Bot REAL en pausa. No abre operaciones nuevas. /reanudar para volver.")
        elif txt.startswith("/reanudar"):
            st["paused"] = ""
            tg("▶️ Bot REAL reanudado.")
        elif txt.startswith("/estado"):
            tg(estado_txt(st))


def estado_txt(st):
    n = st.get("nC", 0)
    return (f"💵 {MODE.upper()} · saldo Kalshi ${st.get('bal', 0):.2f} · hoy ${st.get('day_pnl', 0):+.2f}"
            f" · racha de pérdidas {st.get('streak', 0)}\n"
            f"C: {n} ops · {st.get('wC', 0) / n * 100 if n else 0:.0f}% ganadas · P&L ${st.get('pnlC', 0):+.2f}\n"
            f"Señales con precio real OK: {st.get('real_sig', 0)} · sin llenar: {st.get('nofill', 0)} · "
            f"precio del listado falso (👻): {st.get('ghost', 0)}\n"
            f"Estado: {'⏸️ ' + st['paused'] if st.get('paused') else '▶️ operando'}")


def append_csv(path, row, fields):
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerow(row)


def migrate_csv(path, fields, defaults):
    """Agrega columnas nuevas a un CSV de la V1 sin perder lo que ya tenía."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
        f.seek(0)
        head = f.readline().strip().split(",")
    if all(c in head for c in fields):
        return
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            for k, v in defaults.items():
                if not r.get(k):
                    r[k] = v
            w.writerow(r)
    print("Actualicé", os.path.basename(path), "al formato de la V2.")


# ════════════════════════════ ESTADO ═══════════════════════════════════
def load_state():
    st = {"pend": {}, "n": 0, "w": 0, "pnl": 0.0, "cost": 0.0, "bm": 0.0, "bk": 0.0, "ns": 0,
          "nB": 0, "wB": 0, "pnlB": 0.0, "costB": 0.0, "bmB": 0.0, "nsB": 0, "last_sum": 0.0,
          "nC": 0, "wC": 0, "pnlC": 0.0, "costC": 0.0, "acct": ACCOUNT_START, "acct_peak": ACCOUNT_START,
          "acct_mdd": 0.0, "B_SI": [0, 0, 0.0], "B_NO": [0, 0, 0.0],
          "bal": 0.0, "bal_t": 0.0, "shards": {}, "day": "", "day0": 0.0, "day_pnl": 0.0, "streak": 0, "paused": "", "tg_off": 0}
    if os.path.exists(F_STATE):
        try:
            with open(F_STATE, encoding="utf-8") as f:
                old = json.load(f)
            for k, v in old.items():
                st[k] = v
        except Exception as e:
            print("No pude leer el estado, empiezo de cero:", e)
    for p in st["pend"].values():
        p.setdefault("tradeB", None)
        p.setdefault("tradeC", None)
        p.setdefault("rows", [])
    return st


def save_state(st):
    tmp = F_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, F_STATE)


# ════════════════════════════ DATOS ════════════════════════════════════
def kalshi_current_market():
    js = get(f"{KALSHI}/markets", {"series_ticker": SERIES, "status": "open", "limit": 100})
    best = None
    t = now_utc()
    for m in js.get("markets", []):
        ct = parse_ts(m.get("close_time"))
        if ct is None or ct <= t:
            continue
        if best is None or ct < parse_ts(best.get("close_time")):
            best = m
    return best


def book_levels(js):
    """Bids del libro de Kalshi: {"SI": [(precio, contratos)...], "NO": [...]} del mejor al peor.
    Acepta orderbook_fp (precios en dólares, como hoy) y el formato viejo en centavos."""
    ob = js.get("orderbook_fp") or js.get("orderbook") or {}
    out = {}
    for side, kd, kc in (("SI", "yes_dollars", "yes"), ("NO", "no_dollars", "no")):
        raw, div = ob.get(kd), 1.0
        if raw is None:
            raw, div = ob.get(kc) or [], 100.0
        lv = []
        for x in raw:
            try:
                px, q = float(x[0]) / div, float(x[1])
            except (TypeError, ValueError, IndexError):
                continue
            if 0 < px < 1 and q > 0:
                lv.append((round(px, 4), q))
        out[side] = sorted(lv, reverse=True)
    return out


def book_read(ticker):
    """Lee el libro REAL y saca los precios con los que decide el bot (el listado de Kalshi va atrasado
    ~18 s de mediana y a veces 10¢ o más; medido el 2026-12-18).
    Comprar SÍ cuesta 1 − mejor bid de NO; comprar NO cuesta 1 − mejor bid de SÍ."""
    bids = book_levels(get(f"{KALSHI}/markets/{ticker}/orderbook", {"depth": 20}, tries=2))
    asks = {s: sorted((round(1.0 - px, 4), q) for px, q in bids[o]) for s, o in (("SI", "NO"), ("NO", "SI"))}
    best = lambda lv: lv[0][0] if lv else None
    return {"ya": best(asks["SI"]), "na": best(asks["NO"]), "yb": best(bids["SI"]), "nb": best(bids["NO"]),
            "asks": asks, "t": time.time()}


def book_ask(ticker, side):
    """[(precio de compra, contratos), ...] del más barato al más caro, leído del libro real."""
    return book_read(ticker)["asks"][side]


def kalshi_market(ticker):
    return get(f"{KALSHI}/markets/{ticker}").get("market", {})


def btc_spot():
    try:
        return float(get(f"{COINBASE}/products/BTC-USD/ticker", tries=1)["price"])
    except Exception:
        return float(get(f"{BINANCE}/ticker/price", {"symbol": SYMBOL}, tries=1)["price"])


def index_price():
    """Mediana de Coinbase, Kraken y Bitstamp (se parece al índice con el que liquida Kalshi)."""
    px = {}
    try:
        px["Coinbase"] = float(get(f"{COINBASE}/products/BTC-USD/ticker", tries=1)["price"])
    except Exception:
        pass
    try:
        r = get("https://api.kraken.com/0/public/Ticker", {"pair": "XBTUSD"}, tries=1)["result"]
        px["Kraken"] = float(list(r.values())[0]["c"][0])
    except Exception:
        pass
    try:
        px["Bitstamp"] = float(get("https://www.bitstamp.net/api/v2/ticker/btcusd/", tries=1)["last"])
    except Exception:
        pass
    px = sane_sources(px)
    if not px:
        px["Binance"] = float(get(f"{BINANCE}/ticker/price", {"symbol": SYMBOL})["price"])
    return statistics.median(px.values()), px


SRC_SEEN = {}            # fuente → (último precio, cuándo cambió por última vez)
SRC_STALE_SEC = 120      # si una fuente no cambia en 2 min, se considera congelada
SRC_MAX_DEV = 0.0025     # o si se aleja más de 0.25 % de las demás


def sane_sources(px):
    """Quita fuentes congeladas o desviadas. El 2026-12-19 Coinbase devolvió 47,159.99 fijo durante 45 min
    con BTC en ~46,800; la A tomó ese precio, calculó 98 % de probabilidad y abrió operaciones falsas."""
    now = time.time()
    ok = {}
    for k, v in px.items():
        last = SRC_SEEN.get(k)
        if last is None or last[0] != v:
            SRC_SEEN[k] = (v, now)
        elif now - last[1] > SRC_STALE_SEC:
            print(f"⚠️ {k} congelado en {v:,.2f} desde hace {now - last[1]:.0f} s: no lo uso")
            continue
        ok[k] = v
    if len(ok) >= 2:
        for k in list(ok):
            others = [v for j, v in ok.items() if j != k]
            ref = statistics.median(others)
            if abs(ok[k] - ref) / ref > SRC_MAX_DEV:
                print(f"⚠️ {k} en {ok[k]:,.2f} se aleja de las demás ({ref:,.2f}): no lo uso")
                del ok[k]
    return ok


def open_price_at(t_open):
    ms = int(t_open.timestamp() * 1000)
    k = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1m", "startTime": ms, "limit": 1})
    return float(k[0][1]) if k else None


def chart_candles():
    try:
        k = get(f"{COINBASE}/products/BTC-USD/candles", {"granularity": 60}, tries=1)
        return sorted([[int(x[0]), float(x[3]), float(x[2]), float(x[1]), float(x[4])] for x in k[:60]])
    except Exception:
        k = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1m", "limit": 60})
        return [[int(x[0]) // 1000, float(x[1]), float(x[2]), float(x[3]), float(x[4])] for x in k]


def price_loop():
    while True:
        try:
            TICKS.append([time.time(), btc_spot()])
        except Exception:
            pass
        time.sleep(2)


def market_data(price):
    """Velas 1m y 1h + libro de Binance → factores de la A y parte de los sensores de la B."""
    k = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1m", "limit": 120})
    c = [float(x[4]) for x in k]
    v = [float(x[5]) for x in k]
    tb = [float(x[9]) for x in k]
    rets = [math.log(c[i] / c[i - 1]) for i in range(len(c) - 60, len(c)) if c[i - 1] > 0]
    mu = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / max(1, len(rets) - 1))
    sigma = max(sd * price, price * 0.00015)
    # σ mejorada (para B y C): EWMA de retornos + Garman-Klass con máximos y mínimos
    o_ = [float(x[1]) for x in k]
    hh = [float(x[2]) for x in k]
    ll = [float(x[3]) for x in k]
    ew = None
    for i in range(1, len(c)):
        r2 = math.log(c[i] / c[i - 1]) ** 2 if c[i - 1] > 0 else 0.0
        ew = r2 if ew is None else 0.94 * ew + 0.06 * r2
    gk = [0.5 * math.log(hh[i] / ll[i]) ** 2 - (2 * math.log(2) - 1) * math.log(c[i] / o_[i]) ** 2
          for i in range(len(c) - 60, len(c)) if ll[i] > 0 and o_[i] > 0]
    gk_v = max(0.0, sum(gk) / len(gk)) if gk else (ew or 0.0)
    sigma2 = max(math.sqrt(0.5 * (ew or 0.0) + 0.5 * gk_v) * price, price * 0.00015)
    mom5 = (c[-1] - c[-6]) / (sigma * math.sqrt(5))
    mom15 = (c[-1] - c[-16]) / (sigma * math.sqrt(15))
    e9, e21, e50 = ema(c[-90:], 9), ema(c[-90:], 21), ema(c[-90:], 50)
    trend = (e9 - e21) / (sigma * math.sqrt(10))
    v5 = sum(v[-5:])
    delta = (2.0 * sum(tb[-5:]) - v5) / v5 if v5 > 0 else 0.0
    buy_pct = (sum(tb[-5:]) / v5 * 100.0) if v5 > 0 else 50.0
    book = 0.0
    try:
        d = get(f"{BINANCE}/depth", {"symbol": SYMBOL, "limit": 100}, tries=1)
        mid = (float(d["bids"][0][0]) + float(d["asks"][0][0])) / 2.0
        lim = mid * 0.001
        bq = sum(float(q) for p, q in d["bids"] if mid - float(p) <= lim)
        aq = sum(float(q) for p, q in d["asks"] if float(p) - mid <= lim)
        book = (bq - aq) / (bq + aq) if bq + aq > 0 else 0.0
    except Exception as e:
        print("Libro no disponible:", e)
    scoreA = (W["mom5"] * clip(mom5, -2, 2) / 2 + W["mom15"] * clip(mom15, -2, 2) / 2 +
              W["trend"] * clip(trend, -2, 2) / 2 + W["delta"] * clip(delta * 2, -1, 1) +
              W["book"] * clip(book, -1, 1))
    # EMA 9/21/50 (alineación)
    if e9 > e21 > e50:
        ema_s = 1.0
    elif e9 < e21 < e50:
        ema_s = -1.0
    else:
        ema_s = clip(trend / 2, -0.5, 0.5)
    # tendencia mayor (1 h a 24 h)
    ch = {}
    try:
        kh = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1h", "limit": 25}, tries=1)
        ch_c = [float(x[4]) for x in kh]
        last = c[-1]
        for h in (1, 4, 12, 24):
            ch[f"{h}h"] = (last / ch_c[-1 - h] - 1.0) * 100.0 if len(ch_c) > h else 0.0
    except Exception as e:
        print("Velas de 1 h no disponibles:", e)
    mayor = clip((0.4 * ch.get("1h", 0) + 0.3 * ch.get("4h", 0) + 0.2 * ch.get("12h", 0) + 0.1 * ch.get("24h", 0)) / 0.8, -1, 1)
    return {"sigma": sigma, "sigma2": sigma2, "mom5": mom5, "mom15": mom15, "trend": trend, "delta": delta, "buy_pct": buy_pct,
            "book": book, "scoreA": scoreA, "ema_s": ema_s, "mayor": mayor, "ch": ch,
            "ema": [e9, e21, e50]}


def update_flow(tk):
    """Operaciones de Binance spot desde el inicio de la ronda: flujo total y ballenas."""
    if FLOW["tk"] != tk:
        FLOW.update({"tk": tk, "last": None, "buy": 0.0, "sell": 0.0, "wb": 0.0, "ws": 0.0, "nw": 0})
    for _ in range(3):
        params = {"symbol": SYMBOL, "limit": 1000}
        if FLOW["last"] is not None:
            params["fromId"] = FLOW["last"] + 1
        tr = get(f"{BINANCE}/aggTrades", params, tries=1)
        if not tr:
            break
        first_time = FLOW["last"] is None
        FLOW["last"] = tr[-1]["a"]
        if first_time:
            break                     # la primera vez solo marca dónde empezar
        for x in tr:
            q = float(x["q"])
            px = float(x["p"])
            usd = q * px
            FLOW["px"] = px
            if x["m"]:                # el comprador era pasivo → vendedor agresivo
                FLOW["sell"] += usd
                if q >= WHALE_BTC:
                    FLOW["ws"] += q
                    FLOW["nw"] += 1
            else:
                FLOW["buy"] += usd
                if q >= WHALE_BTC:
                    FLOW["wb"] += q
                    FLOW["nw"] += 1
        if len(tr) < 1000:
            break


def implied_vol(price):
    """Volatilidad implícita de opciones de BTC (índice DVOL de Deribit), pasada a $ por minuto. Cada 5 min."""
    if IV["v"] is not None and time.time() - IV["t"] < 300:
        return IV["v"]
    v = None
    try:
        now_ms = int(time.time() * 1000)
        r = get("https://www.deribit.com/api/v2/public/get_volatility_index_data",
                {"currency": "BTC", "start_timestamp": now_ms - 3 * 3600 * 1000, "end_timestamp": now_ms,
                 "resolution": "60"}, tries=1)
        data = r.get("result", {}).get("data", [])
        if data:
            dvol = float(data[-1][4])
            v = {"dvol": dvol, "sigma": dvol / 100.0 * price / math.sqrt(365.0 * 24 * 60)}
    except Exception as e:
        print("DVOL no disponible:", e)
    IV.update({"t": time.time(), "v": v})
    return v


def derivs():
    """Futuros de Binance: presión de compra/venta (5 min), interés abierto y funding. Se refresca cada 60 s."""
    if DER["d"] is not None and time.time() - DER["t"] < 60:
        return DER["d"]
    d = {"ok": False, "bsr": 1.0, "oi_ch": 0.0, "funding": 0.0, "s": 0.0}
    try:
        r = get(f"{FUTURES}/futures/data/takerlongshortRatio", {"symbol": SYMBOL, "period": "5m", "limit": 2}, tries=1)
        d["bsr"] = float(r[-1]["buySellRatio"])
        oi = get(f"{FUTURES}/futures/data/openInterestHist", {"symbol": SYMBOL, "period": "5m", "limit": 4}, tries=1)
        a, b = float(oi[0]["sumOpenInterest"]), float(oi[-1]["sumOpenInterest"])
        d["oi_ch"] = (b / a - 1.0) * 100.0 if a > 0 else 0.0
        pi = get(f"{FUTURES}/fapi/v1/premiumIndex", {"symbol": SYMBOL}, tries=1)
        d["funding"] = float(pi.get("lastFundingRate", 0.0)) * 100.0
        d["ok"] = True
    except Exception as e:
        print("Futuros no disponibles:", e)
    press = clip((d["bsr"] - 1.0) * 4.0, -1, 1)
    d["s"] = press
    DER.update({"t": time.time(), "d": d})
    return d


def levels(price, sigma):
    """Pisos/techos, liquidez, muros del libro, niveles clave y volumen. Se recalcula cada 60 s."""
    if LEV["d"] is not None and time.time() - LEV["t"] < 60:
        return LEV["d"]
    out = {"zones": [], "liq": [], "walls": [], "keys": [], "hvn": [], "tol": 0.0}
    try:
        k = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1m", "limit": 1000}, tries=1)
    except Exception as e:
        print("Velas para zonas no disponibles:", e)
        return LEV["d"] or out
    h = [float(x[2]) for x in k]
    lo_ = [float(x[3]) for x in k]
    v = [float(x[5]) for x in k]
    n = len(h)
    tol = max(price * 0.0008, sigma * 1.5)
    out["tol"] = tol
    P = ZONE_PIV
    piv = []
    for i in range(P, n - P):
        if h[i] == max(h[i - P:i + P + 1]):
            piv.append((h[i], "H", i))
        if lo_[i] == min(lo_[i - P:i + P + 1]):
            piv.append((lo_[i], "L", i))
    # pisos y techos: pivotes que se repiten en el mismo precio
    piv.sort()
    groups, cur = [], []
    for x in piv:                       # cada zona mide como máximo "tol" de ancho
        if cur and x[0] - cur[0][0] > tol:
            groups.append(cur)
            cur = []
        cur.append(x)
    if cur:
        groups.append(cur)
    zones = []
    for g in groups:
        idx = sorted(x[2] for x in g)   # toques separados por al menos 10 min cuentan aparte
        touches = 1
        for i in range(1, len(idx)):
            if idx[i] - idx[i - 1] >= 10:
                touches += 1
        if touches < 2:
            continue
        a, b = min(x[0] for x in g), max(x[0] for x in g)
        mid = (a + b) / 2
        if b - a < tol * 0.5:
            a, b = mid - tol * 0.25, mid + tol * 0.25
        last = max(x[2] for x in g)
        zones.append({"lo": round(a, 2), "hi": round(b, 2), "mid": round(mid, 2), "t": touches,
                      "kind": "techo" if mid > price else "piso", "hace_min": n - 1 - last})
    below = sorted([z for z in zones if z["kind"] == "piso"], key=lambda z: price - z["mid"])[:3]
    above = sorted([z for z in zones if z["kind"] == "techo"], key=lambda z: z["mid"] - price)[:3]
    out["zones"] = below + above
    # liquidez: máximos y mínimos que el precio todavía no ha barrido (ahí suele haber stops)
    liq = []
    for i in range(10, n - 10):
        if h[i] == max(h[i - 10:i + 11]) and max(h[i + 1:]) < h[i]:
            liq.append({"p": h[i], "side": "arriba", "hace_min": n - 1 - i})
        if lo_[i] == min(lo_[i - 10:i + 11]) and min(lo_[i + 1:]) > lo_[i]:
            liq.append({"p": lo_[i], "side": "abajo", "hace_min": n - 1 - i})
    up_l = sorted([x for x in liq if x["side"] == "arriba"], key=lambda x: x["p"])[:3]
    dn_l = sorted([x for x in liq if x["side"] == "abajo"], key=lambda x: -x["p"])[:3]
    out["liq"] = up_l + dn_l
    # volumen por precio (últimas ~16 h)
    bs = tol / 2
    prof = {}
    for i in range(n):
        a, b = int(lo_[i] // bs), int(h[i] // bs)
        cnt = max(1, b - a + 1)
        for j in range(a, b + 1):
            prof[j] = prof.get(j, 0.0) + v[i] / cnt
    if prof:
        avg = sum(prof.values()) / len(prof)
        pk = [(vv, j) for j, vv in prof.items()
              if vv >= avg * 1.5 and vv >= prof.get(j - 1, 0) and vv >= prof.get(j + 1, 0)]
        pk.sort(reverse=True)
        chosen = []
        for vv, j in pk:
            if all(abs(j - c) > 3 for c in chosen):
                chosen.append(j)
                out["hvn"].append({"lo": round(j * bs, 2), "hi": round((j + 1) * bs, 2), "x": round(vv / avg, 1)})
            if len(chosen) == 3:
                break
    # muros del libro de órdenes (±0.6 %)
    try:
        d = get(f"{BINANCE}/depth", {"symbol": SYMBOL, "limit": 1000}, tries=1)
        bk = max(1.0, round(price * 0.0003))
        agg = {}
        for side, rows in (("compra", d["bids"]), ("venta", d["asks"])):
            for pp, q in rows:
                pp, q = float(pp), float(q)
                if abs(pp - price) / price > 0.006:
                    continue
                key = (side, int(pp // bk))
                agg[key] = agg.get(key, 0.0) + q
        if agg:
            med = statistics.median(agg.values())
            for side in ("compra", "venta"):
                best = sorted([(q, kk) for (sd, kk), q in agg.items() if sd == side], reverse=True)[:2]
                for q, kk in best:
                    if q >= med * 4:
                        out["walls"].append({"p": round((kk + 0.5) * bk, 2), "q": round(q, 1), "side": side})
    except Exception as e:
        print("Libro para muros no disponible:", e)
    # niveles clave
    try:
        dk = get(f"{BINANCE}/klines", {"symbol": SYMBOL, "interval": "1d", "limit": 2}, tries=1)
        out["keys"] += [{"p": float(dk[-1][1]), "n": "Apertura del día"},
                        {"p": float(dk[-2][2]), "n": "Máximo de ayer"},
                        {"p": float(dk[-2][3]), "n": "Mínimo de ayer"}]
    except Exception as e:
        print("Velas diarias no disponibles:", e)
    step = 1000 if price > 20000 else 100 if price > 2000 else 10
    r0 = math.floor(price / step) * step
    out["keys"] += [{"p": float(r0), "n": "Número redondo"}, {"p": float(r0 + step), "n": "Número redondo"}]
    LEV.update({"t": time.time(), "d": out})
    return out


def zone_sensor(price, strike, lv):
    """+1 = zona favorece que SUBA (en un piso / piso protege el colchón); −1 = favorece que BAJE."""
    zs = lv.get("zones", [])
    sup = max((z for z in zs if z["kind"] == "piso"), key=lambda z: z["mid"], default=None)
    res = min((z for z in zs if z["kind"] == "techo"), key=lambda z: z["mid"], default=None)
    v, txt = 0.0, []
    if sup and res:
        dS, dR = max(0.0, price - sup["hi"]), max(0.0, res["lo"] - price)
        v = (dR - dS) / (dR + dS) if dR + dS > 0 else 0.0
    elif sup:
        v = 0.3
    elif res:
        v = -0.3
    if sup:
        txt.append(f"Piso {sup['mid']:,.0f} ({sup['t']} toques) a ${price - sup['mid']:,.0f}")
        if sup["lo"] <= price <= sup["hi"] + lv.get("tol", 0) * 0.3:
            v = max(v, 0.6)
    if res:
        txt.append(f"Techo {res['mid']:,.0f} ({res['t']} toques) a ${res['mid'] - price:,.0f}")
        if res["lo"] - lv.get("tol", 0) * 0.3 <= price <= res["hi"]:
            v = min(v, -0.6)
    if strike:
        if price < strike and any(z["kind"] == "techo" and price < z["mid"] < strike for z in zs):
            v -= 0.4
            txt.append("techo antes del objetivo")
        if price > strike and any(z["kind"] == "piso" and strike < z["mid"] < price for z in zs):
            v += 0.4
            txt.append("un piso protege el colchón")
    return clip(v, -1, 1), " · ".join(txt) or "Sin zonas cercanas"


def model_prob(price, strike, mins_left, sigma, score):
    z = (price - strike) / (sigma * math.sqrt(max(mins_left, 0.25)))
    return clip(phi(z + DRIFT_K * score), 0.02, 0.98)


def model_prob_t(price, strike, mins_left, sigma, score):
    """Igual que model_prob pero con colas gruesas (t de Student de varianza 1)."""
    z = (price - strike) / (sigma * math.sqrt(max(mins_left, 0.25))) + DRIFT_K * score
    return clip(tcdf4(z * math.sqrt(T_NU / (T_NU - 2.0))), 0.02, 0.98)


def arrow(x, th=SENS_TH):
    return "▲" if x > th else ("▼" if x < -th else "•")


def fmt_usd(x):
    return f"${x/1e6:.1f}M" if abs(x) >= 1e6 else f"${x/1e3:.0f}k"


# ════════════════════════════ SENSORES ═════════════════════════════════
def build_sensors(md, der, zone=(0.0, "")):
    tot = FLOW["buy"] + FLOW["sell"]
    flujo = (FLOW["buy"] - FLOW["sell"]) / tot if tot > 0 else 0.0
    wt = FLOW["wb"] + FLOW["ws"]
    ball = ((FLOW["wb"] - FLOW["ws"]) / wt) * min(1.0, wt / (WHALE_BTC * 4)) if wt > 0 else 0.0
    ch = md["ch"]
    s = {
        "mom": {"v": clip((md["mom5"] + md["mom15"]) / 4, -1, 1), "n": "Momentum",
                "d": "Impulso de los últimos 5 y 15 min"},
        "ema": {"v": md["ema_s"], "n": "EMA 9/21/50",
                "d": "Alineadas al alza" if md["ema_s"] >= 1 else "Alineadas a la baja" if md["ema_s"] <= -1 else "Cruzadas (sin alineación)"},
        "mayor": {"v": md["mayor"], "n": "Tendencia mayor",
                  "d": " · ".join(f"{k} {v:+.2f}%" for k, v in ch.items()) or "sin datos"},
        "delta": {"v": clip(md["delta"] * 2, -1, 1), "n": "Delta 5 min",
                  "d": f"{md['buy_pct']:.0f}% compras agresivas"},
        "libro": {"v": clip(md["book"], -1, 1), "n": "Libro de órdenes",
                  "d": "Más compradores cerca del precio" if md["book"] > 0 else "Más vendedores cerca del precio"},
        "ballenas": {"v": clip(ball, -1, 1), "n": "Ballenas",
                     "d": f"{FLOW['nw']} grandes · compran {FLOW['wb']:.1f} BTC · venden {FLOW['ws']:.1f} BTC"},
        "flujo": {"v": clip(flujo * 4, -1, 1), "n": "Flujo de la ronda",
                  "d": f"Compras {fmt_usd(FLOW['buy'])} · ventas {fmt_usd(FLOW['sell'])}" if tot > 0 else "Arrancando…"},
        "derivados": {"v": der["s"], "n": "Derivados",
                      "d": (f"Compra/venta futuros {der['bsr']:.2f} · OI {der['oi_ch']:+.2f}% · funding {der['funding']:.3f}%"
                            if der["ok"] else "sin datos")},
    }
    s["zonas"] = {"v": zone[0], "n": "Zonas (pisos/techos)", "d": zone[1]}
    # Flujo de compras = delta + flujo de la ronda + ballenas en UN solo voto
    fc = 0.40 * s["flujo"]["v"] + 0.35 * s["delta"]["v"] + 0.25 * s["ballenas"]["v"]
    raw_flujo = s.pop("flujo")
    out = {
        "mom": s["mom"], "ema": s["ema"],
        "flujo": {"v": clip(fc, -1, 1), "n": "Flujo de compras", "d": raw_flujo["d"] + " · delta y ballenas incluidos"},
        "derivados": s["derivados"], "zonas": s["zonas"],
    }
    for k in ("delta", "ballenas", "mayor", "libro"):
        x = dict(s[k])
        x["n"] += " · solo info"
        x["info"] = True
        out[k] = x
    s = out
    scoreB = sum(WB[k] * s[k]["v"] for k in WB)
    return s, clip(scoreB, -1, 1)


def consensus(s, side):
    """Solo cuentan los 5 sensores que votan (VOTE)."""
    up = side == "SI"
    vs = [s[k] for k in VOTE if k in s]
    fav = sum(1 for x in vs if (x["v"] > SENS_TH if up else x["v"] < -SENS_TH))
    con = sum(1 for x in vs if (x["v"] < -SENS_TH if up else x["v"] > SENS_TH))
    return fav, con


def kalshi_clean(tk, t, mid, price, sigma):
    """Ronda limpia = el precio de Kalshi no ha dado saltos raros (sin que BTC se mueva) en los últimos 90 s."""
    h = KH.setdefault(tk, {"prev": None, "flag": None})
    if h["prev"] is not None:
        pm, pp = h["prev"]
        if abs(mid - pm) >= SPOOF_JUMP and abs(price - pp) < 0.5 * sigma:
            h["flag"] = t
    h["prev"] = (mid, price)
    return h["flag"] is None or (t - h["flag"]).total_seconds() > 90


# ════════════════════════════ CICLO PRINCIPAL ══════════════════════════
def kelly_stake(st, p_side, q):
    """Monto a usar de la cuenta de la B: ¼ de Kelly, máximo 5 % del saldo."""
    c = q + fee(q)
    if c >= 1.0:
        return 0.0
    f = KELLY_FRAC * max(0.0, (p_side - c) / (1.0 - c))
    return min(f, MAX_RISK) * st["acct"]


def open_trade(p, key, side, px, pm, ev, price, left, t, t_close, strike, s, fav, con, strat, stake=STAKE_USD, st=None):
    n = int(stake // (px + fee(px)))
    if n < 1:
        return False
    cost = round(n * px + fee_order(n, px), 2)
    if strat == "B" and st is not None:
        if cost > st["acct"]:
            return False
        st["acct"] = round(st["acct"] - cost, 2)
    p[key] = {"t": t.isoformat(), "side": side, "px": px, "n": n, "cost": cost, "pm": round(pm, 4),
              "ev": round(ev, 4), "price": price, "left": round(left, 2), "fav": fav, "con": con}
    up = side == "SI"
    myp = pm if up else 1 - pm
    head = {"B": "⭐ B V3.1 · TODO A FAVOR", "C": "🅲 C V3.1 · VENTAJA GRANDE"}.get(strat, "🅰️ A")
    lines = [f"🧪 PRUEBA · BTC 15 min · {head}",
             ("🟢 Compra SÍ (sube)" if up else "🔴 Compra NO (baja)") +
             f" — BTC {'arriba' if up else 'abajo'} de ${strike:,.2f} a las {hhmm(t_close)}",
             f"Precio: {px:.2f} · Mi probabilidad: {myp * 100:.0f}% · Ventaja: +{ev * 100:.1f}¢",
             f"BTC ahora: ${price:,.2f} · faltan {left:.1f} min",
             f"Sensores a favor: {fav}/{len(VOTE)} · en contra: {con}"]
    if strat == "B":
        lines.append(" ".join(f"{s[k]['n'].split()[0]} {arrow(s[k]['v'])}" for k in VOTE))
    lines.append(f"Contratos: {n} (${cost:.2f} con comisión)" +
                 (f" · saldo cuenta ${st['acct']:.2f}" if strat == "B" and st is not None else ""))
    tg("\n".join(lines), strat)
    return True


def step(st):
    m = kalshi_current_market()
    if not m:
        LIVE.clear()
        LIVE.update({"status": "Sin ronda abierta en Kalshi", "t": now_utc().isoformat()})
        return
    tk = m["ticker"]
    t = now_utc()
    t_close = parse_ts(m["close_time"])
    t_open = parse_ts(m.get("open_time")) or (t_close - dt.timedelta(minutes=15))
    left = (t_close - t).total_seconds() / 60.0
    if t < t_open:
        return

    p = st["pend"].setdefault(tk, {"close": m["close_time"], "strike": None, "src": "", "snap": None,
                                    "trade": None, "tradeB": None, "tradeC": None, "rows": []})
    p.setdefault("tradeC", None)
    if p["strike"] is None:
        k = fnum(m.get("floor_strike"))
        if k is not None and k > 0:
            p["strike"], p["src"] = k, "Kalshi"
        else:
            try:
                p["strike"], p["src"] = open_price_at(t_open), "Binance (apertura)"
            except Exception as e:
                print("Sin precio objetivo todavía:", e)
                return
    strike = p["strike"]

    # Precios SOLO del libro de órdenes (el listado de /markets llega atrasado). Del listado solo se usa
    # el ticker, la hora de cierre y el precio objetivo.
    try:
        bk = book_read(tk)
    except Exception as e:
        print("No pude leer el libro de órdenes:", e)
        return
    ya, yb, na_ = bk["ya"], bk["yb"], bk["na"]
    if not ya or not na_:
        LIVE_NOTE["C"] = "libro sin vendedores de un lado"
        return
    idx, srcs = index_price()
    price = srcs.get("Coinbase", idx)                    # la A sigue usando Coinbase, como en la V1
    md = market_data(price)
    try:
        update_flow(tk)
    except Exception as e:
        print("Operaciones de Binance no disponibles:", e)
    der = derivs()
    sigma = md["sigma"]
    lv = levels(idx, sigma)
    sens, scoreB = build_sensors(md, der, zone_sensor(idx, strike, lv))
    iv = implied_vol(idx)
    # la implícita suele venir más alta que la de 1 min: se limita a 2× la realizada
    sigmaB = md["sigma2"] if not iv else (1 - IV_W) * md["sigma2"] + IV_W * min(iv["sigma"], 2 * md["sigma2"])
    pmA = model_prob(price, strike, left, sigma, md["scoreA"])
    pmB = model_prob_t(idx, strike, left, sigmaB, scoreB)
    mkt = (ya + yb) / 2.0 if yb else ya
    spread = (ya - yb) if yb else 0.0
    z = (idx - strike) / (sigmaB * math.sqrt(max(left, 0.25)))
    band = sigmaB * math.sqrt(max(left, 0.25))
    final = idx + DRIFT_K * scoreB * band
    clean = kalshi_clean(tk, t, mkt, idx, sigma)
    try:
        CANDLES[:] = chart_candles()
    except Exception as e:
        print("Velas para la gráfica no disponibles:", e)

    evA_y, evA_n = pmA - ya - fee(ya), (1.0 - pmA) - na_ - fee(na_)
    evB_y, evB_n = evA_y, evA_n

    # ── Estrategia C (DINERO REAL): por qué entra o no ──
    day_roll(st, t)
    if time.time() - st.get("bal_t", 0) > 60:
        try:
            real_balance(st)
        except Exception as e:
            print("No pude leer el saldo de Kalshi:", e)
    sideB = "SI" if evA_y >= evA_n else "NO"
    evB = max(evA_y, evA_n)
    pxB = ya if sideB == "SI" else na_
    fav, con = consensus(sens, sideB)
    stakeB = round(min(RISK_PCT * st.get("bal", 0.0), MAX_STAKE), 2)
    block = []
    if os.path.exists(F_STOP):
        block.append("DETENER.txt existe (paro de emergencia)")
    if st.get("paused"):
        block.append(st["paused"])
    if evB < C_MIN_EDGE:
        block.append(f"ventaja {evB * 100:.1f}¢ (necesita {C_MIN_EDGE * 100:.0f}¢)")
    if not (C_PX_MIN <= pxB <= C_PX_MAX):
        block.append(f"precio {pxB:.2f} fuera de {C_PX_MIN:.2f}–{C_PX_MAX:.2f}")
    if fav < C_MIN_AGREE:
        block.append(f"sensores {fav}/{len(VOTE)} a favor (necesita {C_MIN_AGREE})")
    if spread > MAX_SPREAD:
        block.append(f"diferencial {spread * 100:.0f}¢")
    if not (MIN_LEFT <= left <= MAX_LEFT):
        block.append(f"faltan {left:.1f} min (entra de {MIN_LEFT:.0f} a {MAX_LEFT:.0f})")
    if stakeB < MIN_STAKE:
        block.append(f"saldo insuficiente (${st.get('bal', 0):.2f})")

    LIVE.clear()
    LIVE.update({"status": "En vivo", "t": t.isoformat(), "ticker": tk, "close": m["close_time"],
                 "open": t_open.isoformat(), "strike": strike, "src": p["src"], "price": idx, "srcs": srcs,
                 "pm": pmA, "pmB": pmB, "mkt": mkt, "ya": ya, "yb": yb, "na": na_, "spread": spread,
                 "ev_y": evA_y, "ev_n": evA_n, "evB_y": evB_y, "evB_n": evB_n,
                 "z": z, "band": band, "final": final, "clean": clean, "sigma": sigmaB, "sigmaA": sigma,
                 "iv": iv, "acct": st.get("bal", 0.0), "acct0": st.get("day0", 0.0), "stakeB": stakeB, "tradeC": p["tradeC"],
                 "mode": MODE, "paused": st.get("paused", ""), "noteC": LIVE_NOTE["C"], "dayPnl": st.get("day_pnl", 0.0), "streak": st.get("streak", 0),
                 "sens": sens, "scoreA": clip(md["scoreA"], -1, 1), "scoreB": scoreB,
                 "sideB": sideB, "fav": fav, "con": con, "block": block,
                 "der": der, "ch": md["ch"], "trade": p["trade"], "tradeB": p["tradeB"],
                 "lv": lv, "ns": len(VOTE), "minAgree": C_MIN_AGREE,
                 "min_edge": MIN_EDGE, "win": [MIN_LEFT, MAX_LEFT]})

    # ── datos de cada minuto (para entrenar) ──
    minute = int(left)
    if not p["rows"] or p["rows"][-1]["faltan_min"] != minute:
        row = {"ticker": tk, "hora_mx": hhmm(t), "faltan_min": minute, "objetivo": strike, "btc_indice": round(idx, 2),
               "btc_coinbase": round(price, 2), "sigma": round(sigma, 2), "sigma_b": round(sigmaB, 2),
               "dvol": iv["dvol"] if iv else "", "z": round(z, 3), "si_compra": ya,
               "si_venta": yb, "no_compra": na_, "prob_a": round(pmA, 4), "prob_b": round(pmB, 4),
               "limpia": int(clean), "funding": round(der["funding"], 4), "oi_cambio": round(der["oi_ch"], 3),
               "flujo_compras": round(FLOW["buy"]), "flujo_ventas": round(FLOW["sell"]),
               "ballenas_compra": round(FLOW["wb"], 2), "ballenas_venta": round(FLOW["ws"], 2)}
        for k2, x in sens.items():
            row["s_" + k2] = round(x["v"], 3)
        p["rows"].append(row)

    if p["snap"] is None and left <= SNAP_AT:
        p["snap"] = {"t": t.isoformat(), "left": round(left, 2), "price": price, "pm": round(pmA, 4),
                     "pmB": round(pmB, 4), "mkt": round(mkt, 4), "score": round(md["scoreA"], 3)}

    # ── Estrategia A (igual que la V1) ──
    if p["trade"] is None and MIN_LEFT <= left <= MAX_LEFT and spread <= MAX_SPREAD:
        side, px, ev = None, None, None
        if evA_y >= MIN_EDGE and evA_y >= evA_n:
            side, px, ev = "SI", ya, evA_y
        elif evA_n >= MIN_EDGE:
            side, px, ev = "NO", na_, evA_n
        if side:
            fA, cA = consensus(sens, side)
            open_trade(p, "trade", side, px, pmA, ev, price, left, t, t_close, strike, sens, fA, cA, "A")

    # ── Estrategia C con DINERO REAL ──
    LIVE_NOTE["C"] = ""
    go = p["tradeC"] is None and not block and p.get("triesC", 0) < MAX_TRIES
    if go:
        # 1) Vuelve a leer el libro justo antes de comprar: los sensores tardan segundos y el precio se mueve.
        try:
            lv = book_ask(tk, sideB)
        except Exception as e:
            lv, go = [], False
            print("No pude leer el libro de órdenes:", e)
        p_side = pmA if sideB == "SI" else 1.0 - pmA
        ask = lv[0][0] if lv else None
        ev_real = p_side - ask - fee(ask) if ask is not None else -1.0
        if go and (ask is None or ev_real < C_MIN_EDGE or not (C_PX_MIN <= ask <= C_PX_MAX)):
            go = False
            LIVE_NOTE["C"] = (f"el libro decía {pxB:.2f} hace unos segundos; ahora {'no hay vendedores' if ask is None else f'cuesta {ask:.2f}'}"
                              f" → ventaja {ev_real * 100:.1f}¢")
            if not p.get("ghost_msg"):            # una vez por ronda (antes contaba cada ciclo de 10 s)
                p["ghost_msg"] = True
                st["ghost"] = st.get("ghost", 0) + 1
                tg(f"👻 {MODE.upper()} · señal {('SÍ' if sideB == 'SI' else 'NO')} a {pxB:.2f}, pero al ir a comprar el libro "
                   f"{'no tiene vendedores' if ask is None else f'cuesta {ask:.2f}'} (ventaja {ev_real * 100:.1f}¢). "
                   "No compro.", "C")
    if go:
        # Límite: hasta 1¢ arriba del mejor precio del libro, pero nunca abajo de él (no se llenaría)
        # y sin aceptar menos de los 10¢ de ventaja.
        lim = min(0.99, math.ceil(round((ask + REAL_SLIP) * 100, 6)) / 100.0)
        while round(lim - 0.01, 2) >= ask - 1e-9 and p_side - lim - fee(lim) < C_MIN_EDGE:
            lim = round(lim - 0.01, 2)
        avail = sum(c for a, c in lv if a <= lim + 1e-9)
        n = int(min(stakeB // (lim + fee(lim)), avail))
        if p_side - lim - fee(lim) < C_MIN_EDGE or n < 1:
            go = False                              # no se gasta un intento si no se puede mandar la orden
            LIVE_NOTE["C"] = (f"con límite {lim:.2f} la ventaja queda en {(p_side - lim - fee(lim)) * 100:.1f}¢"
                              if n >= 1 else f"no alcanza para 1 contrato a {lim:.2f}")
    if go:
        p["triesC"] = p.get("triesC", 0) + 1
        st["real_sig"] = st.get("real_sig", 0) + 1
        idx = m.get("exchange_index")
        idx = 2 if idx in (None, "") else int(idx)
        need = n * (lim + fee(lim)) + 0.05
        if n >= 1 and st.get("shards") and st["shards"].get(str(idx), 0.0) < need:
            try:
                fund_shard(st, idx, need)
            except Exception as e:
                tg(f"⚠️ {MODE.upper()} · no pude pasar saldo al exchange {idx}: {str(e)[:200]}\n"
                   "Hazlo una vez a mano: kalshi.com/account/exchange-indexes → Transfer.", "C")
        if n >= 1:
            try:
                r = buy_real(tk, sideB, lim, n)
            except Exception as e:
                r = None
                err = str(e)
                if "insufficient" in err or "HTTP 400" in err or "HTTP 404" in err:
                    p["triesC"] -= 1                # Kalshi la rechazó: no se compró nada, puede reintentar
                    try:
                        real_balance(st)
                        fund_shard(st, idx, need)
                    except Exception as e2:
                        print("No pude pasar saldo:", e2)
                    p["errsC"] = p.get("errsC", 0) + 1
                    if p["errsC"] >= 3:
                        p["triesC"] = MAX_TRIES
                    tg(f"⚠️ {MODE.upper()} · Kalshi rechazó la orden (no se compró nada): {err[:220]}", "C")
                else:
                    p["triesC"] = MAX_TRIES         # no reintenta: no se sabe si la orden entró
                    tg(f"⚠️ {MODE.upper()} · la orden falló o no hubo respuesta: {err[:250]}\n"
                       "Revisa en Kalshi si quedó una posición abierta en esta ronda.", "C")
            if r and r["fill"] > 0:
                avg = round((r["cost"] - r["fees"]) / r["fill"], 4)
                p["tradeC"] = {"t": t.isoformat(), "side": sideB, "px": avg, "n": r["fill"], "cost": r["cost"],
                               "pm": round(pmA, 4), "ev": round(evB, 4), "price": price, "left": round(left, 2),
                               "fav": fav, "con": con, "id": r["id"]}
                up = sideB == "SI"
                tg("\n".join([
                    f"💵 {MODE.upper()} · BTC 15 min · C V3.1",
                    ("🟢 Compré SÍ (sube)" if up else "🔴 Compré NO (baja)") +
                    f" — BTC {'arriba' if up else 'abajo'} de ${strike:,.2f} a las {hhmm(t_close)}",
                    f"Llenó {r['fill']} de {n} contratos · promedio {avg:.2f} · costo ${r['cost']:.2f} (comisión ${r['fees']:.2f})",
                    f"Mi probabilidad: {(pmA if up else 1 - pmA) * 100:.0f}% · ventaja +{evB * 100:.1f}¢ · sensores {fav}/{len(VOTE)}",
                    f"BTC ${price:,.2f} · faltan {left:.1f} min · saldo antes ${st.get('bal', 0):.2f}"]), "C")
                try:
                    real_balance(st)
                except Exception:
                    pass
            elif r is not None:
                st["nofill"] = st.get("nofill", 0) + 1
                tg(f"↩️ {MODE.upper()} · no se llenó la orden ({sideB} a ≤{lim:.2f}, {n} contratos; el libro "
                   f"mostraba {ask:.2f} con {avail:.0f} disponibles). Intento {p['triesC']}/{MAX_TRIES}.", "C")

    LIVE["trade"], LIVE["tradeB"], LIVE["tradeC"], LIVE["acct"] = p["trade"], None, p["tradeC"], st.get("bal", 0.0)
    save_state(st)


def close_trade(st, tk, o, y, strike, tc, strat):
    win = (o["side"] == "SI" and y == 1.0) or (o["side"] == "NO" and y == 0.0)
    pnl = (o["n"] * 1.0 if win else 0.0) - o["cost"]
    sfx = "" if strat == "A" else strat
    if strat == "B":
        if win:
            st["acct"] = round(st["acct"] + o["n"] * 1.0, 2)
        st["acct_peak"] = max(st["acct_peak"], st["acct"])
        st["acct_mdd"] = max(st["acct_mdd"], st["acct_peak"] - st["acct"])
        side_k = "B_" + o["side"]
        st.setdefault(side_k, [0, 0, 0.0])
        st[side_k][0] += 1
        st[side_k][1] += 1 if win else 0
        st[side_k][2] = round(st[side_k][2] + pnl, 2)
    if strat == "C":
        day_roll(st, now_utc())
        st["day_pnl"] = round(st.get("day_pnl", 0.0) + pnl, 2)
        st["streak"] = 0 if win else st.get("streak", 0) + 1
        try:
            real_balance(st)
        except Exception as e:
            print("No pude leer el saldo de Kalshi:", e)
        if not st.get("paused"):
            d0 = st.get("day0") or st.get("bal", 0.0)
            if d0 and st["day_pnl"] <= -DAY_MAX_LOSS_PCT * d0:
                st["paused"] = f"freno diario: perdió ${-st['day_pnl']:.2f} hoy ({DAY_MAX_LOSS_PCT * 100:.0f}% de ${d0:.2f})"
            elif st["streak"] >= MAX_STREAK:
                st["paused"] = f"freno diario: {st['streak']} pérdidas seguidas"
            if st.get("paused"):
                tg(f"🛑 {MODE.upper()} · bot en pausa → {st['paused']}. Vuelve mañana a las 00:00 (o /reanudar).", "C")
    st["n" + sfx] += 1
    st["w" + sfx] += 1 if win else 0
    st["pnl" + sfx] += pnl
    st["cost" + sfx] += o["cost"]
    append_csv(F_OPS, {"ticker": tk, "hora_mx": hhmm(parse_ts(o["t"])), "estrategia": strat, "lado": o["side"],
                       "precio": o["px"], "contratos": o["n"], "costo": o["cost"], "prob_modelo": o["pm"],
                       "ventaja": o["ev"], "btc_entrada": o["price"], "objetivo": strike,
                       "sensores_a_favor": o.get("fav", ""), "resultado": "yes" if y else "no", "gano": int(win),
                       "pnl": round(pnl, 2), "pnl_acum": round(st["pnl" + sfx], 2),
                       "saldo_cuenta": st.get("bal", "") if strat == "C" else "",
                       "modo": MODE if strat == "C" else "papel", "orden_id": o.get("id", "")}, OPS_FIELDS)
    n, w = st["n" + sfx], st["w" + sfx]
    lab = f"{MODE.upper()} C" if strat == "C" else f"papel {strat}"
    tg((f"✅ {lab} · GANADA +${pnl:.2f}" if win else f"❌ {lab} · PERDIDA −${abs(pnl):.2f}") +
       f"\nRonda {hhmm(tc)} · compré {o['side']} a {o['px']:.2f} · resultado: {'SUBIÓ' if y else 'BAJÓ'}"
       f"\nAcumulado {strat}: {n} ops · {w / n * 100:.0f}% ganadas · P&L ${st['pnl' + sfx]:+.2f}" +
       (f"\n💵 Saldo Kalshi: ${st.get('bal', 0):.2f} · hoy ${st.get('day_pnl', 0):+.2f}" if strat == "C" else ""), strat)


def settle(st):
    t = now_utc()
    changed = False
    for tk in list(st["pend"].keys()):
        p = st["pend"][tk]
        tc = parse_ts(p["close"])
        if t < tc + dt.timedelta(seconds=30):
            continue
        try:
            m = kalshi_market(tk)
        except Exception as e:
            print("No pude leer el resultado de", tk, e)
            continue
        res = (m.get("result") or "").lower()
        if res not in ("yes", "no"):
            if t > tc + dt.timedelta(hours=2):
                print("Sin resultado después de 2 h, lo descarto:", tk)
                del st["pend"][tk]
                KH.pop(tk, None)
                changed = True
            continue
        y = 1.0 if res == "yes" else 0.0
        final = fnum(m.get("expiration_value"))
        if p.get("snap"):
            s = p["snap"]
            bm, bk = (s["pm"] - y) ** 2, (s["mkt"] - y) ** 2
            st["bm"] += bm
            st["bk"] += bk
            st["ns"] += 1
            bmB = None
            if s.get("pmB") is not None:
                bmB = (s["pmB"] - y) ** 2
                st["bmB"] += bmB
                st["nsB"] += 1
            append_csv(F_PRED, {"ticker": tk, "hora_mx": hhmm(parse_ts(s["t"])), "faltaban_min": s["left"],
                                "objetivo": p["strike"], "fuente_objetivo": p["src"], "btc": s["price"],
                                "prob_modelo": s["pm"], "prob_mercado": s["mkt"], "score": s["score"],
                                "resultado": res, "valor_final": final, "brier_modelo": round(bm, 4),
                                "brier_mercado": round(bk, 4), "prob_modelo_b": s.get("pmB", ""),
                                "brier_modelo_b": round(bmB, 4) if bmB is not None else ""}, PRED_FIELDS)
        for r in p.get("rows", []):
            r["resultado"] = res
            r["valor_final"] = final
            append_csv(F_DATA, r, list(r.keys()))
        if p.get("trade"):
            close_trade(st, tk, p["trade"], y, p["strike"], tc, "A")
        if p.get("tradeB"):
            close_trade(st, tk, p["tradeB"], y, p["strike"], tc, "B")
        if p.get("tradeC"):
            close_trade(st, tk, p["tradeC"], y, p["strike"], tc, "C")
        del st["pend"][tk]
        KH.pop(tk, None)
        changed = True
    if changed:
        save_state(st)


def summary(st, force=False):
    t = time.time()
    if not force and t - st.get("last_sum", 0.0) < SUMMARY_EVERY_H * 3600:
        return
    st["last_sum"] = t
    save_state(st)
    if st["ns"] == 0 and st["n"] == 0 and st["nC"] == 0:
        return
    lines = [f"📊 RESUMEN · SD Kalshi BTC 15M · C V3.1 · {MODE.upper()}"]
    for lab, sfx in (("C 💵", "C"), ("A (papel)", "")):
        n = st["n" + sfx]
        if n:
            c = st["cost" + sfx]
            lines.append(f"{lab}: {n} ops · {st['w' + sfx] / n * 100:.0f}% ganadas · P&L ${st['pnl' + sfx]:+.2f}"
                         f" (ROI {st['pnl' + sfx] / c * 100 if c else 0:+.1f}%)")
        else:
            lines.append(f"{lab}: sin operaciones todavía")
    lines.append(f"💵 Saldo Kalshi ${st.get('bal', 0):.2f} · hoy ${st.get('day_pnl', 0):+.2f}" +
                 (f" · ⏸️ {st['paused']}" if st.get("paused") else ""))
    if st["ns"] > 0:
        bk = st["bk"] / st["ns"]
        lines.append(f"Brier mercado {bk:.4f} · modelo {st['bm'] / st['ns']:.4f} (más bajo = mejor)")
    tg("\n".join(lines))


# ════════════════════════════ PÁGINA WEB ═══════════════════════════════
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def api_payload():
    st = STATE
    ops = read_csv(F_OPS)
    for o in ops:
        o["estrategia"] = o.get("estrategia") or "A"
    curves = {"A": [], "B": [], "C": []}
    for o in ops:
        curves.setdefault(o["estrategia"], []).append(fnum(o.get("pnl_acum")) or 0.0)
    keys = ("n", "w", "pnl", "cost", "ns", "bm", "bk", "nB", "wB", "pnlB", "costB", "bmB", "nsB",
            "nC", "wC", "pnlC", "costC", "bal", "day0", "day_pnl", "streak", "paused")
    return {"now": now_utc().isoformat(), "live": LIVE, "msgs": list(MSGS),
            "stats": {k: st.get(k, 0) for k in keys}, "ops": ops[-500:][::-1],
            "preds": read_csv(F_PRED)[-40:][::-1], "curves": curves, "candles": CANDLES,
            "ticks": list(TICKS)[-60:], "cfg": {"stake": STAKE_USD, "mode": MODE}}


class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            if self.path.startswith("/api/px"):
                body = json.dumps({"ticks": list(TICKS)[-60:]}).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            elif self.path.startswith("/api"):
                body = json.dumps(api_payload(), ensure_ascii=False).encode("utf-8")
                ctype = "application/json; charset=utf-8"
            else:
                body = PAGE.encode("utf-8")
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            print("Página web:", e)

    def log_message(self, *a):
        pass


def start_web():
    try:
        srv = ThreadingHTTPServer(("0.0.0.0", WEB_PORT), Web)
    except OSError as e:
        print(f"No pude abrir el puerto {WEB_PORT}: {e}")
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"🌐 Panel en http://localhost:{WEB_PORT}")


def main():
    migrate_csv(F_OPS, OPS_FIELDS, {"estrategia": "A"})
    migrate_csv(F_PRED, PRED_FIELDS, {})
    st = load_state()
    STATE.clear()
    STATE.update(st)
    st = STATE
    threading.Thread(target=price_loop, daemon=True).start()
    if WEB_ON:
        start_web()
    if "--resumen" in sys.argv:
        summary(st, force=True)
        return
    if not TG_TOKEN or not TG_CHAT:
        print("⚠️ Telegram NO está configurado: abre kalshi_config.json con el Bloc de notas, "
              "pon tu token y Chat ID entre las comillas, guarda y vuelve a correr el bot.")
    else:
        print(f"Telegram configurado · chat {TG_CHAT} · token …{TG_TOKEN[-4:]}")
    try:
        load_key()
        b = real_balance(st)
    except FileNotFoundError:
        print(f"❌ No encuentro la llave privada '{RC.get('KEY_FILE')}'. Ponla en esta carpeta y revisa KEY_FILE en kalshi_real.json.")
        return
    except Exception as e:
        print(f"❌ Kalshi no aceptó la conexión ({MODE}): {e}\n"
              "Revisa KEY_ID, que la llave sea de la misma cuenta y que MODO coincida (demo/real).")
        return
    day_roll(st, now_utc())
    if not st.get("day0"):
        st["day0"] = b
    save_state(st)
    print(f"✅ Conectado a Kalshi {MODE.upper()} · saldo ${b:.2f} · por exchange: {st.get('shards') or 'sin desglose'}")
    if st.get("shards") and st["shards"].get("2", 0.0) < 1.0:
        try:
            fund_shard(st, 2, b)
        except Exception as e:
            tg(f"⚠️ {MODE.upper()} · no pude pasar saldo al exchange 2: {str(e)[:200]}\n"
               "Hazlo una vez a mano: kalshi.com/account/exchange-indexes → Transfer.", "C")
    tg(f"💵 SD Kalshi BTC 15M · C V3.1 conectado · {MODE.upper()} {'(DINERO REAL)' if MODE == 'real' else '(cuenta demo)'}\n"
       f"Saldo ${b:.2f} · {RISK_PCT * 100:.0f}% por operación (tope ${MAX_STAKE:.0f}) · "
       f"freno −{DAY_MAX_LOSS_PCT * 100:.0f}%/día o {MAX_STREAK} pérdidas seguidas\n"
       f"Comandos: /pausa · /reanudar · /estado · página :{WEB_PORT}")
    errs = 0
    while True:
        try:
            tg_commands(st)
            step(st)
            settle(st)
            summary(st)
            errs = 0
        except KeyboardInterrupt:
            raise
        except Exception as e:
            errs += 1
            print(f"[{hhmm(now_utc())}] Error ({errs}):", e)
            if errs == 30:
                tg(f"⚠️ El bot lleva varios errores seguidos: {str(e)[:200]}")
        time.sleep(POLL_SEC)


# ════════════════════════════ HTML DEL PANEL ═══════════════════════════
PAGE = r'''<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>SD Kalshi BTC 15M · C V3.1 · Real</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;700&display=swap" rel="stylesheet">
<style>
:root{color-scheme:dark;--bg:#141517;--panel:#1c1d20;--panel2:#222428;--line:#2c2e33;--ink:#ecedef;--dim:#9a9ca3;--acc:#ff4f00;--btc:#f7931a;--up:#2fd47e;--dn:#ff4d5e}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Geist,system-ui,sans-serif;overflow-x:clip}
main{max-width:1240px;margin:0 auto;padding:0 16px 48px}
h2{font-size:20px;font-weight:500;margin:0 0 14px}
.scroll{overflow-x:auto}
.up{color:var(--up)}.dn{color:var(--dn)}.dim{color:var(--dim)}.or{color:var(--acc)}
.lab{font-size:14px;color:var(--dim)}
.fig{background:var(--panel);border-radius:10px;padding:12px 14px}
.fig b{display:block;font-size:22px;font-weight:500;font-variant-numeric:tabular-nums}
.fig small{display:block;font-size:13px;color:var(--dim)}
.figs{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-top:16px}
html{scroll-padding-top:20px}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
@media(max-width:600px){table{font-size:13px}.stack thead{display:none}.stack tr{display:grid;padding-block:10px}.stack td{display:flow-root;border:0;padding:3px 0;padding-inline-start:8em;text-align:start}.stack td::before{content:attr(data-l);float:inline-start;width:7.5em;margin-inline-start:-8em;color:var(--dim)}.stack td:empty{display:none}}
</style>
<script>new MutationObserver(()=>{for(const c of document.querySelectorAll('.stack td:not([data-l])')){let i=0,p=c;while(p=p.previousElementSibling)i+=p.colSpan;c.dataset.l=c.closest('table').rows[0].cells[i]?.textContent||''}}).observe(document,{childList:true,subtree:true})</script>
</head>
<body>
<style>
header{background:#e9eaec;color:#111;padding:12px 0}
header>div{max-width:1240px;margin:0 auto;padding:0 16px;display:flex;flex-wrap:wrap;gap:8px 16px;align-items:center}
header b{font-size:20px;font-weight:700}
.pill{background:#111;color:#fff;border-radius:99px;padding:3px 12px;font-size:13px;white-space:nowrap}
.live{display:inline-flex;align-items:center;gap:7px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--up);box-shadow:0 0 0 0 rgba(47,212,126,.6);animation:pulse 1.8s infinite}
.dot.off{background:var(--dn);animation:none}
@keyframes pulse{70%{box-shadow:0 0 0 8px rgba(47,212,126,0)}100%{box-shadow:0 0 0 0 rgba(47,212,126,0)}}
#clock{margin-inline-start:auto;font-variant-numeric:tabular-nums}
nav{background:#e9eaec;border-top:1px solid #d3d5d9}
nav div{max-width:1240px;margin:0 auto;padding:6px 16px;display:flex;gap:18px;overflow-x:auto}
nav a{color:#333;text-decoration:none;font-size:14px;white-space:nowrap;padding:4px 0}
nav a:hover{color:var(--acc)}
</style>
<header><div><b>SD Kalshi · BTC 15 min</b><span class="pill" id="modep" style="background:#5a1d1d;color:#ffb4b4">C V3.1 · compra de verdad</span><span class="pill live"><i class="dot" id="dot"></i><span id="st">Conectando…</span></span><span id="clock"></span></div></header>
<nav><div><a href="#ronda">Ronda</a><a href="#grafica">Gráfica</a><a href="#sensores">Sensores</a><a href="#ab">A contra B</a><a href="#operaciones">Operaciones</a><a href="#predicciones">Predicciones</a><a href="#mensajes">Mensajes</a></div></nav>

<main>
<style>
.inst{padding:24px 0 6px}
.read{display:flex;flex-wrap:wrap;gap:8px 32px;align-items:baseline}
.big{font-size:clamp(38px,7.5vw,60px);font-weight:700;line-height:1.05;font-variant-numeric:tabular-nums}
.scale{position:relative;height:96px;margin:24px 14px 6px}
.track{position:absolute;inset:46px 0 auto;height:14px;border-radius:7px;background:linear-gradient(90deg,var(--dn),#3a3c42 50%,var(--up))}
.tick{position:absolute;top:64px;font-size:12px;color:var(--dim);transform:translateX(-50%)}
.ptr{position:absolute;width:0;transform:translateX(-50%);transition:left .6s}
.ptr i{display:block;width:4px;margin-inline-start:-2px;border-radius:2px}
.ptr span{position:absolute;left:8px;white-space:nowrap;font-size:13px}
.ptr.r span{left:auto;right:8px}
#pk{top:24px}#pk i{height:48px;background:#fff}#pk span{top:-2px}
#pa{top:12px}#pa i{height:60px;background:#7d8089}#pa span{top:-4px;color:#b9bcc4}
#pb{top:0}#pb i{height:72px;background:var(--acc)}#pb span{top:-4px;color:var(--acc)}
@media(max-width:600px){.tick:nth-child(even){display:none}}
.prog{display:flex;align-items:center;gap:12px;margin-top:12px;font-size:13px;color:var(--dim)}
.prog div{flex:1;height:6px;background:var(--panel2);border-radius:3px;overflow:hidden}
.prog i{display:block;height:100%;width:0;background:var(--btc);transition:width 1s linear}
</style>
<section class="inst" id="ronda">
  <div class="read">
    <div><div class="lab">Modelo B: probabilidad de que SUBA</div><div class="big or" id="vpb">–</div></div>
    <div><div class="lab">Modelo A</div><div class="big" id="vpa" style="color:#b9bcc4">–</div></div>
    <div><div class="lab">Mercado (Sí)</div><div class="big" id="vmk">–</div></div>
    <div><div class="lab">Cierra en</div><div class="big" id="vleft">–</div></div>
  </div>
  <div class="scale" id="scale">
    <div class="track"></div>
    <div class="ptr" id="pk" style="left:50%"><i></i><span>Mercado</span></div>
    <div class="ptr" id="pa" style="left:50%"><i></i><span>A</span></div>
    <div class="ptr" id="pb" style="left:50%"><i></i><span>B</span></div>
  </div>
  <div class="prog"><span id="pr0">–</span><div><i id="prbar"></i></div><span id="pr1">–</span></div>
</section>

<style>
.chart{margin-top:24px;background:var(--panel);border-radius:12px;padding:14px 14px 8px}
.chead{display:flex;flex-wrap:wrap;gap:6px 18px;align-items:baseline;margin-bottom:6px}
.chead b{font-size:28px;font-weight:700;font-variant-numeric:tabular-nums}
#svg{width:100%;height:420px;display:block}
@media(max-width:600px){#svg{height:320px}}
.lay{display:flex;flex-wrap:wrap;gap:8px;margin:2px 0 8px}
.lay label{display:inline-flex;align-items:center;gap:6px;background:var(--panel2);border-radius:99px;padding:5px 12px;font-size:13px;cursor:pointer;min-height:32px}
.lay input{accent-color:var(--acc);width:16px;height:16px;margin:0}
.lay i{width:12px;height:12px;border-radius:3px;display:inline-block}
.zt{margin-top:14px}
</style>
<section class="chart" id="grafica">
  <div class="chead"><span class="lab">BTC-USD en vivo · velas de 1 min</span><b id="cpx">–</b><span id="cchg" class="lab"></span><span class="lab" id="crnd" style="margin-inline-start:auto"></span></div>
  <div class="lay" id="lay">
    <label><input type="checkbox" data-k="zones" checked><i style="background:linear-gradient(90deg,#2fd47e,#ff4d5e)"></i>Pisos y techos</label>
    <label><input type="checkbox" data-k="liq" checked><i style="background:#5aa9ff"></i>Liquidez</label>
    <label><input type="checkbox" data-k="walls" checked><i style="background:#c792ea"></i>Muros del libro</label>
    <label><input type="checkbox" data-k="keys" checked><i style="background:#9a9ca3"></i>Niveles clave</label>
    <label><input type="checkbox" data-k="hvn"><i style="background:#f7931a"></i>Volumen</label>
  </div>
  <svg id="svg" role="img" aria-label="Gráfica de BTC en vivo con objetivo, pisos, techos, liquidez y banda de cierre esperada"></svg>
  <div class="zt scroll"><table><thead><tr><th>Zona</th><th>Precio</th><th>Distancia</th><th>Detalle</th></tr></thead><tbody id="tzones"></tbody></table></div>
</section>

<style>
.calls{display:grid;gap:10px;margin-top:12px}
.call{padding:12px 16px;border-radius:10px;background:var(--panel);font-size:16px;border-inline-start:4px solid var(--dim)}
.call.go{border-color:var(--acc)}
.call b.t{display:inline-block;min-width:1.6em}
</style>
<div class="figs">
  <div class="fig"><span class="lab">BTC índice</span><b id="fpx">–</b><small id="fsrcs"></small></div>
  <div class="fig"><span class="lab">Objetivo de la ronda</span><b id="fk">–</b><small id="fsrc"></small></div>
  <div class="fig"><span class="lab">Colchón</span><b id="fd">–</b><small id="fz"></small></div>
  <div class="fig"><span class="lab">Final esperado</span><b id="ffin">–</b><small id="fband"></small></div>
  <div class="fig"><span class="lab">Ronda en Kalshi</span><b id="fcl">–</b><small id="fsp"></small></div>
  <div class="fig"><span class="lab">Derivados</span><b id="fder">–</b><small id="fder2"></small></div>
</div>
<div class="calls"><div class="call" id="callA">Esperando datos del bot…</div><div class="call" id="callB"></div><div class="call" id="callC"></div></div>

<style>
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,440px),1fr));gap:28px;margin-top:34px}
.sr{display:grid;grid-template-columns:minmax(0,1fr) 3.6em;gap:4px 10px;padding:8px 0;border-bottom:1px solid var(--line)}
.sr .bar{grid-column:1/-1}
.sr small{color:var(--dim);font-size:13px;grid-column:1/-1;margin-top:-2px}
.bar{position:relative;height:10px;background:#26282d;border-radius:5px}
.bar::after{content:"";position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:var(--dim)}
.bar i{position:absolute;top:0;bottom:0;border-radius:5px;transition:all .5s}
.sr em{font-style:normal;text-align:end;font-variant-numeric:tabular-nums}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.chip{background:var(--panel);border-radius:99px;padding:4px 12px;font-size:14px;font-variant-numeric:tabular-nums}
.cons{font-size:18px;margin:4px 0 10px}
</style>
<div class="two" id="sensores">
  <section>
    <h2>Lo que dice cada sensor</h2>
    <div class="cons" id="cons">–</div>
    <div id="sens"></div>
    <div class="chips" id="chg"></div>
  </section>
  <section>
    <h2>Cómo decide</h2>
    <div class="fig" style="font-size:15px;line-height:1.6">
      <p style="margin:0 0 8px"><b style="display:inline;font-size:15px">1. Colchón.</b> Mide cuántos movimientos típicos (σ) está BTC del objetivo según el tiempo que falta. Es lo que más pesa.</p>
      <p style="margin:0 0 8px"><b style="display:inline;font-size:15px">2. Sensores.</b> 5 votan (momentum, EMA, flujo de compras, derivados y zonas) y empujan la probabilidad unos puntos. Los marcados "solo info" se muestran pero no votan.</p>
      <p style="margin:0 0 8px"><b style="display:inline;font-size:15px">3. Precio.</b> Compra solo si su probabilidad le gana al precio de Kalshi después de comisión.</p>
      <p style="margin:0 0 8px"><b style="display:inline;font-size:15px">C (dinero real)</b> es la A, pero solo con ventaja de 10¢ o más, contrato 0.30–0.80 y 3+ de 5 sensores a favor. Usa 5 % del saldo real (con tope), paga como mucho 1¢ más que el precio visto y lo que no se llena se cancela.</p>
      <p style="margin:0"><b style="display:inline;font-size:15px">Frenos</b>: pausa el resto del día si pierde 20 % del saldo del día o 5 seguidas. Paro de emergencia: archivo DETENER.txt o /pausa en Telegram.</p>
    </div>
    <div class="figs">
      <div class="fig"><span class="lab">Puntaje sensores A</span><b id="ksa">–</b></div>
      <div class="fig"><span class="lab">Puntaje sensores B</span><b id="ksb">–</b></div>
    </div>
  </section>
</div>

<style>
.abg{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:16px}
.card{background:var(--panel);border-radius:12px;padding:16px}
.card h3{margin:0 0 10px;font-size:18px;font-weight:500}
.kp{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}
.kp div{background:var(--panel2);border-radius:8px;padding:8px 10px}
.kp b{display:block;font-size:20px;font-weight:500;font-variant-numeric:tabular-nums}
.dots{display:flex;flex-wrap:wrap;gap:5px;margin-top:10px}
.dots i{width:13px;height:13px;border-radius:50%}
#curve{width:100%;height:190px;display:block;margin-top:16px;background:var(--panel);border-radius:10px}
</style>
<section style="margin-top:36px" id="ab">
  <h2>Cuenta real y estrategias</h2>
  <div class="abg">
    <div class="card"><h3>A · en papel (referencia)</h3><div class="kp" id="kA"></div><div class="dots" id="dA"></div></div>
    <div class="card" style="box-shadow:inset 0 0 0 1px var(--acc)"><h3 class="or" id="realh">💵 Cuenta Kalshi</h3><div class="kp" id="kB"></div><p class="lab" id="bside" style="margin:10px 0 0"></p></div>
    <div class="card"><h3 style="color:#5aa9ff">C · dinero real</h3><div class="kp" id="kC"></div><div class="dots" id="dC"></div></div>
  </div>
  <svg id="curve" role="img" aria-label="Curvas de P&L acumulado de A y B"></svg>
  <p class="lab" id="verd"></p>
</section>

<style>
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:14px}
th,td{text-align:start;padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--dim);font-weight:500}
.sec{margin-top:36px}
.msg{background:var(--panel);border-radius:10px;padding:10px 14px;margin-bottom:8px;white-space:pre-wrap;font-size:14px}
.msg small{display:block;color:var(--dim);margin-bottom:4px}
footer{margin-top:36px;padding-top:16px;border-top:1px solid var(--line)}
</style>
<section class="sec" id="operaciones">
  <h2>Operaciones de prueba</h2>
  <table class="stack"><thead><tr><th>Hora</th><th>Estr.</th><th>Lado</th><th>Precio</th><th>Contr.</th><th>Mi prob.</th><th>Ventaja</th><th>Sensores</th><th>Resultado</th><th>P&amp;L</th><th>Acumulado</th></tr></thead><tbody id="tops"></tbody></table>
</section>
<section class="sec" id="predicciones">
  <h2>Predicción de cada ronda</h2>
  <div class="scroll"><table><thead><tr><th>Hora</th><th>Objetivo</th><th>BTC</th><th>A</th><th>B</th><th>Mercado</th><th>Resultado</th><th>Más cerca</th></tr></thead><tbody id="tpred"></tbody></table></div>
</section>
<section class="sec" id="mensajes">
  <h2>Mensajes enviados a Telegram</h2>
  <div id="msgs"></div>
</section>
<footer class="lab">Copyright © 2026 Raymundo Abarca Gómez. Todos los derechos reservados. Simulación con datos públicos: no es asesoría financiera ni garantiza resultados.</footer>
</main>

<script>
{
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const usd = (x, d=2) => (x == null || isNaN(x)) ? '–' : '$' + Number(x).toLocaleString('es-MX', {minimumFractionDigits:d, maximumFractionDigits:d});
const pct = x => (x == null || isNaN(x)) ? '–' : Math.round(x * 100) + '%';
const sgn = x => (x >= 0 ? '+' : '−') + Math.abs(x).toFixed(2);
const hm = iso => new Date(iso).toLocaleTimeString('es-MX', {hour:'2-digit', minute:'2-digit', timeZone:'America/Mexico_City'});
const cls = v => v > 0.15 ? 'up' : v < -0.15 ? 'dn' : 'dim';
const arw = v => v > 0.15 ? '▲' : v < -0.15 ? '▼' : '•';
const fp = v => Number(v).toLocaleString('es-MX', {maximumFractionDigits: Math.abs(v) >= 1000 ? 0 : 2});
let D = null, C = [], lastOk = 0;
let LAY = {zones: true, liq: true, walls: true, keys: true, hvn: false};
try { Object.assign(LAY, JSON.parse(localStorage.getItem('sd_v3_layers') || '{}')); } catch (e) {}
document.querySelectorAll('#lay input').forEach(inp => {
  inp.checked = !!LAY[inp.dataset.k];
  inp.addEventListener('change', () => {
    LAY[inp.dataset.k] = inp.checked;
    try { localStorage.setItem('sd_v3_layers', JSON.stringify(LAY)); } catch (e) {}
    drawChart();
  });
});

const scale = $('scale');
[0,10,20,30,40,50,60,70,80,90,100].forEach(v => {
  const t = document.createElement('div'); t.className = 'tick'; t.style.left = v + '%'; t.textContent = v + '%'; scale.appendChild(t);
});

function setPtr(id, v) { const e = $(id); e.style.left = (v * 100) + '%'; e.classList.toggle('r', v > 0.8); }

function drawSensors(L) {
  const s = L.sens || {};
  $('sens').innerHTML = Object.values(s).map(x => {
    const v = x.v || 0, w = Math.abs(v) * 50, left = v >= 0 ? 50 : 50 - w, col = v >= 0 ? 'var(--up)' : 'var(--dn)';
    return `<div class="sr"${x.info ? ' style="opacity:.55"' : ''}><span>${esc(arw(v))} ${esc(x.n)}</span><em class="${cls(v)}">${sgn(v)}</em><div class="bar"><i style="left:${left}%;width:${w}%;background:${col}"></i></div><small>${esc(x.d)}</small></div>`;
  }).join('') || '<p class="dim">Esperando datos…</p>';
  if (L.sideB) {
    const up = L.sideB === 'SI';
    $('cons').innerHTML = `<b class="${L.fav >= (L.minAgree || 4) && L.con <= 1 ? 'up' : 'dim'}">${esc(L.fav)}/${esc(L.ns || 5)} a favor</b> de ${up ? 'SÍ (sube)' : 'NO (baja)'} · ${esc(L.con)} en contra`;
  }
  $('chg').innerHTML = Object.entries(L.ch || {}).map(([k, v]) => `<span class="chip">${esc(k)} <span class="${v>=0?'up':'dn'}">${esc((v>=0?'+':'−') + Math.abs(v).toFixed(2))}%</span></span>`).join('');
  $('ksa').innerHTML = L.scoreA != null ? `<span class="${cls(L.scoreA)}">${sgn(L.scoreA)}</span>` : '–';
  $('ksb').innerHTML = L.scoreB != null ? `<span class="${cls(L.scoreB)}">${sgn(L.scoreB)}</span>` : '–';
}

function drawCurve(cv) {
  const svg = $('curve'), W = svg.clientWidth || 600, H = 190, P = 16;
  const A = [0, ...(cv && cv.A || [])], B = [0, ...(cv && cv.B || [])], Cc = [0, ...(cv && cv.C || [])];
  if (A.length < 3 && B.length < 3 && Cc.length < 3) { svg.innerHTML = `<text x="${W/2}" y="${H/2}" fill="#9a9ca3" text-anchor="middle" font-size="14">Las curvas aparecen con 2 operaciones o más</text>`; return; }
  const all = [...A, ...B, ...Cc], lo = Math.min(0, ...all), hi = Math.max(0, ...all), rg = (hi - lo) || 1, nmax = Math.max(A.length, B.length, Cc.length) - 1 || 1;
  const X = i => P + i * (W - 2 * P - 60) / nmax, Y = v => H - P - (v - lo) * (H - 2 * P) / rg;
  const path = arr => arr.map((v, i) => (i ? 'L' : 'M') + X(i).toFixed(1) + ' ' + Y(v).toFixed(1)).join(' ');
  let g = `<line x1="${P}" x2="${W-P}" y1="${Y(0)}" y2="${Y(0)}" stroke="#3a3c42" stroke-dasharray="4 4"/>`;
  if (A.length > 1) g += `<path d="${path(A)}" fill="none" stroke="#b9bcc4" stroke-width="2"/><text x="${X(A.length-1)+6}" y="${Y(A[A.length-1])+4}" fill="#b9bcc4" font-size="12">A ${esc(usd(A[A.length-1]))}</text>`;
  if (B.length > 1) g += `<path d="${path(B)}" fill="none" stroke="#ff4f00" stroke-width="2.5"/><text x="${X(B.length-1)+6}" y="${Y(B[B.length-1])+4}" fill="#ff4f00" font-size="12">B ${esc(usd(B[B.length-1]))}</text>`;
  if (Cc.length > 1) g += `<path d="${path(Cc)}" fill="none" stroke="#5aa9ff" stroke-width="2"/><text x="${X(Cc.length-1)+6}" y="${Y(Cc[Cc.length-1])+4}" fill="#5aa9ff" font-size="12">C ${esc(usd(Cc[Cc.length-1]))}</text>`;
  svg.innerHTML = g;
}

// ── gráfica de velas en vivo ──────────────────────────────────────────────
function mergeTicks(ticks) {
  for (const [ts, px] of ticks || []) {
    const m = Math.floor(ts / 60) * 60, last = C[C.length - 1];
    if (!last || m > last[0]) { if (!last || m - last[0] < 600) C.push([m, last ? last[4] : px, px, px, px]); }
    else if (m === last[0]) { last[2] = Math.max(last[2], px); last[3] = Math.min(last[3], px); last[4] = px; }
  }
  if (C.length > 90) C = C.slice(-90);
}

function drawChart() {
  const svg = $('svg'), W = svg.clientWidth || 800, H = svg.clientHeight || 360;
  const L = (D && D.live) || {};
  const data = C.slice(-45);
  if (data.length < 2) { svg.innerHTML = `<text x="${W/2}" y="${H/2}" fill="#9a9ca3" text-anchor="middle" font-size="14">Cargando precio…</text>`; return; }
  const padR = 86, padT = 14, padB = 26;
  const t0 = data[0][0], tClose = L.close ? new Date(L.close).getTime() / 1000 : data[data.length-1][0] + 60;
  const t1 = Math.max(data[data.length-1][0] + 60, tClose + 45);
  let lo = Math.min(...data.map(d => d[3])), hi = Math.max(...data.map(d => d[2]));
  if (L.strike) { lo = Math.min(lo, L.strike); hi = Math.max(hi, L.strike); }
  if (L.final && L.band) { lo = Math.min(lo, L.final - L.band); hi = Math.max(hi, L.final + L.band); }
  const LV = L.lv || {}, pNow = data[data.length - 1][4], near = pNow * 0.004;
  for (const z of (LAY.zones ? LV.zones || [] : [])) if (Math.abs(z.mid - pNow) < near) { lo = Math.min(lo, z.lo); hi = Math.max(hi, z.hi); }
  const pad = (hi - lo) * 0.06 || 10; lo -= pad; hi += pad;
  const X = t => (t - t0) / (t1 - t0) * (W - padR - 4) + 4;
  const Y = v => padT + (hi - v) / (hi - lo) * (H - padT - padB);
  const cw = Math.max(2, (X(t0 + 60) - X(t0)) * 0.62);
  let g = '';
  const raw = (hi - lo) / 5, mag = Math.pow(10, Math.floor(Math.log10(raw))), step = [1,2,5,10].map(m => m * mag).find(s => s >= raw) || raw;
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step)
    g += `<line x1="0" x2="${W - padR}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2c2e33"/><text x="${W - padR + 6}" y="${Y(v) + 4}" fill="#9a9ca3" font-size="11">${esc(Math.round(v).toLocaleString('es-MX'))}</text>`;
  if (L.open && L.close) {
    const xo = X(new Date(L.open).getTime() / 1000), xc = X(tClose);
    g += `<rect x="${Math.max(0, xo)}" y="${padT}" width="${Math.max(0, xc - Math.max(0, xo))}" height="${H - padT - padB}" fill="#f7931a" opacity=".06"/>`;
    g += `<line x1="${xc}" x2="${xc}" y1="${padT}" y2="${H - padB}" stroke="#f7931a" stroke-dasharray="3 4"/><text x="${xc}" y="${H - 8}" fill="#f7931a" font-size="11" text-anchor="middle">Cierre ${esc(hm(L.close))}</text>`;
    if (xo > 0) g += `<text x="${xo + 4}" y="${H - 8}" fill="#9a9ca3" font-size="11">Inicio ${esc(hm(L.open))}</text>`;
    if (L.final && L.band) {
      g += `<rect x="${xc - 7}" y="${Y(L.final + L.band)}" width="14" height="${Y(L.final - L.band) - Y(L.final + L.band)}" rx="5" fill="#ff4f00" opacity=".25"/><circle cx="${xc}" cy="${Y(L.final)}" r="5" fill="#ff4f00"/>`;
    }
  }
  const inR = p => p >= lo && p <= hi, xr = W - padR;
  if (LAY.hvn) for (const z of LV.hvn || []) if (inR(z.lo) || inR(z.hi))
    g += `<rect x="0" y="${Y(Math.min(hi, z.hi))}" width="${xr}" height="${Math.max(2, Y(Math.max(lo, z.lo)) - Y(Math.min(hi, z.hi)))}" fill="#f7931a" opacity=".10"/><text x="${xr - 6}" y="${Y(Math.min(hi, z.hi)) + 11}" fill="#f7931a" font-size="10" text-anchor="end" opacity=".9">Volumen ×${esc(z.x)}</text>`;
  if (LAY.zones) for (const z of LV.zones || []) if (inR(z.lo) || inR(z.hi)) {
    const top = Y(Math.min(hi, z.hi)), bot = Y(Math.max(lo, z.lo)), col = z.kind === 'piso' ? '#2fd47e' : '#ff4d5e';
    g += `<rect x="0" y="${top}" width="${xr}" height="${Math.max(3, bot - top)}" fill="${col}" opacity="${Math.min(.18, .06 + z.t * .02)}"/><line x1="0" x2="${xr}" y1="${top}" y2="${top}" stroke="${col}" opacity=".45"/><line x1="0" x2="${xr}" y1="${bot}" y2="${bot}" stroke="${col}" opacity=".45"/>`;
    g += `<text x="6" y="${(z.kind === 'piso' ? bot - 4 : top + 12)}" fill="${col}" font-size="11" font-weight="700">${z.kind === 'piso' ? 'PISO' : 'TECHO'} · ${esc(z.t)} toques</text>`;
  }
  if (LAY.keys) for (const k of LV.keys || []) if (inR(k.p))
    g += `<line x1="0" x2="${xr}" y1="${Y(k.p)}" y2="${Y(k.p)}" stroke="#9a9ca3" stroke-dasharray="2 5" opacity=".8"/><text x="${xr / 2}" y="${Y(k.p) - 4}" fill="#9a9ca3" font-size="10" text-anchor="middle">${esc(k.n)} ${esc(fp(k.p))}</text>`;
  if (LAY.liq) for (const q of LV.liq || []) if (inR(q.p))
    g += `<line x1="0" x2="${xr}" y1="${Y(q.p)}" y2="${Y(q.p)}" stroke="#5aa9ff" stroke-width="1.4" stroke-dasharray="7 5"/><text x="${xr * 0.72}" y="${Y(q.p) + (q.side === 'arriba' ? -4 : 12)}" fill="#5aa9ff" font-size="10">Liquidez ${q.side === 'arriba' ? '↑' : '↓'} ${esc(fp(q.p))}</text>`;
  if (LAY.walls) {
    const qmax = Math.max(1, ...(LV.walls || []).map(w => w.q));
    for (const w of LV.walls || []) if (inR(w.p)) {
      const len = 30 + 70 * w.q / qmax;
      g += `<rect x="${xr - len}" y="${Y(w.p) - 4}" width="${len}" height="8" rx="3" fill="#c792ea" opacity=".85"/><text x="${xr - len - 4}" y="${Y(w.p) + 4}" fill="#c792ea" font-size="10" text-anchor="end">Muro ${w.side} ${esc(w.q)} BTC</text>`;
    }
  }
  for (const [t, o, h, l, c] of data) {
    const x = X(t + 30), col = c >= o ? '#2fd47e' : '#ff4d5e';
    g += `<line x1="${x}" x2="${x}" y1="${Y(h)}" y2="${Y(l)}" stroke="${col}"/><rect x="${x - cw/2}" y="${Math.min(Y(o), Y(c))}" width="${cw}" height="${Math.max(1, Math.abs(Y(o) - Y(c)))}" fill="${col}"/>`;
  }
  if (L.strike) {
    g += `<line x1="0" x2="${W - padR}" y1="${Y(L.strike)}" y2="${Y(L.strike)}" stroke="#ff4f00" stroke-width="1.5" stroke-dasharray="6 4"/>`;
    g += `<rect x="${W - padR + 2}" y="${Y(L.strike) - 10}" width="${padR - 4}" height="20" rx="4" fill="#ff4f00"/><text x="${W - padR + 8}" y="${Y(L.strike) + 4}" fill="#fff" font-size="11" font-weight="700">${esc(Math.round(L.strike).toLocaleString('es-MX'))}</text>`;
    g += `<text x="${W - padR - 6}" y="${Y(L.strike) - 6}" fill="#ff4f00" font-size="11" text-anchor="end" font-weight="700">Objetivo</text>`;
  }
  const px = data[data.length - 1][4], up = !L.strike || px >= L.strike;
  g += `<line x1="0" x2="${W - padR}" y1="${Y(px)}" y2="${Y(px)}" stroke="#ecedef" stroke-dasharray="1 3"/>`;
  g += `<rect x="${W - padR + 2}" y="${Y(px) - 10}" width="${padR - 4}" height="20" rx="4" fill="${up ? '#2fd47e' : '#ff4d5e'}"/><text x="${W - padR + 8}" y="${Y(px) + 4}" fill="#111" font-size="11" font-weight="700">${esc(Math.round(px).toLocaleString('es-MX'))}</text>`;
  svg.innerHTML = g;
  $('cpx').textContent = usd(px);
  const ch = (px - data[0][1]) / data[0][1] * 100;
  $('cchg').innerHTML = `<span class="${ch>=0?'up':'dn'}">${esc((ch>=0?'+':'−') + Math.abs(ch).toFixed(2))}%</span> en ${esc(data.length)} min · punto naranja = cierre esperado`;
  if (L.strike) $('crnd').innerHTML = up ? '<span class="up">Va arriba del objetivo → SÍ ganaría</span>' : '<span class="dn">Va abajo del objetivo → NO ganaría</span>';
}

function card(id, ops, n, w, pnl, cost, bm, ns, bk, extra) {
  const avg = ops.length ? ops.reduce((a, o) => a + (+o.precio), 0) / ops.length : 0;
  const items = [
    ['Operaciones', n || 0],
    ['Ganadas', n ? `${Math.round(w / n * 100)}% <small class="dim" style="font-size:13px">(necesita ~${Math.round((avg + 0.02) * 100)}%)</small>` : '–'],
    ['P&L', `<span class="${pnl>=0?'up':'dn'}">${esc((pnl>=0?'+':'−') + usd(Math.abs(pnl||0)))}</span>`],
    ['ROI', cost ? (pnl / cost * 100).toFixed(1) + '%' : '–'],
    ['Precio prom.', ops.length ? avg.toFixed(2) : '–'],
    ['Brier', ns ? `<span class="${bm/ns < bk/ns ? 'up' : 'dn'}">${(bm/ns).toFixed(4)}</span>` : '–'],
    ...(extra || []),
  ].filter(x => x);
  $('k' + id).innerHTML = items.map(([a, b]) => `<div><span class="lab">${esc(a)}</span><b>${b}</b></div>`).join('');
  $('d' + id).innerHTML = ops.slice(0, 40).reverse().map(o => `<i style="background:${o.gano === '1' ? 'var(--up)' : 'var(--dn)'}"></i>`).join('');
}

function render() {
  if (!D) return;
  const L = D.live || {}, S = D.stats || {};
  $('st').textContent = L.status || '–';
  if (L.pm != null) {
    $('vpb').textContent = pct(L.pmB); $('vpa').textContent = pct(L.pm); $('vmk').textContent = pct(L.mkt);
    setPtr('pk', L.mkt); setPtr('pa', L.pm); setPtr('pb', L.pmB);
    $('fpx').textContent = usd(L.price);
    $('fsrcs').textContent = Object.entries(L.srcs || {}).map(([k, v]) => k + ' ' + Math.round(v).toLocaleString('es-MX')).join(' · ');
    $('fk').textContent = usd(L.strike);
    $('fsrc').textContent = 'Fuente: ' + (L.src || '–');
    const diff = L.price - L.strike;
    $('fd').innerHTML = `<span class="${diff>=0?'up':'dn'}">${esc((diff>=0?'+':'−') + usd(Math.abs(diff)))}</span>`;
    $('fz').textContent = `${L.z >= 0 ? '+' : '−'}${Math.abs(L.z).toFixed(2)}σ · ${diff >= 0 ? 'arriba' : 'abajo'} del objetivo`;
    $('ffin').textContent = usd(L.final, 0);
    $('fband').textContent = `68 %: ${usd(L.final - L.band, 0)} – ${usd(L.final + L.band, 0)}`;
    $('fcl').innerHTML = L.clean ? '<span class="up">Limpia</span>' : '<span class="dn">Maniobra</span>';
    $('fsp').textContent = `Sí ${(+L.yb||0).toFixed(2)} / ${(+L.ya).toFixed(2)} · diferencial ${(L.spread*100).toFixed(0)}¢`;
    const dv = L.der || {};
    $('fder').innerHTML = dv.ok ? `<span class="${dv.bsr>=1?'up':'dn'}">${esc(dv.bsr.toFixed(2))}</span>` : '–';
    $('fder2').textContent = dv.ok ? `compra/venta futuros · OI ${dv.oi_ch>=0?'+':''}${dv.oi_ch.toFixed(2)}% · funding ${dv.funding.toFixed(3)}%` : 'sin datos de futuros';
    let a, ga = false;
    if (L.trade) { ga = true; a = `compré <b>${L.trade.side === 'SI' ? 'SÍ' : 'NO'}</b> a ${esc(L.trade.px.toFixed(2))} (${esc(L.trade.n)} contratos).`; }
    else if (Math.max(L.ev_y, L.ev_n) >= L.min_edge) { ga = true; a = `ventaja ${esc((Math.max(L.ev_y, L.ev_n)*100).toFixed(1))}¢ en <b>${L.ev_y >= L.ev_n ? 'SÍ' : 'NO'}</b>, entra si faltan ${esc(L.win[0])}–${esc(L.win[1])} min.`; }
    else a = `sin ventaja (SÍ ${esc((L.ev_y*100).toFixed(1))}¢ · NO ${esc((L.ev_n*100).toFixed(1))}¢).`;
    $('callA').innerHTML = `<b class="t">A</b> ${a}`; $('callA').classList.toggle('go', ga);
    let b, gb = false;
    if (L.tradeB) { gb = true; b = `⭐ compré <b>${L.tradeB.side === 'SI' ? 'SÍ' : 'NO'}</b> a ${esc(L.tradeB.px.toFixed(2))} con ${esc(L.tradeB.fav)}/${esc(L.ns || 9)} sensores a favor.`; }
    else if (!L.block || !L.block.length) { gb = true; b = `todo a favor de <b>${L.sideB === 'SI' ? 'SÍ' : 'NO'}</b>, entrando…`; }
    else b = `esperando: ${esc(L.block.join(' · '))}.`;
    $('callB').innerHTML = `<b class="t or">💵</b> ${(L.mode || '').toUpperCase()} · saldo ${esc(usd(L.acct))} · monto por operación ${esc(usd(L.stakeB || 0))}${L.paused ? ' · <b class="dn">EN PAUSA</b>' : ''}`;
    let c3, gc = false;
    if (L.tradeC) { gc = true; c3 = `compré <b>${L.tradeC.side === 'SI' ? 'SÍ' : 'NO'}</b>: ${esc(L.tradeC.n)} contratos a ${esc((+L.tradeC.px).toFixed(2))} ($${esc((+L.tradeC.cost).toFixed(2))}).`; }
    else if (L.noteC) c3 = `👻 ${esc(L.noteC)}. No compra.`;
    else if (!L.block || !L.block.length) { gc = true; c3 = `todo se cumple en <b>${L.sideB === 'SI' ? 'SÍ' : 'NO'}</b>, comprando…`; }
    else c3 = `esperando: ${esc(L.block.join(' · '))}.`;
    $('callC').innerHTML = `<b class="t" style="color:#5aa9ff">C</b> ${c3}`; $('callC').classList.toggle('go', gc);
  } else {
    $('callA').textContent = L.status || 'Esperando datos…';
  }
  drawSensors(L);
  const LV = L.lv || {}, pn = L.price || 0, rows = [];
  for (const z of LV.zones || []) rows.push([z.kind === 'piso' ? '<span class="up">Piso</span>' : '<span class="dn">Techo</span>', `${fp(z.lo)} – ${fp(z.hi)}`, z.mid - pn, `${z.t} toques · último hace ${z.hace_min} min`]);
  for (const q of LV.liq || []) rows.push(['<span style="color:#5aa9ff">Liquidez</span>', fp(q.p), q.p - pn, `${q.side === 'arriba' ? 'Máximo' : 'Mínimo'} sin barrer · hace ${q.hace_min} min`]);
  for (const w of LV.walls || []) rows.push(['<span style="color:#c792ea">Muro</span>', fp(w.p), w.p - pn, `${w.q} BTC en ${w.side}`]);
  for (const k of LV.keys || []) rows.push(['<span class="dim">Nivel</span>', fp(k.p), k.p - pn, k.n]);
  for (const z of LV.hvn || []) rows.push(['<span style="color:#f7931a">Volumen</span>', `${fp(z.lo)} – ${fp(z.hi)}`, (z.lo + z.hi) / 2 - pn, `${z.x}× el volumen promedio`]);
  rows.sort((a, b) => b[2] - a[2]);
  $('tzones').innerHTML = rows.map(r => `<tr><td>${r[0]}</td><td>${esc(r[1])}</td><td class="${r[2] >= 0 ? 'up' : 'dn'}">${esc((r[2] >= 0 ? '+' : '−') + usd(Math.abs(r[2]), 0))}</td><td class="dim">${esc(r[3])}</td></tr>`).join('') || '<tr><td colspan="4" class="dim">Calculando zonas…</td></tr>';
  const ops = D.ops || [], opsA = ops.filter(o => o.estrategia === 'A'), opsB = ops.filter(o => o.estrategia === 'B'), opsC = ops.filter(o => o.estrategia === 'C');
  card('A', opsA, S.n, S.w, S.pnl, S.cost, S.bm, S.ns, S.bk);
  const md = (L.mode || (D.cfg || {}).mode || 'demo').toUpperCase(), dp = +(S.day_pnl || 0), openC = L.tradeC ? +L.tradeC.cost : 0;
  $('realh').textContent = `💵 Cuenta Kalshi · ${md}`;
  $('modep').textContent = md === 'REAL' ? 'C V3.1 · DINERO REAL' : 'C V3.1 · cuenta DEMO';
  $('kB').innerHTML = [['Saldo', `<b>${esc(usd(+(S.bal || 0)))}</b>${openC ? `<small class="dim" style="display:block;font-size:12px">+ ${esc(usd(openC))} en juego</small>` : ''}`],
    ['Hoy', `<b class="${dp >= 0 ? 'up' : 'dn'}">${esc((dp >= 0 ? '+' : '−') + usd(Math.abs(dp)))}</b>`],
    ['Inicio del día', `<b>${esc(usd(+(S.day0 || 0)))}</b>`],
    ['Pérdidas seguidas', `<b>${esc(S.streak || 0)}</b>`]].map(([k, v]) => `<div><span class="lab">${k}</span>${v}</div>`).join('');
  $('bside').innerHTML = S.paused ? `<b class="dn">⏸️ ${esc(S.paused)}</b>` : '<span class="up">▶️ Operando</span>';
  card('C', opsC, S.nC, S.wC, S.pnlC, S.costC, 0, 0, S.bk);
  drawCurve(D.curves);
  $('verd').textContent = S.ns ? `Brier del mercado: ${(S.bk / S.ns).toFixed(4)} en ${S.ns} rondas. El Brier de A o B en verde significa que calcula mejor que el mercado (más bajo es mejor). Hacen falta ~300 rondas y ~300 operaciones para sacar conclusiones.` : 'Los puntajes aparecen al cerrar la primera ronda.';
  $('tops').innerHTML = ops.slice(0, 80).map(o => {
    const win = o.gano === '1', myp = o.lado === 'SI' ? +o.prob_modelo : 1 - +o.prob_modelo, b = o.estrategia === 'B', cC = o.estrategia === 'C';
    return `<tr><td>${esc(o.hora_mx)}</td><td class="${b?'or':''}" style="${cC ? 'color:#5aa9ff' : ''}">${b ? '⭐ B' : esc(o.estrategia)}</td><td>${esc(o.lado === 'SI' ? 'SÍ' : 'NO')}</td><td>${esc(o.precio)}</td><td>${esc(o.contratos)}</td><td>${esc(pct(myp))}</td><td>${esc((+o.ventaja*100).toFixed(1))}¢</td><td>${o.sensores_a_favor ? esc(o.sensores_a_favor) + '/5' : '–'}</td><td class="${win?'up':'dn'}">${win ? '✅ Ganada' : '❌ Perdida'}</td><td class="${+o.pnl>=0?'up':'dn'}">${esc(usd(+o.pnl))}</td><td>${esc(usd(+o.pnl_acum))}</td></tr>`;
  }).join('') || '<tr><td colspan="11" class="dim">Todavía no hay operaciones de prueba.</td></tr>';
  $('tpred').innerHTML = (D.preds || []).map(p => {
    const y = p.resultado === 'yes', bm = +p.brier_modelo, bk = +p.brier_mercado, bb = p.brier_modelo_b === '' || p.brier_modelo_b == null ? null : +p.brier_modelo_b;
    const best = [['A', bm], ['Mercado', bk], ...(bb == null ? [] : [['B', bb]])].sort((a, b) => a[1] - b[1])[0][0];
    return `<tr><td>${esc(p.hora_mx)}</td><td>${esc(usd(+p.objetivo))}</td><td>${esc(usd(+p.btc))}</td><td>${esc(pct(+p.prob_modelo))}</td><td>${bb == null ? '–' : esc(pct(+p.prob_modelo_b))}</td><td>${esc(pct(+p.prob_mercado))}</td><td class="${y?'up':'dn'}">${y ? 'SUBIÓ' : 'BAJÓ'}</td><td class="${best==='Mercado'?'dim':best==='B'?'or':'up'}">${esc(best)}</td></tr>`;
  }).join('') || '<tr><td colspan="8" class="dim">Aparecen al cerrar cada ronda.</td></tr>';
  $('msgs').innerHTML = (D.msgs || []).map(m => `<div class="msg"><small>${esc(hm(m.t))}</small>${esc(m.txt)}</div>`).join('') || '<p class="dim">Sin mensajes todavía.</p>';
}

function tick() {
  $('clock').textContent = new Date().toLocaleTimeString('es-MX', {timeZone:'America/Mexico_City'});
  const stale = Date.now() - lastOk > 15000;
  $('dot').classList.toggle('off', stale);
  if (stale && lastOk) $('st').textContent = 'Sin conexión con el bot';
  const L = D && D.live;
  if (L && L.close) {
    const s = Math.max(0, Math.round((new Date(L.close) - new Date()) / 1000));
    $('vleft').textContent = String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
    if (L.open) {
      const tot = (new Date(L.close) - new Date(L.open)) / 1000;
      $('prbar').style.width = Math.min(100, (1 - s / tot) * 100) + '%';
      $('pr0').textContent = hm(L.open); $('pr1').textContent = hm(L.close);
    }
  }
}

async function load() {
  try {
    const r = await fetch('/api', {cache: 'no-store'});
    D = await r.json();
    lastOk = Date.now();
    if (D.candles && D.candles.length) {
      const fresh = !C.length, base = D.candles.map(c => [...c]);
      C = base.concat(C.filter(c => c[0] > base[base.length - 1][0]));
      if (fresh) mergeTicks(D.ticks);
    }
    render();
    drawChart();
  } catch (e) { $('st').textContent = 'Sin conexión con el bot'; }
}

async function loadPx() {
  try {
    const j = await (await fetch('/api/px', {cache: 'no-store'})).json();
    lastOk = Date.now();
    mergeTicks(j.ticks);
    drawChart();
  } catch (e) {}
}

const ro = new ResizeObserver(() => { if (D) { drawCurve(D.curves); drawChart(); } });
ro.observe($('curve')); ro.observe($('svg'));
load();
setInterval(load, 5000);
setInterval(loadPx, 2000);
setInterval(tick, 1000);
}
</script>
</body>
</html>
'''


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nDetenido.")
