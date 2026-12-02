"""BOM opcional: leitura (Altium xlsx, KiCad csv, planilha brasileira), classificação SMD/PTH pelos
part numbers/footprints, lado de montagem, altura da caixa e integração com a análise."""
from __future__ import annotations

import zipfile

import pytest

from core.analyzer import AnalysisOptions, analyze_project
from core.bom import (TECH_MEC, TECH_NAO, TECH_PTH, TECH_SMD, assembled_height, compress_designators,
                      expand_designators, parse_bom, parse_bom_rows)
from tests.synthetic import scenario_mixed


def test_expande_e_compacta_designadores():
    assert expand_designators("R1, R2 R3-R5;R7..R8") == ["R1", "R2", "R3", "R4", "R5", "R7", "R8"]
    assert expand_designators("C10-12") == ["C10", "C11", "C12"]
    assert expand_designators("R1 a R3") == ["R1", "R2", "R3"]
    assert compress_designators(["R1", "R2", "R3", "R7", "R8", "C1"]) == "R1-R3, R7, R8, C1"


def _altium_rows():
    return [["Bill of Materials for Project PCB0002"], [],
            ["Comment", "Description", "Designator", "Footprint", "LibRef", "Quantity",
             "Manufacturer Part Number 1"],
            ["10k", "Resistor", "R1-R6", "RESC1608X55N", "RES", "6", "RC0603FR-0710KL"],
            ["100nF", "Cap", "C1-C4", "CAP_0402", "CAP", "4", "GRM155R71C104KA88D"],
            ["470uF", "Capacitor eletrolítico radial 10x16mm", "C15,C16", "CP_Radial_D10.0mm", "CAPE", "2", ""],
            ["BC817", "NPN", "Q1 Q2", "SOT-23", "NPN", "2", "BC817-40"],
            ["Tact", "Chave táctil 6x6x5mm", "S1-S4", "SW_PUSH", "SW", "4", "TS-1187A"],
            ["Conector", "Barra de pinos 2x13", "P2", "IDC-26", "CONN", "1", ""],
            ["12MHz", "Cristal", "Y1", "HC-49/U", "XTAL", "1", "HC49U-12"],
            ["", "Fiducial", "FID1, FID2", "FID", "FID", "2", ""],
            ["DNP", "Resistor", "R99", "0603", "RES", "1", ""],
            ["", "Parafuso M3", "", "", "", "4", ""],
            ["X", "Peça sem indicação", "U9", "FOO", "", "1", "ABC123"]]


def test_classificacao_por_part_number_footprint_e_descricao():
    bom = parse_bom_rows(_altium_rows(), "PCB0002 BOM.xlsx")
    assert bom.columns["part_number"] == "Manufacturer Part Number 1"   # prioridade sobre LibRef
    by = {ln.designators[0] if ln.designators else ln.description: ln for ln in bom.lines}
    assert by["R1"].tech == TECH_SMD and by["C1"].tech == TECH_SMD and by["Q1"].tech == TECH_SMD
    assert by["C15"].tech == TECH_PTH and by["P2"].tech == TECH_PTH and by["Y1"].tech == TECH_PTH
    assert by["S1"].tech == TECH_PTH                                 # part number de chave táctil PTH
    assert by["FID1"].tech == TECH_NAO and by["R99"].tech == TECH_NAO
    assert by["Parafuso M3"].tech == TECH_MEC
    assert by["U9"].uncertain                                         # sem indicação: a revisar
    assert by["P2"].pins == 26 and by["Q1"].pins == 3 and by["S1"].pins == 4
    assert by["C15"].height == pytest.approx(17.5)                    # Ø10 x 16 mm + afastamento
    assert by["S1"].height == pytest.approx(5.0)                      # 6x6x5
    assert by["Y1"].height == pytest.approx(13.5)                     # HC-49/U
    assert bom.count(TECH_SMD) == 6 + 4 + 2 + 1 and bom.count(TECH_PTH) == 2 + 4 + 1 + 1


