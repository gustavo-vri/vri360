"""Cadastro de caixas (Protheus + manual), caixa dedicada ao produto e expedição com caixa do estoque."""
import os
from types import SimpleNamespace as N

from core.box_catalog import BoxCatalog, BoxEntry, dedicated_targets, matches_product
from core.pack_catalog import choose_box
from core.shipping import ShippingParams, colmeia_in_box, master_in_box, plan_shipping

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _stock(code, desc, eng=""):
    return N(code=code, desc=desc, eng_text=eng, available=0.0, has_qty=False)


STOCK = [
    _stock("VC90035", "EMBALAGEM P/ JV0131/151/193/270 C44XL28X11,5A", "CAIXA DE PAPELÃO ONDA B"),
    _stock("VC90271", "CAIXA DE PAPELAO LOG.VRI-NO.13 440X410X440"),
    _stock("VC90012", "CAIXA DE PAPELAO LOG.VRI-NO.05 28X21X13CM"),
    _stock("14261XA100", "CAIXA DE PAPELAO 190 X 169 X 217 (DC8294G001)"),
    _stock("12345", "RESISTOR 10K 0603"),
]


def test_produtos_da_caixa_dedicada():
    assert dedicated_targets(STOCK[0].desc) == ["JV0131", "JV0151", "JV0193", "JV0270"]
    assert matches_product("JV0131, JV0151", ["JV0151G160 alt. 1"])
    assert matches_product("JV0151", ["Placa JV151 rev B"])
    assert not matches_product("JV0151", ["V29-151R02", "PCB0032"])


def test_cadastro_incluir_alterar_excluir_e_sincronizar(tmp_path):
    f = tmp_path / "caixas.json"
    cat = BoxCatalog()
    assert cat.sync_protheus(STOCK) == 4                       # o resistor não é caixa
    jv = cat.get("VC90035")
    assert jv.dims == (440, 280, 115) and "JV0151" in jv.dedicated_to and jv.source == "protheus"
    assert cat.get("VC90271").dedicated_to == ""
    # alterar
    jv.use = "individual"
    jv.height = 120
    # incluir
    cat.upsert(BoxEntry("MASTER-A", "CAIXA MASTER 600X400X400", 600, 400, 400, "master"))
    # excluir uma do Protheus: não volta ao sincronizar
    cat.remove("VC90012")
    cat.save(f)
    cat2 = BoxCatalog.load(f)
    assert cat2.get("VC90035").height == 120 and cat2.get("VC90035").use == "individual"
    assert cat2.get("MASTER-A") is not None and cat2.get("VC90012") is None
    assert cat2.sync_protheus(STOCK) == 0
    assert cat2.get("VC90012") is None and cat2.get("VC90035").height == 120     # edição mantida
    assert [b.code for b in cat2.pack_items("colmeia")] == ["VC90271", "14261XA100"]


def test_caixa_individual_dedicada_ao_produto_pelo_nome():
    cat = BoxCatalog()
    cat.sync_protheus(STOCK)
    inner = (431, 271, 50)                                       # JV0151: 410 x 250 mm
    ch = choose_box(cat.pack_items("individual"), inner, set(), ["JV0151"])
    assert ch.item.code == "VC90035" and "este produto" in ch.note
    other = choose_box(cat.pack_items("individual"), inner, set(), ["PCB0032"])
    assert other.item is None or other.item.code != "VC90035" or "outro produto" in other.note


def test_colmeia_e_master_em_caixa_do_estoque():
    p = ShippingParams()
    box13 = N(code="VC90271", desc="Nº13", dims=(440, 410, 440), dedicated=False, use="qualquer")
    col = colmeia_in_box(box13, 300, 100, 80, 25, 0.04, p)
    assert col is not None and col.stock_code == "VC90271" and col.inner == (440, 410, 440)
    assert col.layers <= 3 and col.box_weight_kg <= p.col_max_weight_kg and col.per_box >= 50
    m = master_in_box(box13, 30, (120, 100, 35), (126, 106, 47), 0.1, p)
    assert m.stock_code == "VC90271" and m.per_master >= m.a * m.b


def test_expedicao_usa_estoque_ou_sugere_dedicada():
    box13 = N(code="VC90271", desc="Nº13", dims=(440, 410, 440), dedicated=False, use="qualquer",
              dedicated_to="")
    pl = plan_shipping(300, 100, 80, 25, (120, 100, 35), 60, 6, boxes=[box13])
    assert pl.mode == "colmeia" and pl.colmeia.stock_code == "VC90271"
    assert "dedicada" in pl.colmeia.alt_note
    tiny = N(code="X1", desc="pequena", dims=(150, 120, 140), dedicated=False, use="qualquer", dedicated_to="")
    pl2 = plan_shipping(300, 100, 80, 25, (120, 100, 35), 60, 6, boxes=[tiny])
    assert pl2.colmeia.stock_code == "" and "estoque" in pl2.colmeia.alt_note
    # caixa dedicada a OUTRO produto não entra na expedição
    ded = N(code="D1", desc="p/ DC8294", dims=(440, 410, 440), dedicated=True, use="qualquer",
            dedicated_to="DC8294G001")
    assert plan_shipping(300, 100, 80, 25, (120, 100, 35), 60, 6, boxes=[ded]).colmeia.stock_code == ""


def test_produto_com_caixa_propria_vai_em_caixa_individual():
    ib = N(code="VC90035", desc="", dims=(440, 280, 115))
    pl = plan_shipping(60, 410, 250, 40, (431, 271, 50), 900, 60, indiv_box=ib, indiv_is_product_box=True)
    assert pl.mode == "individual" and pl.indiv_code == "VC90035"
    assert pl.materials[1][0].startswith("Caixa individual VC90035")


def test_aba_embalagem_unica():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from ui.main_window import MainWindow
    w = MainWindow()
    names = [w.tabs.tabText(i) for i in range(w.tabs.count())]
    assert "5 · Embalagem" in names and not any("Expedição" in n for n in names) and len(names) == 7
    assert w.packaging_tab.inner.count() == 2
    w._skip_close_question = True
    w.close()
    test_aba_embalagem_unica.keep = w
