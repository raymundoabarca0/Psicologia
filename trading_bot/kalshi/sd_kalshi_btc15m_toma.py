# -*- coding: utf-8 -*-
"""
SD Kalshi BTC 15M — "TOMA" (PAPEL, sin órdenes reales).

Pregunta que responde: si el bot decide como la V3.1 (estrategias A y C, con el precio del
listado de Kalshi) y en cuanto sale la señal COMPRA YA al precio real del libro, sea cual sea,
¿gana o pierde después de comisiones?

  · Señal: idéntica a la V3.1.
      A: ventaja ≥ 4¢ con el precio del listado, faltan 2–13 min, diferencial ≤ 6¢.
      C: ventaja ≥ 10¢, precio 0.30–0.80, ≥ 3/5 sensores a favor, faltan 2–13 min, diferencial ≤ 6¢.
  · Entrada: lee el libro de órdenes real en ese momento y "compra" contra él, nivel por nivel,
    sin tope de precio (como una orden a mercado). Cobra la comisión de Kalshi
    (0.07 × p × (1 − p) por contrato, redondeada hacia arriba al centavo por orden).
  · D (nueva, 2026-12-20): solo faltando 4–8 min; probabilidad = 50 % modelo A + 50 % precio medio del
    libro real; compra si supera el precio real del libro por 3¢ o más ya con comisión. En la columna
    precio_listado de la D va el precio del libro (no usa el listado) y en prob_modelo la probabilidad mezclada.
  · Una operación por estrategia por ronda. Cada estrategia tiene su cuenta virtual
    (100 USD por omisión) y apuesta el 5 % de su saldo (mínimo 1 contrato).
  · Al cerrar la ronda: paga 1 USD por contrato ganado.
  · NO se conecta a tu cuenta ni manda órdenes. Necesita sd_kalshi_btc15m_real.py en la misma carpeta.

Registro: kalshi_toma_operaciones.csv (precio del listado vs precio pagado, comisión, resultado).
Uso:  python sd_kalshi_btc15m_toma.py [--saldo 100] [--reiniciar] [--sin-navegador] [--red  (para verla en el celular)]
Página con los datos: se abre sola en http://localhost:8092 (se actualiza cada 10 s).
Detener: Ctrl+C o crear DETENER_TOMA.txt.
"""
import json
import math
import os
import sys
import csv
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
    raise RuntimeError("TOMA: este bot es de papel, no toca tu cuenta")


bot.k_post = bot.k_get = _blocked

SALDO0 = float(sys.argv[sys.argv.index("--saldo") + 1]) if "--saldo" in sys.argv else 100.0
RIESGO = 0.05
D_MIN_LEFT, D_MAX_LEFT = 4.0, 8.0     # estrategia D: ventana donde el modelo fue un poco mejor que el libro
D_PESO_MODELO = 0.5                  # probabilidad D = 50 % modelo A + 50 % precio medio del libro
D_MIN_EDGE = 0.03                    # ventaja mínima sobre el precio real, ya con comisión
F_STATE = os.path.join(AQUI, "kalshi_toma_estado.json")
F_OPS = os.path.join(AQUI, "kalshi_toma_operaciones.csv")
F_STOP = os.path.join(AQUI, "DETENER_TOMA.txt")
OPS = ["ticker", "hora_utc", "estrategia", "lado", "faltan_min", "prob_modelo", "precio_listado", "ventaja_listado",
       "precio_libro", "precio_pagado", "contratos", "comision", "costo", "ventaja_real", "ms_senal_a_compra",
       "sensores_a_favor", "resultado", "gano", "pnl", "saldo"]


def fee_orden(n, p):
    return math.ceil(round(0.07 * n * p * (1 - p) * 100, 6)) / 100.0


def cargar():
    st = {"cuentas": {"A": SALDO0, "C": SALDO0, "D": SALDO0}, "pend": {}, "n": {"A": 0, "C": 0, "D": 0},
          "w": {"A": 0, "C": 0, "D": 0}}
    if os.path.exists(F_STATE) and "--reiniciar" not in sys.argv:
        with open(F_STATE, encoding="utf-8") as f:
            st.update(json.load(f))
    for k in ("A", "C", "D"):                 # estados viejos sin la D
        st["cuentas"].setdefault(k, SALDO0)
        st["n"].setdefault(k, 0)
        st["w"].setdefault(k, 0)
    return st


