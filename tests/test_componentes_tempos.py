"""Contagem de componentes (não pads), Pick & Place, tabela de furação Altium e tempos."""
from __future__ import annotations

import pytest

from core.analyzer import AnalysisOptions, analyze_project
from core.classifier import LayerType
from core.components import CAT_CHIP, CAT_IC, CAT_SMALL
from core.pnp import parse_pnp
from core.timing import TimeParams, estimate_times, load_params, save_params, time_rows
from render.gerber_renderer import render_dim_drill
from tests.synthetic import MIXED_EXPECTED, scenario_4l_smdtop_pth, scenario_mixed


@pytest.fixture
def mixed(tmp_path):
    def make(with_pnp, options=None):
        s = analyze_project(scenario_mixed(tmp_path / f"m{int(with_pnp)}.zip", with_pnp), options)
        return s
    return make


# --------------------------------------------------------------------------- #
# Componentes
# --------------------------------------------------------------------------- #
def test_estimativa_geometrica_conta_componentes_e_nao_pads(mixed):
    s = mixed(False)
    c = s.result.components
    assert not c.exact
    assert (c.smd_top, c.smd_bot, c.pth) == (MIXED_EXPECTED["smd_top"], MIXED_EXPECTED["smd_bot"],
                                              MIXED_EXPECTED["pth"])
    assert s.result.smd_top > c.smd_top          # pads >> componentes
    cats = c.by_category("SMD", "TOP")
    assert cats[CAT_CHIP] == 11                  # 6 resistores + 4 capacitores + 1 eletrolítico
    assert cats[CAT_SMALL] == 1                  # SOT-23
    assert cats[CAT_IC] == 3                     # SOIC-8, LQFP-32, QFN-16 (+pad térmico)
    terms = sorted(k.terminals for k in c.components if k.kind == "SMD" and k.category == CAT_IC)
    assert terms == [8, 17, 32]


def test_estimativa_pth_dip_barra_axiais_radial_borne_to220(mixed):
    c = mixed(False).result.components
    pth = sorted(k.terminals for k in c.components if k.kind == "PTH")
    assert pth == [2, 2, 2, 3, 3, 6, 8]
    # os dois axiais paralelos são pareados pelo corpo na serigrafia (não na vertical)
    axial = sorted((round(k.x, 1), round(k.y, 1)) for k in c.components if k.kind == "PTH" and k.terminals == 2
                   and k.x < 30)
    assert axial == [(15.1, 62.0), (15.1, 67.0)]


def test_pick_and_place_contagem_exata(mixed):
    s = mixed(True)
    t = {c.source.relpath: c.layer_type for c in s.classified}
    assert t["Assembly/Pick Place for Mista.txt"] == LayerType.PICK_PLACE
    c = s.result.components
    assert c.exact and "Pick & Place" in c.source
    assert (c.smd_top, c.smd_bot, c.pth) == (15, 3, 7)
    assert set(c.excluded) == {"FID1", "MH1"}
    by_ref = {k.designator: k for k in c.components}
    assert by_ref["U2"].terminals == 32 and by_ref["U2"].category == CAT_IC
    assert by_ref["R1"].terminals == 2 and by_ref["R1"].kind == "SMD"
    assert by_ref["U4"].kind == "PTH" and by_ref["U4"].terminals == 8
    assert by_ref["R20"].side == "BOT"


@pytest.mark.parametrize("text,name,expected", [
    ('Ref,Val,Package,PosX,PosY,Rot,Side\n"R1","10k","R_0603",10.0,5.0,0,top\n'
     '"C1","1u","C_0805",12,5,90,bottom\n', "proj-all-pos.csv", [("R1", "TOP"), ("C1", "BOT")]),
    ("### Footprint positions\n## Unit = mm, Angle = deg.\n# Ref     Val    Package        PosX   PosY  Rot  Side\n"
     "U1        MCU    LQFP-48        50.0   40.0  0.0  top\n", "proj.pos", [("U1", "TOP")]),
    ("Designator Footprint Mid X Mid Y Ref X Ref Y Pad X Pad Y TB Rotation Comment\n\n"
     "R5 0603 1000mil 500mil 1000mil 500mil 1030mil 500mil B 0 10k\n", "Pick Place.txt", [("R5", "BOT")]),
    ("R1 10.16 20.32 90 10k R0603\nIC1 30 30 0 ATMEGA TQFP32\n", "board.mnt", [("R1", "TOP"), ("IC1", "TOP")]),
])
def test_formatos_pick_and_place(text, name, expected):
    pf = parse_pnp(text, name)
    assert [(p.designator, p.side) for p in pf.placements] == expected