def test_formatos_de_arquivo(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    for r in _altium_rows():
        wb.active.append(r)
    wb.save(tmp_path / "altium.xlsx")
    assert parse_bom(tmp_path / "altium.xlsx").count(TECH_SMD) == 13

    (tmp_path / "kicad.csv").write_text(
        '"Reference","Value","Footprint","Qty","DNP"\n'
        '"R1,R2","10k","Resistor_SMD:R_0805_2012Metric","2",""\n'
        '"J1","Conn","Connector_PinHeader_2.54mm:PinHeader_1x04_P2.54mm_Vertical","1",""\n'
        '"C9","1uF","Capacitor_SMD:C_0603","1","DNP"\n', encoding="utf-8")
    k = parse_bom(tmp_path / "kicad.csv")
    assert [(ln.tech, ln.pins) for ln in k.lines] == [(TECH_SMD, 2), (TECH_PTH, 4), (TECH_NAO, 2)]

    (tmp_path / "lista.csv").write_bytes(
        "Item;Código;Descrição;Qtde;Posição;Lado\n"
        "1;CRCW060310K0;RESISTOR SMD 10K 0603;3;R1 a R3;Bottom\n"
        "2;;CAPACITOR ELETROLÍTICO 100uF 6,3x11mm;1;C5;TOP\n"
        "3;;BORNE KRE 2 VIAS;1;J2;\n".encode("cp1252"))
    b = parse_bom(tmp_path / "lista.csv")
    assert [(ln.tech, ln.side) for ln in b.lines] == [(TECH_SMD, "BOT"), (TECH_PTH, "TOP"), (TECH_PTH, "")]
    assert b.lines[1].height == pytest.approx(12.5)


def test_altura_da_caixa_pela_bom():
    rows = [["Designator", "Description", "Footprint", "Layer"],
            ["R1", "Resistor", "0603", "Top"],
            ["C1", "Capacitor eletrolítico 10x20mm", "CP_Radial", "Top"],
            ["U1", "MCU", "LQFP-64", "Bottom"]]
    bom = parse_bom_rows(rows)
    z, detail = assembled_height(bom)
    # 1,6 (PCI) + 21,5 (eletrolítico 20 mm + afastamento) + 2,0 (sobra de terminal PTH no BOT, > LQFP 1,6)
    assert z == 26.0 and "C1" in detail


def test_bom_define_contagem_tempo_lado_e_altura(tmp_path):
    """Placa mista: BOM sem coluna de lado -> lado pelo casamento de terminais com o Gerber."""
    zpath = scenario_mixed(tmp_path / "mista.zip")
    rows = [["Designator", "Comment", "Footprint", "Quantity"],
            ["R1-R6", "10k", "RES_0603", "6"], ["C1-C4", "100nF", "CAP_0402", "4"],
            ["U1", "LM358", "SOIC-8", "1"], ["U2", "MCU", "LQFP-32", "1"], ["Q1", "BC817", "SOT-23", "1"],
            ["U3", "DRV", "QFN-16", "1"], ["C10", "100uF", "CAP_ELEC_6.3x5.4 SMD", "1"],
            ["R20-R22", "1k", "RES_0805", "3"],
            ["U4", "NE555", "DIP-8", "1"], ["J1", "Header", "PinHeader_1x06", "1"],
            ["R30,R31", "1k/1W", "AXIAL-0.4", "2"], ["C20", "47uF", "CP_Radial_D5.0mm", "1"],
            ["J2", "Borne", "TerminalBlock_3P_5.08", "1"], ["Q2", "IRFZ44", "TO-220-3", "1"],
            ["R40", "0R", "RES_0603", "0"]]
    import csv
    with open(tmp_path / "bom.csv", "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    s = analyze_project(zpath, AnalysisOptions(use_bom_counts=True), bom=tmp_path / "bom.csv")
    r = s.result
    assert r.count_source.startswith("BOM")
    assert (r.comp_smd_top, r.comp_smd_bot) == (15, 3)        # R20-R22 casados com o BOT pelo Gerber
    assert r.comp_pth_top == 7 and r.comp_pth_bot == 0
    assert r.times.smd_sides[0].types == 7                     # alimentadores = part numbers distintos
    assert r.height_source.startswith("BOM") and r.assembly_height == 23.0   # TO-220: 1,6+19+2 -> 23
    assert r.package[2] == 33.0
    s.project.cleanup()


def test_bom_dentro_do_zip_e_detectada(tmp_path):
    zpath = scenario_mixed(tmp_path / "mista.zip")
    with zipfile.ZipFile(zpath, "a") as z:
        z.writestr("Assembly/Mista BOM.csv", "Designator;Footprint;Qty\nR1-R6;RES_0603;6\nU4;DIP-8;1\n")
    s = analyze_project(zpath)
    assert s.result.bom is not None and s.result.bom.name == "Mista BOM.csv"
    bc = s.result.bom_components
    assert bc.count("SMD") == 6 and bc.count("PTH") == 1
    s.project.cleanup()


def test_resumo_segue_os_desenhos_mesmo_com_bom_divergente(tmp_path):
    """PCB0003: BOM REV11 com muito mais itens que os Gerbers REV07. Por padrão o resumo (e os
    tempos) seguem os desenhos; a BOM vira conferência, com aviso de revisão diferente."""
    from tests.synthetic import MIXED_EXPECTED
    zpath = scenario_mixed(tmp_path / "Placa-REV07.zip")
    rows = [["Designator", "Footprint", "Quantity"],
            [",".join(f"R{i}" for i in range(1, 201)), "RES_0603", "200"],
            ["J1-J50", "PinHeader_1x02", "50"]]
    import csv
    bom_path = tmp_path / "Placa-REV11-BOM.csv"
    with open(bom_path, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rows)
    s = analyze_project(zpath, AnalysisOptions(), bom=bom_path)
    r = s.result
    geo = r.components
    assert (r.comp_smd_top, r.comp_smd_bot) == (geo.smd_top, geo.smd_bot)
    assert r.comp_pth == geo.count("PTH") == MIXED_EXPECTED["pth"]
    assert not r.count_source.startswith("BOM")
    assert r.bom_components.count("SMD") == 200
    assert any("revisão da BOM" in w for w in r.warnings)
    assert any("seguem os desenhos" in w for w in r.warnings)
    s.project.cleanup()


def test_bom_formato_dtx_real():
    """BOM real (PCB0003 REV11): cabeçalho na linha 7, part number em 'Código Fab. [1]',
    acessórios (dissipador, parafuso, isolador) com os designadores do componente e nota no rodapé."""
    from pathlib import Path
    b = parse_bom(Path(__file__).parent / "data" / "BOM_formato_DTX.xlsx")
    assert b.columns["part_number"] == "Código Fab. [1]"
    by = {d: ln for ln in b.lines for d in ln.designators if ln.tech != TECH_MEC}
    assert by["Q2"].tech == TECH_PTH and by["Q2"].part_number == "IRFB11N50A"
    assert by["P4"].tech == TECH_PTH and by["TP1"].tech == TECH_PTH          # "CONECTOR PCI" não é a placa
    assert by["D1"].tech == TECH_PTH and by["D2"].tech == TECH_PTH            # 4-SIP, DO41
    assert by["Q10"].tech == TECH_SMD and by["U4"].tech == TECH_PTH and by["U3"].tech == TECH_SMD
    assert by["PCI"].tech == TECH_NAO
    assert b.count(TECH_MEC) == 28 and not b.warnings                         # acessórios não contam
    assert all(len(d) < 8 for ln in b.lines for d in ln.designators)          # nota do rodapé ignorada
    assert (b.count(TECH_SMD), b.count(TECH_PTH)) == (52, 69)
    assert not by["P5"].uncertain and not by["P6"].uncertain                 # "CONECTOR" = PTH
    # altura: dissipador montado na placa (85x70 mm) define o Z; eletrolítico 1000 µF/250 V é snap-in
    z, detail = assembled_height(b)
    assert z == 74.0 and "dissipador" in detail
    assert by["C8"].height > 40 and by["C42"].height < 20 and by["TP1"].height == 10.0