def guardar(st):
    tmp = F_STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, F_STATE)


def comprar_a_mercado(tk, lado, dinero):
    """Camina el libro real desde el precio más barato; compra lo que alcance con `dinero` (comisión incluida)."""
    lv = bot.book_ask(tk, lado)            # [(precio, contratos)] del más barato al más caro
    n, pagado = 0, 0.0
    for px, q in lv:
        for _ in range(int(q)):
            if pagado + px + fee_orden(n + 1, (pagado + px) / (n + 1)) > dinero:
                return n, pagado, lv
            n, pagado = n + 1, pagado + px
    return n, pagado, lv


def senal(tk, m, t, left, p):
    """Calcula las señales A y C exactamente como la V3.1 (con el precio del listado)."""
    ya, yb, na_ = bot.price_field(m, "yes_ask"), bot.price_field(m, "yes_bid"), bot.price_field(m, "no_ask")
    if not ya or not na_:
        return []
    idx, srcs = bot.index_price()
    price = srcs.get("Coinbase", idx)
    md = bot.market_data(price)
    try:
        bot.update_flow(tk)
    except Exception:
        pass
    der = bot.derivs()
    lv = bot.levels(idx, md["sigma"])
    sens, _ = bot.build_sensors(md, der, bot.zone_sensor(idx, p["strike"], lv))
    pmA = bot.model_prob(price, p["strike"], left, md["sigma"], md["scoreA"])
    spread = (ya - yb) if yb else 0.0
    ev_y, ev_n = pmA - ya - bot.fee(ya), (1.0 - pmA) - na_ - bot.fee(na_)
    win = bot.MIN_LEFT <= left <= bot.MAX_LEFT and spread <= bot.MAX_SPREAD
    out = []
    # A
    if win and "A" not in p["hechas"]:
        if ev_y >= bot.MIN_EDGE and ev_y >= ev_n:
            out.append(("A", "SI", ya, ev_y, pmA, bot.consensus(sens, "SI")[0]))
        elif ev_n >= bot.MIN_EDGE:
            out.append(("A", "NO", na_, ev_n, pmA, bot.consensus(sens, "NO")[0]))
    # C
    lado = "SI" if ev_y >= ev_n else "NO"
    ev, px = (ev_y, ya) if lado == "SI" else (ev_n, na_)
    fav, _ = bot.consensus(sens, lado)
    if (win and "C" not in p["hechas"] and ev >= bot.C_MIN_EDGE and bot.C_PX_MIN <= px <= bot.C_PX_MAX
            and fav >= bot.C_MIN_AGREE):
        out.append(("C", lado, px, ev, pmA, fav))
    # D: solo de 4 a 8 min, probabilidad = mitad modelo A + mitad precio del LIBRO real,
    #    compra si supera el precio real del libro por más que comisión + 3¢.
    if D_MIN_LEFT <= left <= D_MAX_LEFT and "D" not in p["hechas"]:
        try:
            bk = bot.book_read(tk)
        except Exception:
            bk = None
        if bk and bk["ya"] and bk["na"] and bk["yb"]:
            mid = (bk["ya"] + bk["yb"]) / 2.0
            pD = D_PESO_MODELO * pmA + (1 - D_PESO_MODELO) * mid
            dy, dn = pD - bk["ya"] - bot.fee(bk["ya"]), (1 - pD) - bk["na"] - bot.fee(bk["na"])
            ladoD, evD, pxD = ("SI", dy, bk["ya"]) if dy >= dn else ("NO", dn, bk["na"])
            if evD >= D_MIN_EDGE:
                out.append(("D", ladoD, pxD, evD, pD, bot.consensus(sens, ladoD)[0]))
    return out


