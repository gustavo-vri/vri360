"""Furos de cada PTH pelo corpo desenhado na serigrafia (v1.9.4)."""
from types import SimpleNamespace as NS

from core.analyzer import Hole
from core.components import HAS_SHAPELY, Component
from core.parsers import GerberLayer
from core.reconcile import _assign_pth_by_faces, _main_group, _pin_filter


def _h(x, y, d=1.1):
    return Hole(x, y, d, True, False)


def test_vias_dentro_do_corpo_nao_sao_terminais():
    pins = [_h(0, 0, 1.8), _h(4, 0, 1.8)]
    assert _pin_filter(pins + [_h(2, 3, 0.76)]) == pins
    small = [_h(0, 0, 0.7), _h(2.54, 0, 0.7)]
    assert _pin_filter(small) == small            # só furos pequenos: são os terminais


def test_grupo_de_outro_componente_no_mesmo_contorno():
    c = Component("PTH", "TOP", 0, 0, (0, 0, 0, 0), 2, "C166")
    mine = [_h(-2, -2, 0.9), _h(-2, 3, 0.9)]
    other = [_h(8.8, 1.4, 1.0), _h(8.8, -2.4, 1.0)]
    assert _main_group(c, mine + other) == mine


def _rect(layer, x0, y0, x1, y1):
    from core.parsers import Track
    for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
        layer.tracks.append(Track(a[0], a[1], b[0], b[1], 0.2))


def test_corpo_da_serigrafia_e_axial_simetrico():
    if not HAS_SHAPELY:
        return
    silk = GerberLayer()
    _rect(silk, 0, 0, 10, 10)            # capacitor: furos dentro do corpo
    _rect(silk, 30, 0, 40, 4)            # resistor axial: furos fora, nas pontas
    holes = [_h(3, 5), _h(7, 5), _h(5, 8.5, 0.7),   # 0,7 mm = via dentro do corpo
             _h(27, 2), _h(43, 2),                   # terminais do axial
             _h(60, 2), _h(64, 2)]                   # conector sem contorno, centro em 62
    board = NS(bbox=(0, 0, 80, 20), silk_top=silk, silk_bot=None)
    comps = [Component("PTH", "TOP", 5, 5, (0, 0, 0, 0), 2, "C1"),
             Component("PTH", "TOP", 35, 2, (0, 0, 0, 0), 2, "R1"),
             Component("PTH", "TOP", 62, 2, (0, 0, 0, 0), 2, "J1")]
    assert _assign_pth_by_faces(board, comps, holes)
    got = {c.designator: sorted(c.holes) for c in comps}
    assert got["C1"] == [(3, 5), (7, 5)]
    assert got["R1"] == [(27, 2), (43, 2)]
    assert got["J1"] == [(60, 2), (64, 2)]
    assert comps[0].bbox[2] - comps[0].bbox[0] < 12     # caixa justa no corpo, não "40 mm"


def test_pads_smd_por_simetria_sem_pegar_vizinho():
    """Fileira de resistores 0805 iguais + SOT-23: cada um fica só com os seus pads."""
    from core.components import _Pad, _smd_pads_by_symmetry
    pl = [NS(x=0.0, y=0.0, footprint="CR2012-0805"), NS(x=3.0, y=0.0, footprint="CR2012-0805"),
          NS(x=6.0, y=0.0, footprint="CR2012-0805"), NS(x=12.0, y=0.0, footprint="sot23")]
    pads = [_Pad(-0.95, 0, 1.0, 1.3), _Pad(0.95, 0, 1.0, 1.3),
            _Pad(2.05, 0, 1.0, 1.3), _Pad(3.95, 0, 1.0, 1.3),
            _Pad(5.05, 0, 1.0, 1.3), _Pad(6.95, 0, 1.0, 1.3),
            _Pad(11.05, -1.1, 1.0, 1.4), _Pad(12.95, -1.1, 1.0, 1.4), _Pad(12.0, 1.1, 1.0, 1.4)]
    out = _smd_pads_by_symmetry(pl, [0, 1, 2, 3], pads)
    assert sorted(out[0]) == [0, 1] and sorted(out[1]) == [2, 3] and sorted(out[2]) == [4, 5]
    assert sorted(out[3]) == [6, 7, 8]


def test_dpak_lado_a_lado_e_conector_ffc():
    """Dois DPAK lado a lado (pinos vizinhos mais perto entre si que dos próprios) e conector FFC com
    2 pads de fixação: cada um vira 1 componente."""
    from core.components import _Pad, _merge_connector_anchors, _power_tab_groups, _smd_components
    pads = [_Pad(0, 0, 6.2, 6.6), _Pad(-2.3, 7, 1.3, 2.5), _Pad(2.3, 7, 1.3, 2.5),      # DPAK 1
            _Pad(7.5, 0, 6.2, 6.6), _Pad(5.2, 7, 1.3, 2.5), _Pad(9.8, 7, 1.3, 2.5)]     # DPAK 2
    groups = sorted(sorted(g) for g in _power_tab_groups(pads))
    assert groups == [[0, 1, 2], [3, 4, 5]]
    ffc = [_Pad(30 + 2.5 * i, 10, 1.2, 4.0) for i in range(8)] + [_Pad(23, 4, 2.4, 3.8), _Pad(54.5, 4, 2.4, 3.8)]
    comps = _merge_connector_anchors(_smd_components(ffc, "TOP", None))
    assert len(comps) == 1 and comps[0].terminals == 10
