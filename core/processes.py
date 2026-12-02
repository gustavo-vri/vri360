"""Processos após a montagem, lançados na aba 7 (Preços): conformal coating (verniz), teste,
burn-in e run-in.

Conformal coating — fórmula da planilha de custo de coating da VRI ("custo_coating_com_instruções.xlsx"),
transportada sem mudanças:

* % de sólidos após mistura  = razão × sólidos / (1 + razão)                         (célula B14)
* custo do litro da mistura  = (razão × US$/L verniz + US$/L solvente) / (1 + razão)  (B16)
* custo por placa (US$)      = custo/L × comprimento × largura × espessura(mils) × 0,0254
                               / (1.000.000 × sólidos aplicados)                      (B26)

A espessura em mils já contempla os dois lados (3 mils por mão de verniz: 2 mãos = 6 mils).
Padrões da VRI: Verniz Dowsil 1-2577 Low VOC (15 kg), aplicado com a pistola 3M 16587.

Teste, burn-in e run-in: tempos lançados manualmente. Teste em minutos por placa (+ setup por
lote); burn-in e run-in em horas por ciclo e quantas placas entram em cada ciclo (câmara/rack).
Com custo-hora informado, o tempo vira custo; com 0, só o tempo aparece.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

MIL_MM = 0.0254


@dataclass
class CoatingCalc:
    solids_mix: float          # fração de sólidos da mistura verniz + solvente (B14)
    cost_l_usd: float          # US$ por litro da mistura (B16)
    liters_board: float        # litros de mistura por placa
    cost_usd_board: float      # US$ por placa (B26)


def coating_calc(length_mm: float, width_mm: float, solids: float, coat_l_usd: float, solvent_l_usd: float,
                 ratio: float, mils: float, solids_applied: float) -> CoatingCalc:
    ratio = max(ratio, 0.0)
    solids_mix = ratio * solids / (1 + ratio)
    cost_l = (ratio * coat_l_usd + solvent_l_usd) / (1 + ratio)
    liters = (length_mm * width_mm * mils * MIL_MM) / (1_000_000 * solids_applied) if solids_applied > 0 else 0.0
    return CoatingCalc(solids_mix, cost_l, liters, cost_l * liters)


@dataclass
class ProcessRow:
    name: str
    basis: str
    hours_lot: float
    brl_lot: float


@dataclass
class ProcessResult:
    rows: list[ProcessRow] = field(default_factory=list)
    coating: CoatingCalc | None = None
    coat_material_brl_lot: float = 0.0
    board_mm: tuple[float, float] | None = None     # (comprimento, largura) usados no coating

    @property
    def brl_lot(self) -> float:
        return sum(r.brl_lot for r in self.rows) + self.coat_material_brl_lot

    @property
    def hours_lot(self) -> float:
        return sum(r.hours_lot for r in self.rows)


def _fmt_h(h: float) -> str:
    return f"{h:.2f} h".replace(".", ",")


def compute_processes(p, lot: int, board_mm: tuple[float, float] | None) -> ProcessResult:
    """``p``: QuoteParams. Retorna as linhas de tempo/custo dos processos adicionais do lote."""
    lot = max(int(lot), 1)
    res = ProcessResult()
    if p.coat_enabled:
        L, W = (max(board_mm), min(board_mm)) if board_mm else (0.0, 0.0)
        res.board_mm = (L, W)
        c = coating_calc(L, W, p.coat_solids, p.coat_price_l_usd, p.coat_solvent_l_usd, p.coat_ratio,
                         p.coat_mils, p.coat_solids_applied)
        res.coating = c
        res.coat_material_brl_lot = c.cost_usd_board * lot * p.usd_brl
        h = (p.coat_setup_min + p.coat_min_board * lot) / 60.0
        res.rows.append(ProcessRow("Conformal coating — aplicação (pistola 3M 16587)",
                                   f"setup {p.coat_setup_min:g} min + {lot} × {p.coat_min_board:g} min",
                                   h, h * p.coat_rate_brl_h))
    if p.test_enabled:
        h = (p.test_setup_min + p.test_min_board * lot) / 60.0
        res.rows.append(ProcessRow("Teste", f"setup {p.test_setup_min:g} min + {lot} × {p.test_min_board:g} min",
                                   h, h * p.test_rate_brl_h))
    for key, label in (("burnin", "Burn-in"), ("runin", "Run-in")):
        hc = getattr(p, f"{key}_h_cycle")
        if not getattr(p, f"{key}_enabled"):
            continue
        per = max(int(getattr(p, f"{key}_boards_cycle")), 1)
        cycles = math.ceil(lot / per)
        h = cycles * hc
        res.rows.append(ProcessRow(label, f"{cycles} ciclo(s) × {hc:g} h ({per} placas por ciclo)",
                                   h, h * getattr(p, f"{key}_rate_brl_h")))
    return res


def process_time_rows(p, lot: int, board_mm=None) -> list[tuple[str, str, str]]:
    """Linhas (etapa, base, tempo) dos processos adicionais para a aba 6 e o PDF técnico."""
    from core.timing import fmt_time
    r = compute_processes(p, lot, board_mm)
    rows = []
    lot = max(int(lot), 1)
    for x in r.rows:
        if x.name.startswith("Conformal"):
            per = p.coat_min_board * 60
            rows.append((x.name, f"{p.coat_min_board:g} min/placa · setup {p.coat_setup_min:g} min/lote",
                         fmt_time(per)))
            if r.coating is not None and r.board_mm:
                c = r.coating
                rows.append(("Conformal coating — verniz Dowsil 1-2577 Low VOC",
                             (f"{p.coat_mils:g} mils · sólidos após mistura {c.solids_mix * 100:.1f} % · "
                              f"razão {p.coat_ratio:g}:1").replace(".", ","),
                             f"{c.liters_board * 1000:.1f} mL/placa".replace(".", ",")))
        elif x.name == "Teste":
            rows.append(("Teste", f"{p.test_min_board:g} min/placa · setup {p.test_setup_min:g} min/lote",
                         fmt_time(p.test_min_board * 60)))
        else:
            rows.append((x.name, x.basis, f"{x.hours_lot:.1f} h no lote".replace(".", ",")))
    if rows:
        rows.append((f"Processos adicionais — total do lote ({lot} placas)", "",
                     f"{r.hours_lot:.2f} h".replace(".", ",")))
    return rows

