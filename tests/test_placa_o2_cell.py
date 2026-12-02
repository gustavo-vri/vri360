"""Placa 035.01210 (O2 Cell): passivos 0603 lado a lado, fileira ponta a ponta, SOT-23-5 separado
pela serigrafia, MSOP de passo fino, grade de passivos que não é BGA, furação duplicada e terminal
Faston de 1 pino."""
import zipfile

import numpy as np
import shapely

from core.components import (_Pad, _UF, _bga_like, _cluster_smd, _merge_sot_rows, _pair_chains,
                             _single_pin_body, _smd_components)
from core.extractor import extract_project
from core.classifier import classify_files


def _terms(pads):
    return sorted(c.terminals for c in _smd_components(pads, "TOP", None, 50 * 25, 50))


def test_0603_lado_a_lado_pareiam_pela_face_longa():
    # pad 1,0 (x) x 0,9 (y): o par fica em y (passo 1,6), mesmo com o vizinho em x a 1,5
    pads = []
    for x in (15.0, 16.8, 18.4, 21.0, 23.5, 25.0, 27.5, 29.0, 32.0, 33.5, 35.0):
        pads += [_Pad(x, 16.2, 1.0, 0.9), _Pad(x, 17.8, 1.0, 0.9)]
    comps = _smd_components(pads, "TOP", None, 50 * 25, 50)
    assert len(comps) == 11
    assert all(abs((c.bbox[2] - c.bbox[0]) - 1.0) < 0.05 for c in comps)   # todos verticais


def test_fileira_ponta_a_ponta_com_vaos_alternados():
    # 4 pads numa coluna: 1,6 (par) / 1,4 (entre componentes) / 1,6 (par)
    pads = [_Pad(16.5, y, 1.0, 0.9) for y in (4.2, 5.8, 7.2, 8.8)]
    P = np.array([(p.x, p.y) for p in pads])
    uf = _UF(4)
    _pair_chains(pads, P, range(4), uf)
    assert sorted(sorted(g) for g in uf.groups()) == [[0, 1], [2, 3]]


def test_sot23_5_separado_pelos_colchetes_volta_a_ser_um():
    pads = [_Pad(31.55, 4.7, 0.6, 1.05), _Pad(32.5, 4.7, 0.6, 1.05), _Pad(33.45, 4.7, 0.6, 1.05),
            _Pad(31.55, 7.3, 0.6, 1.05), _Pad(33.45, 7.3, 0.6, 1.05)]
    groups = [[0, 3], [2, 4], [1]]               # como a serigrafia "[ ]" tinha separado
    out = _merge_sot_rows(groups, pads)
    assert out == [[0, 1, 2, 3, 4]]


def test_grade_de_passivos_nao_e_bga():
    # 4 pares 0603 empilhados (passo 1,6 no par, 2,0 entre pares) + 1 par ao lado
    Q = np.array([(x, y) for y in (14, 16, 18, 20) for x in (16.7, 18.3)] + [(20.2, 14), (21.8, 14)])
    assert not _bga_like(Q)
    bga = np.array([(x * 0.8, y * 0.8) for x in range(5) for y in range(5)])
    assert _bga_like(bga)
    pads = [_Pad(x, y, 0.9, 1.0) for x, y in Q]
    assert _terms(pads) == [2, 2, 2, 2, 2]


def test_msop_de_passo_fino_nao_vira_um_pad_so():
    pads = [_Pad(x, y, 1.6, 0.45) for x in (20.87, 25.12) for y in (16.02, 16.68, 17.33, 17.98)]
    assert len(_cluster_smd(pads)) == 1 and _terms(pads) == [8]


def test_faston_de_um_pino_e_anel_de_fixacao():
    class H:
        def __init__(self, d):
            self.diameter = d
    box = shapely.box(43.85, 0.99, 48.15, 3.01)                  # Faston 62395-1 (P3)
    assert _single_pin_body(box, H(1.3))
    ring = shapely.Point(4, 7).buffer(3.3).difference(shapely.Point(4, 7).buffer(3.0))
    assert not _single_pin_body(shapely.Polygon(ring.exterior), H(3.0))   # furo de fixação
    assert not _single_pin_body(shapely.box(45.1, 18.5, 46.9, 20.5), H(1.2))   # quadradinho do pino 1


def test_furacao_copiada_em_duas_pastas_conta_uma_vez(tmp_path):
    drill = ("M48\nMETRIC,LZ\nT1C1.200\n%\nT1\nX46000Y12150\nX46000Y14650\nM30\n")
    z = tmp_path / "placa.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("placa.TXT", drill)
        zf.writestr("FAB/NC Drill/placa.TXT", drill)
    proj = extract_project(z)
    files = classify_files(proj.files)
    drills = [c for c in files if "TXT" in c.source.relpath.upper()]
    assert len(drills) == 1 and "NC Drill" in drills[0].source.relpath
    proj.cleanup()
