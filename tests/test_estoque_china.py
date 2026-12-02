"""v1.8: cotação China (LCSC), custo posto por origem (EUA x China) e estoque VRI (TOTVS Protheus)
com equivalência mecanicamente compatível."""
from __future__ import annotations

import hashlib
import urllib.parse
from pathlib import Path

import openpyxl
import pytest

from core.bom import parse_bom, parse_bom_rows
from core.erp import ErpConfig, StockItem, allocate_stock, build_sql, load_stock_db, load_stock_sheet
from core.pricing import (ORIGIN_CN, ORIGIN_US, ApiError, Credentials, LcscProvider, Offer, QuoteParams,
                          build_quote, choose_offer, export_xlsx, fetch_offers, need_qty)
from core.similar import EMBALAGEM, IGUAL, SIMILAR, match_level, parse_spec, pn_level, spec_compatible

DATA = Path(__file__).parent / "data"


# --------------------------------------------------------------------------- #
# Equivalência
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bom,erp,lv", [
    ("LM358DR", "LM358DR", IGUAL), ("LM358DR", "LM358D", EMBALAGEM), ("LM358DT", "LM358D", EMBALAGEM),
    ("IRF540NPBF", "IRF540N", EMBALAGEM), ("LM336M-2.5/NOPB", "LM336M-2.5", EMBALAGEM),
    ("TL431AIDBZR", "TL431AIDBZ", EMBALAGEM), ("BC847B,215", "BC847B", IGUAL),
    ("LM358D", "LM358N", None),            # SOIC x DIP: não é embalagem
    ("1N4148", "1N4148W", None),           # DO-35 x SOD-123
])
def test_nivel_por_part_number(bom, erp, lv):
    assert pn_level(bom, erp) == lv


def test_parametros_de_passivos():
    r = parse_spec("RESISTOR SMD 0805 3K65 1/8W 1%")
    assert (r.kind, r.package, r.value, r.power, r.tol) == ("RES", "0805", 3650.0, 0.125, 1.0)
    c = parse_spec("CAPACITOR SMD 0805 220NF 50VDC 10% X7R")
    assert (c.kind, c.package, c.volt, c.dielectric) == ("CAP_CER", "0805", 50.0, "X7R")
    assert abs(c.value - 220e-9) < 1e-15
    l = parse_spec("INDUTOR SMD 10UH 1A 1210")
    assert (l.kind, l.package, l.current) == ("IND", "1210", 1.0) and abs(l.value - 10e-6) < 1e-12


@pytest.mark.parametrize("have,ok", [
    ("CAP CER 0805 220NF 100V 10% X7R", True),      # tensão maior: aceita
    ("CAP CER 0805 220NF 25V 10% X7R", False),      # tensão menor
    ("CAP CER 0603 220NF 50V 10% X7R", False),      # outro encapsulamento
    ("CAP CER 0805 220NF 50V 20% Y5V", False),      # dielétrico inferior
    ("CAP CER 0805 100NF 50V 10% X7R", False),      # outro valor
    ("CAP CER 0805 220NF 50V 10% C0G", True),       # dielétrico superior
])
def test_similar_capacitor(have, ok):
    need = parse_spec("CAPACITOR SMD 0805 220NF 50VDC 10% X7R")
    assert spec_compatible(need, parse_spec(have))[0] is ok


def test_similar_resistor_e_ci():
    need = parse_spec("RESISTOR SMD 0805 10K 1/8W 1%")
    assert spec_compatible(need, parse_spec("RES SMD 0805 10K 1% 1/4W"))[0]
    assert not spec_compatible(need, parse_spec("RES SMD 0805 10K 5% 1/4W"))[0]      # tolerância pior
    assert not spec_compatible(need, parse_spec("RES SMD 0805 10K 1% 1/10W"))[0]     # potência menor
    # PTH axial: sem passo informado não dá para garantir a furação
    assert not spec_compatible(parse_spec("RESISTOR PTH AXIAL 10R 2W 5%"), parse_spec("RES AXIAL 10R 2W 5%"))[0]
    # CI: nunca por "parecido"; só pelo part number
    lv, _ = match_level(["LM358DR"], "CI AMP OP SOIC8", "", "CI AMP OP DUPLO SOIC8 TL072CDR")
    assert lv is None