def paso(st, t0_ciclo):
    m = bot.kalshi_current_market()
    if not m:
        return
    tk, t = m["ticker"], bot.now_utc()
    t_close = bot.parse_ts(m["close_time"])
    left = (t_close - t).total_seconds() / 60.0
    p = st["pend"].setdefault(tk, {"close": m["close_time"], "strike": None, "hechas": {}})
    if p["strike"] is None:
        k = bot.fnum(m.get("floor_strike"))
        if not k:
            return
        p["strike"] = k
    if os.path.exists(F_STOP):
        return
    for est, lado, px_list, ev_list, pmA, fav in senal(tk, m, t, left, p):
        dinero = max(RIESGO * st["cuentas"][est], 0.0)
        n, pagado, lv = comprar_a_mercado(tk, lado, dinero)
        if n < 1:                       # el 5 % no alcanza: compra 1 contrato si hay vendedores
            n, pagado, lv = (1, lv[0][0], lv) if lv else (0, 0.0, lv)
        if n < 1:
            continue
        avg = pagado / n
        fee = fee_orden(n, avg)
        costo = round(pagado + fee, 2)
        st["cuentas"][est] = round(st["cuentas"][est] - costo, 2)
        p_lado = pmA if lado == "SI" else 1 - pmA
        p["hechas"][est] = {"hora_utc": t.strftime("%Y-%m-%d %H:%M:%S"), "lado": lado, "faltan_min": round(left, 1),
                            "prob_modelo": round(p_lado, 4), "precio_listado": px_list, "ventaja_listado": round(ev_list, 4),
                            "precio_libro": lv[0][0] if lv else "", "precio_pagado": round(avg, 4), "contratos": n,
                            "comision": fee, "costo": costo, "ventaja_real": round(p_lado - avg - fee / n, 4),
                            "ms_senal_a_compra": round((time.perf_counter() - t0_ciclo) * 1000),
                            "sensores_a_favor": fav}
        bot.tg(f"🧪 PAPEL TOMA · {est} · {'🟢 SÍ' if lado == 'SI' else '🔴 NO'} ronda {bot.hhmm(t_close)}\n"
               f"Listado {px_list:.2f} · pagado {avg:.3f} ({n} contratos, comisión ${fee:.2f}) · "
               f"ventaja real {(p_lado - avg - fee / n) * 100:+.1f}¢ · saldo {est} ${st['cuentas'][est]:.2f}")
    guardar(st)


def liquidar(st):
    t = bot.now_utc()
    for tk in list(st["pend"]):
        p = st["pend"][tk]
        if t < bot.parse_ts(p["close"]) + bot.dt.timedelta(seconds=30):
            continue
        try:
            res = (bot.kalshi_market(tk).get("result") or "").lower()
        except Exception:
            continue
        if res not in ("yes", "no"):
            if t > bot.parse_ts(p["close"]) + bot.dt.timedelta(hours=2):
                del st["pend"][tk]
            continue
        for est, o in p["hechas"].items():
            gano = (o["lado"] == "SI") == (res == "yes")
            if gano:
                st["cuentas"][est] = round(st["cuentas"][est] + o["contratos"], 2)
            pnl = round((o["contratos"] if gano else 0) - o["costo"], 2)
            st["n"][est] += 1
            st["w"][est] += int(gano)
            bot.append_csv(F_OPS, {"ticker": tk, "estrategia": est, **o, "resultado": res, "gano": int(gano),
                                   "pnl": pnl, "saldo": st["cuentas"][est]}, OPS)
            n, w = st["n"][est], st["w"][est]
            bot.tg(f"{'✅' if gano else '❌'} PAPEL TOMA · {est} · {pnl:+.2f} USD · {n} ops, {w / n * 100:.0f}% ganadas · "
                   f"saldo {est} ${st['cuentas'][est]:.2f}")
        del st["pend"][tk]
    guardar(st)


# ═══════════════════════════ PÁGINA PARA VER LOS DATOS ═══════════════════════════
WEB_PORT = 8092
STATE_REF = {}


