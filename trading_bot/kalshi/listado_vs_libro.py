"""¿El listado de Kalshi va atrasado respecto al libro de órdenes? (solo lectura)

grabar:   cada INTERVALO s guarda, para el mercado BTC 15 min abierto,
          - el listado que usa el bot: GET /markets?series_ticker=KXBTC15M&status=open
          - la ficha del mercado:      GET /markets/{ticker}
          - el libro real:             GET /markets/{ticker}/orderbook
          (ask SÍ = 1 − mejor bid NO, ask NO = 1 − mejor bid SÍ)
analizar: para cada muestra del listado busca el retraso L (0 a 300 s) con el que
          el libro de hace L segundos tenía exactamente los mismos ask SÍ y ask NO.

Uso (desde trading_bot/):
  python -m kalshi.listado_vs_libro grabar --minutos 60
  python -m kalshi.listado_vs_libro analizar
"""
from __future__ import annotations

import argparse
import csv
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

API = "https://api.elections.kalshi.com/trade-api/v2"
SERIE = "KXBTC15M"
F = Path(__file__).resolve().parent / "listado_vs_libro.csv"
CAMPOS = ["t", "ticker", "fuente", "ask_si", "ask_no", "bid_si", "bid_no", "ms_respuesta"]
TOL = 0.0015          # mismos precios = diferencia ≤ 0,15¢ (los precios van de 0,1¢ en 0,1¢)
S = requests.Session()


def _get(url, params=None):
    for i in range(4):
        t0 = time.time()
        r = S.get(url, params=params, timeout=10)
        if r.status_code == 429:
            time.sleep(1.0 + i)
            continue
        r.raise_for_status()
        return r.json(), t0, (time.time() - t0) * 1000
    raise RuntimeError("429 seguido")


def _f(m, k):
    v = m.get(k + "_dollars")
    if v not in (None, ""):
        return float(v)
    v = m.get(k)
    return None if v in (None, "") else float(v) / 100.0


def _mercado_abierto(js):
    ahora = datetime.now(timezone.utc)
    best = None
    for m in js.get("markets", []):
        ct = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00"))
        if ct > ahora and (best is None or ct < best[0]):
            best = (ct, m)
    return best[1] if best else None


def _libro(js):
    ob = js.get("orderbook_fp") or js.get("orderbook") or {}

    def mejor(lado):
        d = ob.get(lado + "_dollars")
        if d:
            return max(float(p) for p, _ in d)
        d = ob.get(lado)
        return max(p for p, _ in d) / 100.0 if d else None

    bs, bn = mejor("yes"), mejor("no")
    return {"ask_si": None if bn is None else round(1 - bn, 4), "ask_no": None if bs is None else round(1 - bs, 4),
            "bid_si": bs, "bid_no": bn}


def grabar(minutos: float, intervalo: float):
    nuevo = not F.exists()
    fin = time.time() + minutos * 60
    with F.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CAMPOS)
        if nuevo:
            w.writeheader()
        while time.time() < fin:
            t_ini = time.time()
            try:
                js, t0, ms = _get(f"{API}/markets", {"series_ticker": SERIE, "status": "open", "limit": 100})
                m = _mercado_abierto(js)
                if m:
                    tk = m["ticker"]
                    w.writerow({"t": round(t0, 3), "ticker": tk, "fuente": "listado", "ask_si": _f(m, "yes_ask"),
                                "ask_no": _f(m, "no_ask"), "bid_si": _f(m, "yes_bid"), "bid_no": _f(m, "no_bid"),
                                "ms_respuesta": round(ms)})
                    js, t0, ms = _get(f"{API}/markets/{tk}/orderbook")
                    w.writerow({"t": round(t0, 3), "ticker": tk, "fuente": "libro", **_libro(js), "ms_respuesta": round(ms)})
                    js, t0, ms = _get(f"{API}/markets/{tk}")
                    m = js.get("market", {})
                    w.writerow({"t": round(t0, 3), "ticker": tk, "fuente": "ficha", "ask_si": _f(m, "yes_ask"),
                                "ask_no": _f(m, "no_ask"), "bid_si": _f(m, "yes_bid"), "bid_no": _f(m, "no_bid"),
                                "ms_respuesta": round(ms)})
                    fh.flush()
            except Exception as e:
                print(datetime.now(timezone.utc).strftime("%H:%M:%S"), "error:", e)
            time.sleep(max(0.0, intervalo - (time.time() - t_ini)))


def analizar(fuente: str = "listado", max_lag: float = 300.0):
    import pandas as pd
    d = pd.read_csv(F).dropna(subset=["ask_si", "ask_no"])
    lib = d[d.fuente == "libro"]
    lst = d[d.fuente == fuente]
    filas = []
    for _, r in lst.iterrows():
        b = lib[(lib.ticker == r.ticker) & (lib.t <= r.t + 2) & (lib.t >= r.t - max_lag)]
        if b.empty:
            continue
        ahora = b.iloc[(b.t - r.t).abs().argmin()]
        ok = b[((b.ask_si - r.ask_si).abs() <= TOL) & ((b.ask_no - r.ask_no).abs() <= TOL)]
        lag = None if ok.empty else float(r.t - ok.t.max())    # el más reciente que coincide
        filas.append({"t": r.t, "ticker": r.ticker, "dif_ahora_si_c": (ahora.ask_si - r.ask_si) * 100,
                      "coincide_ahora": abs(ahora.ask_si - r.ask_si) <= TOL and abs(ahora.ask_no - r.ask_no) <= TOL,
                      "lag_s": lag, "cobertura_s": float(r.t - b.t.min())})
    a = pd.DataFrame(filas)
    n = len(a)
    print(f"{fuente}: {n} muestras · {a.ticker.nunique()} rondas")
    print(f"  coincide con el libro del mismo momento: {a.coincide_ahora.sum()} ({a.coincide_ahora.mean():.0%})")
    atr = a[~a.coincide_ahora & a.lag_s.notna()]
    nada = a[~a.coincide_ahora & a.lag_s.isna()]
    print(f"  no coincide ahora pero sí con un libro anterior: {len(atr)} ({len(atr) / n:.0%})")
    if len(atr):
        q = atr.lag_s.quantile([.1, .5, .9]).round(0).tolist()
        print(f"    retraso (s) p10/mediana/p90: {q}")
        for lo, hi in ((0, 15), (15, 45), (45, 90), (90, 180), (180, 301)):
            k = ((atr.lag_s > lo) & (atr.lag_s <= hi)).sum()
            print(f"    {lo:>3}–{hi:<3} s: {k}")
    print(f"  no coincide con ningún libro de los últimos {max_lag:.0f} s: {len(nada)} ({len(nada) / n:.0%})")
    if len(nada):
        print(f"    diferencia ask SÍ (libro − {fuente}) ¢, mediana {nada.dif_ahora_si_c.median():.1f}, "
              f"|dif| mediana {nada.dif_ahora_si_c.abs().median():.1f}")
    print(f"  |dif| ask SÍ libro vs {fuente} (¢): mediana {a.dif_ahora_si_c.abs().median():.1f}, "
          f"p90 {a.dif_ahora_si_c.abs().quantile(.9):.1f}, máx {a.dif_ahora_si_c.abs().max():.1f}")
    return a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("accion", choices=["grabar", "analizar"])
    ap.add_argument("--minutos", type=float, default=60)
    ap.add_argument("--intervalo", type=float, default=3.0)
    a = ap.parse_args()
    if a.accion == "grabar":
        grabar(a.minutos, a.intervalo)
    else:
        analizar("listado")
        analizar("ficha")


if __name__ == "__main__":
    main()
