"""v1.9: estrutura do Protheus como BOM e contagem cruzando BOM + centroide + Gerber."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.bom import TECH_MEC, TECH_NAO, TECH_PTH, TECH_SMD, parse_bom_rows
from core.bom_protheus import choose_by_placements, expand_br, mpns_from_text, norm_des
from core.pnp import Placement, parse_pnp


@pytest.mark.parametrize("txt,exp", [
    ("Q26 À 30,Q104", ["Q26", "Q27", "Q28", "Q29", "Q30", "Q104"]),
    ("ci1 à 3, 28, 29,63", ["CI1", "CI2", "CI3", "CI28", "CI29", "CI63"]),
    ("R5,9 Á 11,15", ["R5", "R9", "R10", "R11", "R15"]),
    ("RR2(A~C) ,RR3-A,RR3E,RR3G~H", ["RR2-A", "RR2-B", "RR2-C", "RR3-A", "RR3E", "RR3-G", "RR3-H"]),
    ("RR1(A-B)RR5(A-B)", ["RR1-A", "RR1-B", "RR5-A", "RR5-B"]),
    ("D51,51a,52", ["D51", "D51A", "D52"]),
    ("MP NIVAUX", ["MP", "NIVAUX"]),
    ("RJTG1  à  RJTG3", ["RJTG1", "RJTG2", "RJTG3"]),
    ("AUT1,2, N1,2", ["AUT1", "AUT2", "N1", "N2"]),
    ("SEGG, -12V, 5V, 12V, 20F, 3V3", ["SEGG", "-12V", "5V", "12V", "20F", "3V3"]),
    ("C73,74,74A,7AB", ["C73", "C74", "C74A", "C7AB"]),
    ("CONF. LISTA", []),
])
def test_designadores(txt, exp):
    assert expand_br(txt) == exp


def test_part_numbers_do_texto_de_engenharia():
    t = ("Resistor 2512 100R\nSMW2100RJT(7-1676966-3) TE\nBC807-25,215 NXP\nTLP620-4(GB-LF1,F) - TOSHIBA\n"
         "ref. RC2512JK-0710RL fabr. yag\nAtenção CQ: inspecionar\n2322 730 61181L PHYCOMP\n"
         "APLICADO PARA PRODUTO JV0151")
    assert mpns_from_text(t) == ["SMW2100RJT", "7-1676966-3", "BC807-25,215", "TLP620-4(GB-LF1,F)",
                                 "RC2512JK-0710RL", "232273061181L"]
    assert norm_des("RR3-E") == norm_des("RR3E") and norm_des("-12V") != norm_des("12V")


HDR = ["", "Pai", "Alt.", "Sequência", "Filho", "Tipo", "Qtde Ligação", "Fixa Qtde", "Perda", "Uso Mrp",
       "Medida 1", "Medida 2", "Qtde Peças", "Posição Desenho", "Qtde Desenho", "Comentário", "Posto Entrega",
       "Local", "Sub Local", "Validade Fim", "Validade Início", "Ajuste Lead Time", "Descrição Pai",
       "Descrição Filho", "Medida 1 Alter.", "Medida 2 Alter.", "Medida 3 Ater.", "Comprador",
       "Mais Baixo Nível", "Peça Crítica", "Texto Engenharia Filho ", "Ativo Inativo Pai", "Ativo Inativo Filho"]


def _row(pai, alt, filho, qty, pos, des, desc, eng):
    r = [""] * len(HDR)
    r[1], r[2], r[4], r[6], r[13], r[15], r[23], r[30] = pai, alt, filho, qty, pos, des, desc, eng
    r[31] = r[32] = "Ativo"
    return r


def _estrutura():
    rows = [["#EXCEL#", "Consulta das Estruturas"], ["", "28/11/2026"], HDR]
    for alt in ("1", "2"):
        rows += [
            _row("JV1", alt, "13432BA194", 3.0, "SMD", "R1 à 3", "RESISTOR SMD 0805 200R 1%",
                 "RES 0805 200R\nRC0805FR-07200RL YAGEO\nCRCW0805200RFKEBC VISHAY"),
            _row("JV1", alt, "73430NM016", 2.0, "PTH", "K1, 2" if alt == "1" else "CONF. LISTA",
                 "RELÉ MINIATURA 12V PARA PCI", "RELE\nG5V-2-12VDC OMRON"),
            _row("JV1", alt, "13426BA187", 1.0, "SMD" if alt == "1" else "PTH", "D1", "DIODO ZENER",
                 "Z\nSMBJ5339B MCC"),
            _row("JV1", alt, "JP0151X003S09", 1.0, "", "", "P.C.I. JP0151 S09", "Conforme Gerber"),
            _row("JV1", alt, "14261XA078", 1.0, "", "", "EMBALAGEM BOLHA BLINDADA 360MM X 480MM", "Embalagem"),
        ]
    return rows


def test_estrutura_protheus_como_bom():
    bom = parse_bom_rows(_estrutura(), "Consulta_das_Estruturas.xls")
    assert set(bom.structures) == {"JV1 alt. 1", "JV1 alt. 2"} and bom.structure == "JV1 alt. 1"
    by = {ln.vri_code: ln for ln in bom.lines}
    r = by["13432BA194"]
    assert r.designators == ["R1", "R2", "R3"] and r.tech == TECH_SMD
    assert r.part_number == "RC0805FR-07200RL" and r.alt_part_numbers == ["CRCW0805200RFKEBC"]
    assert by["73430NM016"].tech == TECH_PTH and by["JP0151X003S09"].tech == TECH_NAO
    assert by["14261XA078"].tech == TECH_MEC
    # com centroide: fica a estrutura de designadores que coincidem
    pl = [Placement(d, i, 0, "TOP") for i, d in enumerate(["R1", "R2", "R3", "K1", "K2", "D1"])]
    choose_by_placements(bom, pl)
    assert bom.structure == "JV1 alt. 1"


class _Board:
    """Placa mínima para a conciliação: 3 resistores SMD, 2 relés PTH, D1 com footprint duplo."""

    def __init__(self, tmp):
        from core.analyzer import Hole
        self.placements = [Placement("R1", 10, 10, "TOP", "CR2012-0805"), Placement("R2", 14, 10, "TOP", "CR2012-0805"),
                           Placement("R3", 18, 10, "TOP", "CR2012-0805"),
                           Placement("K1", 40, 40, "TOP", "RELERA"), Placement("K2", 70, 40, "TOP", "RELERA"),
                           Placement("D1", 30, 10, "TOP", "DIOM5336X262N"), Placement("D1", 30, 10.2, "TOP", "DO14"),
                           Placement("R99", 60, 10, "TOP", "CR2012-0805")]      # fora da BOM: não montado
        self.pnp_names, self.pnp_excluded = ["pnp.txt"], []
        self.holes = [Hole(x, y, 1.0, True, False, False) for x, y in
                      [(36, 38), (44, 38), (36, 42), (44, 42), (66, 38), (74, 38), (66, 42), (74, 42)]]
        self.paste_top = self.paste_bot = None
        self.silk_top = self.silk_bot = None
        self.copper_top = self.copper_bot = None
        self.width = self.height = 100.0


def test_contagem_bom_mais_centroide(tmp_path, monkeypatch):
    import core.reconcile as rc
    monkeypatch.setattr(rc, "_assign_pth_holes", lambda board, comps, holes: None)
    bom = parse_bom_rows(_estrutura(), "estrutura.xls")
    res = rc.count_with_bom(_Board(tmp_path), bom)
    assert res.count("SMD") == 4 and res.count("PTH") == 2          # R1-3 + D1 (SMD na alt. 1); K1, K2
    txt = " ".join(res.warnings)
    assert "R99" in txt and "NÃO MONTADAS" in txt                    # posição fora da BOM
    assert "D1 (DO14)" in txt                                         # footprint alternativo
    assert [c.kind for c in res.components if c.designator == "D1"] == ["SMD"]


def test_pnp_ignora_fiducial_furo_e_sem_designador():
    txt = ("Designator    Comment Layer    Footprint  Center-X(mil) Center-Y(mil) Rotation Description\n"
           'Designator97  Comment TopLayer FD-C100M200Y050_2  100 100 0 ""\n'
           '""            ""      TopLayer FUROM3  200 200 0 ""\n'
           '""            ""      TopLayer CK06  300 300 0 ""\n'
           '-12V          ""      TopLayer LED_0805_151  400 400 270 ""\n'
           'AV            ""      TopLayer PTESTE  500 500 0 ""\n')
    p = parse_pnp(txt, "Pick Place for x.txt")
    assert [x.designator for x in p.placements] == ["-12V"]
