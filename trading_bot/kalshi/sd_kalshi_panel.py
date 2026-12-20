# -*- coding: utf-8 -*-
"""
SD Kalshi BTC 15M — PANEL EN VIVO (solo lectura: no manda órdenes, no toca tu cuenta).

Página con estilo neón que se abre sola en http://localhost:8093 y se actualiza cada 2 s:
  · Ronda actual: objetivo, BTC ahora, distancia y cuenta regresiva, con gráfica de BTC en la ronda.
  · Libro de Kalshi REAL: precio de compra de SÍ/NO (1 − mejor bid contrario), spread y contratos de cada lado.
  · Probabilidades: mercado (libro) · tu modelo · mezcla 50/50 y ventaja real después de comisión.
  · Indicadores: RSI 1m y 5m, EMA 9/21/50, momentum, volatilidad, ballenas, flujo, derivados, zonas.
  · Señal unificada (reglas de la estrategia D del TOMA):
        ENTRAR  → faltan 4–8 min y la mezcla supera el precio real del libro por ≥ 3¢ con comisión.
        ESPERAR → fuera de esa ventana o sin ventaja.
        ENTRADA VENCIDA → hubo señal pero el precio real ya subió por encima del límite.
        NO OPERAR → faltan menos de 2 min.
  · Historial de la D si tienes corriendo el TOMA en la misma carpeta (kalshi_toma_operaciones.csv).

Nada de esto es una ventaja probada: es para VER los datos. La D se está midiendo en el TOMA.
Necesita sd_kalshi_btc15m_real.py en la misma carpeta.

Uso:  python sd_kalshi_panel.py            (solo en esta compu)
      python sd_kalshi_panel.py --red      (también desde tu celular en la misma red wifi: http://IP-DE-TU-PC:8093)
      python sd_kalshi_panel.py --telegram (además avisa por Telegram cuando aparezca ENTRAR)
"""
import csv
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
D_MIN_LEFT, D_MAX_LEFT, D_MIN_EDGE, D_PESO = 4.0, 8.0, 0.03, 0.5
F_TOMA = os.path.join(AQUI, "kalshi_toma_operaciones.csv")
V = {"estado": "Iniciando…"}               # lo que ve la página
LENTO = {"t": 0.0}                          # datos que se recalculan cada ~10 s
SERIE = {"tk": None, "pts": []}             # BTC durante la ronda
SEN = {"tk": None, "lado": None, "lim": None, "t": None, "aviso": False}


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


def libro_completo(tk):
    js = bot.get(f"{bot.KALSHI}/markets/{tk}/orderbook", {"depth": 10}, tries=2)
    lv = bot.book_levels(js)
    q_si, q_no = sum(q for _, q in lv["SI"]), sum(q for _, q in lv["NO"])
    return lv, q_si, q_no


def datos_lentos(tk, idx, strike, price):
    md = bot.market_data(price)
    try:
        bot.update_flow(tk)
    except Exception:
        pass
    der = bot.derivs()
    lv = bot.levels(idx, md["sigma"])
    sens, scoreB = bot.build_sensors(md, der, bot.zone_sensor(idx, strike, lv))
    k = bot.get(f"{bot.BINANCE}/klines", {"symbol": bot.SYMBOL, "interval": "1m", "limit": 150})
    c1 = [float(x[4]) for x in k]
    c5 = c1[4::5] if len(c1) >= 75 else c1
    try:
        velas = bot.chart_candles()
    except Exception:
        velas = []
    LENTO.update({"t": time.time(), "md": md, "sens": sens, "rsi1": rsi(c1), "rsi5": rsi(c5[-60:]),
                  "velas": velas[-45:]})


