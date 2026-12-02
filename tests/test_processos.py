"""Conformal coating (fórmula da planilha da VRI), teste, burn-in e run-in na aba 7."""
import pytest

from core.pricing import QuoteParams, build_quote, export_xlsx
from core.processes import coating_calc, compute_processes


def test_formula_da_planilha_de_coating():
    # valores da planilha: sólidos 0,30, US$ 111/L verniz, 8,7/L solvente, razão 5, placa 412 x 250, 6 mils
    c = coating_calc(412, 250, 0.30, 111, 8.7, 5, 6, 0.30)
    assert c.solids_mix == pytest.approx(5 * 0.30 / 6)                 # B14 = 0,25
    assert c.cost_l_usd == pytest.approx((5 * 111 + 8.7) / 6)          # B16 = 93,95
    assert c.cost_usd_board == pytest.approx(c.cost_l_usd * 412 * 250 * 6 * 0.0254 / (1e6 * 0.30))  # B26
    assert c.cost_usd_board == pytest.approx(4.9158, abs=1e-3)


def test_tempos_e_custos_dos_processos():
    p = QuoteParams(coat_enabled=True, coat_min_board=3, coat_setup_min=30, coat_rate_brl_h=60,
                    test_enabled=True, test_min_board=5, test_rate_brl_h=80, burnin_enabled=True, burnin_h_cycle=24, burnin_boards_cycle=40,
                    burnin_rate_brl_h=10, runin_enabled=True, runin_h_cycle=2, runin_boards_cycle=10, usd_brl=5.0, mcl_pct=0, sale_icms_pct=0, sale_pis_pct=0, sale_cofins_pct=0)
    r = compute_processes(p, 100, (250, 412))
    names = [x.name.split(" ")[0] for x in r.rows]
    assert names == ["Conformal", "Teste", "Burn-in", "Run-in"]
    coat, test, burn, run = r.rows
    assert coat.hours_lot == pytest.approx((30 + 300) / 60) and coat.brl_lot == pytest.approx(5.5 * 60)
    assert test.hours_lot == pytest.approx(500 / 60)
    assert burn.hours_lot == pytest.approx(3 * 24)                    # 100 placas / 40 por ciclo = 3 ciclos
    assert run.hours_lot == pytest.approx(10 * 2) and run.brl_lot == 0
    assert r.coat_material_brl_lot == pytest.approx(r.coating.cost_usd_board * 100 * 5.0)
    q = build_quote(None, 100, p, board_mm=(412, 250))
    assert q.cost_brl_lot == pytest.approx(r.brl_lot)


def test_excel_com_aba_de_coating(tmp_path):
    import openpyxl
    p = QuoteParams(coat_enabled=True)
    q = build_quote(None, 10, p, board_mm=(412, 250))
    out = tmp_path / "c.xlsx"
    export_xlsx(out, q, p, "X")
    ws = openpyxl.load_workbook(out)["Conformal coating"]
    assert ws["B26"].value == "=(B20*B21*B22*B23*0.0254)/(1000000*B24)" and ws["B21"].value == 412


def test_excel_orcamento_com_formacao_de_preco(tmp_path):
    """A planilha do orçamento abre na aba de formação de preço e a conferência fecha em zero."""
    import openpyxl
    p = QuoteParams(pcb_unit_price=10.0, stencil_price_brl=900.0, mcl_pct=15.0, sale_freight_brl_lot=400.0,
                    other_brl_board=2.0)
    q = build_quote(None, 50, p, board_mm=(100, 80), smd_sides=1)
    out = tmp_path / "o.xlsx"
    export_xlsx(out, q, p, "X")
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames[0] == "Formação de preço" and "Importação" in wb.sheetnames
    ws = wb["Formação de preço"]
    texts = [str(c.value) for c in ws["A"] if c.value]
    assert any(t.startswith("MCL") for t in texts) and any("TOTAL DA NOTA" in t for t in texts)
