# -*- coding: utf-8 -*-
"""
Blockchain de juguete para aprender (sin dinero real, sin red, todo en tu compu).

Qué enseña, paso a paso:
  1. Billeteras: una llave privada (secreta) firma; la llave pública es tu "dirección".
  2. Transacciones firmadas: nadie puede gastar tus monedas sin tu llave privada.
  3. Comisiones: cada transacción paga una comisión al minero que la mete en un bloque.
  4. Bloques encadenados por hash: cambiar un bloque viejo rompe toda la cadena.
  5. Prueba de trabajo (minado): hay que encontrar un número que dé un hash con ceros al inicio.
  6. Validación: se rechazan firmas falsas y gastos de dinero que no tienes (doble gasto).

Correr:  python cadena.py
Necesita: pip install cryptography
"""
import hashlib
import json
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DIFICULTAD = 4          # ceros al inicio del hash (cada cero extra ≈ 16 veces más trabajo)
RECOMPENSA = 50         # monedas nuevas que gana quien mina un bloque
COMISION_MINIMA = 1     # la red no acepta transacciones que paguen menos


def sha256(datos):
    return hashlib.sha256(json.dumps(datos, sort_keys=True).encode()).hexdigest()


# ─────────────────────────── 1. BILLETERAS ───────────────────────────
class Billetera:
    def __init__(self, nombre):
        self.nombre = nombre
        self._privada = Ed25519PrivateKey.generate()          # NUNCA se comparte
        pub = self._privada.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.direccion = pub.hex()                            # se comparte: es tu "número de cuenta"

    def firmar(self, tx):
        tx["firma"] = self._privada.sign(json.dumps(contenido(tx), sort_keys=True).encode()).hex()
        return tx

    def __repr__(self):
        return f"{self.nombre} ({self.direccion[:10]}…)"


# ─────────────────────────── 2. TRANSACCIONES ───────────────────────
def nueva_tx(de, para, monto, comision):
    return {"de": de.direccion, "para": para.direccion, "monto": monto, "comision": comision, "t": time.time()}


def contenido(tx):
    """Lo que se firma: todo menos la firma misma."""
    return {k: v for k, v in tx.items() if k != "firma"}


def firma_valida(tx):
    if tx["de"] == "RED":                                     # recompensa del minero: no lleva firma
        return True
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(tx["de"])).verify(
            bytes.fromhex(tx["firma"]), json.dumps(contenido(tx), sort_keys=True).encode())
        return True
    except (InvalidSignature, KeyError, ValueError):
        return False


# ─────────────────────────── 3-5. BLOQUES Y CADENA ──────────────────
class Cadena:
    def __init__(self):
        self.bloques = [self._bloque_inicial()]
        self.pendientes = []                                  # "mempool": esperan a ser minadas

    def _bloque_inicial(self):
        b = {"altura": 0, "anterior": "0" * 64, "txs": [], "nonce": 0, "t": 0}
        b["hash"] = sha256({k: v for k, v in b.items() if k != "hash"})
        return b

    def saldo(self, direccion, incluir_pendientes=False):
        s = 0
        txs = [tx for b in self.bloques for tx in b["txs"]]
        if incluir_pendientes:
            txs += self.pendientes
        for tx in txs:
            if tx["para"] == direccion:
                s += tx["monto"]
            if tx["de"] == direccion:
                s -= tx["monto"] + tx["comision"]
        return s

    def enviar(self, tx):
        """La red revisa la transacción antes de aceptarla."""
        if not firma_valida(tx):
            return "❌ rechazada: la firma no corresponde al dueño de las monedas"
        if tx["comision"] < COMISION_MINIMA:
            return f"❌ rechazada: comisión menor a {COMISION_MINIMA}"
        if tx["monto"] <= 0:
            return "❌ rechazada: monto inválido"
        if self.saldo(tx["de"], incluir_pendientes=True) < tx["monto"] + tx["comision"]:
            return "❌ rechazada: no tiene saldo suficiente (intento de doble gasto)"
        self.pendientes.append(tx)
        return "✅ aceptada, esperando a que la minen"

    def minar(self, minero):
        # el minero se lleva la recompensa + todas las comisiones del bloque
        comisiones = sum(tx["comision"] for tx in self.pendientes)
        premio = {"de": "RED", "para": minero.direccion, "monto": RECOMPENSA + comisiones, "comision": 0, "t": time.time()}
        b = {"altura": len(self.bloques), "anterior": self.bloques[-1]["hash"],
             "txs": self.pendientes + [premio], "nonce": 0, "t": time.time()}
        t0 = time.time()
        while True:                                           # prueba de trabajo: probar nonce tras nonce
            h = sha256({k: v for k, v in b.items() if k != "hash"})
            if h.startswith("0" * DIFICULTAD):
                break
            b["nonce"] += 1
        b["hash"] = h
        self.bloques.append(b)
        self.pendientes = []
        return b, time.time() - t0

    # ─────────────────────── 6. VALIDACIÓN ───────────────────────
    def validar(self):
        for i in range(1, len(self.bloques)):
            b, prev = self.bloques[i], self.bloques[i - 1]
            if b["anterior"] != prev["hash"]:
                return f"❌ bloque {i}: no apunta al hash del bloque anterior"
            if sha256({k: v for k, v in b.items() if k != "hash"}) != b["hash"]:
                return f"❌ bloque {i}: su contenido fue alterado (el hash ya no coincide)"
            if not b["hash"].startswith("0" * DIFICULTAD):
                return f"❌ bloque {i}: no tiene prueba de trabajo"
            for tx in b["txs"]:
                if not firma_valida(tx):
                    return f"❌ bloque {i}: tiene una transacción con firma falsa"
        return "✅ cadena válida"