def test_pnp_legado_altium_em_mil():
    pf = parse_pnp("Designator Footprint Mid X Mid Y TB\nR5 0603 1000mil 500mil T\n", "x.txt")
    assert pf.placements[0].x == pytest.approx(25.4) and pf.placements[0].y == pytest.approx(12.7)


def test_override_manual_de_componentes(mixed):
    s = mixed(False)
    r = s.reevaluate(AnalysisOptions(smd_top_override=30, pth_override=10))
    assert r.comp_smd_top == 30 and r.comp_pth == 10
    assert r.times.smd_sides[0].placement_s > 0


# --------------------------------------------------------------------------- #
# Tabela de furação padrão Altium
# --------------------------------------------------------------------------- #
def test_tabela_furacao_padrao_altium(tmp_path):
    s = analyze_project(scenario_4l_smdtop_pth(tmp_path / "a.zip"))
    g = s.result.drill_groups
    assert [x.diameter for x in g] == sorted(x.diameter for x in g)        # ordenado por diâmetro
    assert g[0].hole_size_text == "0.300mm (11.81mil)"
    assert [x.plated_text for x in g] == ["PTH", "PTH", "PTH", "NPTH"]
    assert all(x.hole_type_text == "Round" for x in g)
    assert render_dim_drill(s.board, s.result, dpi=50).startswith(b"\x89PNG")


# --------------------------------------------------------------------------- #
# Tempos
# --------------------------------------------------------------------------- #
def test_tempos_smd_e_pth(mixed):
    r = mixed(True, AnalysisOptions(lot_qty=100)).result
    t = r.times
    p = TimeParams()
    top = t.smd_sides[0]
    assert top.placement_s == pytest.approx(11 * p.t_chip_s + 1 * p.t_small_s + 3 * p.t_ic_s)
    assert top.takt_s == max(top.pnp_cycle_s, top.print_s, top.reflow_takt_s)
    assert top.reflow_takt_s == pytest.approx((100 + p.board_gap_mm) / (p.conveyor_m_min * 1000 / 60))
    assert t.pth_components == 7 and t.pth_joints == 26
    # padrão VRI: preparo na máquina (1 s) + inserção/inspeção + onda Delta 5 + retoque 5 % + corte
    wave = (100 + p.wave_gap_mm) / (p.wave_conveyor_m_min * 1000 / 60) + p.t_wave_load_s
    assert t.pth_unit_s == pytest.approx(7 * (1 + 6 + 3) + wave + 26 * 0.05 * 4 + 26 * 1.5 + 30)
    assert t.lot_total_h == pytest.approx((t.setup_total_min * 60 + 100 * t.unit_total_s) / 3600)
    labels = [a for a, _, _ in time_rows(t, p)]
    assert "TOTAL do lote (100 placas)" in labels


def test_tempos_sem_montagem():
    from core.components import ComponentCount

    t = estimate_times(ComponentCount(), 50, 50, TimeParams(), 10)
    assert t.unit_total_s == 0 and t.setup_total_min == 0


def test_parametros_salvos(tmp_path):
    f = tmp_path / "tempos.json"
    p = TimeParams(t_chip_s=0.4, machine="Fuji AIM H08")
    save_params(p, f)
    q = load_params(f)
    assert q.t_chip_s == 0.4 and q.machine == "Fuji AIM H08"
    assert load_params(tmp_path / "nao_existe.json") == TimeParams()


