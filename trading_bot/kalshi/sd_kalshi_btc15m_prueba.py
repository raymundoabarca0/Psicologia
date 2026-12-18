# -*- coding: utf-8 -*-
"""
SD Kalshi BTC 15M — VERSIÓN DE PRUEBA (sin dinero, sin órdenes).

Corre el bot real (sd_kalshi_btc15m_real.py, debe estar en la misma carpeta) tal cual,
pero:
  · NO se conecta a tu cuenta: no lee tu saldo ni manda órdenes (no necesita llave).
  · Cuando el bot compraría, lee el libro de órdenes REAL de Kalshi en ese instante y
    simula la orden "immediate_or_cancel": se llena solo con los contratos que hay a tu
    precio límite o mejor. Si no hay, queda "no se llenó", igual que en Kalshi.
  · Cuenta virtual (100 USD por omisión): resta lo que cuesta cada compra y suma 1 USD
    por contrato ganado al cerrar la ronda. Mismos frenos que el real (5 %/op, −20 %/día,
    5 pérdidas seguidas).
  · Avisos de Telegram marcados "PRUEBA" (si tienes kalshi_config.json).
  · Archivos propios (no toca los del bot real): kalshi_prueba_*.csv, kalshi_prueba_estado.json,
    página en el puerto 8091 y paro de emergencia con DETENER_PRUEBA.txt.

Uso:
  python sd_kalshi_btc15m_prueba.py              # cuenta virtual de 100 USD
  python sd_kalshi_btc15m_prueba.py --saldo 50   # otra cantidad
  python sd_kalshi_btc15m_prueba.py --reiniciar  # borra el estado de prueba y empieza de cero
Cada orden simulada queda en kalshi_prueba_ordenes.csv.
"""
import json
import os
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)

# El bot real se detiene al importarse si no existe kalshi_real.json: para probar no hace falta llave,
# así que se crea uno en modo demo (no se usa para nada en la prueba).
_f_real = os.path.join(AQUI, "kalshi_real.json")
if not os.path.exists(_f_real):
    with open(_f_real, "w", encoding="utf-8") as _f:
        json.dump({"MODO": "demo", "CONFIRMO_DINERO_REAL": False, "KEY_ID": "", "KEY_FILE": "kalshi_llave.key",
                   "BASE_URL": "", "TOPE_POR_OPERACION": 25.0}, _f, indent=1)

import sd_kalshi_btc15m_real as bot  # noqa: E402


def _arg(nombre, defecto):
    if nombre in sys.argv:
        i = sys.argv.index(nombre)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return defecto


SALDO_INICIAL = float(_arg("--saldo", 100.0))

# ── Archivos y etiquetas propios ──
bot.MODE = "prueba"
bot.F_PRED = os.path.join(AQUI, "kalshi_prueba_predicciones.csv")
bot.F_OPS = os.path.join(AQUI, "kalshi_prueba_operaciones.csv")
bot.F_DATA = os.path.join(AQUI, "kalshi_prueba_datos.csv")
bot.F_STATE = os.path.join(AQUI, "kalshi_prueba_estado.json")
bot.F_STOP = os.path.join(AQUI, "DETENER_PRUEBA.txt")
bot.WEB_PORT = 8091
F_ORD = os.path.join(AQUI, "kalshi_prueba_ordenes.csv")
ORD_FIELDS = ["hora_utc", "ticker", "lado", "contratos_pedidos", "limite", "precio_libro_al_decidir",
              "precio_libro_al_enviar", "contratos_hasta_limite", "llenados", "precio_promedio", "costo",
              "comision", "ms_de_leer_libro_a_enviar", "saldo_virtual"]


# ── Nada sale hacia tu cuenta ──
def _bloqueado(*a, **k):
    raise RuntimeError("PRUEBA: el bot de prueba no se conecta a tu cuenta de Kalshi")