def ciclo():
    m = bot.kalshi_current_market()
    if not m:
        V.update({"estado": "Sin ronda abierta en Kalshi"})
        return
    tk = m["ticker"]
    t = bot.now_utc()
    t_close = bot.parse_ts(m["close_time"])
    left = (t_close - t).total_seconds() / 60.0
    strike = bot.fnum(m.get("floor_strike"))
    if not strike:
        V.update({"estado": "Esperando el objetivo de la ronda"})
        return
    idx, srcs = bot.index_price()
    price = srcs.get("Coinbase", idx)
    if SERIE["tk"] != tk:
        SERIE.update({"tk": tk, "pts": []})
        SEN.update({"tk": tk, "lado": None, "lim": None, "t": None, "aviso": False})
        LENTO["t"] = 0.0
    SERIE["pts"].append([round(time.time()), round(idx, 2)])
    SERIE["pts"] = SERIE["pts"][-600:]
    if time.time() - LENTO["t"] > 10:
        datos_lentos(tk, idx, strike, price)
    md, sens = LENTO["md"], LENTO["sens"]

    lv, q_si, q_no = libro_completo(tk)
    yb = lv["SI"][0][0] if lv["SI"] else None
    nb = lv["NO"][0][0] if lv["NO"] else None
    ya = round(1 - nb, 4) if nb is not None else None
    na = round(1 - yb, 4) if yb is not None else None
    mid = (ya + yb) / 2 if ya and yb else None

    pm = bot.model_prob(price, strike, left, md["sigma"], md["scoreA"])
    pmix = D_PESO * pm + (1 - D_PESO) * mid if mid is not None else None
    ev_y = pmix - ya - bot.fee(ya) if pmix is not None and ya else None
    ev_n = (1 - pmix) - na - bot.fee(na) if pmix is not None and na else None
    lado = None
    if ev_y is not None and ev_n is not None:
        lado = "SI" if ev_y >= ev_n else "NO"
    ev = (ev_y if lado == "SI" else ev_n) if lado else None
    px = (ya if lado == "SI" else na) if lado else None
    fav, con = bot.consensus(sens, lado) if lado else (0, 0)

    # ── señal unificada ──
    if left < bot.MIN_LEFT:
        estado, razon = "NO OPERAR", "faltan menos de 2 min"
    elif SEN["lado"]:
        pxs = ya if SEN["lado"] == "SI" else na
        if pxs is not None and pxs > SEN["lim"] + 1e-9:
            estado, razon = "ENTRADA VENCIDA", f"el precio real subió a {pxs:.2f} (límite {SEN['lim']:.2f})"
        else:
            estado, razon = "ENTRAR", f"{'SÍ' if SEN['lado'] == 'SI' else 'NO'} hasta {SEN['lim']:.2f}"
    elif D_MIN_LEFT <= left <= D_MAX_LEFT and ev is not None and ev >= D_MIN_EDGE:
        lim = round(min(0.99, px + 0.01), 2)
        SEN.update({"lado": lado, "lim": lim, "t": t.isoformat()})
        estado, razon = "ENTRAR", f"{'SÍ' if lado == 'SI' else 'NO'} hasta {lim:.2f}"
    elif not (D_MIN_LEFT <= left <= D_MAX_LEFT):
        estado, razon = "ESPERAR", ("la ventana abre faltando 8 min" if left > D_MAX_LEFT else "ventana cerrada")
    else:
        estado, razon = "ESPERAR", f"ventaja {ev * 100:+.1f}¢ (necesita +{D_MIN_EDGE * 100:.0f}¢)" if ev is not None else "sin libro"
    if estado == "ENTRAR" and "--telegram" in sys.argv and not SEN["aviso"]:
        SEN["aviso"] = True
        bot.tg(f"📟 PANEL · ENTRAR {razon} · ronda {bot.hhmm(t_close)} · faltan {left:.1f} min\n"
               f"Mezcla {pmix * 100:.0f}% · ventaja {ev * 100:+.1f}¢ · sensores {fav}/5 (sin ventaja probada)")

    s_list = [{"k": k, "n": x["n"], "v": round(x["v"], 3), "d": x["d"], "info": bool(x.get("info"))} for k, x in sens.items()]
    mom5 = md["mom5"]
    giro = None
    if abs(mom5) > 1.2 and math.copysign(1, mom5) != math.copysign(1, md["trend"] or 1e-9):
        giro = "↑ posible giro al alza" if mom5 > 0 else "↓ posible giro a la baja"
    V.clear()
    V.update({
        "estado": "En vivo", "hora": t.strftime("%H:%M:%S UTC"), "ticker": tk, "cierre": bot.hhmm(t_close),
        "faltan_s": int((t_close - t).total_seconds()), "objetivo": strike, "btc": idx, "srcs": srcs,
        "dist": idx - strike, "sigma": md["sigma"], "serie": SERIE["pts"], "velas": LENTO["velas"],
        "libro": {"ya": ya, "na": na, "yb": yb, "nb": nb, "q_si": round(q_si), "q_no": round(q_no),
                  "spread": round((ya - yb) * 100, 1) if ya and yb else None},
        "prob": {"mercado": mid, "modelo": pm, "mezcla": pmix},
        "ev": {"SI": ev_y, "NO": ev_n}, "lado": lado, "fav": fav, "con": con,
        "senal": {"estado": estado, "razon": razon, "ventana": [D_MIN_LEFT, D_MAX_LEFT]},
        "ind": {"rsi1": LENTO["rsi1"], "rsi5": LENTO["rsi5"], "ema": md["ema"], "mom5": mom5, "mom15": md["mom15"],
                "ch": md["ch"], "buy_pct": md["buy_pct"], "giro": giro},
        "sens": s_list, "hist": historial(),
    })


