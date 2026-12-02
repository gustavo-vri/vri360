"""Máquinas da VRI (IPC-1720A): impressoras, pick & place, fornos, solda PTH, preforma e AOI."""
import pytest

from core.components import CAT_CHIP, ComponentCount
from core.timing import (MACHINES, OVENS, PRINTERS, PTH_MANUAL, PTH_ONDA_DELTA5, PTH_ONDA_NOUSSTAR, PTH_PROCESSES,
                         PTH_REFUSAO, PTH_SELETIVA, TimeParams, estimate_times, load_params, save_params, time_rows)


class _CC(ComponentCount):
    """Contagem fixa: SMD por lado e PTH TOP com juntas."""
    def __init__(self, smd_top=20, smd_bot=0, pth=10, joints=30):
        super().__init__()
        self._d = {("SMD", "TOP"): smd_top, ("SMD", "BOT"): smd_bot, ("PTH", "TOP"): pth, ("PTH", "BOT"): 0}
        self._j = joints

    def by_category(self, kind, side):
        n = self._d.get((kind, side), 0)
        return {CAT_CHIP: n} if n else {}

    def count(self, kind, side=None):
        return self._d.get((kind, side), 0) if side else sum(v for (k, _), v in self._d.items() if k == kind)

    def terminals(self, kind, side=None):
        return self._j if (kind, side) == ("PTH", "TOP") else 0

    def distinct_types(self, kind, side):
        return 5 if self._d.get((kind, side)) else 0

    @property
    def pth(self):
        return self._d[("PTH", "TOP")]


def test_lista_de_maquinas_da_ipc1720a():
    assert {"Samsung CP743ME", "Fuji AIM", "Mydata MY100", "MannCorp SMT Place 2000 (bancada)"} <= set(MACHINES)
    assert {"EKRA E1 semiautomática", "EKRA X3 automática", "Larese (manual)"} <= set(PRINTERS)
    assert {"Heller 1809EXL", "Vitronics Soltec MR1243+"} <= set(OVENS)
    assert TimeParams().pth_process == PTH_ONDA_DELTA5           # padrão: onda


def test_solda_pth_por_processo():
    cc = _CC()
    res = {}
    for proc in PTH_PROCESSES:
        p = TimeParams()
        p.pth_process = proc
        res[proc] = estimate_times(cc, 100, 80, p, 50)
    p = TimeParams()
    man = res[PTH_MANUAL].pth_sides[0]
    assert man.solder_s == pytest.approx(30 * p.t_pth_solder_joint_s)
    onda = res[PTH_ONDA_DELTA5].pth_sides[0]
    assert onda.solder_s == pytest.approx((100 + 100) / (1000 / 60) + 15 + 30 * 0.05 * 4)
    assert onda.solder_s < man.solder_s
    sel = res[PTH_SELETIVA].pth_sides[0]
    assert sel.solder_s == pytest.approx(30 * 3.0 + 20)
    pip = res[PTH_REFUSAO].pth_sides[0]
    assert pip.solder_s == 0 and pip.cut_s == 0                   # junto com o SMD TOP no forno
    assert res[PTH_ONDA_DELTA5].pth_setup_min == p.setup_pth_min + p.setup_wave_min
    assert res[PTH_SELETIVA].pth_setup_min == p.setup_pth_min + p.setup_selective_min
    rows = [a for a, _, _ in time_rows(res[PTH_ONDA_DELTA5], TimeParams())]
    assert any(PTH_ONDA_DELTA5 in r for r in rows)


def test_avisos_de_onda():
    p = TimeParams()
    p.pth_process = PTH_ONDA_NOUSSTAR
    est = estimate_times(_CC(smd_bot=12), 420, 380, p, 10)         # 380 mm > 350 mm da Nousstar; SMD no BOT
    txt = " ".join(est.notes)
    assert "Nousstar" in txt and "pallet seletivo" in txt


def test_preforma_na_maquina_e_aoi():
    cc = _CC()
    p = TimeParams()
    a = estimate_times(cc, 100, 80, p, 10).pth_sides[0].prep_s
    p.pth_prep_mode = "Manual"
    b = estimate_times(cc, 100, 80, p, 10).pth_sides[0].prep_s
    assert a == 10 * 1.0 and b == 10 * 4.0
    p.smd_inspection = "AOI ALeader ALD-520 (off-line)"
    top = estimate_times(cc, 100, 80, p, 10).smd_sides[0]
    assert top.inspect_s == pytest.approx(20 + 20 * 0.05)


def test_impressora_e_forno_trocam_tempos_e_ficam_salvos(tmp_path):
    p = TimeParams().with_printer("EKRA X3 automática").with_oven("Vitronics Soltec MR1243+")
    assert p.t_print_load_s == 10 and p.oven_length_m == 3.6 and p.oven_max_width_mm == 457
    p.conveyor_m_min = 0.9
    f = tmp_path / "tempos.json"
    save_params(p, f)
    q = load_params(f)
    assert q.printer == "EKRA X3 automática" and q.oven == "Vitronics Soltec MR1243+" and q.conveyor_m_min == 0.9
    h = q.with_oven("Heller 1809EXL")
    assert h.oven_length_m == 2.54 and h.with_oven("Vitronics Soltec MR1243+").conveyor_m_min == 0.9
    big = estimate_times(_CC(), 470, 300, h.with_printer("EKRA E1 semiautomática"), 10)
    assert any("EKRA E1" in n for n in big.notes)                  # 470 mm > 450 mm da E1
