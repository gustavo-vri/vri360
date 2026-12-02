"""Cotação da PCB nos fabricantes (respostas simuladas), custo posto da PCB em remessa própria e NCM."""
import dataclasses
import hashlib
import hmac
import json

import pytest

from core.ncm import lookup, norm_ncm
from core.pcb_quote import JLCPCBClient, PCBWayClient, PcbSpec, pcb_ncm, quote_pcb
from core.pricing import Credentials, QuoteParams, build_quote
from core.taxes import import_taxes


def test_pcbway_monta_o_pedido_e_le_a_resposta():
    sent = {}

    def fake(url, body, headers):
        sent.update(url=url, body=json.loads(body), headers=headers)
        return {"Status": "ok", "Code": 0, "priceList": [{"BuildDays": 4, "Price": 312.5, "Standard": True},
                                                          {"BuildDays": 2, "Price": 401.0, "Express": True}],
                "Shipping": {"ShipCost": 48.9, "ShipDays": "4-7"}}
    c = PCBWayClient("chave", post=fake)
    offers = c.quote(PcbSpec(layers=4, length_mm=410.21, width_mm=250.19, qty=180))
    b = sent["body"]
    assert sent["headers"]["api-key"] == "chave" and b["Qty"] == 200 and b["Layers"] == 4      # 180 -> tabela 200
    assert b["InsideThickness"] == "1" and b["AcceptHASLUp"] == "Yes" and b["CountryCode"] == "BR"
    assert [o.price_usd for o in offers] == [312.5, 401.0] and offers[0].ship_usd == 48.9
    assert offers[0].total_usd == pytest.approx(361.4)


def test_pcbway_erro_vira_mensagem():
    c = PCBWayClient("x", post=lambda *a: {"Status": "error", "ErrorText": "Width out of range"})
    r = quote_pcb(PcbSpec(2, 100, 80, 50), None, clients=[c])
    assert not r.offers and "Width out of range" in r.errors[0]


def test_jlcpcb_assina_e_acha_o_preco():
    seen = {}

    def fake(url, body, headers):
        seen.update(url=url, body=body.decode(), auth=headers["Authorization"])
        return {"code": 200, "success": True, "data": {"pcbPrice": 152.3, "shippingFee": 31.0, "buildDays": 3}}
    c = JLCPCBClient("app", "ak", "sk", post=fake)
    o = c.quote(PcbSpec(2, 100, 80, 50))[0]
    assert o.price_usd == 152.3 and o.ship_usd == 31.0 and o.build_days == 3
    assert seen["url"].endswith("/pcb/calculate") and ", \"" not in seen["body"]          # JSON compacto
    parts = dict(x.split("=", 1) for x in seen["auth"].split(" ", 1)[1].split(","))
    ts, nonce = parts["timestamp"].strip('"'), parts["nonce"].strip('"')
    expect = hmac.new(b"sk", f"POST\n/pcb/calculate\n{ts}\n{nonce}\n{seen['body']}\n".encode(), hashlib.sha256).hexdigest()
    assert parts["signature"].strip('"') == expect


def test_sem_chave_avisa():
    r = quote_pcb(PcbSpec(2, 100, 80, 50), Credentials())
    assert r.errors and "Nenhuma chave" in r.errors[0]


def test_ncm_da_pcb_e_do_produto():
    assert pcb_ncm(1) == "8534.00.13" and pcb_ncm(2) == "8534.00.33" and pcb_ncm(6) == "8534.00.51"
    assert norm_ncm("85389090") == "8538.90.90"
    assert lookup("8538.90.90").ipi == 9.75 and lookup("84733049").ipi == 15.0
    assert lookup("8534.00.33").ii == 9.6


def test_pcb_em_remessa_propria_paga_os_tributos_pela_ncm_8534():
    p = QuoteParams(usd_brl=5.0, pcb_currency="USD", pcb_unit_price=2.0, pcb_route="direto",
                    pcb_freight_usd_lot=50.0, pcb_insurance_pct=0.0, pcb_fixed_brl_lot=100.0, mcl_pct=0,
                    sale_icms_pct=0, sale_pis_pct=0, sale_cofins_pct=0, stencil_price_brl=0)
    q = build_quote(None, 100, p)
    cif = (200 + 50) * 5.0
    t = import_taxes(cif, dataclasses.replace(p, imp_ii_pct=9.6, imp_ipi_pct=6.5))
    assert q.pcb_direct["landed_brl"] == pytest.approx(cif + t.cost + 100)
    assert q.pass_through_brl_lot == pytest.approx(cif + t.cost + 100)        # repasse sem margem, com tributos
    assert t.cost == pytest.approx(cif * 0.096)                                # créditos: sobra o II
