"""Footprint duplo SMD/PTH e footprints alternativos no mesmo lugar (V29-151R02, sem BOM que cubra o centroide)."""
from types import SimpleNamespace as NS

import numpy as np

from core.components import _geo_kind, drop_colocated


def _pl(d, fp, x, y, side="TOP"):
    return NS(designator=d, footprint=fp, value="", x=x, y=y, side=side)


def _pad(x, y, w, h):
    return NS(x=x, y=y, w=w, h=h)


def test_pasta_manda_mesmo_com_nome_pth_e_furos_perto():
    # CAPACITOR_CASE_F_E_PTH: pads de pasta a ±3,65 mm e furos da versão PTH mais perto do centro
    pads = {"TOP": [_pad(343.82, 244.85, 4.0, 2.0), _pad(351.12, 244.85, 4.0, 2.0)]}
    HP = np.array([(345.5, 244.85), (349.4, 244.85)])
    assert _geo_kind(_pl("C33", "CAPACITOR_CASE_F_E_PTH", 347.47, 244.85), pads, HP) == "SMD"
    # resistor 2512 com furos do footprint "sw2" entre os pads
    pads = {"TOP": [_pad(273.66, 207.77, 2.8, 3.3), _pad(280.06, 207.77, 2.8, 3.3)]}
    HP = np.array([(276.0, 207.0), (277.6, 207.5)])
    assert _geo_kind(_pl("R22", "resistorjv151_sw2", 276.86, 207.77), pads, HP) == "SMD"
    # sem pasta, o nome PTH continua valendo
    assert _geo_kind(_pl("J1", "HDR_PTH", 10, 10), {"TOP": []}, np.array([(9.0, 10.0), (11.0, 10.0)])) == "PTH"


def test_d2pack_e_smd():
    assert _geo_kind(_pl("Q1", "D2PACK", 46.1, 207.8), {"TOP": []}, np.array([(46.5, 207.8)])) == "SMD"


def test_footprint_alternativo_no_mesmo_lugar_conta_uma_vez():
    pl = [_pl("D124", "DIOM5336X262N", 335.79, 18.29), _pl("D124", "DO14", 335.79, 18.07),
          _pl("D130", "DIOM5336X262N", 362.71, 246.38), _pl("D14", "DO14", 362.20, 246.38),
          _pl("R1", "0805", 10, 10), _pl("R2", "0805", 10, 10, side="BOT")]
    kept, alt = drop_colocated(pl)
    assert [p.designator for p in kept] == ["D124", "D130", "R1", "R2"] and len(alt) == 2
