"""Tributos da importação dos componentes e formação do preço de venda (MCL) — VRI, Campo Mourão/PR.

Importação (kit consolidado em Orlando/FL e enviado à fábrica), sobre o valor aduaneiro V
(mercadoria + frete internacional + seguro, em R$):

* II           = II% × V
* IPI          = IPI% × (V + II)
* PIS-Imp.     = 2,10 % × V           (Lei 10.865/2004, base = valor aduaneiro)
* COFINS-Imp.  = 9,65 % × V
* ICMS-Imp.    = ICMS% × (V + II + IPI + PIS + COFINS) ÷ (1 − ICMS%)   ("por dentro"; PR 19,5 %)

O que é pago no desembaraço sai do caixa; o que a VRI recupera como crédito (Lucro Real não
cumulativo: PIS/COFINS; estabelecimento industrial: IPI e ICMS) não é custo. Custo da importação =
V + II + tributos sem crédito + despesas (despachante, armazenagem, Siscomex) + frete até a fábrica.

Preço de venda — markup divisor com a MCL (margem de contribuição líquida) da VRI:

    Preço (sem tributos "por fora") = Custo com margem ÷ (1 − Σ% "por dentro" − MCL%)
                                      + Repasse sem margem ÷ (1 − Σ% "por dentro")

"Por dentro": ICMS, PIS, COFINS (ou IRPJ/CSLL presumidos no Lucro Presumido), comissão, despesas
fixas/administrativas e financeiras. "Por fora" (somados na nota): IPI e, a partir de 2027, CBS e IBS.
Repasse sem margem: PCB nua e stencil (cotados com fornecedor e só repassados), frete de entrega.

Os percentuais são parâmetros: o regime, a NCM do produto e o estado do cliente mudam as alíquotas.
Confirme com a contabilidade da VRI.
"""
from __future__ import annotations

from dataclasses import dataclass, field

# Destino da venda (alíquota de ICMS na saída do Paraná)
ICMS_DEST = {
    "PR (operação interna) — 19,5 %": 19.5,
    "S/SE (SP, RJ, MG, SC, RS) — 12 %": 12.0,
    "N/NE/CO e ES — 7 %": 7.0,
    "Interestadual com conteúdo importado > 40 % — 4 %": 4.0,
}
YEARS = ("2026", "2027")


@dataclass
class ImportTaxes:
    base_brl: float                 # valor aduaneiro (CIF) em R$
    ii: float = 0.0
    ipi: float = 0.0
    pis: float = 0.0
    cofins: float = 0.0
    icms: float = 0.0
    credit: float = 0.0             # parte recuperada como crédito

    @property
    def paid(self) -> float:        # pago no desembaraço
        return self.ii + self.ipi + self.pis + self.cofins + self.icms

    @property
    def cost(self) -> float:        # o que fica como custo (sem crédito)
        return self.paid - self.credit


def import_taxes(base_brl: float, p) -> ImportTaxes:
    """``p``: QuoteParams (campos imp_*)."""
    t = ImportTaxes(base_brl)
    t.ii = base_brl * p.imp_ii_pct / 100.0
    t.ipi = (base_brl + t.ii) * p.imp_ipi_pct / 100.0
    t.pis = base_brl * p.imp_pis_pct / 100.0
    t.cofins = base_brl * p.imp_cofins_pct / 100.0
    a = p.imp_icms_pct / 100.0
    t.icms = (base_brl + t.ii + t.ipi + t.pis + t.cofins) * a / (1 - a) if a < 1 else 0.0
    if p.credit_ipi:
        t.credit += t.ipi
    if p.credit_pis_cofins:
        t.credit += t.pis + t.cofins
    if p.credit_icms:
        t.credit += t.icms
    return t


def import_cost_pct(p) -> float:
    """% sobre o CIF que vira custo (tributos sem crédito) — usado para escolher a oferta."""
    return import_taxes(100.0, p).cost


def import_paid_pct(p) -> float:
    return import_taxes(100.0, p).paid


@dataclass
class SaleCalc:
    cost_margin: float              # custo sobre o qual incide a MCL
    pass_through: float             # repasse sem margem (PCB, stencil, frete de entrega)
    inside_pct: float               # Σ % "por dentro"
    mcl_pct: float
    price: float                    # preço de venda (base, sem tributos "por fora")
    lines: list[tuple[str, float, float]] = field(default_factory=list)   # (nome, %, R$) "por dentro"
    outside: list[tuple[str, float, float]] = field(default_factory=list)  # (nome, %, R$) "por fora"
    mcl_brl: float = 0.0

    @property
    def invoice(self) -> float:     # total da nota (com IPI / CBS / IBS)
        return self.price + sum(v for _n, _p, v in self.outside)

    @property
    def divisor(self) -> float:
        return 1 - (self.inside_pct + self.mcl_pct) / 100.0


def inside_rates(p) -> list[tuple[str, float]]:
    """Percentuais sobre o preço ("por dentro"), conforme ano e regime."""
    out = [("ICMS", p.sale_icms_pct)]
    if p.sale_year == "2026":
        if p.regime == "Lucro Presumido":
            out += [("PIS (cumulativo)", 0.65), ("COFINS (cumulativo)", 3.0),
                    ("IRPJ + CSLL presumidos", p.presumido_irpj_csll_pct)]
        else:
            out += [("PIS", p.sale_pis_pct), ("COFINS", p.sale_cofins_pct)]
    elif p.regime == "Lucro Presumido":
        out += [("IRPJ + CSLL presumidos", p.presumido_irpj_csll_pct)]
    out += [("Comissão de venda", p.commission_pct), ("Despesas fixas / administrativas", p.fixed_exp_pct),
            ("Despesas financeiras", p.financial_pct)]
    return [(n, v) for n, v in out if v]


def outside_rates(p) -> list[tuple[str, float]]:
    out = []
    if p.sale_year == "2026":
        out.append(("IPI", p.sale_ipi_pct))
    else:
        out += [("CBS", p.sale_cbs_pct), ("IBS", p.sale_ibs_pct)]
    return [(n, v) for n, v in out if v]


def sale_price(cost_margin: float, pass_through: float, p) -> SaleCalc:
    ins = inside_rates(p)
    tot = sum(v for _n, v in ins)
    mcl = p.mcl_pct
    d_all = 1 - (tot + mcl) / 100.0
    d_tax = 1 - tot / 100.0
    if d_all <= 0.01 or d_tax <= 0.01:
        raise ValueError("Soma de impostos, despesas e MCL chega a 100 % do preço.")
    price = cost_margin / d_all + pass_through / d_tax
    calc = SaleCalc(cost_margin, pass_through, tot, mcl, price)
    calc.lines = [(n, v, price * v / 100.0) for n, v in ins]
    calc.mcl_brl = (cost_margin / d_all) * mcl / 100.0
    calc.outside = [(n, v, price * v / 100.0) for n, v in outside_rates(p)]
    return calc
