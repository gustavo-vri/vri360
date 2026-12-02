"""A planilha do orçamento tem fórmulas vivas: Qtd × preço, totais, importação, custos do lote e MCL.
Quando o LibreOffice está instalado, recalcula a planilha e confere com os valores do Python."""
import shutil
import subprocess
from types import SimpleNamespace as NS

import pytest

from core.bom import parse_bom_rows
from core.pricing import Offer, QuoteParams, build_quote, export_xlsx


def _quote(detail=True, via=False, pcb_direct=False):
    bom = parse_bom_rows([["Designator", "Description", "Quantity", "Manufacturer Part Number"],
                          ["U1", "CI SOIC8", "1", "LM358DR"], ["Q1-Q4", "MOSFET TO220", "4", "IRFB11N50A"],
                          ["R1-R10", "RES 0603", "10", "RC0603"], ["H1", "Dissipador", "1", ""]])
    p = QuoteParams(usd_brl=5.3, freight_usd_lot=180, insurance_pct=0.5, fixed_brl_lot=350, pcb_unit_price=12.0,
                    pcb_currency="BRL", pcb_nre=250, rate_smd_brl_h=180, rate_pth_brl_h=90, stencil_price_brl=900,
                    mcl_pct=15, sale_freight_brl_lot=400, other_brl_board=1.5, import_tax_detail=detail,
                    cn_via_miami=via, cn_freight_usd_lot=60, cn_insurance_pct=1.0, cn_fixed_brl_lot=120,
                    dom_freight_brl_lot=220, coat_enabled=True, test_enabled=True, test_min_board=3,
                    test_rate_brl_h=70, sale_ipi_pct=5, product_ncm="8538.90.90")
    if pcb_direct:
        p.pcb_currency, p.pcb_unit_price, p.pcb_nre, p.pcb_route = "USD", 3.2, 0.0, "direto"
        p.pcb_freight_usd_lot, p.pcb_insurance_pct, p.pcb_fixed_brl_lot = 85.0, 0.5, 150.0
    offers = {"LM358DR": [Offer("Mouser", "Mouser", "LM358DR", stock=10**6, breaks=[(1, 0.5), (100, 0.2)])],
              "IRFB11N50A": [Offer("DigiKey", "DigiKey", "IRFB11N50A", stock=10**6, breaks=[(1, 2.0), (100, 1.5)])],
              "RC0603": [Offer("LCSC", "LCSC", "RC0603", stock=10**6, country="CN", breaks=[(1, 0.004)])]}
    t = NS(smd_unit_s=95, smd_setup_min=60, pth_unit_s=40, pth_setup_min=20)
    return build_quote(bom, 120, p, offers, manual={3: 4.0}, times=t, board_mm=(120, 90)), p


def test_planilha_tem_formulas(tmp_path):
    import openpyxl
    q, p = _quote()
    out = tmp_path / "o.xlsx"
    export_xlsx(out, q, p, "T")
    wb = openpyxl.load_workbook(out)
    m = wb["Materiais"]
    h1 = next(r for r in range(5, m.max_row + 1) if m.cell(r, 1).value == "H1")
    assert m.cell(h1, 21).value == f"=S{h1}*T{h1}"                      # Total = Qtd cotada × Preço unit.
    assert m.cell(h1, 14).value == f"=MAX(0,G{h1}-M{h1})"              # Comprar = necessário − estoque
    assert m.cell(h1, 20).value == 4.0                                  # preço manual editável
    assert str(m.cell(m.max_row, 21).value).startswith("=SUM(")
    assert wb["Importação"]["B21"].value.startswith("=SUMIF(Materiais!")
    f = wb["Formação de preço"]
    assert f["B6"].value == "=Importação!P25-Importação!P26"
    assert any(str(c.value).startswith("=(D") and "/3600" in str(c.value) for c in f["B"])   # montagem
    for sh in ("Compra EUA", "Compra China"):
        s = wb[sh]
        assert s["G2"].value == "=E2*F2" and str(s.cell(s.max_row, 7).value).startswith("=SUM(")


@pytest.mark.skipif(not shutil.which("soffice"), reason="LibreOffice não instalado")
@pytest.mark.parametrize("detail,via,pcb", [(True, False, False), (False, True, False), (True, True, False),
                                             (True, False, True), (False, False, True)])
def test_recalculo_bate_com_o_python(tmp_path, detail, via, pcb):
    import openpyxl
    q, p = _quote(detail, via, pcb)
    src = tmp_path / "o.xlsx"
    export_xlsx(src, q, p, "T")
    outdir = tmp_path / "rc"
    subprocess.run(["soffice", "--headless", "--calc", "--convert-to", "xlsx", "--outdir", str(outdir), str(src)],
                   check=True, capture_output=True, timeout=120)
    wb = openpyxl.load_workbook(outdir / "o.xlsx", data_only=True)
    vals = {r[0].value: r[1].value for r in wb["Formação de preço"].iter_rows(max_col=2) if r[0].value}
    price = next(v for k, v in vals.items() if str(k).startswith("Preço de venda"))
    assert price == pytest.approx(q.sale.price, rel=1e-6)
    assert vals["TOTAL DA NOTA FISCAL"] == pytest.approx(q.sale.invoice, rel=1e-6)
    assert wb["Importação"]["P25"].value == pytest.approx(q.landed_brl_lot, rel=1e-6)
    conf = next(v for k, v in vals.items() if "Conferência" in str(k))
    assert abs(conf) < 1e-6