# ─────────────────────────── DEMOSTRACIÓN ───────────────────────────
def paso(titulo):
    print(f"\n{'─' * 60}\n{titulo}\n{'─' * 60}")


if __name__ == "__main__":
    red = Cadena()
    ray, ana, minero = Billetera("Ray"), Billetera("Ana"), Billetera("Minero")

    def saldos():
        for w in (ray, ana, minero):
            print(f"   {w.nombre:7} {red.saldo(w.direccion):>4} monedas")

    paso("1. Billeteras creadas (la dirección es la llave pública)")
    for w in (ray, ana, minero):
        print("  ", w, "→ dirección completa:", w.direccion)

    paso("2. Ray mina el primer bloque y gana la recompensa")
    b, seg = red.minar(ray)
    print(f"   Bloque {b['altura']} minado en {seg:.2f} s tras probar {b['nonce']:,} números")
    print(f"   hash: {b['hash']}  ← empieza con {DIFICULTAD} ceros")
    saldos()

    paso("3. Ray le manda 20 a Ana pagando 2 de comisión")
    print("  ", red.enviar(ray.firmar(nueva_tx(ray, ana, 20, 2))))
    b, seg = red.minar(minero)
    print(f"   El Minero metió la transacción en el bloque {b['altura']} y cobró {RECOMPENSA} + 2 de comisión")
    saldos()

    paso("4. Ataques que la red rechaza")
    falsa = nueva_tx(ana, minero, 10, 1)
    print("   a) Ray intenta gastar las monedas de Ana firmando él:")
    falsa["firma"] = ray._privada.sign(json.dumps(contenido(falsa), sort_keys=True).encode()).hex()
    print("     ", red.enviar(falsa))
    print("   b) Ana intenta mandar 100 teniendo solo 20:")
    print("     ", red.enviar(ana.firmar(nueva_tx(ana, ray, 100, 1))))
    print("   c) Ana intenta gastar sus 20 dos veces antes de que se mine (doble gasto):")
    print("      primera:", red.enviar(ana.firmar(nueva_tx(ana, ray, 15, 1))))
    print("      segunda:", red.enviar(ana.firmar(nueva_tx(ana, minero, 15, 1))))
    print("   d) Una transacción sin comisión:")
    print("     ", red.enviar(ray.firmar(nueva_tx(ray, ana, 5, 0))))
    red.minar(minero)
    saldos()

    paso("5. Alguien altera un bloque viejo para quedarse con más monedas")
    print("   Antes:", red.validar())
    red.bloques[2]["txs"][0]["monto"] = 1000                  # cambia 20 → 1000 en el bloque 2
    print("   Después de cambiar 20 → 1000 en el bloque 2:", red.validar())
    print("   Para que pase tendría que volver a minar ese bloque Y todos los siguientes,")
    print("   más rápido que el resto de la red. Eso es lo que hace segura a una blockchain.")

    paso("Resumen")
    print("   • La llave privada es tu dinero: si la pierdes o te la roban, se acabó.")
    print("   • La comisión paga a quien mantiene la red; sin mineros/validadores no hay red.")
    print("   • La seguridad viene de que MUCHOS validen; con uno solo (como aquí) no vale nada.")
    print(f"   • Prueba: cambia DIFICULTAD a {DIFICULTAD + 1} y verás que minar tarda ~16 veces más.")
