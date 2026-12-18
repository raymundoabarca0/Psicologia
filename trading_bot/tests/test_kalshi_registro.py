from kalshi.registro import evaluar, parse_libro, precio_limite_correcto, precio_real_compra

# Bids de SÍ hasta 0,40; bids de NO hasta 0,55 → ask de SÍ = 0,45, ask de NO = 0,60.
RESP = {"orderbook": {"yes": [[38, 100], [40, 25]], "no": [[52, 300], [55, 10]]}}


def test_precio_real_es_uno_menos_bid_contrario():
    libro = parse_libro(RESP)
    assert precio_real_compra(libro, "si") == (0.45, 10)
    assert precio_real_compra(libro, "no") == (0.6, 25)


def test_limite_en_el_bid_no_se_llena():
    libro = parse_libro(RESP)
    f = evaluar("X", libro, "si", 0.40, 1.0)  # el bot pone el bid de SÍ
    assert not f["se_llenaria"] and f["faltaria_centavos"] == 5.0


def test_limite_en_el_ask_real_se_llena():
    libro = parse_libro(RESP)
    f = evaluar("X", libro, "si", 0.45, 1.0)
    assert f["se_llenaria"] and f["contratos_dentro_limite"] == 10


def test_formato_en_dolares():
    libro = parse_libro({"orderbook": {"yes_dollars": [["0.40", "25"]], "no_dollars": [["0.55", "10"]]}})
    assert precio_real_compra(libro, "si") == (0.45, 10)


def test_correccion_no_paga_mas_del_maximo():
    libro = parse_libro(RESP)
    assert precio_limite_correcto(libro, "si", 0.50) == 0.45
    assert precio_limite_correcto(libro, "si", 0.50, max_pago=0.44) is None