# --------------------------------------------------------------------------- #
# Planilha do Protheus e banco
# --------------------------------------------------------------------------- #
def _sheet(tmp_path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Saldos em estoque"])
    ws.append([])
    ws.append(["Filial", "B1_COD", "B1_DESC", "B2_LOCAL", "B2_QATU", "B2_RESERVA", "B2_QEMP"])
    for r in [("01", "MP000123", "RESISTOR SMD 0805 10K 1% RC0805FR-0710KL", "01", 800, 0, 100),
              ("01", "MP000123", "RESISTOR SMD 0805 10K 1% RC0805FR-0710KL", "02", 500, 0, 0),
              ("01", "MP000123", "RESISTOR SMD 0805 10K 1% RC0805FR-0710KL", "98", 9999, 0, 0),   # rejeitados
              ("01", "MP000200", "RES SMD 0805 100K 1% 1/4W YAGEO", "01", 5000, 0, 0),
              ("01", "MP000201", "RES SMD 0603 33K 1% 1/10W", "01", 5000, 0, 0),
              ("01", "MP000300", "CI AMP OP LM358DR SOIC8", "01", 150, 10, 0),
              ("01", "MP000301", "CI LM358N DIP8", "01", 1000, 0, 0),
              ("01", "MP000400", "CI CD4049UBDR SOIC16 ROLO", "01", 50, 0, 0)]:
        ws.append(list(r))
    p = tmp_path / "estoque.xlsx"
    wb.save(p)
    return p


def test_planilha_protheus_saldo_disponivel(tmp_path):
    items, warns = load_stock_sheet(_sheet(tmp_path), warehouses="01,02")
    by = {i.code: i for i in items}
    assert by["MP000123"].available == 1200          # 800 + 500 - 100 empenhado; armazém 98 fora
    assert by["MP000300"].available == 140           # 150 - 10 reservado
    assert any("part number" in w for w in warns)


def test_planilha_com_titulos_em_portugues(tmp_path):
    p = tmp_path / "estoque.csv"
    p.write_text("Código;Descrição;Part Number;Saldo Atual\nMP1;CAPACITOR CER 0805 100NF 50V X7R;"
                 "C0805C104K5RAC;1.500,00\n", encoding="cp1252")
    items, _ = load_stock_sheet(p)
    assert items[0].code == "MP1" and items[0].pn == "C0805C104K5RAC" and items[0].available == 1500


def test_estoque_abate_compra_e_respeita_encapsulamento(tmp_path):
    items, _ = load_stock_sheet(_sheet(tmp_path), warehouses="01,02")
    bom = parse_bom(DATA / "BOM_formato_DTX.xlsx")
    p = QuoteParams()
    need = {i: need_qty(l.qty, 100, l.tech, p) for i, l in enumerate(bom.lines)}
    al = allocate_stock(bom, items, need)
    pn = {bom.lines[i].part_number: a for i, a in al.items()}
    assert pn["RC0805FR-0710KL"].level == IGUAL and pn["RC0805FR-0710KL"].used == need_for(bom, need, "RC0805FR-0710KL")
    # LM358* (SOIC8 na BOM): aceita LM358DR, recusa LM358N (DIP8) mesmo com muito saldo
    assert pn["LM358*"].codes == "MP000300" and pn["LM358*"].used == 140
    assert pn["CD4049UBD"].level == EMBALAGEM and pn["CD4049UBD"].used == 50
    assert pn["RC0805FR-07100KL"].level == SIMILAR and "engenharia" in pn["RC0805FR-07100KL"].note
    assert "RC0805FR-0733KL" not in pn                # só existe 0603 no estoque: não é compatível
    q = build_quote(bom, 100, p, {}, None, None, al)
    u6 = next(l for l in q.lines if l.part_numbers and l.part_numbers[0] == "CD4049UBD")
    assert (u6.stock_used, u6.buy_need) == (50, u6.need - 50)
    full = next(l for l in q.lines if l.part_numbers and l.part_numbers[0] == "RC0805FR-0710KL")
    # em estoque, mas continua COTADO (o material é cobrado na venda); só não entra na lista de compra
    assert full.buy_need == 0 and full.status == "não consultado" and full.order_qty == full.need
    assert any("SIMILAR" in w for w in q.warnings)
    # sem abater similar
    al2 = allocate_stock(bom, items, need, deduct_similar=False)
    assert next(a for i, a in al2.items() if bom.lines[i].part_number == "RC0805FR-07100KL").used == 0
    # o mesmo saldo não é usado duas vezes
    out = tmp_path / "orc.xlsx"
    export_xlsx(out, q, p, "PCB0003")
    wb = openpyxl.load_workbook(out)
    assert "Estoque VRI" in wb.sheetnames and wb["Estoque VRI"].max_row == 5


def need_for(bom, need, pn):
    return next(need[i] for i, l in enumerate(bom.lines) if l.part_number == pn)


def test_saldo_compartilhado_nao_duplica():
    bom = parse_bom_rows([["Designator", "Quantity", "Part Number", "Description"],
                          ["R1", "1", "RC0805FR-0710KL", "RES 0805 10K 1%"],
                          ["R2", "1", "RC0805FR-0710KL", "RES 0805 10K 1%"]])
    items = [StockItem("MP1", "RES 0805 10K", "RC0805FR-0710KL", qty=120)]
    al = allocate_stock(bom, items, {0: 100, 1: 100})
    assert al[0].used + al[1].used == 120


class _FakeCursor:
    def __init__(self):
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        self._rows = ([("MP000300", "CI AMP OP SOIC8", "", "PC", 150, 10, 0)] if "SB1" in sql
                      else [("MP000300", "LM358DR", "TEXAS")])

    def fetchall(self):
        return self._rows


class _FakeCon:
    def __init__(self):
        self.cur = _FakeCursor()

    def cursor(self):
        return self.cur

    def close(self):
        pass


def test_banco_protheus_sb1_sb2_sa5():
    con = _FakeCon()
    cfg = ErpConfig(company="010", branch="01", warehouses="01,02")
    items, warns = load_stock_db(cfg, "DSN=x", "leitura", "s", connect=lambda cs: con)
    sql, params = con.cur.sql[0]
    assert "FROM SB1010 B1 LEFT JOIN SB2010 B2" in sql and "B2_LOCAL IN (?,?)" in sql and params == ["01", "01", "02"]
    assert items[0].alt_pns == ["LM358DR"] and items[0].available == 140      # PN vindo do SA5
    with pytest.raises(ValueError):
        build_sql(ErpConfig(company="010; DROP TABLE SB1010"))


# --------------------------------------------------------------------------- #
# LCSC e origem
# --------------------------------------------------------------------------- #
class FakeLcsc:
    def __init__(self, code=200):
        self.code = code
        self.calls = []

    def __call__(self, method, url, headers=None, data=None, json_body=None, timeout=25.0):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        self.calls.append(q)
        sig = hashlib.sha1(f"key={q['key']}&nonce={q['nonce']}&secret=SEC&timestamp={q['timestamp']}"
                           .encode()).hexdigest()
        assert q["signature"] == sig and len(q["nonce"]) == 16 and q["currency"] == "USD"
        if self.code != 200:
            return {"code": self.code, "msg": "invalid key", "result": None}
        if q["keyword"] == "LM358DR":
            return {"code": 200, "msg": "success", "result": {"total": 1, "productList": [{
                "productCode": "C7950", "productModel": "LM358DR", "brandNameEn": "Texas Instruments",
                "stockNumber": 50000, "minBuyNumber": 5, "productArrange": "Tape & Reel",
                "productPriceList": [{"ladder": 5, "usdPrice": 0.0620}, {"ladder": 500, "usdPrice": 0.0401}]}]}}
        return {"code": 200, "result": {"productList": []}}


def test_lcsc_assinatura_e_leitura():
    cr = Credentials(lcsc_api_key="KEY", lcsc_api_secret="SEC")
    assert "LCSC" in cr.enabled()
    fake = FakeLcsc()
    offers, warns = fetch_offers(["LM358DR"], cr, QuoteParams(), transport=fake, sleep=lambda s: None)
    o = offers["LM358DR"][0]
    assert (o.source, o.sku, o.stock, o.moq, o.origin) == ("LCSC", "C7950", 50000, 5, ORIGIN_CN)
    assert o.unit_price(1000) == 0.0401 and fake.calls[0]["match_type"] == "exact" and not warns


def test_lcsc_chave_recusada():
    with pytest.raises(ApiError) as e:
        LcscProvider(Credentials(lcsc_api_key="KEY", lcsc_api_secret="SEC"), FakeLcsc(4002), lambda s: None) \
            .search(["LM358DR"], QuoteParams())
    assert e.value.code == 403


def _off(source, seller, price, stock=100000, country="US"):
    return Offer(source, seller, "X1", stock=stock, breaks=[(1, price)], country=country)


def test_escolha_pelo_custo_posto_por_origem():
    p = QuoteParams(import_taxes_pct=60, cn_import_taxes_pct=120, import_tax_detail=False)
    us, cn = _off("Mouser", "Mouser", 0.100), _off("LCSC", "LCSC", 0.080, country="CN")
    # China 0.08 x 2.2 = 0.176  >  EUA 0.10 x 1.6 = 0.160: os EUA ganham apesar do preço de tabela maior
    o, *_ = choose_offer([us, cn], 1000, p)
    assert o.origin == ORIGIN_US
    p.cn_import_taxes_pct = 60
    o, *_ = choose_offer([us, cn], 1000, p)
    assert o.origin == ORIGIN_CN
    p.use_china = False
    o, *_ = choose_offer([us, cn], 1000, p)
    assert o.origin == ORIGIN_US


def _bom2():
    return parse_bom_rows([["Designator", "Quantity", "Part Number", "Description"],
                           ["U1", "1", "AAA", "CI"], ["U2", "1", "BBB", "CI"]])


def test_rota_china_so_abre_se_compensar():
    bom = _bom2()
    p = QuoteParams(cn_freight_usd_lot=60, cn_fixed_brl_lot=500)
    offers = {"AAA": [_off("Mouser", "Mouser", 0.50), _off("LCSC", "LCSC", 0.45, country="CN")],
              "BBB": [_off("Mouser", "Mouser", 1.00)]}
    q = build_quote(bom, 100, p, offers)
    # economia pequena (~US$ 5) não paga frete + despachante da remessa: tudo pelos EUA
    assert all(l.origin == ORIGIN_US for l in q.lines) and any("China" in w for w in q.warnings)
    assert set(q.by_origin) == {ORIGIN_US}
    # lote grande: compensa abrir a remessa
    q = build_quote(bom, 20000, p, offers)
    a = next(l for l in q.lines if l.part_numbers == ["AAA"])
    assert a.origin == ORIGIN_CN and set(q.by_origin) == {ORIGIN_US, ORIGIN_CN}
    assert q.by_origin[ORIGIN_CN]["taxes_brl"] > 0
    assert abs(q.landed_brl_lot - sum(v["landed_brl"] for v in q.by_origin.values())) < 1e-6


def test_so_china_tem_estoque_usa_china():
    bom = _bom2()
    offers = {"AAA": [_off("Mouser", "Mouser", 0.50, stock=0), _off("LCSC", "LCSC", 0.45, country="CN")],
              "BBB": [_off("Mouser", "Mouser", 1.00)]}
    q = build_quote(bom, 10, QuoteParams(), offers)
    assert next(l for l in q.lines if l.part_numbers == ["AAA"]).origin == ORIGIN_CN


def test_china_via_miami_entra_no_kit():
    bom = _bom2()
    p = QuoteParams(cn_via_miami=True)
    offers = {"AAA": [_off("LCSC", "LCSC", 0.45, country="CN")], "BBB": [_off("Mouser", "Mouser", 1.00)]}
    q = build_quote(bom, 1000, p, offers)
    assert q.by_origin[ORIGIN_CN].get("via_miami") and q.by_origin[ORIGIN_US]["cn_inside_usd"] > 0


# --------------------------------------------------------------------------- #
# v1.8.1: planilha de CADASTRO (sem saldo) no formato "Consulta aos Textos dos Produtos"
# --------------------------------------------------------------------------- #
def _cadastro(tmp_path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["#EXCEL#R3C2:R9C14", "Consulta aos Textos dos Produtos"])
    ws.append(["", "16/11/2026 - 13:48:42"])
    ws.append(["", "Produto", "Tipo", "Ativo Inativo", "Descrição", "Especificação", "Grupo Estoque",
               "Grupo Produto", "Texto Engenharia ", "Texto Comercial ", "Especificação Produto",
               "Referência 1", "Referência 2", "Referência 3"])
    rows = [
        ("#N/D", "Fabricado", "Ativo", "CLIF BOX", "", "PA", "KIT", "CLIF Box", "", "", "", "", ""),
        (": DB4201G002", "Fabricado", "Ativo", "ARMARIO", "", "MIS", "EAS", "ARMARIO", "", "", "", "", ""),
        ("73426NX013", "Comprado", "Ativo", "DIODO PTH 1N4007", "", "MPR", "", "Diodo Retificador PTH 1n4007 "
         "DO-41 \n1N4007-TP MCC\n1N4007TA SMC", "", "", "1N4007", "1N4007TA", ""),
        ("13426AA122", "Comprado", "Ativo", "DIODO ZENER PTH TZX5V1C-TR", "", "MPR", "",
         "DIODO ZENER PTH TZX5V1C-TR\nTZX5V1C-TR - Vishay", "", "", "1N4007", "", ""),     # erro de cadastro
        ("73426NX054", "Comprado", "Ativo", "DIODO SMD 1N4007 SOD80C", "", "MPR", "",
         "DIODO CD1408 (1N4007 SMD) D-SOD80C\nCD1408-R1400 Bourns", "", "", "CD1408-R1400", "", ""),
        ("13432BB659", "Comprado", "Ativo", "RESISTOR SMD 0805 100K 1/8W 1%", "", "MPR", "",
         "RESISTOR SMD 0805 100K 1/8W 1%\nRC0805FR-07100KL YAGEO", "", "", "", "", ""),
        ("05123", "Comprado", "Ativo", "CAP. SMD 0805 330PF 50V 5%", "", "MPR", "",
         "CAP. SMD 0805 – 330PF – 50V – C0G – 5%\nGRM2165C1H331JA01D MURATA", "", "", "GRM2165C1H331JA01D", "", ""),
    ]
    for r in rows:
        ws.append([""] + list(r))
    p = tmp_path / "qualquer nome de arquivo.xlsx"
    wb.save(p)
    return p


def test_planilha_cadastro_sem_saldo(tmp_path):
    items, warns = load_stock_sheet(_cadastro(tmp_path))
    codes = {i.code for i in items}
    assert codes == {"73426NX013", "13426AA122", "73426NX054", "13432BB659", "05123"}   # fabricados fora
    assert any("CADASTRO" in w for w in warns) and not any(i.has_qty for i in items)
    d = next(i for i in items if i.code == "73426NX013")
    assert d.pn == "1N4007" and d.alt_pns == ["1N4007TA"]
    bom = parse_bom_rows([["Designator", "Quantity", "Part Number", "Description"],
                          ["D1", "2", "1N4007", "DIODO USO GERAL 1KV 1A DO41"],
                          ["R1", "1", "RC0805FR-07100KL", "RESISTOR SMD 0805 100K 1/8W 1%"],
                          ["C1", "1", "C0805C331K5RACTU", "CAPACITOR SMD 0805 330PF 50VDC 10%"]])
    p = QuoteParams()
    need = {i: need_qty(l.qty, 10, l.tech, p) for i, l in enumerate(bom.lines)}
    al = allocate_stock(bom, items, need)
    # DO-41: aceita o 1N4007 PTH ("SMC" é fabricante, não encapsulamento); recusa o SMD SOD80 e o zener
    assert al[0].codes_of(IGUAL, EMBALAGEM) == "73426NX013"
    assert al[1].codes_of(IGUAL) == "13432BB659"
    assert al[2].codes_of(SIMILAR) == "05123"
    q = build_quote(bom, 10, p, {}, None, None, al)
    assert all(l.stock_used == 0 and l.buy_need == l.need for l in q.lines)          # nada abatido
    out = tmp_path / "compras.xlsx"
    export_xlsx(out, q, p, "X")
    wb = openpyxl.load_workbook(out)
    ws = wb["Materiais"]
    hdr = [c.value for c in ws[4]]
    col_pn, col_sim = hdr.index("Código VRI (mesmo PN)"), hdr.index("Código VRI (similar)")
    vals = {r[3]: (r[col_pn], r[col_sim]) for r in ws.iter_rows(min_row=5, values_only=True)}
    assert vals["1N4007"] == ("73426NX013", None) and vals["C0805C331K5RACTU"] == (None, "05123")
    assert "Códigos VRI" in wb.sheetnames


def test_item_em_estoque_continua_cotado():
    bom = parse_bom_rows([["Designator", "Quantity", "Part Number", "Description"],
                          ["R1 R2", "2", "RC0805FR-0710KL", "RES 0805 10K 1%"]])
    items = [StockItem("MP1", "RES 0805 10K RC0805FR-0710KL", qty=10000)]
    p = QuoteParams()
    need = {0: need_qty(2, 100, "SMD", p)}
    al = allocate_stock(bom, items, need)
    offers = {"RC0805FR-0710KL": [_off("Mouser", "Mouser", 0.01)]}
    q = build_quote(bom, 100, p, offers, None, None, al)
    l = q.lines[0]
    assert l.buy_need == 0 and l.stock_used == l.need
    assert l.total_usd == pytest.approx(0.01 * l.need) and q.material_usd_lot == pytest.approx(0.01 * l.need)
    assert l.buy_total_usd == 0
