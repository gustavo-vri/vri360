"""Expedição do lote: colmeia com andares, limite de peso, caixa individual + master."""
import math

from core.shipping import ShippingParams, estimate_board_weight_g, plan_shipping
from render.shipping_renderer import render_shipping

INDIV = (120, 100, 35)          # caixa individual (X+20, Y+20, Z+10) de uma placa 100 x 80, Z 25


def _plan(lot, **kw):
    return plan_shipping(lot, 100, 80, 25, INDIV, 60, 6, ShippingParams(**kw))


def test_peso_estimado_da_placa():
    g = estimate_board_weight_g(100, 80, 60, 6)
    assert 30 < g < 50            # 100x80x1,6 FR-4 ≈ 23,7 g + componentes


def test_lote_grande_vai_em_colmeia_com_andares_e_caixas_iguais():
    pl = _plan(1000)
    c = pl.colmeia
    assert pl.mode == "colmeia" and c.layers >= 2
    assert c.boxes * c.fill >= 1000 and c.fill <= c.per_box
    assert c.box_weight_kg <= 12.0
    assert all(a <= b for a, b in zip(sorted(c.inner[:2], reverse=True), (600, 400))) and c.inner[2] <= 400
    assert c.dividers == c.boxes * c.layers
    assert c.separators == c.boxes * (c.layers - 1 + 2)        # entre andares + fundo e topo
    assert ("Saco bolha antiestático", 1000) == pl.materials[0][:2]


def test_peso_maximo_limita_placas_por_caixa():
    leve = _plan(1000, board_weight_g=40)
    pesada = _plan(1000, board_weight_g=400)
    assert pesada.colmeia.per_box < leve.colmeia.per_box
    assert pesada.colmeia.box_weight_kg <= 12.0
    assert "peso" in pesada.colmeia.limit


def test_andares_maximos_respeitados():
    pl = _plan(1000, max_layers=1)
    assert pl.colmeia.layers == 1
    pl2 = _plan(1000, max_layers=2)
    assert pl2.colmeia.per_box >= pl.colmeia.per_box


def test_lote_pequeno_caixa_individual_e_master():
    pl = _plan(3)
    assert pl.mode == "individual" and pl.master is None               # abaixo de 5 caixas
    pl = _plan(12)
    assert pl.mode == "individual" and pl.master is not None
    m = pl.master
    assert m.per_master >= 12 and m.masters == 1
    assert m.inner[0] >= m.a * m.indiv_outer[0] or m.inner[0] >= m.a * m.indiv_outer[1]
    assert m.master_weight_kg <= 15.0


def test_modo_forcado_e_limiar_ajustavel():
    assert _plan(12, mode="colmeia").mode == "colmeia"
    assert _plan(1000, mode="individual").mode == "individual"
    assert _plan(12, colmeia_from=10).mode == "colmeia"
    assert _plan(12, master_from=20).master is None


def test_parametros_salvos_e_restaurados():
    p = ShippingParams(max_layers=4, col_max_dims=(500, 300, 300), mode="colmeia")
    q = ShippingParams.from_dict(p.to_dict())
    assert q.max_layers == 4 and q.col_max_dims == (500, 300, 300) and q.mode == "colmeia"


def test_desenho_da_expedicao():
    for lot in (3, 12, 500):
        png = render_shipping(_plan(lot), dpi=60)
        assert png[:4] == b"\x89PNG"
    assert math.isclose(_plan(500).total_weight_kg, _plan(500).total_weight_kg)