def historial():
    if not os.path.exists(F_TOMA):
        return None
    with open(F_TOMA, encoding="utf-8", newline="") as f:
        x = [r for r in csv.DictReader(f) if r.get("estrategia") == "D"]
    if not x:
        return {"n": 0}
    pnl = sum(float(r["pnl"]) for r in x)
    pc = [(1.0 if r["gano"] == "1" else 0.0) - float(r["costo"]) / max(1, int(r["contratos"])) for r in x]
    m = sum(pc) / len(pc)
    sd = (sum((v - m) ** 2 for v in pc) / (len(pc) - 1)) ** 0.5 if len(pc) > 1 else 0
    return {"n": len(x), "gan": sum(r["gano"] == "1" for r in x), "pnl": round(pnl, 2), "pc": round(m * 100, 1),
            "err": round(1.96 * sd / len(pc) ** 0.5 * 100, 1) if len(pc) > 1 else None,
            "ult": [{"r": r["ticker"][-12:], "l": r["lado"], "p": r["precio_pagado"], "g": r["gano"], "pnl": r["pnl"]}
                    for r in x[-8:][::-1]]}


def bucle():
    threading.Thread(target=bot.price_loop, daemon=True).start()
    while True:
        t0 = time.time()
        try:
            ciclo()
        except Exception as e:
            V["estado"] = f"Error: {str(e)[:120]}"
            print("Error:", e)
        time.sleep(max(0.5, 2.5 - (time.time() - t0)))