# --------------------------------------------------------------------------- #
# Casos reportados pela VRI (placa Deltronix PCB0032): PTH separados pelo contorno da serigrafia
# --------------------------------------------------------------------------- #
def test_casos_pth_reportados(tmp_path):
    from tests.synthetic import PTH_CASES_EXPECTED, scenario_pth_cases

    s = analyze_project(scenario_pth_cases(tmp_path / "casos.zip"))
    c = s.result.components
    pth = [k for k in c.components if k.kind == "PTH"]
    assert c.pth == PTH_CASES_EXPECTED["pth"]

    def at(x, y):
        return [k for k in pth if k.bbox[0] - 0.5 <= x <= k.bbox[2] + 0.5 and k.bbox[1] - 0.5 <= y <= k.bbox[3] + 0.5]

    # TP1..TP7: 7 componentes de 3 pinos (contornos empilhados que compartilham um lado)
    assert sorted(k.terminals for k in pth if 39 <= k.x <= 46 and k.y < 45) == [3] * 7
    # C60 e C51 (radiais lado a lado) são 2 componentes; C52 e C61 também
    assert len({id(k) for k in at(10.0, 40.0) + at(16.5, 40.0)}) == 2
    assert len({id(k) for k in at(30.0, 60.0) + at(36.5, 60.0)}) == 2
    # Y1: 2 terminais; o furo de passagem ao lado (dentro de nenhum contorno) não entra
    y1 = at(60.0, 20.0)
    assert len(y1) == 1 and y1[0].terminals == 2
    # furos de passagem junto ao SMD C41, isolado (C45) e par sem contorno: não são componentes
    for x, y in ((70.0, 42.6), (75.0, 45.0), (80.0, 50.0), (85.0, 50.0), (62.4, 24.6)):
        assert not at(x, y)
    # P13..P16 (4 pinos encostados) e P6 (2x5) são 5 componentes distintos
    assert sorted(k.terminals for k in pth if k.y > 60) == [4, 4, 4, 4, 10]
    assert any("sem componente" in w for w in c.warnings)


def test_barra_2x3_em_contornos_de_2_pinos_vira_um_componente():
    from core.components import _merge_continuous_grids
    from core.analyzer import Hole

    holes = [Hole(x, y, 1.0, True, False) for y in (0.0, 2.54, 5.08) for x in (0.0, 2.54)]
    groups = [([0, 1], "TOP"), ([2, 3], "TOP"), ([4, 5], "TOP")]
    assert [len(g) for g, _ in _merge_continuous_grids(holes, groups)] == [6]
    # fileiras a 5 mm (como TP1..TP7) continuam separadas
    holes2 = [Hole(x, y, 1.0, True, False) for y in (0.0, 5.0) for x in (0.0, 2.54, 5.08)]
    assert len(_merge_continuous_grids(holes2, [([0, 1, 2], "TOP"), ([3, 4, 5], "TOP")])) == 2


# --------------------------------------------------------------------------- #
# Borda da placa em layers diferentes (GKO, GM, GM1, GM13...)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("variant,expected_file", [
    ("gm1", "Placa.GM1"),     # GKO é keep-out recuado (deixa pads de fora); GM1 tem borda + moldura
    ("gm13", "Placa.GM13"),   # GM1 só tem moldura/carimbo (maior): borda real no GM13
    ("gm", "Placa.GM"),       # borda em .GM sem número
    ("tie", "Placa.GKO"),     # mesma borda em GKO e GM1: prioridade para o GKO
])
def test_borda_detectada_no_layer_correto(tmp_path, variant, expected_file):
    from tests.synthetic import scenario_outline_layers

    s = analyze_project(scenario_outline_layers(tmp_path / f"{variant}.zip", variant))
    assert s.board.outline_name == expected_file
    assert (round(s.result.board_x, 2), round(s.result.board_y, 2)) == (100.0, 80.0)
    assert s.result.shape == "Retangular"
    assert not any("Nenhum contorno" in w for w in s.result.warnings)