def leer_ops():
    if not os.path.exists(F_OPS):
        return []
    with open(F_OPS, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def resumen():
    st = STATE_REF.get("st") or {}
    ops = leer_ops()
    est = {}
    for k in ("A", "C", "D"):
        x = [r for r in ops if r.get("estrategia") == k]
        n = len(x)
        pnl = sum(float(r["pnl"]) for r in x)
        cost = sum(float(r["costo"]) for r in x)
        pc = [(1.0 if r["gano"] == "1" else 0.0) - float(r["costo"]) / max(1, int(r["contratos"])) for r in x]
        m = sum(pc) / n if n else 0.0
        sd = (sum((v - m) ** 2 for v in pc) / (n - 1)) ** 0.5 if n > 1 else 0.0
        dif = sorted(float(r["precio_pagado"]) - float(r["precio_listado"]) for r in x if r["precio_listado"])
        curva, acc = [], 0.0
        for r in x:
            acc += float(r["pnl"])
            curva.append(round(acc, 2))
        est[k] = {"n": n, "gan": sum(r["gano"] == "1" for r in x), "pnl": round(pnl, 2),
                  "roi": round(pnl / cost * 100, 1) if cost else 0.0, "pc": round(m * 100, 1),
                  "err": round(1.96 * sd / n ** 0.5 * 100, 1) if n > 1 else None,
                  "dif": round(dif[len(dif) // 2] * 100, 1) if dif else None,
                  "saldo": (st.get("cuentas") or {}).get(k), "curva": curva}
    abiertas = []
    for tk, p in (st.get("pend") or {}).items():
        for k, o in p.get("hechas", {}).items():
            abiertas.append({"ticker": tk, "estrategia": k, "cierra": p["close"], **o})
    return {"hora": bot.now_utc().strftime("%Y-%m-%d %H:%M:%S UTC"), "est": est,
            "abiertas": abiertas, "ultimas": ops[-40:][::-1], "vivo": STATE_REF.get("vivo", {})}


PAGINA = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>TOMA · papel</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--tx:#1b1f24;--mut:#667085;--line:#e4e7ec;--up:#12805c;--dn:#c0362c;
--A:#3b6fd8;--C:#b8541f;--D:#7a4fc9}
@media (prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#171a21;--tx:#e6e8eb;--mut:#98a2b3;--line:#262b35;--up:#3fbf8a;--dn:#ef6b5f}}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 system-ui,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:16px}
h1{font-size:20px;margin:0 0 2px}.mut{color:var(--mut)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin:14px 0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px}
.k{font-size:13px;font-weight:600;display:flex;align-items:center;gap:6px}
.dot{width:10px;height:10px;border-radius:50%}
.big{font-size:26px;font-weight:700;margin:6px 0 2px;font-variant-numeric:tabular-nums}
.row{display:flex;justify-content:space-between;font-size:13px;padding:2px 0}
.up{color:var(--up)}.dn{color:var(--dn)}
table{width:100%;border-collapse:collapse;font-size:12.5px;font-variant-numeric:tabular-nums}
th,td{padding:6px 8px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}
th{color:var(--mut);font-weight:600}
.scroll{overflow-x:auto}
h2{font-size:15px;margin:18px 0 8px}
svg{width:100%;height:220px;display:block}
.note{font-size:12px;color:var(--mut);margin-top:6px}
</style></head><body><main>
<h1>TOMA · operaciones en papel</h1>
<div class="mut">Compra al precio real del libro de Kalshi, con comisión. Sin dinero real. <span id="hora"></span></div>
<div class="grid" id="tarjetas"></div>
<div class="card"><div class="k">Ganancia acumulada (USD)</div><svg id="graf" viewBox="0 0 1000 220" preserveAspectRatio="none"></svg>
<div class="note">Con menos de ~300 operaciones por estrategia el resultado puede ser suerte: mira el margen (±) de la ganancia por contrato.</div></div>
<h2>Abiertas</h2><div class="card scroll"><table id="ab"></table></div>
<h2>Últimas 40 cerradas</h2><div class="card scroll"><table id="ult"></table></div>
</main><script>
const COL={A:'var(--A)',C:'var(--C)',D:'var(--D)'};
const NOM={A:'A · V3.1',C:'C · V3.1',D:'D · 4-8 min, mezcla'};
const f=(v,d=2)=>v==null?'—':(+v).toFixed(d);
const sg=v=>v==null?'':(v>0?'up':v<0?'dn':'');
async function load(){
 let j; try{j=await (await fetch('/api')).json()}catch(e){return}
 document.getElementById('hora').textContent='· actualizado '+j.hora;
 document.getElementById('tarjetas').innerHTML=Object.entries(j.est).map(([k,e])=>`
 <div class="card"><div class="k"><span class="dot" style="background:${COL[k]}"></span>${NOM[k]}</div>
 <div class="big ${sg(e.pnl)}">${e.pnl>0?'+':''}${f(e.pnl)} USD</div>
 <div class="row"><span class="mut">Operaciones</span><span>${e.n} · ${e.n?Math.round(e.gan/e.n*100):0}% ganadas</span></div>
 <div class="row"><span class="mut">Por contrato</span><span class="${sg(e.pc)}">${e.pc>0?'+':''}${f(e.pc,1)}¢ ${e.err!=null?'±'+f(e.err,0)+'¢':''}</span></div>
 <div class="row"><span class="mut">Sobre lo invertido</span><span class="${sg(e.roi)}">${f(e.roi,1)}%</span></div>
 <div class="row"><span class="mut">Pagó vs listado (mediana)</span><span>${e.dif==null?'—':(e.dif>0?'+':'')+f(e.dif,1)+'¢'}</span></div>
 <div class="row"><span class="mut">Saldo virtual</span><span>${f(e.saldo)} USD</span></div></div>`).join('');
 // gráfica
 const cs=Object.entries(j.est).filter(([k,e])=>e.curva.length);
 let all=[0];cs.forEach(([k,e])=>all.push(...e.curva));
 const mx=Math.max(...all),mn=Math.min(...all),r=(mx-mn)||1,L=Math.max(2,...cs.map(([k,e])=>e.curva.length));
 const y=v=>210-(v-mn)/r*200;
 let s=`<line x1="0" x2="1000" y1="${y(0)}" y2="${y(0)}" stroke="var(--line)" stroke-width="1.5"/>`;
 cs.forEach(([k,e])=>{s+=`<polyline fill="none" stroke="${COL[k]}" stroke-width="2.5" vector-effect="non-scaling-stroke" points="${[0,...e.curva].map((v,i)=>(i/(L)*1000).toFixed(1)+','+y(v).toFixed(1)).join(' ')}"/>`});
 document.getElementById('graf').innerHTML=s;
 const H=['Ronda','Estr.','Lado','Faltan','Prob.','Listado','Pagado','Contr.','Costo','Ventaja real'];
 document.getElementById('ab').innerHTML='<tr>'+H.map(h=>`<th>${h}</th>`).join('')+'</tr>'+(j.abiertas.length?j.abiertas.map(o=>`<tr><td>${o.ticker.slice(-12)}</td><td>${o.estrategia}</td><td>${o.lado}</td><td>${o.faltan_min}</td><td>${f(o.prob_modelo,2)}</td><td>${f(o.precio_listado,2)}</td><td>${f(o.precio_pagado,3)}</td><td>${o.contratos}</td><td>${f(o.costo)}</td><td class="${sg(o.ventaja_real)}">${f(o.ventaja_real*100,1)}¢</td></tr>`).join(''):'<tr><td colspan="10" class="mut">Ninguna</td></tr>');
 const H2=['Ronda','Estr.','Lado','Listado','Pagado','Contr.','Resultado','P&L','Saldo'];
 document.getElementById('ult').innerHTML='<tr>'+H2.map(h=>`<th>${h}</th>`).join('')+'</tr>'+(j.ultimas.length?j.ultimas.map(o=>`<tr><td>${o.ticker.slice(-12)}</td><td>${o.estrategia}</td><td>${o.lado}</td><td>${f(o.precio_listado,2)}</td><td>${f(o.precio_pagado,3)}</td><td>${o.contratos}</td><td>${o.gano=='1'?'✅ ganó':'❌ perdió'}</td><td class="${sg(+o.pnl)}">${+o.pnl>0?'+':''}${f(o.pnl)}</td><td>${f(o.saldo)}</td></tr>`).join(''):'<tr><td colspan="9" class="mut">Todavía no hay operaciones cerradas</td></tr>');
}
load();setInterval(load,10000);
</script></body></html>"""


class Web(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api"):
            body, ct = json.dumps(resumen()).encode(), "application/json"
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


def iniciar_pagina():
    try:
        host = "0.0.0.0" if "--red" in sys.argv else "127.0.0.1"
        srv = ThreadingHTTPServer((host, WEB_PORT), Web)
    except OSError as e:
        print(f"No pude abrir la página en el puerto {WEB_PORT}: {e}")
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


def main():
    st = cargar()
    STATE_REF["st"] = st
    iniciar_pagina()
    threading.Thread(target=bot.price_loop, daemon=True).start()
    print(f"🧪 PAPEL TOMA · A y C de la V3.1, compra al precio real del libro sin tope · "
          f"cuentas A ${st['cuentas']['A']:.2f} / C ${st['cuentas']['C']:.2f} / D ${st['cuentas']['D']:.2f}\n   Registro: {F_OPS}")
    while True:
        t0 = time.perf_counter()
        try:
            paso(st, t0)
            liquidar(st)
        except KeyboardInterrupt:
            raise
        except Exception as e:
            print(f"[{bot.hhmm(bot.now_utc())}] Error:", e)
        time.sleep(max(0.0, bot.POLL_SEC - (time.perf_counter() - t0)))


if __name__ == "__main__":
    main()
