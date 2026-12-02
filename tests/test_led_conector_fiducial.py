"""Placa de LEDs (BOM 035.01209): LED RGB de 6 pads em grade 2x3, conector SMD de fileira única
com abas (Micro-Lock) e fiduciais na camada de pasta."""
from types import SimpleNamespace

import openpyxl

from core.bom import parse_bom
from core.components import _Pad, _fiducials, _smd_components


def _led(x, y):
    # SMLVN6: 2 colunas (passo 2,8) x 3 fileiras (passo 1,05); pads do meio mais estreitos
    out = []
    for dy, h in ((-1.05, 0.75), (0.0, 0.55), (1.05, 0.75)):
        for dx in (-1.4, 1.4):
            out.append(_Pad(x + dx, y + dy, 1.25, h))
    return out


def _passive(x, y, vertical=False):
    if vertical:
        return [_Pad(x, y - 0.8, 1.0, 0.9), _Pad(x, y + 0.8, 1.0, 0.9)]
    return [_Pad(x - 0.8, y, 0.9, 1.0), _Pad(x + 0.8, y, 0.9, 1.0)]


def test_led_rgb_6_pads_e_um_componente():
    pads = _led(16.4, 2.5) + _led(48.5, 2.5) + _led(80.6, 2.5)
    pads += _passive(60, 8) + _passive(64.5, 8) + _passive(69.8, 8)
    comps = _smd_components(pads, "TOP", None, 100 * 10, 100)
    assert sorted(c.terminals for c in comps) == [2, 2, 2, 6, 6, 6]


def test_passivos_vizinhos_nao_viram_um_so():
    # resistores verticais lado a lado (passo 2,0) continuam separados
    pads = []
    for x in (14.3, 16.3, 18.3):
        pads += _passive(x, 6.5, vertical=True)
    comps = _smd_components(pads, "BOT", None, 100 * 10, 100)
    assert [c.terminals for c in comps] == [2, 2, 2]


def test_conector_fileira_unica_com_abas_e_um_componente():
    pads = [_Pad(62.0 + 1.5 * k, 3.4, 0.6, 1.0) for k in range(7)]
    pads += [_Pad(59.4, 8.6, 1.25, 1.8), _Pad(73.6, 8.6, 1.25, 1.8)]
    for x in (14.3, 16.3, 18.3):
        pads += _passive(x, 6.5, vertical=True)
    comps = _smd_components(pads, "BOT", None, 100 * 10, 100)
    big = [c for c in comps if c.terminals > 2]
    assert len(big) == 1 and big[0].terminals >= 7
    assert len(comps) <= 1 + 3 + 2          # abas podem ficar juntas ou não, mas a fileira é única


def test_fiducial_na_pasta_nao_conta():
    pads = [_Pad(2.0, 8.0, 1.0, 1.0, True), _Pad(95.5, 1.5, 1.0, 1.0, True)] + _passive(60, 8)
    ap = lambda d: SimpleNamespace(shape="C", half_size=lambda: (d / 2, d / 2))  # noqa: E731
    mask = SimpleNamespace(flashes=[SimpleNamespace(x=2.0, y=8.0, aperture=ap(2.0)),
                                    SimpleNamespace(x=95.5, y=1.5, aperture=ap(2.0))])
    keep, n = _fiducials(pads, mask)
    assert n == 2 and len(keep) == 2


def test_bom_vendor_pn_e_linha_de_total(tmp_path):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Bill of Materials"])
    ws.append(["Designator", "Description", None, None, "Vendor", "Vendor PN", "Quantity"])
    ws.append(["C2", "Ceramic Capacitor 10000pF 25V", None, None, "KEMET", "C0603C103J3GACTU", 1])
    ws.append(["D1, D2, D3", "LED RGB SMD SMLVN6RGB1U1", None, None, "ROHM", "SMLVN6RGB1U1", 3])
    ws.append([None, None, None, None, None, None, 4])        # total no rodapé
    p = tmp_path / "bom.xlsx"
    wb.save(p)
    bom = parse_bom(p)
    assert [ln.designators for ln in bom.lines] == [["C2"], ["D1", "D2", "D3"]]
    assert bom.lines[0].part_number == "C0603C103J3GACTU" and bom.lines[0].manufacturer == "KEMET"
    assert bom.lines[0].tech == "SMD"


def test_0402_empilhados_continuam_separados():
    pads = []
    for y in (10.0, 11.2, 12.4, 13.6):
        pads += [_Pad(19.52, y, 0.5, 0.55), _Pad(20.48, y, 0.5, 0.55)]
    comps = _smd_components(pads, "TOP", None, 100 * 10, 100)
    assert [c.terminals for c in comps] == [2, 2, 2, 2]