bot.k_post = bot.k_get = _bloqueado
bot.load_key = lambda: None
bot.fund_shard = lambda *a, **k: False
bot.tg_commands = lambda st: None          # Telegram /pausa etc. queda para el bot real


def saldo_virtual(st):
    st.setdefault("vbal", SALDO_INICIAL)
    st["bal"], st["bal_t"], st["shards"] = round(st["vbal"], 2), time.time(), {}
    return st["bal"]


bot.real_balance = saldo_virtual

# ── Medir cuánto pasa entre leer el libro y mandar la orden ──
_book_read = bot.book_read
ULTIMA = {}


def book_read_medido(tk):
    b = _book_read(tk)
    ULTIMA.update({"t": time.perf_counter(), "tk": tk, "ya": b["ya"], "na": b["na"]})
    return b


bot.book_read = book_read_medido


def buy_prueba(tk, side, lim, n):
    """Simula la orden IOC contra el libro real en este instante."""
    ms = (time.perf_counter() - ULTIMA.get("t", time.perf_counter())) * 1000
    decidido = ULTIMA.get("ya") if side == "SI" else ULTIMA.get("na")
    lv = _book_read(tk)["asks"][side]       # [(precio, contratos)] del más barato al más caro
    faltan, llen, pagado = n, 0, 0.0
    for px, q in lv:
        if px > lim + 1e-9 or faltan <= 0:
            break
        k = int(min(faltan, q))
        llen, pagado, faltan = llen + k, pagado + k * px, faltan - k
    hasta = sum(q for px, q in lv if px <= lim + 1e-9)
    avg = round(pagado / llen, 4) if llen else 0.0
    fees = round(bot.fee_order(llen, avg), 2) if llen else 0.0
    cost = round(pagado + fees, 2)
    st = bot.STATE
    st["vbal"] = round(st.get("vbal", SALDO_INICIAL) - cost, 2)
    bot.append_csv(F_ORD, {"hora_utc": bot.now_utc().strftime("%Y-%m-%d %H:%M:%S"), "ticker": tk, "lado": side,
                           "contratos_pedidos": n, "limite": lim, "precio_libro_al_decidir": decidido,
                           "precio_libro_al_enviar": lv[0][0] if lv else "", "contratos_hasta_limite": hasta,
                           "llenados": llen, "precio_promedio": avg, "costo": cost, "comision": fees,
                           "ms_de_leer_libro_a_enviar": round(ms), "saldo_virtual": st["vbal"]}, ORD_FIELDS)
    return {"fill": llen, "cost": cost, "fees": fees, "id": "PRUEBA",
            "status": f"llenó {llen}, quedan 0 (simulado)"}


bot.buy_real = buy_prueba

_tg = bot.tg


def tg_prueba(msg, strat=""):
    return _tg(msg.replace("PRUEBA (cuenta demo)", "PRUEBA (simulado, sin dinero)")
                  .replace("Saldo Kalshi", "Saldo virtual"), strat)


bot.tg = tg_prueba

# ── Al cerrar una ronda ganada se cobra 1 USD por contrato en la cuenta virtual ──
_close_trade = bot.close_trade


def close_trade_prueba(st, tk, o, y, strike, tc, strat):
    if strat == "C":
        gano = (o["side"] == "SI" and y == 1.0) or (o["side"] == "NO" and y == 0.0)
        if gano:
            st["vbal"] = round(st.get("vbal", SALDO_INICIAL) + o["n"] * 1.0, 2)
    return _close_trade(st, tk, o, y, strike, tc, strat)


bot.close_trade = close_trade_prueba


if __name__ == "__main__":
    if "--reiniciar" in sys.argv and os.path.exists(bot.F_STATE):
        os.remove(bot.F_STATE)
    print(f"🧪 PRUEBA · sin órdenes ni conexión a tu cuenta · saldo virtual inicial ${SALDO_INICIAL:.2f}\n"
          f"   Órdenes simuladas: {F_ORD}\n   Para detener: Ctrl+C o crea DETENER_PRUEBA.txt")
    bot.main()
