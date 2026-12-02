"""v1.8.2: saco bolha antiestático e caixa de papelão sugeridos a partir do cadastro VRI (Protheus)."""
from __future__ import annotations

import pytest

from core.erp import StockItem
from core.pack_catalog import choose_bag, choose_box, packaging_items, parse_dims, suggest


@pytest.mark.parametrize("txt,mm", [
    ("SACO BOLHA ANTI-ESTÁTICO 15X18CM", [150, 180]),
    ("SACO BOLHA ANTI-ESTÁTICO 30CM X 40CM", [300, 400]),
    ("EMBALAGEM BOLHA BLINDADA 150MM X 180MM", [150, 180]),
    ("SACO BLINDADO 0,30 X 0,21 DA NEW HORIZON", [300, 210]),
    ("Caixa de Papelão N. 6 de 2 Cores Comp.33cm; Larg.\n27cm. e Alt.18cm.", [330, 270, 180]),
    ("Caixa Papelao Triplex, 52cm. Compr., 45cm Larg., 27,5cm Altura", [520, 450, 275]),
    ("Caixa de Papelao N.4 02 Cores Alt.370mm Larg.230mm Compr.270mm", [270, 230, 370]),
    ("CX.PAPEL.LOG.VRI-NO.1 , SEMI-KRAFT 57 X 51 X 43,5, 02 CORES", [570, 510, 435]),
    ("CAIXA DE PAPELAO LOG.VRI-NO.7 SEMI-KRAFT 565 X 510 X 670.", [565, 510, 670]),
    ("CAIXA DE PAPELAO 6,0 X 6,0 X 3,5 CM", [60, 60, 35]),
])
def test_medidas(txt, mm):
    assert parse_dims(txt) == pytest.approx(mm)


def _cad():
    it = lambda c, d, e="": StockItem(c, d, eng_text=e, has_qty=False)  # noqa: E731
    return [
        it("VC90061", "SACO BOLHA ANTI-ESTÁTICO 15X18CM", "SACO BOLHA ANTI-ESTÁTICO ROSA 15X18CM P/ JV0231G001"),
        it("VC90062", "SACO BOLHA ANTI-ESTÁTICO  23X29CM"),
        it("VC90063", "SACO BOLHA ANTI-ESTÁTICO 30CM X 40CM"),
        it("14261XA079", "EMBALAGEM BOLHA BLINDADA 300MM X 400MM"),
        it("VC90103", "SACO BOLHA 80 X 70 CM"),                                  # não antiestático
        it("VC90013", "CAIXA DE PAPELAO LOGO VRI-N0.6", "Caixa de Papelão N. 6 Comp.33cm; Larg.\n27cm. e Alt.18cm."),
        it("VC90012", "CAIXA DE PAPELAO LOG.VRI-NO.05", "Caixa Papelao Duplex 28cm Compr., / 21cm., Larg., 13cm. Altura"),
        it("14261XA065", "CAIXA PAPELAO 200 X 100 X 80", "CAIXA PAPELAO 0427 200 X 100 X 80 (USADO JV0233)"),
        it("14261XA113", "CJ. DIVISÓRIA TABULEIRO DE PAPELÃO CX Nº10"),
        it("00546", "CAIXA KK 2 PINOS"),
    ]


def test_filtra_sacos_e_caixas():
    pk = {p.code: p for p in packaging_items(_cad())}
    assert set(pk) == {"VC90061", "VC90062", "VC90063", "14261XA079", "VC90013", "VC90012", "14261XA065"}
    assert pk["14261XA065"].dedicated and not pk["VC90013"].dedicated


def test_escolhe_menor_saco_e_caixa_que_cabem():
    pk = packaging_items(_cad())
    # placa 120 x 100, Z 20 -> saco >= 140 x 155 (15x18 cm serve); caixa >= 140 x 120 x 30
    s = suggest(pk, 120, 100, 20, (140, 120, 30))
    assert s.bag.item.code == "VC90061"
    assert s.box.item.code == "VC90012"                    # 280x210x130 (menor genérica que cabe)
    # placa 180 x 150 com Z 74 (dissipador): 23x29 não cabe -> 30x40 (o saco padrão antes da blindada)
    assert choose_bag(pk, 180, 150, 74).item.code == "VC90063"
    assert choose_box(pk, (200, 170, 84)).item.code == "VC90012"


def test_sem_item_indica_compra():
    pk = packaging_items(_cad())
    s = suggest(pk, 800, 500, 40, (820, 520, 50))
    assert s.bag.item is None and s.bag.buy == (550, 850) and "COMPRAR 550 x 850" in s.bag.text
    assert s.box.item is None and s.box.buy == (820, 520, 50)
