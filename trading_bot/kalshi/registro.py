"""Registro de llenado en Kalshi SIN mandar órdenes (solo lectura).

Para cada señal guarda: mejor bid de SÍ y de NO, el precio que calcula el bot,
el precio real de compra (1 − mejor bid del lado contrario), los contratos
disponibles a ese precio, los contratos dentro del límite del bot, los ms entre
leer el libro y el momento en que se mandaría la orden, y si se habría llenado.

Kalshi solo publica bids. Comprar SÍ = cruzar el bid de NO: el ask de SÍ es
1 − mejor bid de NO (y al revés). Una orden de compra con límite debajo de ese
ask no cruza; si además es IOC/FoK se cancela al instante: Filled 0, Remaining 0.

Uso (desde trading_bot/):
  python -m kalshi.registro --bot mi_modulo:mi_funcion --n 10
  python -m kalshi.registro --manual TICKER si 0.42 --n 1

`mi_funcion(libro)` recibe el libro (dict con "si"/"no": lista [(precio, cant)])
y el ticker, y devuelve None o (lado, precio_limite) con precio en dólares (0–1).
Nunca se envía nada: no hay ninguna llamada POST en este archivo.
"""
from __future__ import annotations

import argparse
import csv
import importlib
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.elections.kalshi.com/trade-api/v2"
SALIDA = Path(__file__).resolve().parent / "registro_llenado.csv"
COLUMNAS = ["hora_utc", "ticker", "lado", "bid_si", "bid_no", "precio_bot",
            "precio_real_compra", "contratos_en_precio_real", "contratos_dentro_limite",
            "ms_lectura_a_envio", "se_llenaria", "faltaria_centavos"]


def _niveles(libro: dict, lado: str) -> list[tuple[float, float]]:
    """Niveles de bid de un lado en dólares, acepta formato en centavos o *_dollars."""
    dol = libro.get(f"{lado}_dollars")
    if dol:
        return [(float(p), float(q)) for p, q in dol]
    return [(p / 100.0, float(q)) for p, q in (libro.get(lado) or [])]


def parse_libro(resp: dict) -> dict:
    ob = resp.get("orderbook_fp") or resp.get("orderbook") or resp
    return {"si": _niveles(ob, "yes"), "no": _niveles(ob, "no")}


def leer_libro(ticker: str, sesion: requests.Session | None = None) -> dict:
    s = sesion or requests.Session()
    r = s.get(f"{API}/markets/{ticker}/orderbook", params={"depth": 0}, timeout=10)
    r.raise_for_status()
    return parse_libro(r.json())


def mejor(niveles: list[tuple[float, float]]) -> tuple[float | None, float]:
    if not niveles:
        return None, 0
    p = max(x[0] for x in niveles)
    return p, sum(q for x, q in niveles if x == p)


def precio_real_compra(libro: dict, lado: str) -> tuple[float | None, float]:
    """Ask efectivo del lado a comprar = 1 − mejor bid del lado contrario."""
    contrario = "no" if lado == "si" else "si"
    p, q = mejor(libro[contrario])
    return (None, 0) if p is None else (round(1 - p, 4), q)


def contratos_dentro_limite(libro: dict, lado: str, limite: float) -> float:
    contrario = "no" if lado == "si" else "si"
    return sum(q for p, q in libro[contrario] if round(1 - p, 4) <= limite + 1e-9)


def evaluar(ticker: str, libro: dict, lado: str, precio_bot: float, ms: float) -> dict:
    real, disp = precio_real_compra(libro, lado)
    dentro = contratos_dentro_limite(libro, lado, precio_bot)
    return {
        "hora_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
        "ticker": ticker, "lado": lado,
        "bid_si": mejor(libro["si"])[0], "bid_no": mejor(libro["no"])[0],
        "precio_bot": precio_bot, "precio_real_compra": real,
        "contratos_en_precio_real": disp, "contratos_dentro_limite": dentro,
        "ms_lectura_a_envio": round(ms, 1),
        "se_llenaria": dentro > 0,
        "faltaria_centavos": None if real is None else round(max(0.0, real - precio_bot) * 100, 1),
    }


def precio_limite_correcto(libro: dict, lado: str, precio_justo: float,
                           max_pago: float | None = None) -> float | None:
    """Corrección: pagar el ask real (1 − bid contrario) solo si no pasa del máximo.

    max_pago = lo más que el bot acepta pagar (p. ej. su probabilidad menos el
    margen). Si el ask real es mayor, no se manda nada: no hay ventaja a ese precio.
    """
    real, _ = precio_real_compra(libro, lado)
    tope = precio_justo if max_pago is None else max_pago
    if real is None or real > tope + 1e-9:
        return None
    return real


def correr(obtener_senal, tickers: list[str], n: int, pausa: float = 5.0) -> list[dict]:
    filas: list[dict] = []
    s = requests.Session()
    while len(filas) < n:
        for t in tickers:
            libro = leer_libro(t, s)
            t0 = time.perf_counter()  # momento en que se tiene el precio
            senal = obtener_senal(libro, t)
            if senal is None:
                continue
            lado, precio = senal
            # aquí el bot mandaría la orden; no se manda
            ms = (time.perf_counter() - t0) * 1000
            filas.append(evaluar(t, libro, lado, float(precio), ms))
            _guardar(filas[-1])
            print(filas[-1])
            if len(filas) >= n:
                break
        time.sleep(pausa)
    llenas = sum(f["se_llenaria"] for f in filas)
    print(f"Se habrían llenado {llenas} de {len(filas)}")
    return filas


def _guardar(fila: dict) -> None:
    nuevo = not SALIDA.exists()
    with SALIDA.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNAS)
        if nuevo:
            w.writeheader()
        w.writerow(fila)


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--bot", help="modulo:funcion(libro, ticker) -> None | (lado, precio)")
    g.add_argument("--manual", nargs=3, metavar=("TICKER", "LADO", "PRECIO"))
    ap.add_argument("--tickers", nargs="*", default=[])
    ap.add_argument("--n", type=int, default=10)
    a = ap.parse_args()
    if a.manual:
        t, lado, p = a.manual
        correr(lambda libro, _t: (lado, float(p)), [t], a.n)
    else:
        mod, fn = a.bot.split(":")
        correr(getattr(importlib.import_module(mod), fn), a.tickers, a.n)


if __name__ == "__main__":
    main()