PAGINA = r"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Panel Kalshi BTC 15m</title>
<style>
:root{--bg:#05070d;--card:#0b1120;--line:#1b2a44;--tx:#d9e6ff;--mut:#7f93b5;--cy:#27e1ff;--gr:#2bff9a;--rd:#ff3d6e;--yl:#ffd23f;--vi:#b07cff}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#0d1f3d 0,var(--bg) 60%);color:var(--tx);
font:14px/1.4 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
main{max-width:1200px;margin:0 auto;padding:14px}
.top{display:flex;flex-wrap:wrap;gap:10px;align-items:baseline;justify-content:space-between}
h1{margin:0;font-size:18px;letter-spacing:.08em;color:var(--cy);text-shadow:0 0 12px #27e1ff88}
.mut{color:var(--mut)}.gr{color:var(--gr)}.rd{color:var(--rd)}.yl{color:var(--yl)}.cy{color:var(--cy)}
.grid{display:grid;grid-template-columns:repeat(12,1fr);gap:12px;margin-top:12px}
.c{background:linear-gradient(180deg,#0d1528,#0a0f1d);border:1px solid var(--line);border-radius:12px;padding:12px;
box-shadow:inset 0 0 0 1px #ffffff05,0 0 18px #27e1ff10;grid-column:span 12}
@media(min-width:900px){.s4{grid-column:span 4}.s6{grid-column:span 6}.s8{grid-column:span 8}.s5{grid-column:span 5}.s7{grid-column:span 7}}
.t{font-size:11px;letter-spacing:.14em;text-transform:uppercase;color:var(--cy);margin-bottom:8px}
.big{font-size:clamp(20px,5.2vw,30px);font-weight:800;letter-spacing:.02em;overflow-wrap:anywhere}
.sig{text-align:center;padding:16px 10px;border-radius:12px;border:2px solid var(--line)}
.sig .big{font-size:clamp(26px,7vw,34px)}
.ENTRAR{border-color:var(--gr);box-shadow:0 0 28px #2bff9a55;color:var(--gr)}
.ESPERAR{border-color:var(--yl);box-shadow:0 0 22px #ffd23f33;color:var(--yl)}
.VENCIDA{border-color:var(--rd);box-shadow:0 0 22px #ff3d6e44;color:var(--rd)}
.NO{border-color:#5a6785;color:#9aa7c4}
.row{display:flex;justify-content:space-between;gap:8px;padding:3px 0;border-bottom:1px dashed #1b2a4466}
.row:last-child{border-bottom:0}
.bar{height:8px;background:#12203a;border-radius:6px;overflow:hidden;position:relative}
.bar>i{position:absolute;top:0;bottom:0;border-radius:6px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.box{border:1px solid var(--line);border-radius:10px;padding:10px;text-align:center}
.box .big{font-size:24px}
svg{width:100%;display:block}
.sens .row{align-items:center}.sens .bar{width:42%}
.pill{display:inline-block;padding:1px 8px;border-radius:999px;border:1px solid var(--line);font-size:11px}
.warn{font-size:11.5px;color:var(--mut);margin-top:8px}
table{width:100%;border-collapse:collapse;font-size:12px}td{padding:4px 6px;border-bottom:1px solid #1b2a4466}
</style></head><body><main>
<div class="top"><h1>◢ PANEL KALSHI · BTC 15 MIN</h1><span class="mut" id="hora">conectando…</span></div>
<div class="grid">
 <div class="c s8"><div class="t">Ronda <span id="tk"></span></div>
  <div class="two"><div><div class="mut">Objetivo</div><div class="big" id="obj">—</div></div>
  <div><div class="mut">BTC ahora</div><div class="big" id="btc">—</div><div id="dist"></div></div></div>
  <svg id="graf" viewBox="0 0 800 230" preserveAspectRatio="none" style="height:230px;margin-top:8px"></svg>
  <div class="mut" style="font-size:11px">Línea amarilla = objetivo · velas 1 min · línea cian = BTC en esta ronda</div></div>
 <div class="c s4"><div class="t">Señal unificada</div>
  <div class="sig" id="sigbox"><div class="mut" id="reloj" style="font-size:22px">--:--</div><div class="big" id="sig">—</div><div id="razon" class="mut"></div></div>
  <div class="row" style="margin-top:10px"><span class="mut">Lado con más ventaja</span><span id="lado">—</span></div>
  <div class="row"><span class="mut">Ventaja real (con comisión)</span><span id="ev">—</span></div>
  <div class="row"><span class="mut">Sensores a favor</span><span id="fav">—</span></div>
  <div class="warn">Reglas de la estrategia D (4–8 min, ventaja ≥ 3¢ sobre el precio REAL). Todavía en prueba: no es ventaja probada.</div></div>

 <div class="c s5"><div class="t">Libro de órdenes Kalshi (real)</div>
  <div class="two"><div class="box"><div class="mut">Comprar SÍ ▲</div><div class="big gr" id="ya">—</div><div class="mut" id="yb"></div></div>
  <div class="box"><div class="mut">Comprar NO ▼</div><div class="big rd" id="na">—</div><div class="mut" id="nb"></div></div></div>
  <div style="margin-top:10px" class="row"><span class="mut">Contratos esperando (10 niveles)</span><span id="qq">—</span></div>
  <div class="bar" style="height:12px"><i id="qbar" style="left:0;background:var(--gr)"></i></div>
  <div class="row"><span class="mut">Spread</span><span id="spr">—</span></div></div>

 <div class="c s7"><div class="t">Probabilidad de que cierre ARRIBA del objetivo</div><div id="probs"></div>
  <div class="warn">Mercado = precio medio del libro real. Modelo = tu modelo A. Mezcla = 50/50 (lo que usa la señal).</div></div>

 <div class="c s6"><div class="t">Indicadores</div><div id="ind"></div></div>
 <div class="c s6 sens"><div class="t">Sensores (5 votan · 4 solo info)</div><div id="sens"></div></div>
 <div class="c s12"><div class="t">Historial estrategia D (del TOMA)</div><div id="hist" class="mut">Corre el TOMA en esta carpeta para ver el historial.</div></div>
</div></main><script>
const $=id=>document.getElementById(id);
const f=(v,d=2)=>v==null||isNaN(v)?'—':(+v).toFixed(d);
const usd=v=>v==null?'—':'$'+(+v).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
let D=null,base=0;
function reloj(){if(!D)return;const s=Math.max(0,D.faltan_s-Math.round((Date.now()-base)/1000));$('reloj').textContent=String(Math.floor(s/60)).padStart(2,'0')+':'+String(s%60).padStart(2,'0')}
setInterval(reloj,500);
function bar(p,col){return `<div class="bar"><i style="left:0;width:${Math.max(0,Math.min(100,p*100))}%;background:${col};box-shadow:0 0 10px ${col}"></i></div>`}
function grafica(d){
 const v=d.velas||[],s=d.serie||[];let ys=[d.objetivo,...s.map(x=>x[1])];v.forEach(x=>ys.push(x[2],x[3]));
 const mx=Math.max(...ys),mn=Math.min(...ys),r=(mx-mn)||1,Y=y=>220-(y-mn)/r*210;
 let o='';const n=v.length||1,w=760/n;
 v.forEach((x,i)=>{const up=x[4]>=x[1],c=up?'#2bff9a':'#ff3d6e',cx=i*w+w/2;   // [t, apertura, máx, mín, cierre]
  o+=`<line x1="${cx}" x2="${cx}" y1="${Y(x[2])}" y2="${Y(x[3])}" stroke="${c}" stroke-width="1" opacity=".55"/>`+
  `<rect x="${cx-w*.32}" width="${w*.64}" y="${Y(Math.max(x[1],x[4]))}" height="${Math.max(1,Math.abs(Y(x[1])-Y(x[4])))}" fill="${c}" opacity=".55"/>`});
 o+=`<line x1="0" x2="800" y1="${Y(d.objetivo)}" y2="${Y(d.objetivo)}" stroke="#ffd23f" stroke-dasharray="6 5" stroke-width="1.5"/>`;
 if(s.length>1){const t0=s[0][0],t1=Math.max(s[s.length-1][0],t0+1);
  o+=`<polyline fill="none" stroke="#27e1ff" stroke-width="2.2" style="filter:drop-shadow(0 0 4px #27e1ff)" points="${s.map(x=>(560+(x[0]-t0)/(t1-t0)*230).toFixed(1)+','+Y(x[1]).toFixed(1)).join(' ')}"/>`}
 $('graf').innerHTML=o}
async function load(){
 let d;try{d=await (await fetch('/api')).json()}catch(e){$('hora').textContent='sin conexión con el bot';return}
 if(d.estado!=='En vivo'){$('hora').textContent=d.estado;return}
 D=d;base=Date.now();reloj();
 $('hora').textContent='en vivo · '+d.hora+' · cierra '+d.cierre+' (MX)';$('tk').textContent=d.ticker;
 $('obj').textContent=usd(d.objetivo);$('btc').textContent=usd(d.btc);
 const up=d.dist>=0;$('dist').innerHTML=`<span class="${up?'gr':'rd'}">${up?'▲':'▼'} ${usd(Math.abs(d.dist))} ${up?'arriba':'abajo'}</span> <span class="mut">· σ1m ${f(d.sigma,1)}</span>`;
 grafica(d);
 const S=d.senal,cls=S.estado==='ENTRAR'?'ENTRAR':S.estado==='ESPERAR'?'ESPERAR':S.estado==='ENTRADA VENCIDA'?'VENCIDA':'NO';
 $('sigbox').className='sig '+cls;$('sig').textContent=S.estado;$('razon').textContent=S.razon;
 $('lado').innerHTML=d.lado?(d.lado==='SI'?'<span class="gr">SÍ ▲</span>':'<span class="rd">NO ▼</span>'):'—';
 const ev=d.lado?d.ev[d.lado]:null;$('ev').innerHTML=ev==null?'—':`<span class="${ev>=0.03?'gr':ev>0?'yl':'rd'}">${ev>0?'+':''}${f(ev*100,1)}¢</span>`;
 $('fav').textContent=d.lado?`${d.fav}/5 a favor · ${d.con} en contra`:'—';
 const L=d.libro;$('ya').textContent=f(L.ya);$('na').textContent=f(L.na);
 $('yb').textContent='mejor bid SÍ '+f(L.yb);$('nb').textContent='mejor bid NO '+f(L.nb);
 const tq=(L.q_si+L.q_no)||1;$('qq').innerHTML=`<span class="gr">SÍ ${L.q_si.toLocaleString()}</span> · <span class="rd">NO ${L.q_no.toLocaleString()}</span>`;
 $('qbar').style.width=(L.q_si/tq*100)+'%';$('qbar').parentNode.style.background='var(--rd)';
 $('spr').textContent=L.spread==null?'—':L.spread+'¢';
 const P=d.prob;$('probs').innerHTML=[['Mercado',P.mercado,'#27e1ff'],['Tu modelo',P.modelo,'#b07cff'],['Mezcla',P.mezcla,'#2bff9a']].map(([n,v,c])=>
  `<div class="row"><span>${n}</span><span style="color:${c}">${v==null?'—':f(v*100,1)+'%'}</span></div>${bar(v||0,c)}`).join('');
 const I=d.ind,rc=v=>v==null?'':v>70?'rd':v<30?'gr':'';
 $('ind').innerHTML=`
  <div class="row"><span class="mut">RSI 1m / 5m</span><span><b class="${rc(I.rsi1)}">${f(I.rsi1,1)}</b> / <b class="${rc(I.rsi5)}">${f(I.rsi5,1)}</b></span></div>
  <div class="row"><span class="mut">EMA 9 / 21 / 50</span><span>${I.ema.map(x=>f(x,0)).join(' / ')}</span></div>
  <div class="row"><span class="mut">Alineación EMA</span><span>${I.ema[0]>I.ema[1]&&I.ema[1]>I.ema[2]?'<span class="gr">alcista</span>':I.ema[0]<I.ema[1]&&I.ema[1]<I.ema[2]?'<span class="rd">bajista</span>':'<span class="yl">cruzadas</span>'}</span></div>
  <div class="row"><span class="mut">Momentum 5m / 15m (σ)</span><span>${f(I.mom5,2)} / ${f(I.mom15,2)}</span></div>
  <div class="row"><span class="mut">Compras agresivas 5m</span><span>${f(I.buy_pct,0)}%</span></div>
  <div class="row"><span class="mut">BTC 1h / 4h / 24h</span><span>${['1h','4h','24h'].map(k=>I.ch[k]==null?'—':(I.ch[k]>0?'+':'')+f(I.ch[k],2)+'%').join(' / ')}</span></div>
  <div class="row"><span class="mut">Giro (sin validar)</span><span class="${I.giro?'yl':'mut'}">${I.giro||'no'}</span></div>
  <div class="row"><span class="mut">Fuentes BTC</span><span>${Object.entries(d.srcs).map(([k,v])=>k+' '+f(v,0)).join(' · ')}</span></div>`;
 $('sens').innerHTML=d.sens.map(s=>{const c=s.v>0.15?'#2bff9a':s.v<-0.15?'#ff3d6e':'#7f93b5';
  return `<div class="row"><span title="${s.d}">${s.info?'<span class="mut">':''}${s.n}${s.info?'</span>':''}</span>
  <div class="bar"><i style="left:${s.v>=0?50:50+s.v*50}%;width:${Math.abs(s.v)*50}%;background:${c};box-shadow:0 0 8px ${c}"></i><i style="left:50%;width:1px;background:#3a4a6a"></i></div></div>`}).join('');
 const H=d.hist;if(H&&H.n){$('hist').innerHTML=`<div class="row"><span>${H.n} operaciones · ${Math.round(H.gan/H.n*100)}% ganadas</span>
  <span class="${H.pnl>=0?'gr':'rd'}">${H.pnl>0?'+':''}${f(H.pnl)} USD · ${H.pc>0?'+':''}${f(H.pc,1)}¢/contrato ${H.err!=null?'±'+f(H.err,0)+'¢':''}</span></div>
  <table>${H.ult.map(o=>`<tr><td>${o.r}</td><td>${o.l}</td><td>${f(o.p,2)}</td><td>${o.g=='1'?'✅':'❌'}</td><td class="${+o.pnl>=0?'gr':'rd'}">${f(o.pnl)}</td></tr>`).join('')}</table>`}
 else if(H){$('hist').textContent='La D del TOMA todavía no tiene operaciones cerradas.'}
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


def main():
    host = "0.0.0.0" if "--red" in sys.argv else "127.0.0.1"
    srv = ThreadingHTTPServer((host, PORT), Web)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://localhost:{PORT}"
    print(f"📟 Panel Kalshi BTC 15m (solo lectura) en {url}" +
          (" · desde el celular: http://IP-DE-ESTA-PC:8093 (misma red wifi)" if host == "0.0.0.0" else ""))
    if "--sin-navegador" not in sys.argv:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    bucle()


if __name__ == "__main__":
    main()
