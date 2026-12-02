"""Ciclo de vida do componente no fabricante: status dos distribuidores, pior caso, planilha e avisos."""
import openpyxl

from core.bom import parse_bom_rows
from core.lifecycle import ATIVO, DIST, FIM, NOVO, NRND, OBSOLETO, SEM, classify, summarize
from core.pricing import NexarProvider, Offer, QuoteParams, build_quote, export_xlsx


def test_status_dos_distribuidores():
    assert classify("Active") == ATIVO and classify("Production") == ATIVO
    assert classify("New Product") == NOVO and classify("New at Mouser") == NOVO
    assert classify("Not Recommended for New Designs") == NRND and classify("Not For New Designs") == NRND
    assert classify("NRND") == NRND
    assert classify("End of Life") == FIM and classify("Last Time Buy") == FIM and classify("EOL") == FIM
    assert classify("Obsolete") == OBSOLETO
    assert classify("Discontinued at Digi-Key") == DIST and classify("") == SEM


def test_pior_caso_e_detalhe_por_distribuidor():
    offs = [Offer("Mouser", "Mouser", "LM358DR", lifecycle="New Product"),
            Offer("DigiKey", "DigiKey", "LM358DR", lifecycle="Not For New Designs"),
            Offer("DigiKey", "DigiKey", "LM358N", lifecycle="Obsolete")]           # outro PN: fora
    code, det = summarize(offs, "LM358DR")
    assert code == NRND and "DigiKey: Not For New Designs" in det and "Mouser: New Product" in det
    # só "descontinuado no distribuidor" não vira status do fabricante se houver outro
    code, _ = summarize([Offer("DigiKey", "DigiKey", "X1", lifecycle="Discontinued at Digi-Key"),
                         Offer("Mouser", "Mouser", "X1", lifecycle="New Product")], "X1")
    assert code == NOVO


def test_nexar_le_lifecyclestatus():
    resp = {"data": {"supMultiMatch": [{"reference": "BC817", "parts": [{
        "mpn": "BC817", "manufacturer": {"name": "Nexperia"},
        "specs": [{"attribute": {"name": "Lifecycle Status", "shortname": "lifecyclestatus"},
                   "displayValue": "EOL"}],
        "sellers": [{"country": "US", "isAuthorized": True, "company": {"name": "Arrow"},
                     "offers": [{"sku": "a1", "inventoryLevel": 1000, "moq": 1, "orderMultiple": 1,
                                 "prices": [{"currency": "USD", "price": 0.02, "quantity": 1}]}]}]}]}]}}

    class C:
        nexar_client_id = nexar_client_secret = "x"

    def transport(method, url, headers=None, data=None, json_body=None, **_):
        return {"access_token": "t", "expires_in": 3600} if data else resp
    prov = NexarProvider(C(), transport=transport, sleep=lambda *_: None)
    offers = prov.search(["BC817"], QuoteParams())["BC817"]
    assert offers[0].lifecycle == "EOL"


def test_planilha_e_aviso(tmp_path):
    bom = parse_bom_rows([["Designator", "Description", "Quantity", "Manufacturer Part Number"],
                          ["U1", "CI", "1", "LM358DR"], ["Q1", "MOSFET", "1", "IRFB11N50A"], ["R1", "RES", "1", "RC0603"]])
    offers = {"LM358DR": [Offer("Mouser", "Mouser", "LM358DR", stock=10**6, breaks=[(1, 0.5)], lifecycle="Obsolete")],
              "IRFB11N50A": [Offer("DigiKey", "DigiKey", "IRFB11N50A", stock=10**6, breaks=[(1, 2.0)],
                                   lifecycle="Not For New Designs")],
              "RC0603": [Offer("DigiKey", "DigiKey", "RC0603", stock=10**6, breaks=[(1, 0.01)], lifecycle="Active")]}
    q = build_quote(bom, 10, QuoteParams(), offers)
    assert [l.lifecycle for l in q.lines] == [OBSOLETO, NRND, ATIVO]
    assert any("obsoleto" in w and "LM358DR" in w for w in q.warnings)
    assert any("não recomendado" in w for w in q.warnings)
    out = tmp_path / "o.xlsx"
    export_xlsx(out, q, QuoteParams(), "T")
    ws = openpyxl.load_workbook(out)["Materiais"]
    assert ws.cell(4, 25).value == "Ciclo de vida (fabricante)" and ws.cell(4, 27).value.startswith("Rota")
    vals = [ws.cell(r, 25).value for r in range(5, 8)]
    assert vals == ["Obsoleto", "Não recomendado p/ novos projetos", "Ativo"]
    assert ws.cell(5, 25).fill.fgColor.rgb.endswith("F4C7C3") and ws.cell(5, 25).comment is not None