def test_borda_manual_tem_prioridade(tmp_path):
    from tests.synthetic import scenario_outline_layers

    s = analyze_project(scenario_outline_layers(tmp_path / "m.zip", "gm1"))
    for c in s.classified:      # orçamentista força o GKO como Outline e o GM1 como mecânico
        if c.name == "Placa.GKO":
            c.layer_type, c.reason = LayerType.OUTLINE, "definido manualmente"
        elif c.name == "Placa.GM1":
            c.layer_type = LayerType.MECHANICAL
    r = s.reload()
    assert s.board.outline_name == "Placa.GKO" and round(r.board_x, 2) == 94.0
    assert any("Nenhum contorno" in w for w in r.warnings)


# --------------------------------------------------------------------------- #
# Painel frontal: chaves tácteis (furos fora do contorno) e PTH no lado BOT pela serigrafia .GBO
# --------------------------------------------------------------------------- #
def test_chaves_tacteis_e_pth_no_bot_pela_serigrafia(tmp_path):
    from tests.synthetic import FRONT_EXPECTED, scenario_front_panel

    s = analyze_project(scenario_front_panel(tmp_path / "f.zip"))
    r, c = s.result, s.result.components
    assert c.count("PTH", "TOP") == FRONT_EXPECTED["TOP"]
    assert c.count("PTH", "BOT") == FRONT_EXPECTED["BOT"]
    tops = sorted(k.terminals for k in c.components if k.kind == "PTH" and k.side == "TOP")
    bots = sorted(k.terminals for k in c.components if k.kind == "PTH" and k.side == "BOT")
    assert tops == [4, 4, 4, 10]                 # 3 chaves tácteis + display
    assert bots == [2, 2, 2, 4, 26]              # C5, DS1, LS1, S4 (táctil) e P2 2x13
    assert r.pth_sides_detected == (True, True)
    assert r.status_bot == "LADO BOT: SEM MONTAGEM SMD (APENAS PTH)"
    assert r.assembly_height == 30.0             # PTH + componentes no lado oposto
    # orçamentista desmarca o BOT: tudo vai para o TOP
    r2 = s.reevaluate(AnalysisOptions(pth_top=True, pth_bot=False))
    assert r2.components.count("PTH", "BOT") == 0 and r2.status_bot == "LADO BOT: SEM MONTAGEM"


def test_chave_tactil_sem_contorno_retangulo_de_4_furos():
    from core.analyzer import Hole
    from core.components import _pth_components

    holes = [Hole(10 + sx * 3.25, 10 + sy * 2.25, 1.0, True, False) for sx in (-1, 1) for sy in (-1, 1)]
    comps = _pth_components(holes, lambda x, y, s=None: s or "TOP", None, None, [], 1000.0, {})
    assert [k.terminals for k in comps] == [4]


# --------------------------------------------------------------------------- #
# SMD separado pela serigrafia (casos reais: R "[ ]" encostados, SOT com colchete, caixa por pad,
# LEDs "H", diodos "∩", display SMD de contorno longo e chave com SMD+PTH)
# --------------------------------------------------------------------------- #
def test_smd_separado_pela_serigrafia(tmp_path):
    from collections import Counter

    from tests.synthetic import SILK_SMD_EXPECTED, scenario_silk_smd

    s = analyze_project(scenario_silk_smd(tmp_path / "silk.zip"))
    c = s.result.components
    assert c.smd_top == SILK_SMD_EXPECTED["smd_top"]
    assert c.smd_bot == SILK_SMD_EXPECTED["smd_bot"]
    assert c.count("PTH", "BOT") == SILK_SMD_EXPECTED["pth_bot"]
    top = Counter(k.terminals for k in c.components if k.kind == "SMD" and k.side == "TOP")
    assert top == {2: 27, 3: 9}                       # nenhum componente juntado ou partido
    ds53 = [k for k in c.components if k.kind == "SMD" and k.side == "BOT" and k.bbox[2] - k.bbox[0] > 200]
    assert len(ds53) == 1                             # display com pads nas duas pontas = 1 componente
    dual = [k for k in c.components if k.dual]
    assert {k.kind for k in dual} == {"SMD", "PTH"}   # S4: SMD + PTH sinalizado
    assert any("duas opções" in w for w in c.warnings)
    r = s.result
    assert (r.comp_pth_top, r.comp_pth_bot) == (0, 1)
    assert [p.components for p in r.times.pth_sides] == [0, 1]


