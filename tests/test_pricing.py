"""Orçamento de materiais: provedores (respostas simuladas no formato real das APIs), escolha da
oferta (estoque, lote mínimo, múltiplo, Europa por último) e custo posto no Brasil."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.bom import parse_bom, parse_bom_rows
from core.pricing import (ApiError, Credentials, Offer, PriceCache, QuoteParams, build_quote, choose_offer,
                          export_xlsx, fetch_offers, need_qty)


# --------------------------------------------------------------------------- #
# Transporte falso: responde como Mouser, DigiKey v4 e Nexar
# --------------------------------------------------------------------------- #
class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, headers=None, data=None, json_body=None, timeout=25.0):
        self.calls.append((method, url, headers or {}, data, json_body))
        if "mouser.com" in url:
            assert "apiKey=MK" in url
            pn = json_body["SearchByPartRequest"]["mouserPartNumber"]
            if pn == "LM358DR":
                return {"Errors": [], "SearchResults": {"NumberOfResult": 1, "Parts": [{
                    "ManufacturerPartNumber": "LM358DR", "Manufacturer": "Texas Instruments",
                    "MouserPartNumber": "595-LM358DR", "AvailabilityInStock": "12345", "Min": "1", "Mult": "1",
                    "LeadTime": "6 Weeks", "ProductDetailUrl": "https://www.mouser.com/x",
                    "PriceBreaks": [{"Quantity": 1, "Price": "$0.45", "Currency": "USD"},
                                    {"Quantity": 100, "Price": "$0.21", "Currency": "USD"},
                                    {"Quantity": 2500, "Price": "$0.10", "Currency": "USD"}]}]}}
            if pn == "IRFB11N50A":
                return {"Errors": [], "SearchResults": {"Parts": [{
                    "ManufacturerPartNumber": "IRFB11N50APBF", "Manufacturer": "Vishay",   # outro MPN: ignora
                    "PriceBreaks": [{"Quantity": 1, "Price": "$1.00", "Currency": "USD"}]}]}}
            return {"Errors": [], "SearchResults": {"Parts": []}}
        if url.endswith("/v1/oauth2/token"):
            assert data["grant_type"] == "client_credentials"
            return {"access_token": "DKTOKEN", "expires_in": 599}
        if "api.digikey.com/products/v4/search/keyword" in url:
            assert headers["X-DIGIKEY-Locale-Currency"] == "USD" and headers["X-DIGIKEY-Locale-ShipToCountry"] == "us"
            kw = json_body["Keywords"]
            if kw == "IRFB11N50A":
                return {"ExactMatches": [{"ManufacturerProductNumber": "IRFB11N50A",
                                          "Manufacturer": {"Name": "Vishay"}, "ProductUrl": "https://dk/x"}],
                        "Products": []}
            return {"Products": [], "ExactMatches": []}
        if "productdetails" in url:
            return {"Product": {"ManufacturerProductNumber": "IRFB11N50A", "Manufacturer": {"Name": "Vishay"},
                                "QuantityAvailable": 900, "ProductUrl": "https://dk/x",
                                "ProductVariations": [{"DigiKeyProductNumber": "IRFB11N50A-ND",
                                                       "PackageType": {"Name": "Tube"},
                                                       "StandardPricing": [{"BreakQuantity": 1, "UnitPrice": 3.10},
                                                                           {"BreakQuantity": 50, "UnitPrice": 2.40},
                                                                           {"BreakQuantity": 500, "UnitPrice": 1.90}],
                                                       "MinimumOrderQuantity": 1,
                                                       "QuantityAvailableforPackageType": 900}]}}
        if "identity.nexar.com" in url:
            return {"access_token": "NXTOKEN", "expires_in": 3600}
        if "api.nexar.com/graphql" in url:
            qs = json_body["variables"]["queries"]
            res = []
            for q in qs:
                parts = []
                if q["mpn"] == "IRFB11N50A":
                    parts = [{"mpn": "IRFB11N50A", "manufacturer": {"name": "Vishay"}, "sellers": [
                        {"country": "US", "isAuthorized": True, "company": {"name": "Avnet"},
                         "offers": [{"sku": "AV-1", "inventoryLevel": 5000, "moq": 50, "orderMultiple": 50,
                                     "packaging": "Tube", "clickUrl": "https://av", "factoryLeadDays": 84,
                                     "prices": [{"currency": "USD", "price": 1.70, "quantity": 50}]}]},
                        {"country": "DE", "isAuthorized": True, "company": {"name": "Rutronik"},
                         "offers": [{"sku": "RU-1", "inventoryLevel": 9999, "moq": 1, "orderMultiple": 1,
                                     "prices": [{"currency": "EUR", "price": 0.50, "quantity": 1}]}]},
                        {"country": "US", "isAuthorized": False, "company": {"name": "Broker X"},
                         "offers": [{"sku": "BX", "inventoryLevel": 10000, "moq": 1,
                                     "prices": [{"currency": "USD", "price": 0.10, "quantity": 1}]}]}]}]
                res.append({"reference": q["reference"], "parts": parts})
            return {"data": {"supMultiMatch": res}}
        raise AssertionError(f"URL inesperada: {url}")


CREDS = Credentials("MK", "DKID", "DKSECRET", "NXID", "NXSECRET")


def test_provedores_e_escolha_da_oferta(tmp_path):
    http = FakeHttp()
    cache = PriceCache(tmp_path / "cache.json")
    offers, warns = fetch_offers(["LM358DR", "IRFB11N50A"], CREDS, QuoteParams(), transport=http, cache=cache,
                                 sleep=lambda s: None)
    assert not warns
    srcs = {(o.source, o.seller) for o in offers["IRFB11N50A"]}
    assert ("DigiKey", "DigiKey") in srcs and ("Octopart", "Avnet") in srcs
    assert ("Octopart", "Broker X") not in srcs                    # só distribuidores autorizados
    assert all(o.mpn == "IRFB11N50A" for o in offers["IRFB11N50A"])  # MPN diferente (…PBF) descartado
    lm = offers["LM358DR"][0]
    assert (lm.source, lm.stock, lm.breaks[1]) == ("Mouser", 12345, (100, 0.21))

    # lote 100 x 4 MOSFETs = 408 com perda: Avnet (lote 50, múltiplo 50) a 1,70 vence DigiKey a 2,40;
    # a Rutronik (Alemanha) é mais barata mas a Europa só entra em último caso
    o, q, up, st = choose_offer(offers["IRFB11N50A"], need_qty(4, 100, "PTH", QuoteParams()), QuoteParams())
    assert (o.seller, q, up, st) == ("Avnet", 450, 1.70, "ok")
    p_eu = QuoteParams(europe_last=False)
    o2, *_ = choose_offer(offers["IRFB11N50A"], 408, p_eu)
    assert o2.seller == "Rutronik"

    # cache: segunda busca não chama a rede
    n = len(http.calls)
    fetch_offers(["LM358DR", "IRFB11N50A"], CREDS, QuoteParams(), transport=http,
                 cache=PriceCache(tmp_path / "cache.json"), sleep=lambda s: None)
    assert len(http.calls) == n


def test_sem_estoque_e_europa_por_ultimo():
    us = Offer("Mouser", "Mouser", "X", stock=10, breaks=[(1, 1.0)])
    eu = Offer("Octopart", "Farnell UK", "X", stock=5000, country="GB", breaks=[(1, 2.0)], currency="GBP")
    o, q, up, st = choose_offer([us, eu], 100, QuoteParams())
    assert o is eu and st.startswith("Europa") and up == pytest.approx(2.0 * 1.27)
    o, q, up, st = choose_offer([us], 100, QuoteParams())
    assert o is us and st.startswith("sem estoque")
    # ninguém com a quantidade toda: prefere quem tem mais estoque, mesmo mais caro
    cheap0 = Offer("Octopart", "Avnet", "X", stock=0, breaks=[(1, 0.5)])
    more = Offer("DigiKey", "DigiKey", "X", stock=80, breaks=[(1, 0.9)])
    o, *_ = choose_offer([cheap0, more, us], 100, QuoteParams())
    assert o is more


def test_custo_posto_no_brasil_e_pcb_manual():
    bom = parse_bom_rows([["Designator", "Description", "Quantity", "Manufacturer Part Number"],
                          ["U1", "CI SOIC8", "1", "LM358DR"], ["Q1-Q4", "MOSFET TO220", "4", "IRFB11N50A"],
                          ["H1", "Dissipador 85x70mm", "1", ""], ["PCI", "PCI PLACA X", "1", ""]])
    p = QuoteParams(usd_brl=5.0, freight_usd_lot=100.0, insurance_pct=0.0, import_taxes_pct=50.0,
                    fixed_brl_lot=0.0, pcb_unit_price=20.0, pcb_currency="BRL", pcb_nre=300.0,
                    import_tax_detail=False, mcl_pct=10.0, sale_icms_pct=0, sale_pis_pct=0, sale_cofins_pct=0)
    offers = {"LM358DR": [Offer("Mouser", "Mouser", "LM358DR", stock=10**6, breaks=[(1, 0.5), (100, 0.2)])],
              "IRFB11N50A": [Offer("DigiKey", "DigiKey", "IRFB11N50A", stock=10**6, breaks=[(1, 2.0), (100, 1.5)])]}
    q = build_quote(bom, 100, p, offers, manual={2: 4.0})           # dissipador: US$ 4,00 manual
    by = {l.designators: l for l in q.lines}
    assert "PCI" not in by                                          # a placa é o item manual da PCB
    assert by["U1"].need == 105 and by["U1"].total_usd == pytest.approx(105 * 0.2)   # perda mínima 5 peças SMD
    assert by["Q1-Q4"].need == 408 and by["Q1-Q4"].total_usd == pytest.approx(408 * 1.5)
    assert by["H1"].status == "manual" and by["H1"].effective_total_usd == pytest.approx(100 * 4.0)
    material = 105 * 0.2 + 408 * 1.5 + 400.0
    assert q.material_usd_lot == pytest.approx(material)
    landed = (material + 100.0) * 5.0 * 1.5
    assert q.landed_brl_lot == pytest.approx(landed)
    assert q.pcb_brl_lot == pytest.approx(20.0 * 100 + 300.0)
    # MCL 10 % sobre o que tem margem; a PCB é repassada sem margem
    assert q.price_brl_lot == pytest.approx(landed / 0.90 + 2300.0)


def test_bom_real_monta_orcamento_e_exporta(tmp_path):
    bom = parse_bom(Path(__file__).parent / "data" / "BOM_formato_DTX.xlsx")
    q = build_quote(bom, 50, QuoteParams(pcb_unit_price=35.0))
    assert all(l.status in ("não consultado", "sem part number") for l in q.lines)
    assert any("sem preço" in w for w in q.warnings)
    mec = [l for l in q.lines if l.tech == "MEC"]
    assert mec and all(l.qty_board > 0 for l in mec)                # dissipadores/parafusos entram no orçamento
    out = tmp_path / "orc.xlsx"
    export_xlsx(out, q, QuoteParams(), "PCB0003")
    import openpyxl
    wb = openpyxl.load_workbook(out)
    assert wb.sheetnames[0] == "Formação de preço" and "Resumo" in wb.sheetnames and wb["Materiais"].max_row > 60


def test_login_recusado_vira_aviso():
    def bad(method, url, headers=None, data=None, json_body=None, timeout=25):
        raise ApiError("acesso negado (401): confira o login/chave")
    offers, warns = fetch_offers(["X"], Credentials(mouser_api_key="errada"), QuoteParams(), transport=bad,
                                 sleep=lambda s: None)
    assert offers == {} and warns and warns[0].startswith("Mouser") and "acesso negado" in warns[0]


def test_asterisco_aceita_qualquer_sufixo():
    """BOM DTX: 'LM358*' (nota 1 da lista) = qualquer sufixo; a busca vai sem o asterisco."""
    from core.pricing import MouserProvider, _mpn_matches
    assert _mpn_matches("LM358DR", "LM358*") and _mpn_matches("LM358DT", "LM358*")
    assert not _mpn_matches("LM358DR", "LM358") and not _mpn_matches("LM324D", "LM358*")
    http = FakeHttp()
    res = MouserProvider(CREDS, http, sleep=lambda s: None).search(["LM358*"], QuoteParams())
    body = http.calls[0][4]["SearchByPartRequest"]
    assert body == {"mouserPartNumber": "LM358", "partSearchOptions": "None"} and res == {"LM358*": []}


def _mouser_part(mpn, stock=100, price="$1.00"):
    return {"ManufacturerPartNumber": mpn, "Manufacturer": "TI", "MouserPartNumber": "595-" + mpn,
            "AvailabilityInStock": str(stock), "Min": "1", "Mult": "1",
            "PriceBreaks": [{"Quantity": 1, "Price": price, "Currency": "USD"}]}


def test_limite_por_minuto_da_mouser_espera_e_continua():
    """Caso real (PCB0003): 36 de 168 consultados e depois 403. Agora: pausa entre chamadas, ao ser
    recusado no meio espera ~1 min e continua; nada fica perdido."""
    calls, sleeps = [], []

    def http(method, url, headers=None, data=None, json_body=None, timeout=25):
        pn = json_body["SearchByPartRequest"]["mouserPartNumber"]
        calls.append(pn)
        if len(calls) == 4:                                    # 4ª chamada: limite por minuto
            raise ApiError("acesso negado (403): confira o login/chave", 403)
        return {"Errors": [], "SearchResults": {"Parts": [_mouser_part(pn)]}}

    pns = [f"P{k}" for k in range(6)]
    offers, warns = fetch_offers(pns, Credentials(mouser_api_key="K"), QuoteParams(), transport=http,
                                 sleep=sleeps.append)
    assert not warns and all(offers[p] for p in pns)
    assert any(s >= 60 for s in sleeps)                         # esperou o limite por minuto
    assert sum(1 for s in sleeps if 2.0 <= s <= 2.2) >= 3      # ritmo de ~28 consultas/min


def test_limite_diario_deixa_o_resto_como_nao_consultado():
    n = {"c": 0}

    def http(method, url, headers=None, data=None, json_body=None, timeout=25):
        n["c"] += 1
        if n["c"] > 2:
            raise ApiError("limite", 429)
        pn = json_body["SearchByPartRequest"]["mouserPartNumber"]
        return {"Errors": [], "SearchResults": {"Parts": [_mouser_part(pn)]}}

    offers, warns = fetch_offers(["A1", "A2", "A3", "A4"], Credentials(mouser_api_key="K"), QuoteParams(),
                                 transport=http, sleep=lambda s: None)
    assert set(offers) == {"A1", "A2"} and "não consultado" in warns[0]
    bom = parse_bom_rows([["Designator", "Quantity", "Manufacturer Part Number"], ["U1", "1", "A1"], ["U3", "1", "A3"]])
    q = build_quote(bom, 10, QuoteParams(), offers)
    assert [l.status for l in q.lines] == ["ok", "não consultado"]


def test_grafia_diferente_na_mouser_e_alternativo_so_quando_preciso():
    """LM336D-2-5: a busca exata pode não achar; tenta 'começa com' e compara normalizado
    (LM336D-2.5 = LM336D-2-5). O alternativo só é consultado se o principal não tiver estoque."""
    from core.pricing import fetch_for_bom
    calls = []

    def http(method, url, headers=None, data=None, json_body=None, timeout=25):
        b = json_body["SearchByPartRequest"]
        calls.append((b["mouserPartNumber"], b["partSearchOptions"]))
        pn = b["mouserPartNumber"]
        if pn == "LM336D-2-5":
            if b["partSearchOptions"] == "Exact":
                return {"Errors": [], "SearchResults": {"Parts": []}}
            return {"Errors": [], "SearchResults": {"Parts": [_mouser_part("LM336D-2.5", 2159, "$1.93"),
                                                              _mouser_part("LM336DR-2-5", 50)]}}
        if pn == "SEMESTOQUE":
            return {"Errors": [], "SearchResults": {"Parts": [_mouser_part("SEMESTOQUE", 0)]}}
        return {"Errors": [], "SearchResults": {"Parts": [_mouser_part(pn)]}}

    bom = parse_bom_rows([["Referência", "Qtd.", "Código Fab. [1]", "Código Fab. [2]"],
                          ["D8", "1", "LM336D-2-5", "LM336BD-2-5"], ["U1", "1", "SEMESTOQUE", "ALTERNATIVO1"]])
    offers, warns = fetch_for_bom(bom, Credentials(mouser_api_key="K"), QuoteParams(), transport=http,
                                  sleep=lambda s: None)
    assert [o.mpn for o in offers["LM336D-2-5"]] == ["LM336D-2.5"] and offers["LM336D-2-5"][0].stock == 2159
    assert "LM336BD-2-5" not in [c[0] for c in calls]          # principal com estoque: não gasta consulta
    assert "ALTERNATIVO1" in offers                            # principal sem estoque: busca o [2]
    q = build_quote(bom, 10, QuoteParams(), offers)
    assert q.lines[0].status == "ok" and q.lines[1].offer.mpn == "ALTERNATIVO1"


def test_preco_pela_mcl_com_impostos_e_repasse_sem_margem():
    """Markup divisor: (custo com margem) ÷ (1 − impostos − MCL) + (PCB + stencil + frete) ÷ (1 − impostos)."""
    from core.taxes import import_taxes
    p = QuoteParams(pcb_unit_price=10.0, stencil_price_brl=900.0, stencil_charge=True, sale_freight_brl_lot=500.0,
                    mcl_pct=15.0, sale_icms_pct=19.5, sale_pis_pct=1.65, sale_cofins_pct=7.6, sale_ipi_pct=5.0)
    q = build_quote(None, 100, p, smd_sides=2)
    assert q.stencil_brl_lot == 1800.0                       # 1 stencil por lado com SMD
    tax = (19.5 + 1.65 + 7.6) / 100
    assert q.sale.price == pytest.approx((1000 + 1800 + 500) / (1 - tax))
    assert q.sale.invoice == pytest.approx(q.sale.price * 1.05)   # IPI por fora
    q2 = build_quote(None, 100, QuoteParams(pcb_unit_price=10.0, stencil_price_brl=900.0, stencil_charge=False))
    assert q2.stencil_brl_lot == 0                           # pedido seguinte: stencil já existe
    # importação: créditos de IPI, PIS/COFINS e ICMS => custo = só o II
    t = import_taxes(1000.0, QuoteParams(imp_ii_pct=10, imp_ipi_pct=5))
    assert t.ii == 100 and t.ipi == pytest.approx(55) and t.pis == pytest.approx(21) and t.cofins == pytest.approx(96.5)
    assert t.icms == pytest.approx((1000 + 100 + 55 + 21 + 96.5) * 0.195 / 0.805)
    assert t.cost == pytest.approx(100)
