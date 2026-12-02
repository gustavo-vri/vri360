"""v1.9.1: altura dos componentes pelo part number (datasheet / distribuidores / orçamentista)."""
from __future__ import annotations

import pytest

import core.heights as H
from core.bom import TECH_PTH, BomLine, estimate_height


@pytest.fixture(autouse=True)
def _db(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "DB_FILE", tmp_path / "alturas.json")
    monkeypatch.setattr(H, "_cache", None)
    yield


def _ln(pn, alts=(), desc="", tech=TECH_PTH, eng=""):
    ln = BomLine(["X1"], 1, pn, list(alts), desc)
    ln.tech, ln.eng_text = tech, eng
    return ln


def test_datasheet_embutido_e_pior_caso_entre_alternativos():
    h, src = estimate_height(_ln("MY4-02-AC50", desc="RELE USO GERAL 250VAC/125VDC 3A"))
    assert h == 36.06 and "Omron MY" in src
    assert estimate_height(_ln("G5V-2-12VDC", desc="RELÉ MINIATURA"))[0] == 11.5
    # 4700 µF 25 V: o 1º part number é desconhecido, os alternativos têm 31,5 mm no datasheet
    h, src = estimate_height(_ln("3hm1evb478mha25025", ["B41835-A5478-M", "B41821A5478M000", "ECA-1EM472"],
                                 "CAPACITOR PTH ELETROLÍTICO 4700UF 25V 20%"))
    assert h == 31.5 and "datasheet" in src


def test_medidas_no_texto_de_engenharia():
    ln = _ln("XYZ123", desc="CAPACITOR PTH ELETROLÍTICO 220UF 100V",
             eng="Capacitor Elco Radial 220uf; 100V; 20%; CANECA 12,5x25; LEAD")
    assert estimate_height(ln) == (26.5, "descrição (Ø x A)")
    ln = _ln("QQQ1", desc="INDUTOR SMD 33UH", tech="SMD", eng="INDUTOR SMD 33UH 2.7A (12MM*12MM*5,4MM)")
    assert estimate_height(ln)[0] == 5.4


def test_estimada_marcada_e_aprendida():
    ln = _ln("ZZZ999", desc="CAPACITOR PTH ELETROLÍTICO 1000UF 63V")
    h, src = estimate_height(ln)
    assert src.startswith("ESTIMADA")
    H.remember(["ZZZ999"], 35.5, "orçamentista (Revisar BOM)")
    assert estimate_height(ln) == (35.5, "orçamentista (Revisar BOM) — ZZZ999")
    H.remember(["ZZZ999"], 20.0, "DigiKey (distribuidor)", overwrite=False)   # não sobrescreve o orçamentista
    assert estimate_height(ln)[0] == 35.5


def test_altura_dos_atributos_do_distribuidor():
    assert H.height_from_attrs([("Height - Seated (Max)", '1.260" (32.00mm)')]) == 32.0
    assert H.height_from_attrs([("Height", "36.06 mm")]) == 36.06
    assert H.height_from_attrs([("Size / Dimension", '0.630" Dia (16.00mm)')]) is None
    assert H.height_from_attrs([("Size / Dimension", "21.5mm x 28.0mm x 36.0mm")]) == 36.0


def test_tantalo_pelo_case():
    assert estimate_height(_ln("T1", desc="CAPACITOR SMD TÂNTALO 47UF 16V 10% CASE C", tech="SMD"))[0] == 2.8


def test_tela_sobre_com_animacao():
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from ui.about_dialog import DEVELOPER, HeroScene
    s = HeroScene()
    assert not s.face.isNull() and DEVELOPER == "Eng. Gustavo Ventura de Oliveira"
    for t in (0.5, 2.8, 3.9, 4.8, 6.9):
        assert not s.render_frame(t).isNull()