def test_camada_interna_so_com_pads_nao_conta(tmp_path):
    import zipfile as _z

    from tests.synthetic import GerberWriter, excellon_altium

    top, bot, g1, gko = (GerberWriter(n, "mm") for n in ("T", "B", "G1", "KO"))
    gko.rect_outline(50, 30)
    for w in (top, bot, g1):
        w.flash_circle(10, 10, 1.8); w.flash_circle(12.54, 10, 1.8)
    top.line(10, 10, 40, 10)
    z = tmp_path / "e.zip"
    with _z.ZipFile(z, "w") as f:
        for w, ext in ((top, "GTL"), (bot, "GBL"), (g1, "G1"), (gko, "GKO")):
            f.writestr(f"e.{ext}", w.render())
        f.writestr("e-Plated.TXT", excellon_altium([(10, 10, 1.0), (12.54, 10, 1.0)], True, "mm"))
    s = analyze_project(z)
    assert s.result.layers == 2
    assert any("interna" in w for w in s.result.warnings)
    s.project.cleanup()


# --------------------------------------------------------------------------- #
# PCB0002 (Deltronix): vias não podem virar componente PTH
# --------------------------------------------------------------------------- #
def test_furos_sem_serigrafia_nao_sao_componente():
    """Com serigrafia na placa, furos sem corpo desenhado (vias em fileira) não contam."""
    from core.analyzer import Hole
    from core.components import _pth_components
    from core.parsers import GerberLayer, Track

    silk = GerberLayer("TopOverlay", tracks=[Track(80, 80, 90, 80, 0.15)])   # serigrafia longe
    vias = [Hole(10 + k * 1.4, 10, 0.5, True, False) for k in range(4)]
    vias += [Hole(30 + sx * 3.25, 30 + sy * 2.25, 0.5, True, False) for sx in (-1, 1) for sy in (-1, 1)]
    comps = _pth_components(vias, lambda x, y, s=None: s or "TOP", silk, None, [], 10000.0, {})
    assert comps == []


def test_via_coberta_pela_mascara_nao_conta_mesmo_com_limite_zero(tmp_path):
    """Furo metalizado sem abertura na máscara de solda (tented) = via, independente do Ø."""
    from core.analyzer import AnalysisOptions, BoardData, _resolve_holes
    from core.parsers import DrillFile, DrillHole, GerberLayer, parse_gerber
    from core.classifier import LayerType
    from tests.synthetic import GerberWriter

    comp = [(10.0 + k * 2.54, 10.0, 1.0) for k in range(6)]
    vias = [(40.0 + k * 1.4, 10.0, 0.5) for k in range(5)]
    mask = GerberWriter("TopSolder", "mm")
    for x, y, d in comp:
        mask.flash_circle(x, y, d * 2.0)
    df = DrillFile()
    df.holes = [DrillHole(x, y, d, True) for x, y, d in comp + vias]
    board = BoardData(mask_top=parse_gerber(mask.render(), "m.GTS"))
    board.drills = [(df, LayerType.DRILL_PTH)]
    holes = _resolve_holes(board, 0.0)
    assert sum(not h.is_via for h in holes) == 6
    assert board.tented_vias == 5


