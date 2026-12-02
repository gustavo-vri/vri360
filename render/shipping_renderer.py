"""Desenho da expedição do lote: colmeia (vista superior + corte com andares) ou caixas individuais
dentro da caixa master (vista superior + corte com as camadas)."""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")

from matplotlib.backends.backend_agg import FigureCanvasAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from core.shipping import STANDING, ShippingPlan  # noqa: E402

BRAND = "#000099"
KRAFT = "#E9CDA0"
KRAFT_DARK = "#C29A5F"
LINE = "#3B2A14"
PCB = "#2E8B57"
BAG = "#CFE3F7"
ARROW = dict(arrowstyle="<|-|>", color=BRAND, lw=1.0, shrinkA=0, shrinkB=0, mutation_scale=10)
TXT = dict(fontsize=9, fontweight="bold", color=BRAND, ha="center", va="center",
           bbox=dict(fc="white", ec="none", pad=1.0))


def _dim(ax, p1, p2, text, rot=0):
    ax.annotate("", xy=p1, xytext=p2, arrowprops=ARROW)
    ax.text((p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2, text, rotation=rot, **TXT)


def _frame(ax, title, w, h):
    ax.set_title(title, fontsize=11, fontweight="bold", color=BRAND, loc="left")
    ax.set_aspect("equal")
    ax.axis("off")
    m = 0.14 * max(w, h)
    ax.set_xlim(-m, w + m)
    ax.set_ylim(-m, h + m)


def _colmeia_top(ax, c):
    L, W, _ = c.inner
    sl, sw = c.cell[0], c.cell[1]
    _frame(ax, f"Vista superior — colmeia {c.nx} x {c.ny} ({c.nx * c.ny} células por andar)", L, W)
    ax.add_patch(Rectangle((0, 0), L, W, fc=KRAFT_DARK, ec=LINE, lw=1.6))
    gapL = (L - c.nx * sl) / (c.nx - 1) if c.nx > 1 else 0
    gapW = (W - c.ny * sw) / (c.ny - 1) if c.ny > 1 else 0
    for i in range(c.nx):
        for j in range(c.ny):
            x, y = i * (sl + gapL), j * (sw + gapW)
            ax.add_patch(Rectangle((x, y), sl, sw, fc="white", ec=KRAFT_DARK, lw=0.4))
            # placa ensacada em pé: vista de cima é uma faixa fina no sentido da célula mais comprida
            if c.base_along_L:
                ax.add_patch(Rectangle((x + 0.1 * sl, y + 0.3 * sw), 0.8 * sl, 0.4 * sw, fc=BAG, ec=PCB, lw=0.5))
            else:
                ax.add_patch(Rectangle((x + 0.3 * sl, y + 0.1 * sw), 0.4 * sl, 0.8 * sw, fc=BAG, ec=PCB, lw=0.5))
    off = 0.07 * max(L, W)
    _dim(ax, (0, -off), (L, -off), f"{L:.0f}")
    _dim(ax, (-off, 0), (-off, W), f"{W:.0f}", rot=90)
    ax.text(L / 2, W + off, f"célula {sl:.0f} x {sw:.0f} mm, altura {c.cell[2]:.0f} mm",
            fontsize=8.5, ha="center", color=LINE)


def _colmeia_side(ax, c, plan):
    """Corte pelo comprimento (C) da caixa."""
    L, _, H = c.inner
    _frame(ax, f"Corte — {c.layers} andar(es), placas {STANDING.get(c.standing, '')}", L, H)
    ax.add_patch(Rectangle((0, 0), L, H, fc="white", ec=LINE, lw=1.6))
    ch, sl, sw = c.cell[2], c.cell[0], c.cell[1]
    n_sep = (c.layers - 1) + (2 if c.separators and c.separators >= c.boxes * (c.layers + 1) else 0)
    sep = (H - c.layers * ch) / n_sep if n_sep else 0
    pads = n_sep > c.layers - 1
    gapL = (L - c.nx * sl) / (c.nx - 1) if c.nx > 1 else 0
    y = 0.0
    if pads:
        ax.add_patch(Rectangle((0, 0), L, sep, fc=KRAFT_DARK, ec=LINE, lw=0.6))
        y = sep
    for k in range(c.layers):
        for i in range(c.nx):
            x = i * (sl + gapL)
            if i:
                ax.add_patch(Rectangle((x - gapL, y), gapL, ch, fc=KRAFT_DARK, ec="none"))
            if c.base_along_L:  # placa de frente: retângulo inteiro
                ax.add_patch(Rectangle((x + 0.05 * sl, y + 0.04 * ch), 0.9 * sl, 0.9 * ch, fc=BAG, ec=PCB, lw=0.7))
                ax.add_patch(Rectangle((x + 0.1 * sl, y + 0.08 * ch), 0.8 * sl, 0.8 * ch, fc=PCB, ec="none", alpha=0.35))
            else:             # placa de lado: faixa fina
                ax.add_patch(Rectangle((x + 0.3 * sl, y + 0.04 * ch), 0.4 * sl, 0.9 * ch, fc=BAG, ec=PCB, lw=0.7))
        y += ch
        if k < c.layers - 1 or pads:
            ax.add_patch(Rectangle((0, y), L, sep, fc=KRAFT_DARK, ec=LINE, lw=0.6))
            y += sep
        ax.text(L * 1.02, y - ch / 2 - (sep if (k < c.layers - 1 or pads) else 0), f"{k + 1}º andar",
                fontsize=8.5, color=BRAND, va="center")
    off = 0.07 * max(L, H)
    _dim(ax, (-off, 0), (-off, H), f"{H:.0f}", rot=90)
    _dim(ax, (0, -off), (L, -off), f"{L:.0f}")


def _master_cell(m):
    """Medida de cada caixa individual na vista (respeita a caixa real, que pode sobrar espaço)."""
    L, W, _ = m.inner
    eL, eW = m.indiv_outer[0], m.indiv_outer[1]
    if m.a * eL <= L + 1 and m.b * eW <= W + 1:
        return eL, eW
    if m.a * eW <= L + 1 and m.b * eL <= W + 1:
        return eW, eL
    return (L - 5) / m.a, (W - 5) / m.b


def _master_top(ax, m):
    L, W, _ = m.inner
    _frame(ax, f"Vista superior — master com {m.a} x {m.b} caixas por camada", L, W)
    ax.add_patch(Rectangle((0, 0), L, W, fc="white", ec=LINE, lw=1.6))
    u, v = _master_cell(m)
    for i in range(m.a):
        for j in range(m.b):
            ax.add_patch(Rectangle((2.5 + i * u + 1, 2.5 + j * v + 1), u - 2, v - 2, fc=KRAFT, ec=KRAFT_DARK, lw=0.7))
    off = 0.07 * max(L, W)
    _dim(ax, (0, -off), (L, -off), f"{L:.0f}")
    _dim(ax, (-off, 0), (-off, W), f"{W:.0f}", rot=90)
    ax.text(L / 2, W + off, f"caixa individual {m.indiv_outer[0]:.0f} x {m.indiv_outer[1]:.0f} x "
            f"{m.indiv_outer[2]:.0f} mm (externas)", fontsize=8.5, ha="center", color=LINE)


def _master_side(ax, m):
    L, _, H = m.inner
    _frame(ax, f"Corte — {m.c} camada(s) de caixas", L, H)
    ax.add_patch(Rectangle((0, 0), L, H, fc="white", ec=LINE, lw=1.6))
    u, h = _master_cell(m)[0], min((H - 5) / m.c, m.indiv_outer[2])
    for k in range(m.c):
        for i in range(m.a):
            ax.add_patch(Rectangle((2.5 + i * u + 1, k * h + 1), u - 2, h - 2, fc=KRAFT, ec=KRAFT_DARK, lw=0.7))
            ax.add_patch(Rectangle((2.5 + i * u + 0.2 * u, k * h + 0.4 * h), 0.6 * u, 0.15 * h, fc=PCB, ec="none", alpha=0.6))
    off = 0.07 * max(L, H)
    _dim(ax, (-off, 0), (-off, H), f"{H:.0f}", rot=90)
    _dim(ax, (0, -off), (L, -off), f"{L:.0f}")


def _individual_only(ax, plan):
    L, W, H = plan.indiv_inner
    _frame(ax, "Caixa individual (1 placa por caixa)", L, W)
    ax.add_patch(Rectangle((0, 0), L, W, fc=KRAFT, ec=LINE, lw=1.6))
    bl, bw = plan.bagged[0], plan.bagged[1]
    ax.add_patch(Rectangle(((L - bl) / 2, (W - bw) / 2), bl, bw, fc=BAG, ec=PCB, lw=1))
    off = 0.07 * max(L, W)
    _dim(ax, (0, -off), (L, -off), f"{L:.0f}")
    _dim(ax, (-off, 0), (-off, W), f"{W:.0f}", rot=90)


def _table(ax, plan: ShippingPlan):
    ax.axis("off")
    rows = [("Lote", f"{plan.lot} placas"),
            ("Peso por placa", f"{plan.board_weight_g:.0f} g" + (" (estimado)" if plan.board_weight_estimated else "")),
            ("Embalagem", plan.summary),
            ("Peso total", f"{plan.total_weight_kg:.1f} kg")]
    rows += [(a, f"{q} un. — {d}") for a, q, d in plan.materials]
    y = 0.98
    for a, b in rows:
        ax.text(0.0, y, a, fontsize=9, fontweight="bold", color=BRAND, va="top", transform=ax.transAxes)
        ax.text(0.28, y, b, fontsize=9, color="#222", va="top", transform=ax.transAxes, wrap=True)
        y -= 0.1


def render_shipping(plan: ShippingPlan, dpi: int = 130) -> bytes:
    fig = Figure(figsize=(13, 8.2), dpi=dpi)
    FigureCanvasAgg(fig)
    gs = fig.add_gridspec(2, 2, height_ratios=[1.25, 1], hspace=0.28, wspace=0.12)
    a1, a2 = fig.add_subplot(gs[0, 0]), fig.add_subplot(gs[0, 1])
    if plan.mode == "colmeia" and plan.colmeia:
        _colmeia_top(a1, plan.colmeia)
        _colmeia_side(a2, plan.colmeia, plan)
        title = "Expedição — caixa com colmeia (placas em pé, cada uma no saco bolha antiestático)"
    elif plan.master:
        _master_top(a1, plan.master)
        _master_side(a2, plan.master)
        title = "Expedição — caixas individuais dentro da caixa master (entrega ao cliente)"
    else:
        _individual_only(a1, plan)
        a2.axis("off")
        title = "Expedição — caixas individuais"
    fig.suptitle(title, fontsize=13, fontweight="bold", color=BRAND, x=0.02, ha="left")
    _table(fig.add_subplot(gs[1, :]), plan)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=dpi, facecolor="white", bbox_inches="tight")
    return buf.getvalue()