# --------------------------------------------------------------------------- #
# Duas máquinas SMD: Fuji AIM e Mydata MY100, cada uma com seus tempos
# --------------------------------------------------------------------------- #
def test_selecao_de_maquina_recalcula_tempos(tmp_path):
    from core.timing import MACHINE_DEFAULTS, MACHINES, TimeParams, estimate_times, load_params, save_params
    from core.components import Component, ComponentCount

    assert {"Fuji AIM", "Mydata MY100"} <= set(MACHINES)
    cc = ComponentCount(components=[Component("SMD", "TOP", 0, 0, (0, 0, 1, 1), 2) for _ in range(200)]
                        + [Component("SMD", "TOP", 0, 0, (0, 0, 1, 1), 32) for _ in range(4)])
    fuji = TimeParams()
    my = fuji.with_machine("Mydata MY100")
    assert my.machine == "Mydata MY100" and my.t_ic_s == MACHINE_DEFAULTS["Mydata MY100"]["t_ic_s"]
    tf = estimate_times(cc, 100, 80, fuji, 50)
    tm = estimate_times(cc, 100, 80, my, 50)
    assert tf.machine == "Fuji AIM" and tm.machine == "Mydata MY100"
    assert tm.smd_unit_s != tf.smd_unit_s

    # calibração de uma máquina não altera a outra, e a última máquina usada fica salva
    my.t_chip_s = 0.42
    f = tmp_path / "tempos.json"
    save_params(my, f)
    q = load_params(f)
    assert q.machine == "Mydata MY100" and q.t_chip_s == 0.42
    assert q.with_machine("Fuji AIM").t_chip_s == MACHINE_DEFAULTS["Fuji AIM"]["t_chip_s"]
    assert q.with_machine("Fuji AIM").with_machine("Mydata MY100").t_chip_s == 0.42


def test_arquivo_de_tempos_antigo_vira_perfil_da_maquina_ativa(tmp_path):
    import json
    from core.timing import load_params
    f = tmp_path / "tempos.json"
    f.write_text(json.dumps({"machine": "Fuji AIM", "t_chip_s": 0.5, "t_ic_s": 2.5}), encoding="utf-8")
    p = load_params(f)
    assert p.profiles["Fuji AIM"]["t_chip_s"] == 0.5 and p.with_machine("Mydata MY100").t_chip_s == 0.60


def test_limite_de_via_alto_nao_some_com_componentes():
    """PCB0003: com 'Ø máx. de via' = 0,95 mm, DIP (U4, U7) e radiais (C20...) de furo 0,8-0,9 mm
    sumiam. Furo >= 0,7 mm com abertura na máscara de solda é terminal, não via."""
    from core.analyzer import BoardData, _resolve_holes
    from core.classifier import LayerType
    from core.parsers import DrillFile, DrillHole, parse_gerber
    from tests.synthetic import GerberWriter

    comp = [(10.0 + k * 2.54, 10.0, 0.8) for k in range(8)] + [(40.0, 10.0, 0.9), (45.0, 10.0, 0.9)]
    vias = [(60.0 + k * 1.5, 10.0, 0.5) for k in range(6)]
    mask = GerberWriter("TopSolder", "mm")
    for x, y, d in comp:
        mask.flash_circle(x, y, d + 0.6)
    df = DrillFile()
    df.holes = [DrillHole(x, y, d, True) for x, y, d in comp + vias]
    board = BoardData(mask_top=parse_gerber(mask.render(), "m.GTS"))
    board.drills = [(df, LayerType.DRILL_PTH)]
    holes = _resolve_holes(board, 0.95)
    assert sum(not h.is_via for h in holes) == 10 and board.via_rescued == 10


def test_linha_vri_ekra_e1_e_heller_1809exl():
    """Impressora semiautomática (ciclo pelo tamanho da placa) e forno Heller (2,54 m, máx. 1,88 m/min)."""
    from core.timing import TimeParams, print_cycle_s
    p = TimeParams()
    assert p.printer.startswith("EKRA E1") and p.oven == "Heller 1809EXL"
    assert p.oven_length_m == pytest.approx(2.54)
    t, det = print_cycle_s(410, 250, p)
    # carga 20 + (250 + 40)/40 + separação 6 + 90/10
    assert t == pytest.approx(20 + 290 / 40 + 6 + 9)
    assert "rodo" in det
    t2, _ = print_cycle_s(100, 80, p)
    assert t2 < t                                 # placa menor imprime mais rápido
