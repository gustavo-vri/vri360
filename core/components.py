"""Contagem de COMPONENTES (não de pads/furos) para cotação de tempo de montagem.

Exemplo: um resistor 0603 tem 2 pads SMD, mas é 1 componente; um SOIC-8 tem 8 pads e é
1 componente; um DIP-14 tem 14 furos e é 1 componente PTH.

Fontes, em ordem de confiabilidade:
1. **Arquivo Pick & Place (centroide)** enviado pelo cliente (Altium, KiCad, Eagle, CSV):
   contagem exata por designador (R1, C5, U3...). Cada componente é classificado como SMD ou
   PTH pelo nome do footprint e, na dúvida, pela geometria (pads de pasta x furos metalizados).
2. **Estimativa geométrica** (sem Pick & Place): os pads da camada Paste e os furos PTH de
   componente são agrupados em componentes por padrão de encapsulamento:
   pares de pads iguais (passivos), fileiras com passo constante (pinos de CI), fileiras
   paralelas/opostas com o mesmo centro (SOIC, QFP, QFN), pad térmico interno, SOT-23,
   matriz de esferas (BGA); para PTH: fileiras de passo 2,54/5,08 mm, DIP (duas fileiras
   paralelas), pares axiais/radiais. Os **contornos fechados da serigrafia** (corpo do
   componente) unem grupos que pertencem ao mesmo componente (SOT, cristais, relés, trafos).

Os textos da serigrafia (ex.: "R1") são traços vetoriais no Gerber — não há texto legível
sem OCR; por isso o Pick & Place é a fonte recomendada (é o mesmo arquivo usado para
programar a Fuji AIM).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

import numpy as np

from core.geometry import chain_loops
from core.parsers import GerberLayer
from core.pnp import Placement

try:  # contornos da serigrafia (opcional: sem shapely, agrupa só pelo passo dos furos)
    import shapely

    HAS_SHAPELY = True
except ImportError:  # pragma: no cover
    shapely = None
    HAS_SHAPELY = False

# Categorias usadas no cálculo de tempo
CAT_CHIP = "Chip (2 terminais)"
CAT_SMALL = "SOT / pequeno (3–6 terminais)"
CAT_IC = "CI / multipinos (7+ terminais)"
CAT_PTH = "PTH"


@dataclass
class Component:
    kind: str                 # "SMD" | "PTH"
    side: str                 # "TOP" | "BOT"
    x: float
    y: float
    bbox: tuple[float, float, float, float]
    terminals: int            # pads (SMD) ou terminais/furos (PTH)
    designator: str = ""
    footprint: str = ""
    value: str = ""
    signature: str = ""       # identifica o "tipo" (para estimar alimentadores/feeders)
    dual: bool = False        # footprint com pads SMD e furos PTH (duas opções de montagem)
    holes: tuple = ()         # PTH: (x, y) de cada furo do componente (desenho e contagem de furos)
    placed: bool = True       # False: está na BOM mas não tem posição no centroide (só conta)
    source: str = ""          # BOM: código/descrição da linha que define a tecnologia

    @property
    def category(self) -> str:
        if self.kind == "PTH":
            return CAT_PTH
        if self.terminals <= 2:
            return CAT_CHIP
        if self.terminals <= 6:
            return CAT_SMALL
        return CAT_IC


@dataclass
class ComponentCount:
    components: list[Component] = field(default_factory=list)
    source: str = ""                      # descrição da fonte
    exact: bool = False                   # True quando veio do Pick & Place
    excluded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def count(self, kind: str, side: str | None = None) -> int:
        return sum(1 for c in self.components if c.kind == kind and (side is None or c.side == side))

    @property
    def smd_top(self) -> int:
        return self.count("SMD", "TOP")

    @property
    def smd_bot(self) -> int:
        return self.count("SMD", "BOT")

    @property
    def pth(self) -> int:
        return self.count("PTH")

    def by_category(self, kind: str, side: str | None = None) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.components:
            if c.kind == kind and (side is None or c.side == side):
                out[c.category] = out.get(c.category, 0) + 1
        return out

    def terminals(self, kind: str, side: str | None = None) -> int:
        return sum(c.terminals for c in self.components if c.kind == kind and (side is None or c.side == side))

    def distinct_types(self, kind: str, side: str | None = None) -> int:
        return len({c.signature for c in self.components if c.kind == kind and (side is None or c.side == side)})


# =========================================================================== #
# Utilidades
# =========================================================================== #
@dataclass
class _Pad:
    x: float
    y: float
    w: float
    h: float
    rnd: bool = False      # abertura circular (fiducial, ponto de teste)


def _pads(layer: GerberLayer | None) -> list[_Pad]:
    if layer is None:
        return []
    out = []
    for f in layer.flashes:
        hx, hy = f.aperture.half_size()
        out.append(_Pad(f.x, f.y, max(2 * hx, 0.05), max(2 * hy, 0.05), f.aperture.shape == "C"))
    for r in layer.regions:
        x0, y0 = r.min(axis=0)
        x1, y1 = r.max(axis=0)
        out.append(_Pad((x0 + x1) / 2, (y0 + y1) / 2, max(x1 - x0, 0.05), max(y1 - y0, 0.05)))
    return out


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra

    def groups(self, items=None):
        g: dict[int, list[int]] = {}
        for i in (items if items is not None else range(len(self.p))):
            g.setdefault(self.find(i), []).append(i)
        return list(g.values())


def _same_size(a: _Pad, b: _Pad, tol: float = 0.12) -> bool:
    sa, sb = sorted((a.w, a.h)), sorted((b.w, b.h))
    return all(abs(p - q) <= tol * max(p, q) + 0.02 for p, q in zip(sa, sb))


def _bbox(pts_sizes) -> tuple[float, float, float, float]:
    x0 = min(x - w / 2 for x, y, w, h in pts_sizes)
    y0 = min(y - h / 2 for x, y, w, h in pts_sizes)
    x1 = max(x + w / 2 for x, y, w, h in pts_sizes)
    y1 = max(y + h / 2 for x, y, w, h in pts_sizes)
    return (x0, y0, x1, y1)


def _row_info(pts: np.ndarray):
    """Retorna (direção unitária, comprimento, passo médio, colinear?) de um grupo de pontos."""
    if len(pts) < 2:
        return np.array([1.0, 0.0]), 0.0, 0.0, True
    c = pts.mean(axis=0)
    u, s, vt = np.linalg.svd(pts - c)
    d = vt[0]
    proj = (pts - c) @ d
    perp = (pts - c) @ np.array([-d[1], d[0]])
    order = np.sort(proj)
    steps = np.diff(order)
    length = float(order[-1] - order[0])
    pitch = float(steps.mean()) if len(steps) else 0.0
    collinear = float(np.abs(perp).max()) <= max(0.15 * pitch, 0.05) if pitch else True
    uniform = bool(len(steps) == 0 or (steps.max() - steps.min()) <= 0.05 * pitch + 0.01)
    return d, length, pitch, collinear and uniform


# =========================================================================== #
# Estimativa geométrica — SMD
# =========================================================================== #
def _cluster_smd(pads: list[_Pad], blocked=None) -> list[list[int]]:
    """Agrupa pads SMD em componentes. ``blocked(i, j)`` = True quando um traço de serigrafia
    passa entre os dois pads (contorno de componentes vizinhos): eles não podem ser unidos."""
    n = len(pads)
    if n == 0:
        return []
    blocked = blocked or (lambda i, j: False)
    P = np.array([(p.x, p.y) for p in pads])
    uf = _UF(n)
    elong = []
    for p in pads:
        if p.w < 0.87 * p.h:
            elong.append("x")        # eixo curto = x: pinos vizinhos ficam lado a lado em x
        elif p.h < 0.87 * p.w:
            elong.append("y")
        else:
            elong.append("sq")

    # Fase 1: pads alongados -> vizinhos ao longo do eixo curto (fileiras de pinos e pares).
    # A serigrafia só desempata: se um pad tem vizinho dos dois lados e só um deles está separado
    # por serigrafia (']' '[' de componentes vizinhos), esse vínculo é descartado.
    links: dict[int, list[int]] = {i: [] for i in range(n)}
    for i, a in enumerate(pads):
        if elong[i] == "sq":
            continue
        d = P - P[i]
        for j in np.nonzero((np.abs(d[:, 0]) < 3 * max(a.w, a.h)) & (np.abs(d[:, 1]) < 3 * max(a.w, a.h)))[0]:
            j = int(j)
            if j <= i or elong[j] != elong[i] or not _same_size(a, pads[j]):
                continue
            dx, dy = abs(d[j, 0]), abs(d[j, 1])
            if (elong[i] == "x" and dy <= 0.15 * a.h and dx <= 2.4 * a.w) or \
               (elong[i] == "y" and dx <= 0.15 * a.w and dy <= 2.4 * a.h):
                links[i].append(j)
                links[j].append(i)
    drop = set()
    for i, nb in links.items():
        if len(nb) >= 2:
            bl = [j for j in nb if blocked(i, j)]
            if 0 < len(bl) < len(nb):
                drop |= {(min(i, j), max(i, j)) for j in bl}
    for i, nb in links.items():
        for j in nb:
            if j > i and (i, j) not in drop:
                uf.union(i, j)

    # Fase 1b: cadeias colineares com passo ALTERNADO (passivos encostados ponta a ponta) não são
    # fileiras de CI: divide em pares consecutivos a partir de uma das pontas.
    for g in uf.groups():
        if len(g) < 3 or elong[g[0]] == "sq":
            continue
        d, length, pitch, ok = _row_info(P[g])
        if ok:
            continue
        proj = (P[g] - P[g].mean(axis=0)) @ d
        perp = (P[g] - P[g].mean(axis=0)) @ np.array([-d[1], d[0]])
        if float(np.abs(perp).max()) > 0.2 * max(pads[g[0]].w, pads[g[0]].h):
            continue
        order = [g[k] for k in np.argsort(proj)]
        for k in order:
            uf.p[k] = k
        for a in range(0, len(order) - 1, 2):
            uf.union(order[a], order[a + 1])

    # Fase 2: pads quadrados/redondos -> matriz (BGA) ou pares pelo vizinho mútuo mais próximo
    sq = [i for i in range(n) if elong[i] == "sq"]
    if sq:
        uf_sq = _UF(n)
        for i in sq:
            a = pads[i]
            s = max(a.w, a.h)
            for j in sq:
                if j <= i or not _same_size(a, pads[j]):
                    continue
                dx, dy = abs(P[j, 0] - P[i, 0]), abs(P[j, 1] - P[i, 1])
                if (dy <= 0.15 * s and dx <= 2.2 * s) or (dx <= 0.15 * s and dy <= 2.2 * s):
                    uf_sq.union(i, j)
        for g in uf_sq.groups(sq):
            xs = np.unique(np.round(P[g, 0], 2))
            ys = np.unique(np.round(P[g, 1], 2))
            if len(g) >= 9 and len(xs) >= 3 and len(ys) >= 3 and _bga_like(P[g]):   # matriz de esferas (BGA)
                for k in g[1:]:
                    uf.union(g[0], k)
        # pares por vizinho mútuo mais próximo (mesmo tamanho)
        singles = [i for i in sq if len([k for k in range(n) if uf.find(k) == uf.find(i)]) == 1]
        _pair_chains(pads, P, singles, uf)
        singles = [i for i in singles if len([k for k in range(n) if uf.find(k) == uf.find(i)]) == 1]
        _pair_mutual(pads, P, singles, uf, max_factor=3.2, blocked=blocked)

    # Fase 3: fileiras paralelas que se encaram (SOIC/SSOP) e grupos de mesmo centro (QFP/QFN)
    def rows():
        out = []
        for g in uf.groups():
            if len(g) >= 3:
                d, length, pitch, ok = _row_info(P[g])
                if ok:
                    out.append((g, d, length, pitch))
        return out

    rws = rows()
    for a_i in range(len(rws)):
        ga, da, la, pa = rws[a_i]
        ca = P[ga].mean(axis=0)
        for b_i in range(a_i + 1, len(rws)):
            gb, db, lb, pb = rws[b_i]
            if uf.find(ga[0]) == uf.find(gb[0]) or not _same_size(pads[ga[0]], pads[gb[0]]):
                continue
            if abs(abs(float(da @ db)) - 1) > 0.02 or abs(pa - pb) > 0.15 * max(pa, pb):
                continue
            o = P[gb].mean(axis=0) - ca
            along = abs(float(o @ da))
            perp = abs(float(o @ np.array([-da[1], da[0]])))
            plong = max(pads[ga[0]].w, pads[ga[0]].h)
            if along <= pa * 0.6 and plong < perp <= max(4.0 * plong, 1.5 * max(la, lb) + 2.0):
                uf.union(ga[0], gb[0])
    # mesmo centro -> mesmo CI (QFP/QFN com 4 fileiras)
    groups = [g for g in uf.groups() if len(g) >= 6]
    for i in range(len(groups)):
        for j in range(i + 1, len(groups)):
            ci, cj = P[groups[i]].mean(axis=0), P[groups[j]].mean(axis=0)
            s = min(min(pads[groups[i][0]].w, pads[groups[i][0]].h), 1.0)
            if np.hypot(*(ci - cj)) <= max(0.3, s):
                uf.union(groups[i][0], groups[j][0])

    # Fase 4: pad térmico / janelas de pasta dentro do corpo de um CI
    ics = [g for g in uf.groups() if len(g) >= 6]
    for g in ics:
        x0, y0 = P[g].min(axis=0)
        x1, y1 = P[g].max(axis=0)
        for h in uf.groups():
            if uf.find(h[0]) == uf.find(g[0]) or len(h) > 9:
                continue
            c = P[h].mean(axis=0)
            if x0 < c[0] < x1 and y0 < c[1] < y1:
                uf.union(g[0], h[0])

    # Fase 5: fileira de 3+ pinos + par/pad oposto (SOT-23-5, SOT-223, DPAK)
    for g, d, length, pitch in rows():
        if len(uf.groups([k for k in range(n) if uf.find(k) == uf.find(g[0])])[0]) != len(g):
            continue  # já incorporada a um CI
        c = P[g].mean(axis=0)
        plong = max(pads[g[0]].w, pads[g[0]].h)
        nrm = np.array([-d[1], d[0]])
        for h in uf.groups():
            if len(h) > 2 or uf.find(h[0]) == uf.find(g[0]):
                continue
            o = P[h].mean(axis=0) - c
            if abs(float(o @ d)) <= length / 2 + 0.3 and plong * 0.8 < abs(float(o @ nrm)) <= 3.5 * plong + 1.0:
                uf.union(g[0], h[0])

    # Fase 6: pares de pads isolados (passivos com pads largos) e SOT-23 (par + 1 pad em frente)
    singles = [g[0] for g in uf.groups() if len(g) == 1]
    _pair_chains(pads, P, singles, uf)
    singles = [g[0] for g in uf.groups() if len(g) == 1]
    _pair_mutual(pads, P, singles, uf, max_factor=3.0, blocked=blocked)
    for g in [g for g in uf.groups() if len(g) == 1]:
        i = g[0]
        best = None
        for h in uf.groups():
            if len(h) != 2 or not _same_size(pads[h[0]], pads[i]):
                continue
            a, b = P[h[0]], P[h[1]]
            span = float(np.hypot(*(b - a)))
            mid = (a + b) / 2
            u = (b - a) / max(span, 1e-9)
            o = P[i] - mid
            along, perp = abs(float(o @ u)), abs(float(o @ np.array([-u[1], u[0]])))
            if along <= 0.3 * span and 0.5 * span <= perp <= 1.6 * span and not blocked(i, h[0]) \
                    and not blocked(i, h[1]):
                if best is None or perp < best[0]:
                    best = (perp, h[0])
        if best:
            uf.union(best[1], i)
    return uf.groups()


def _axis_penalty(p: "_Pad", dx: float, dy: float) -> float:
    """Pad quase quadrado de passivo (ex.: 1,0 x 0,9 mm do 0603): o par fica do lado da face LONGA do
    pad (o pad é mais largo na direção perpendicular ao componente). Unir pela direção em que o pad
    é mais comprido custa mais: (extensão nessa direção / lado menor)²."""
    d = math.hypot(dx, dy)
    if d < 1e-9:
        return 1.0
    e = abs(dx) / d * p.w + abs(dy) / d * p.h
    return (e / max(min(p.w, p.h), 1e-6)) ** 2


def _pair_chains(pads, P, idx, uf):
    """Fileira de 4, 6, 8... pads iguais alinhados na direção em que o passivo "anda" (eixo CURTO do
    pad; pad quadrado: qualquer eixo), com os vãos alternados iguais (vão do par, vão entre
    componentes, vão do par...) = passivos/diodos encostados ponta a ponta: pares consecutivos a
    partir de uma ponta (com número par de pads o resultado é o mesmo pelas duas pontas)."""
    idx = list(idx)
    used = set()
    for i in idx:
        if i in used:
            continue
        a = pads[i]
        square = abs(a.w - a.h) <= 0.03 * max(a.w, a.h)
        for along_x in ((True, False) if square else (a.w < a.h,)):
            if i in used:
                break
            line = [j for j in idx if j not in used and _same_size(a, pads[j], 0.05)
                    and (square or (pads[j].w < pads[j].h) == along_x)
                    and abs((pads[j].y - a.y) if along_x else (pads[j].x - a.x)) <= 0.08]
            if len(line) < 4:
                continue
            key = (lambda k: P[k, 0]) if along_x else (lambda k: P[k, 1])
            line.sort(key=key)
            s_ = max(a.w, a.h)
            runs, run = [], [line[0]]
            for k in line[1:]:
                step = key(k) - key(run[-1])
                ok = step <= 2.2 * s_
                if ok and len(run) >= 3:       # vãos alternados: compara com o de 2 passos atrás
                    ok = abs(step - (key(run[-2]) - key(run[-3]))) <= 0.1
                if ok:
                    run.append(k)
                else:
                    runs.append(run)
                    run = [k]
            runs.append(run)
            for run in runs:
                if len(run) >= 4 and len(run) % 2 == 0:
                    for m in range(0, len(run), 2):
                        uf.union(run[m], run[m + 1])
                    used.update(run)


def _bga_like(Q: np.ndarray) -> bool:
    """Matriz de esferas: passo igual em x e y (BGA tem passo único; pares de passivos empilhados
    têm um passo dentro do par e outro entre os componentes) e ao menos 75 % das posições da grade
    ocupadas (BGA pode ter o miolo vazio, mas não falhas soltas)."""
    xs = np.unique(np.round(Q[:, 0], 2))
    ys = np.unique(np.round(Q[:, 1], 2))
    dx, dy = np.diff(xs), np.diff(ys)
    if not len(dx) or not len(dy):
        return False
    px, py = float(np.median(dx)), float(np.median(dy))
    if abs(px - py) > 0.08 * max(px, py):
        return False
    if np.abs(dx - px).max() > 0.1 * px or np.abs(dy - py).max() > 0.1 * py:
        return False
    return len(Q) >= 0.75 * len(xs) * len(ys)


def _pair_mutual(pads, P, idx, uf, max_factor, blocked=None):
    blocked = blocked or (lambda i, j: False)
    idx = list(idx)
    if len(idx) < 2:
        return
    Q = P[idx]
    nearest = {}
    for a, i in enumerate(idx):
        d = np.hypot(Q[:, 0] - Q[a, 0], Q[:, 1] - Q[a, 1])
        d[a] = np.inf
        eff = np.array([d[b] * _axis_penalty(pads[i], Q[b, 0] - Q[a, 0], Q[b, 1] - Q[a, 1])
                        if np.isfinite(d[b]) else np.inf for b in range(len(idx))])
        for b in np.argsort(eff):
            j = idx[int(b)]
            if not np.isfinite(d[b]):
                break
            if _same_size(pads[i], pads[j]):
                lim = max_factor * max(pads[i].w, pads[i].h)
                if d[b] > lim:
                    continue
                if blocked(i, j):      # serigrafia entre os dois: são componentes diferentes
                    continue
                nearest[i] = j
                break
    for i, j in nearest.items():
        if nearest.get(j) == i:
            uf.union(i, j)


# =========================================================================== #
# Estimativa geométrica — PTH
# =========================================================================== #
def _link_pth_by_pitch(holes, idx) -> list[list[int]]:
    """Agrupa furos SEM contorno de serigrafia: fileiras de passo padrão (2,54 / 2,0 / 2,5 mm;
    até 5,08 mm só para furos >= 1,3 mm — bornes) e DIP (duas fileiras paralelas)."""
    idx = list(idx)
    if not idx:
        return []
    P = np.array([(holes[i].x, holes[i].y) for i in idx])
    D = np.array([holes[i].diameter for i in idx])
    uf = _UF(len(idx))
    for a in range(len(idx)):
        lim = 5.2 if D[a] >= 1.25 else 2.75
        d = np.hypot(P[:, 0] - P[a, 0], P[:, 1] - P[a, 1])
        for b in np.nonzero((d <= lim) & (np.abs(D - D[a]) <= 0.06))[0]:
            if b != a:
                uf.union(a, int(b))
    rws = []
    for g in uf.groups():
        if len(g) >= 2:
            d, length, pitch, ok = _row_info(P[g])
            if ok:
                rws.append((g, d, length, pitch))
    for x in range(len(rws)):
        ga, da, la, pa = rws[x]
        for y in range(x + 1, len(rws)):
            gb, db, lb, pb = rws[y]
            if uf.find(ga[0]) == uf.find(gb[0]) or len(ga) != len(gb) or len(ga) < 2:
                continue
            if abs(abs(float(da @ db)) - 1) > 0.02 or abs(pa - pb) > 0.1 * pa:
                continue
            o = P[gb].mean(axis=0) - P[ga].mean(axis=0)
            along = abs(float(o @ da))
            perp = abs(float(o @ np.array([-da[1], da[0]])))
            if along <= 0.3 * pa and 5.0 <= perp <= 16.0:
                uf.union(ga[0], gb[0])
    return [[idx[k] for k in g] for g in uf.groups()]


# =========================================================================== #
# Serigrafia: contornos fechados do corpo dos componentes
# =========================================================================== #
def _silk_bodies(silk: GerberLayer | None, max_dim: float, board_area: float = 0.0) -> list[np.ndarray]:
    if silk is None or not silk.tracks:
        return []
    loops = []
    for lp in chain_loops(silk):
        w = float(np.ptp(lp[:, 0]))
        h = float(np.ptp(lp[:, 1]))
        if board_area and w * h > 0.08 * board_area:
            continue  # contorno de bloco/placa, não de um componente
        if 1.2 <= max(w, h) <= max_dim and min(w, h) >= 0.5:
            loops.append(lp)
    return loops


def _merge_by_silk(groups: list[list[int]], P: np.ndarray, loops, allow) -> list[list[int]]:
    """Une grupos cujo centro está dentro do MESMO contorno de serigrafia (o menor que os contém)."""
    if not loops or len(groups) < 2:
        return groups
    from matplotlib.path import Path

    paths = [(Path(lp), float(np.ptp(lp[:, 0]) * np.ptp(lp[:, 1]))) for lp in loops]
    owner: dict[int, int] = {}
    for gi, g in enumerate(groups):
        if not allow(g):
            continue
        pts = P[g]
        best = None
        for li, (path, area) in enumerate(paths):
            if all(path.contains_point(tuple(p), radius=0.25) or path.contains_point(tuple(p), radius=-0.25)
                   for p in pts):
                if best is None or area < best[1]:
                    best = (li, area)
        if best is not None:
            owner[gi] = best[0]
    merged: dict[int, list[int]] = {}
    out = []
    for gi, g in enumerate(groups):
        if gi in owner:
            merged.setdefault(owner[gi], []).extend(g)
        else:
            out.append(g)
    return out + list(merged.values())


# =========================================================================== #
# Montagem dos componentes
# =========================================================================== #
def _body_faces(silk: GerberLayer | None, board_area: float, max_frac: float = 0.08):
    """Contornos fechados que são CORPO de componente (não molduras de bloco): pouca serigrafia
    dentro deles além de marcas de polaridade."""
    faces = silk_faces(silk, board_area, max_dim=400.0, max_frac=max_frac)
    if not faces:
        return []
    segs = _silk_segments(silk)
    out = []
    for f in faces:
        if len(segs):
            inside = shapely.contains_xy(f.buffer(-0.15), segs[:, 0], segs[:, 1])
            inner = float(segs[inside, 2].sum())
        else:
            inner = 0.0
        if inner <= 0.5 * f.length:
            out.append(f)
    return out


def _merge_apertures(pads: list[_Pad], gap: float = 0.12, copper: GerberLayer | None = None,
                     sep=None) -> list[_Pad]:
    """Junta aberturas de pasta que formam UM pad: sobrepostas/encostadas, ou janelas de pasta
    sobre o MESMO pad de cobre (pad dividido em várias janelas, aba térmica em "windowpane")."""
    n = len(pads)
    if n < 2:
        return list(pads)
    uf = _UF(n)
    own = np.full(n, -1)          # pad de cobre próprio (flash centrado na abertura de pasta)
    if copper is not None and copper.flashes:
        FX = np.array([f.x for f in copper.flashes]); FY = np.array([f.y for f in copper.flashes])
        for i, p in enumerate(pads):
            k = np.nonzero((np.abs(FX - p.x) <= 0.05) & (np.abs(FY - p.y) <= 0.05))[0]
            if len(k):
                own[i] = int(k[0])
    if copper is not None and copper.flashes:
        cx = np.array([p.x for p in pads]); cy = np.array([p.y for p in pads])
        for f in copper.flashes:
            hx, hy = f.aperture.half_size()
            if hx * hy * 4 > 150.0:
                continue
            inside = np.nonzero((np.abs(cx - f.x) <= hx + 0.01) & (np.abs(cy - f.y) <= hy + 0.01))[0]
            for k in inside[1:]:
                uf.union(int(inside[0]), int(k))
    X0 = np.array([p.x - p.w / 2 for p in pads]); X1 = np.array([p.x + p.w / 2 for p in pads])
    Y0 = np.array([p.y - p.h / 2 for p in pads]); Y1 = np.array([p.y + p.h / 2 for p in pads])
    for i in range(n):
        gx = np.maximum(X0 - X1[i], X0[i] - X1)
        gy = np.maximum(Y0 - Y1[i], Y0[i] - Y1)
        for j in np.nonzero((gx <= gap) & (gy <= gap))[0]:
            if j > i:
                uf.union(i, int(j))
        # segmentos do mesmo pad lado a lado (mesma altura/largura, fresta <= 0,25 mm) e sem
        # serigrafia entre eles (ex.: pad de display dividido em 3 partes)
        W = X1 - X0
        H = Y1 - Y0
        same_y = ((np.abs(Y0 - Y0[i]) <= 0.05) & (np.abs(Y1 - Y1[i]) <= 0.05) & (gx > gap) & (gx <= 0.25)
                  & (H >= 1.5) & (W >= 0.5) & (W[i] >= 0.5))
        same_x = ((np.abs(X0 - X0[i]) <= 0.05) & (np.abs(X1 - X1[i]) <= 0.05) & (gy > gap) & (gy <= 0.25)
                  & (W >= 1.5) & (H >= 0.5) & (H[i] >= 0.5))
        for j in np.nonzero(same_y | same_x)[0]:
            j = int(j)
            thin = (W[i] if same_y[j] else H[i]) <= 0.8
            if thin and own[i] >= 0 and own[j] >= 0 and own[i] != own[j]:
                continue          # pino fino no seu próprio pad de cobre: CI de passo fino (MSOP)
            if j > i and (sep is None or not sep.blocked(pads[i], pads[j])):
                uf.union(i, j)
    out = []
    for g in uf.groups():
        x0, y0 = X0[g].min(), Y0[g].min()
        x1, y1 = X1[g].max(), Y1[g].max()
        out.append(pads[g[0]] if len(g) == 1 else _Pad((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0))
    return out


def _silk_drawings(silk: GerberLayer | None, board_area: float, board_span: float, max_span_frac: float = 0.9):
    """Desenhos da serigrafia: grupos de traços que se tocam, sem os textos (letras < 1,2 mm)."""
    if not HAS_SHAPELY or silk is None or not silk.tracks:
        return []
    bufs = [shapely.LineString([(t.x1, t.y1), (t.x2, t.y2)]).buffer(max(t.width / 2, 0.05) + 0.01, quad_segs=2)
            for t in silk.tracks if math.hypot(t.x2 - t.x1, t.y2 - t.y1) > 1e-6]
    if not bufs:
        return []
    area = shapely.unary_union(bufs)
    out = []
    for g in getattr(area, "geoms", [area]):
        minx, miny, maxx, maxy = g.bounds
        span = max(maxx - minx, maxy - miny)
        if span < 1.2:                       # letras/números de designadores
            continue
        if (maxx - minx) * (maxy - miny) > 0.08 * board_area or span > max_span_frac * board_span:
            continue
        out.append(g)
    return out


class _SilkSep:
    """Separação pela serigrafia entre dois pads.

    Bloqueia a união quando, no trecho entre os pads (fora deles), passam traços de DOIS ou mais
    desenhos diferentes (ex.: ']' de um resistor e '[' do vizinho) ou de um desenho que não
    encosta nos dois pads (contorno de outro componente)."""

    def __init__(self, drawings):
        self.d = drawings
        self.tree = shapely.STRtree(drawings) if drawings else None

    def blocked(self, a: "_Pad", b: "_Pad") -> bool:
        if self.tree is None:
            return False
        seg = shapely.LineString([(a.x, a.y), (b.x, b.y)])
        ba = shapely.box(a.x - a.w / 2, a.y - a.h / 2, a.x + a.w / 2, a.y + a.h / 2)
        bb = shapely.box(b.x - b.w / 2, b.y - b.h / 2, b.x + b.w / 2, b.y + b.h / 2)
        out = seg.difference(ba.union(bb))
        if out.is_empty:
            return False
        hits = [int(k) for k in self.tree.query(out, predicate="intersects")]
        if len(hits) >= 2:
            return True
        for k in hits:
            g = self.d[k]
            if g.distance(ba) > 1.0 or g.distance(bb) > 1.0:
                return True
        return False


def _smd_components(pads: list[_Pad], side: str, silk, board_area: float = 0.0,
                    board_span: float = 1e9, copper: GerberLayer | None = None) -> list[Component]:
    """SMD: a serigrafia de cada footprint, analisada como um todo, define o componente.

    0. Aberturas de pasta encostadas/sobrepostas formam um único pad.
    1. Pads dentro do mesmo contorno fechado de CORPO (o menor) = 1 componente (ex.: resistores
       em caixinhas lado a lado).
    2. Pads encostados no MESMO desenho de serigrafia (até 0,8 mm) = 1 componente (SOT com
       colchete, LED com 'H', diodo, display SMD com contorno longo...). Um pad que toca dois
       desenhos une os dois.
    3. Pads sem serigrafia: padrão geométrico, sem nunca unir pads separados por serigrafia.
    """
    if not pads:
        return []
    drawings = _silk_drawings(silk, board_area, board_span)
    sep = _SilkSep(drawings)
    pads = _merge_apertures(pads, copper=copper, sep=sep)
    groups: list[list[int]] = []
    owner: dict[int, int] = {}
    # 0) DPAK / D2PAK / SOT-223: aba grande + terminais pequenos centrados logo além de uma borda.
    #    Resolvido antes de tudo: os pinos de dois DPAK lado a lado ficam mais perto um do outro do
    #    que dos pinos do próprio componente (Q5/Q6 da PCB0032) e seriam pareados errado.
    taken: set[int] = set()
    for g in _power_tab_groups(pads):
        groups.append(g)
        taken.update(g)
    faces = _body_faces(silk, board_area)
    if faces:
        tree = shapely.STRtree(faces)
        for i, p in enumerate(pads):
            if i in taken:
                continue
            cand = tree.query(shapely.Point(p.x, p.y), predicate="within")
            if len(cand):
                owner[i] = int(min(cand, key=lambda k: faces[int(k)].area))
    by_face: dict[int, list[int]] = {}
    for i, f in owner.items():
        by_face.setdefault(f, []).append(i)
    for g in by_face.values():
        if len(g) >= 2:          # caixa com 1 pad só é "caixa de pad", não corpo do componente
            groups.append(g)
        else:
            owner.pop(g[0], None)
    free = [i for i in range(len(pads)) if i not in owner and i not in taken]

    # 2) cada pad pertence ao desenho de serigrafia MAIS PRÓXIMO (<= 0,5 mm) e aos que encostam
    #    nele (<= 0,25 mm); pads ligados ao mesmo desenho = um componente (LED 'H', diodo, SOT,
    #    display SMD de contorno longo...). Desenho ligado a mais de 8 pads é ignorado.
    if free and drawings:
        dtree = shapely.STRtree(drawings)
        n = len(pads)
        touch: dict[int, set[int]] = {}
        gapd: dict[tuple[int, int], float] = {}
        for i in free:
            p = pads[i]
            box = shapely.box(p.x - p.w / 2, p.y - p.h / 2, p.x + p.w / 2, p.y + p.h / 2)
            cand = [int(k) for k in dtree.query(box, predicate="dwithin", distance=0.5)]
            if not cand:
                continue
            dist = {k: drawings[k].distance(box) for k in cand}
            best = min(cand, key=lambda k: dist[k])
            for k in cand:
                if k == best or dist[k] <= 0.25:
                    touch.setdefault(k, set()).add(i)
                    gapd[(k, i)] = dist[k]
        # pad de OUTRO tamanho que só encosta de longe no desenho, quando os pads do desenho estão
        # colados nele (ex.: pad de baixo do capacitor C41 a 0,49 mm do colchete do SOT D7): fica fora
        for k, ps in touch.items():
            close = [i for i in ps if gapd[(k, i)] <= 0.15]
            if not close:
                continue
            for i in list(ps):
                if gapd[(k, i)] > 0.3 and not any(_same_size(pads[i], pads[c]) for c in close):
                    ps.discard(i)
        uf = _UF(n)
        linked = set()
        for k, ps in touch.items():
            ps = sorted(ps)
            if 2 <= len(ps) <= 8:
                for i in ps[1:]:
                    uf.union(ps[0], i)
                linked |= set(ps)
        comp: dict[int, list[int]] = {}
        for i in linked:
            comp.setdefault(uf.find(i), []).append(i)
        groups += list(comp.values())
        free = [i for i in free if i not in linked]

    # 3) geometria pura, nunca unindo pads separados pela serigrafia
    sub = [pads[i] for i in free]

    def blocked(a, b):
        return sep.blocked(sub[a], sub[b])

    for g in _cluster_smd(sub, blocked):
        groups.append([free[k] for k in g])
    groups = _merge_split_tabs(groups, pads)
    groups = _attach_sot_singles(groups, pads, sep)
    groups = _repair_crossed_pairs(groups, pads)
    groups = _merge_pin_rows(groups, pads, sep)
    groups = _merge_sot_rows(groups, pads)
    groups = _merge_stacked_pairs(groups, pads, sep)
    comps = []
    for g in groups:
        ps = [pads[i] for i in g]
        bb = _bbox([(p.x, p.y, p.w, p.h) for p in ps])
        big = max(ps, key=lambda p: p.w * p.h)
        sig = f"SMD-{len(g)}-{round(min(big.w, big.h), 1)}x{round(max(big.w, big.h), 1)}"
        comps.append(Component("SMD", side, (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2, bb, len(g), signature=sig))
    return comps


def _power_tab_groups(pads: list[_Pad]) -> list[list[int]]:
    """Aba grande (>= 12 mm²) com 1, 2 ou 3 terminais pequenos logo além de UMA borda, centrados no
    eixo da aba (par simétrico e/ou pino central) = DPAK, D2PAK, SOT-223, TO-252/263."""
    out: list[list[int]] = []
    used: set[int] = set()
    areas = [p.w * p.h for p in pads]
    order = sorted(range(len(pads)), key=lambda i: -areas[i])
    for t in order:
        T = pads[t]
        if areas[t] < 12.0:
            break
        if t in used:
            continue
        best = None
        for vert in (True, False):
            for sgn in (1, -1):
                # terminais além da borda (acima/abaixo se vert; à direita/esquerda se não)
                cand = []
                for i, q in enumerate(pads):
                    if i == t or i in used or areas[i] > 0.35 * areas[t] or areas[i] < 0.15:
                        continue
                    if vert:
                        gap = (q.y - q.h / 2) - (T.y + T.h / 2) if sgn > 0 else (T.y - T.h / 2) - (q.y + q.h / 2)
                        off, half = q.x - T.x, T.w / 2 + 0.6
                    else:
                        gap = (q.x - q.w / 2) - (T.x + T.w / 2) if sgn > 0 else (T.x - T.w / 2) - (q.x + q.w / 2)
                        off, half = q.y - T.y, T.h / 2 + 0.6
                    if 0.2 <= gap <= 5.0 and abs(off) <= half:
                        cand.append((i, off, gap))
                if not cand:
                    continue
                # pinos do mesmo tamanho entre si, na mesma linha e centrados na aba (um capacitor
                # vizinho que caia na faixa — ex.: C18 ao lado do VR3 — fica de fora)
                sel = None
                for c0 in cand:
                    grp = [c for c in cand if _same_size(pads[c0[0]], pads[c[0]], 0.2) and abs(c[2] - c0[2]) <= 0.3]
                    if not 1 <= len(grp) <= 4 or abs(sum(c[1] for c in grp) / len(grp)) > 0.35:
                        continue
                    if sel is None or len(grp) > len(sel):
                        sel = grp
                if sel is None:
                    continue
                cand = sel
                if best is None or len(cand) > len(best):
                    best = cand
        if best:
            g = [t] + [c[0] for c in best]
            out.append(g)
            used.update(g)
    return out


def _passive_partners(pads: list[_Pad], idx: list[int]) -> dict[int, int]:
    """Pares mútuos de pads de mesmo tamanho, isolados (nenhum terceiro pad igual alinhado no mesmo
    passo) — o desenho típico de resistor/capacitor/indutor de 2 terminais."""
    out: dict[int, int] = {}
    if len(idx) < 2:
        return out
    P = np.array([(pads[i].x, pads[i].y) for i in idx])
    near = {}
    for a, i in enumerate(idx):
        d = np.hypot(P[:, 0] - P[a, 0], P[:, 1] - P[a, 1])
        d[a] = np.inf
        ok = [b for b in np.argsort(d)[:4] if _same_size(pads[i], pads[idx[b]])]
        if ok and d[ok[0]] <= 2.6 * max(pads[i].w, pads[i].h):
            near[a] = (int(ok[0]), float(d[ok[0]]))
    for a, (b, dab) in near.items():
        if near.get(b, (None,))[0] != a:
            continue
        # isolado: nenhum outro pad igual alinhado com o par a ~ mesmo passo
        u = (P[b] - P[a]) / max(dab, 1e-9)
        third = False
        for c in range(len(idx)):
            if c in (a, b) or not _same_size(pads[idx[a]], pads[idx[c]]):
                continue
            for e in (a, b):
                v = P[c] - P[e]
                along, perp = abs(float(v @ u)), abs(float(v @ np.array([-u[1], u[0]])))
                if perp < 0.3 and along <= 1.2 * dab:
                    third = True
        if not third:
            out[idx[a]] = idx[b]
    return out


def _merge_connector_anchors(comps: list[Component]) -> list[Component]:
    """Conector SMD (FFC/FPC, USB, cartão): fileira de terminais + 2 pads de fixação iguais,
    simétricos em relação ao centro da fileira, logo além das pontas = 1 componente (ex.: P3)."""
    smd = [c for c in comps if c.kind == "SMD"]
    singles = [c for c in smd if c.terminals == 1]
    gone: set[int] = set()
    for row in sorted(smd, key=lambda c: -c.terminals):
        if row.terminals < 4 or id(row) in gone:
            continue
        x0, y0, x1, y1 = row.bbox
        horiz = (x1 - x0) >= (y1 - y0)
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        L = max(x1 - x0, y1 - y0)
        cands = [c for c in singles if id(c) not in gone and math.hypot(c.x - cx, c.y - cy) <= 0.5 * L + 8.0]
        best = None
        for i, a in enumerate(cands):
            for b in cands[i + 1:]:
                wa, ha = a.bbox[2] - a.bbox[0], a.bbox[3] - a.bbox[1]
                wb, hb = b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]
                if abs(wa - wb) > 0.2 or abs(ha - hb) > 0.2:
                    continue
                if horiz:
                    sym = abs((a.x + b.x) / 2 - cx) <= 0.5 and abs(a.y - b.y) <= 0.3
                    outside = min(a.x, b.x) < x0 and max(a.x, b.x) > x1
                    near = abs(a.y - cy) <= 8.0
                else:
                    sym = abs((a.y + b.y) / 2 - cy) <= 0.5 and abs(a.x - b.x) <= 0.3
                    outside = min(a.y, b.y) < y0 and max(a.y, b.y) > y1
                    near = abs(a.x - cx) <= 8.0
                if sym and outside and near:
                    d = math.hypot(a.x - cx, a.y - cy)
                    if best is None or d < best[0]:
                        best = (d, a, b)
        if best:
            _, a, b = best
            _merge_comps(row, a)
            _merge_comps(row, b)
            gone.update({id(a), id(b)})
    return [c for c in comps if id(c) not in gone]


def _repair_crossed_pairs(groups, pads):
    """Par "cruzado": dois pads iguais unidos de longe (um traço de serigrafia passando pelos dois)
    enquanto cada um tem, mais perto, um pad igual sozinho, com o mesmo deslocamento nos dois casos
    (ex.: C25 e C26 lado a lado) -> vira dois pares, um por componente."""
    singles = {g[0]: g for g in groups if len(g) == 1}
    for g in [g for g in groups if len(g) == 2]:
        a, b = g
        if not _same_size(pads[a], pads[b]):
            continue
        dab = math.hypot(pads[a].x - pads[b].x, pads[a].y - pads[b].y)

        def mate(i):
            best = None
            for j in singles:
                if not _same_size(pads[i], pads[j]):
                    continue
                d = math.hypot(pads[i].x - pads[j].x, pads[i].y - pads[j].y)
                if d < 0.75 * dab and (best is None or d < best[0]):
                    best = (d, j)
            return best
        ma, mb = mate(a), mate(b)
        if not ma or not mb or ma[1] == mb[1]:
            continue
        va = (pads[ma[1]].x - pads[a].x, pads[ma[1]].y - pads[a].y)
        vb = (pads[mb[1]].x - pads[b].x, pads[mb[1]].y - pads[b].y)
        if abs(va[0] - vb[0]) > 0.3 or abs(va[1] - vb[1]) > 0.3:
            continue
        groups.remove(g)
        for i, (_, j) in ((a, ma), (b, mb)):
            groups.remove(singles.pop(j))
            groups.append([i, j])
    return groups


def _fiducials(pads: list[_Pad], mask: GerberLayer | None) -> tuple[list[_Pad], int]:
    """Remove fiduciais da pasta: pad REDONDO isolado (Ø 0,5-2,0 mm, nenhum pad a menos de 2,5 mm)
    com abertura de máscara concêntrica >= 1,6x o pad. Não é componente (marca ótica da máquina)."""
    if mask is None or not pads or not mask.flashes:
        return pads, 0
    M = np.array([(f.x, f.y, 2 * f.aperture.half_size()[0]) for f in mask.flashes if f.aperture.shape == "C"])
    if not len(M):
        return pads, 0
    P = np.array([(p.x, p.y) for p in pads])
    keep, n = [], 0
    for i, p in enumerate(pads):
        if p.rnd and 0.5 <= p.w <= 2.0 and abs(p.w - p.h) < 0.05:
            k = np.nonzero(np.hypot(M[:, 0] - p.x, M[:, 1] - p.y) <= 0.05)[0]
            if len(k) and float(M[k, 2].max()) >= 1.6 * p.w:
                dd = np.hypot(P[:, 0] - p.x, P[:, 1] - p.y)
                dd[i] = np.inf
                if float(dd.min()) >= max(2.5, 2 * p.w):
                    n += 1
                    continue
        keep.append(p)
    return keep, n


def _merge_stacked_pairs(groups, pads, sep, max_gap: float = 0.5):
    """Grade de 2 colunas de pads EMPILHADOS colados (fresta <= 0,5 mm entre as fileiras, mesmas
    fileiras dos dois lados) = um componente: LED RGB de 4/6 terminais (2x2, 2x3), array de
    resistores, cristal de 4 pads. Dois passivos separados nunca ficam tão encostados; quando cada
    fileira tem o SEU desenho de corpo na serigrafia (dois passivos empilhados), ficam separados."""
    small = [k for g in groups if len(g) <= 2 for k in g]
    if len(small) < 4:
        return groups
    cols: list[tuple[str, list[int]]] = []
    for orient in ("v", "h"):         # "v": coluna vertical (fileiras em y); "h": coluna horizontal
        uf = _UF(len(pads))
        for i in small:
            a = pads[i]
            for j in small:
                if j <= i:
                    continue
                b = pads[j]
                if orient == "v":
                    along, gap, same = abs(a.x - b.x), abs(a.y - b.y) - (a.h + b.h) / 2, abs(a.w - b.w) <= 0.15
                else:
                    along, gap, same = abs(a.y - b.y), abs(a.x - b.x) - (a.w + b.w) / 2, abs(a.h - b.h) <= 0.15
                if along <= 0.1 and same and 0.0 < gap <= max_gap and not sep.blocked(a, b):
                    uf.union(i, j)
        for g in uf.groups(small):
            if 2 <= len(g) <= 6:
                key = (lambda k: pads[k].y) if orient == "v" else (lambda k: pads[k].x)
                cols.append((orient, sorted(g, key=key)))

    def body(a, b):
        if sep.tree is None:
            return set()
        seg = shapely.LineString([(a.x, a.y), (b.x, b.y)]).difference(
            shapely.box(a.x - a.w / 2, a.y - a.h / 2, a.x + a.w / 2, a.y + a.h / 2).union(
                shapely.box(b.x - b.w / 2, b.y - b.h / 2, b.x + b.w / 2, b.y + b.h / 2)))
        return set() if seg.is_empty else {int(k) for k in sep.tree.query(seg, predicate="intersects")}

    grids: list[list[int]] = []
    taken: set[int] = set()
    for ci, (oi, A) in enumerate(cols):
        best = None
        for cj, (oj, B) in enumerate(cols):
            if cj == ci or oj != oi or len(B) != len(A) or set(A) & taken or set(B) & taken:
                continue
            if oi == "v":
                rows_ok = all(abs(pads[a].y - pads[b].y) <= 0.1 for a, b in zip(A, B))
                dist = abs(pads[B[0]].x - pads[A[0]].x)
                span = max(pads[A[0]].w, pads[B[0]].w)
            else:
                rows_ok = all(abs(pads[a].x - pads[b].x) <= 0.1 for a, b in zip(A, B))
                dist = abs(pads[B[0]].y - pads[A[0]].y)
                span = max(pads[A[0]].h, pads[B[0]].h)
            if not rows_ok or dist <= span:
                continue
            if best is None or dist < best[0]:
                best = (dist, B, span)
        if best is None:
            continue
        key = (lambda k: pads[k].y) if oi == "v" else (lambda k: pads[k].x)
        pitch = (key(A[-1]) - key(A[0])) / (len(A) - 1)
        # a coluna vizinha mais próxima tem de estar bem mais afastada que o passo das fileiras
        # (senão é só um passivo ao lado do outro, ex.: 0402 empilhados) e a no máx. 6 mm
        if best[0] > max(6.0, 4 * best[2]) or best[0] < 1.5 * pitch:
            best = None
        if best is None:
            continue
        B = best[1]
        bodies = [body(pads[a], pads[b]) for a, b in zip(A, B)]
        if all(bodies) and all(not (bodies[x] & bodies[y]) for x in range(len(bodies))
                               for y in range(x + 1, len(bodies))):
            continue                  # cada fileira com o seu corpo: passivos empilhados
        grids.append(A + B)
        taken |= set(A) | set(B)
    if not grids:
        return groups
    out = list(groups)
    for gr in grids:
        gs = set(gr)
        hit = [g for g in out if gs & set(g)]
        if any(len(g) > 2 for g in hit):
            continue
        out = [g for g in out if not (gs & set(g))] + [sorted({k for g in hit for k in g})]
    return out


def _merge_pin_rows(groups, pads, sep):
    """Fileira ÚNICA de 4+ terminais iguais, alongados, em passo constante (conector SMD tipo
    Micro-Lock/Pico-Lock/JST, até 2,6 mm de passo) = 1 componente, junto com o que já estiver
    agrupado a esses pinos (abas de fixação). Fileiras espelhadas (passivos lado a lado, SOIC)
    ficam de fora: já são tratadas pelas outras regras."""
    n = len(pads)
    cand = [i for i, p in enumerate(pads) if max(p.w, p.h) >= 1.4 * min(p.w, p.h)]
    rows: list[list[int]] = []
    used: set[int] = set()
    for i in cand:
        if i in used:
            continue
        a = pads[i]
        along_x = a.w < a.h                       # eixo curto = x -> fileira corre em x
        line = [j for j in cand if j not in used and _same_size(a, pads[j], 0.08)
                and (pads[j].w < pads[j].h) == along_x
                and abs((pads[j].y - a.y) if along_x else (pads[j].x - a.x)) <= 0.1]
        if len(line) < 4:
            continue
        key = (lambda k: pads[k].x) if along_x else (lambda k: pads[k].y)
        line.sort(key=key)
        short = min(a.w, a.h)
        run = [line[0]]
        for k in line[1:] + [None]:
            if k is not None:
                step = key(k) - key(run[-1])
                pitch = key(run[1]) - key(run[0]) if len(run) > 1 else step
                if short < step <= min(3.0 * short, 2.6) and abs(step - pitch) <= 0.05 \
                        and not sep.blocked(pads[run[-1]], pads[k]):
                    run.append(k)
                    continue
            if len(run) >= 4:
                # espelhada? (outra fileira igual nas mesmas posições)
                xs = [key(r) for r in run]
                mirror = 0
                for x in xs:
                    for j in cand:
                        q = pads[j]
                        if j in run or not _same_size(a, q, 0.08):
                            continue
                        if abs((q.x if along_x else q.y) - x) <= 0.1 and \
                                abs((q.y - a.y) if along_x else (q.x - a.x)) > 0.1:
                            mirror += 1
                            break
                if mirror < len(run) / 2:
                    rows.append(list(run))
                    used.update(run)
            if k is not None:
                run = [k]
    if not rows:
        return groups
    out = list(groups)
    for row in rows:
        rs = set(row)
        hit = [g for g in out if rs & set(g)]
        if len(hit) <= 1:
            continue
        out = [g for g in out if not (rs & set(g))] + [[k for g in hit for k in g]]
    return out


def _merge_sot_rows(groups, pads):
    """SOT-23-5/6, SOT-353/363, SC-70: fileira de 3 pinos iguais (passo 0,5-1,3 mm) + 1 a 3 pinos
    iguais em frente, nas mesmas posições = 1 componente, mesmo quando a serigrafia "[ ]" separou
    as duas colunas (REG1 LDK320 da 035.01210)."""
    owner = {k: gi for gi, g in enumerate(groups) for k in g}
    el = [i for i, p in enumerate(pads) if max(p.w, p.h) >= 1.3 * min(p.w, p.h) and max(p.w, p.h) <= 1.6]
    merged_any = False
    done: set[int] = set()
    for i in el:
        if i in done:
            continue
        a = pads[i]
        along_x = a.w < a.h
        line = sorted([j for j in el if _same_size(a, pads[j], 0.08) and (pads[j].w < pads[j].h) == along_x
                       and abs((pads[j].y - a.y) if along_x else (pads[j].x - a.x)) <= 0.05],
                      key=lambda k: pads[k].x if along_x else pads[k].y)
        if len(line) != 3:
            continue
        pos = [pads[k].x if along_x else pads[k].y for k in line]
        pitch = pos[1] - pos[0]
        if not (0.5 <= pitch <= 1.3) or abs((pos[2] - pos[1]) - pitch) > 0.05:
            continue
        plong = max(a.w, a.h)
        base = a.y if along_x else a.x
        opp = []
        for sgn in (1, -1):
            cand = [j for j in el if j not in line and _same_size(a, pads[j], 0.08)
                    and (pads[j].w < pads[j].h) == along_x
                    and 1.4 * plong <= sgn * ((pads[j].y if along_x else pads[j].x) - base) <= 3.2 * plong
                    and any(abs((pads[j].x if along_x else pads[j].y) - q) <= 0.05 for q in pos)]
            if cand:
                opp = cand
                break
        if not opp or len(opp) > 3:
            continue
        mine = set(line) | set(opp)
        gis = {owner[k] for k in mine if k in owner}
        if len(gis) <= 1 or any(not set(groups[g]) <= mine for g in gis):
            done |= mine
            continue
        new = sorted(mine)
        for g in gis:
            groups[g] = []
        groups.append(new)
        for k in new:
            owner[k] = len(groups) - 1
        done |= mine
        merged_any = True
    return [g for g in groups if g] if merged_any else groups


def _attach_sot_singles(groups, pads, sep):
    """Pad isolado de mesmo tamanho centralizado em frente a um par (SOT-23) = mesmo componente."""
    singles = [g for g in groups if len(g) == 1]
    pairs = [g for g in groups if len(g) == 2]
    for sg in singles:
        i = sg[0]
        best = None
        for h in pairs:
            if not _same_size(pads[h[0]], pads[i]) or not _same_size(pads[h[1]], pads[i]):
                continue
            a = np.array([pads[h[0]].x, pads[h[0]].y]); b = np.array([pads[h[1]].x, pads[h[1]].y])
            span = float(np.hypot(*(b - a)))
            u = (b - a) / max(span, 1e-9)
            o = np.array([pads[i].x, pads[i].y]) - (a + b) / 2
            along, perp = abs(float(o @ u)), abs(float(o @ np.array([-u[1], u[0]])))
            if along <= 0.3 * span and 0.5 * span <= perp <= 1.6 * span:
                if sep.blocked(pads[i], pads[h[0]]) and sep.blocked(pads[i], pads[h[1]]):
                    continue
                if best is None or perp < best[0]:
                    best = (perp, h)
        if best:
            best[1].append(i)
            groups.remove(sg)
            pairs.remove(best[1])
    return groups


def _merge_split_tabs(groups, pads):
    """Aba térmica com a pasta dividida em janelas grandes (ex.: regulador DPAK): pad grande
    isolado colado (< 1 mm) a outro pad grande de um grupo pertence ao mesmo componente."""
    big = lambda p: p.w * p.h >= 4.0  # noqa: E731
    changed = True
    while changed:
        changed = False
        for a, ga in enumerate(groups):
            if len(ga) != 1 or not big(pads[ga[0]]):
                continue
            pa = pads[ga[0]]
            for b, gb in enumerate(groups):
                if b == a:
                    continue
                for j in gb:
                    q = pads[j]
                    if not big(q):
                        continue
                    gx = abs(pa.x - q.x) - (pa.w + q.w) / 2
                    gy = abs(pa.y - q.y) - (pa.h + q.h) / 2
                    if max(gx, gy) <= 1.0:
                        groups[b] = gb + ga
                        del groups[a]
                        changed = True
                        break
                if changed:
                    break
            if changed:
                break
    return groups


def _is_uniform_grid(P: np.ndarray) -> bool:
    """Pontos formam uma matriz completa e regular (mesmo passo) nos eixos principais?"""
    if len(P) < 2:
        return True
    d, _, _, _ = _row_info(P)
    n = np.array([-d[1], d[0]])
    u = np.round((P @ d) / 0.05) * 0.05
    v = np.round((P @ n) / 0.05) * 0.05
    uu, vv = np.unique(u), np.unique(v)
    if len(uu) * len(vv) != len(P):
        return False
    steps = np.concatenate([np.diff(uu), np.diff(vv)])
    return bool(len(steps) == 0 or (steps.max() - steps.min()) <= 0.01 * steps.mean() + 0.03)


def _merge_continuous_grids(holes, groups):
    """Une contornos vizinhos cujos furos continuam a MESMA matriz de passo padrão
    (ex.: barra 2x3 desenhada como 3 retângulos de 2 pinos). Conectores encostados com
    espaçamento diferente do passo (ou fileiras a 5 mm) continuam separados."""
    changed = True
    groups = [(list(g), s) for g, s in groups]
    while changed:
        changed = False
        for a in range(len(groups)):
            for b in range(a + 1, len(groups)):
                ga, gb = groups[a][0], groups[b][0]
                if abs(holes[ga[0]].diameter - holes[gb[0]].diameter) > 0.06:
                    continue
                Pa = np.array([(holes[i].x, holes[i].y) for i in ga])
                Pb = np.array([(holes[i].x, holes[i].y) for i in gb])
                dmin = float(np.min(np.hypot(Pa[:, None, 0] - Pb[None, :, 0], Pa[:, None, 1] - Pb[None, :, 1])))
                if dmin > 2.75 or not _is_uniform_grid(np.vstack([Pa, Pb])):
                    continue
                if len(Pa) > 1:   # passo = menor distância entre furos do próprio grupo
                    dd = np.hypot(Pa[:, None, 0] - Pa[None, :, 0], Pa[:, None, 1] - Pa[None, :, 1])
                    pitch_a = float(dd[dd > 1e-6].min())
                else:
                    pitch_a = dmin
                if abs(dmin - pitch_a) > 0.01 * pitch_a + 0.03:
                    continue
                groups[a] = (ga + gb, groups[a][1])
                del groups[b]
                changed = True
                break
            if changed:
                break
    return groups


def _silk_segments(silk: GerberLayer | None):
    if silk is None or not silk.tracks:
        return np.zeros((0, 3))
    return np.array([((t.x1 + t.x2) / 2, (t.y1 + t.y2) / 2, math.hypot(t.x2 - t.x1, t.y2 - t.y1))
                     for t in silk.tracks])


def _silk_len(seg: np.ndarray, box) -> float:
    if not len(seg):
        return 0.0
    m = (seg[:, 0] >= box[0]) & (seg[:, 0] <= box[2]) & (seg[:, 1] >= box[1]) & (seg[:, 1] <= box[3])
    return float(seg[m, 2].sum())


def silk_faces(silk: GerberLayer | None, board_area: float = 0.0, max_dim: float = 80.0,
               max_frac: float = 0.08):
    """Regiões FECHADAS desenhadas pela serigrafia (contorno do corpo de cada componente).

    Os traços são engrossados pela própria largura e unidos; os "buracos" da área resultante são
    as regiões fechadas. Isso funciona mesmo com contornos vizinhos que compartilham um lado
    (conectores empilhados) e tolera pequenas falhas nos cantos.
    """
    if silk is None or not silk.tracks or not HAS_SHAPELY:
        return []
    from shapely import LineString, unary_union

    bufs = []
    for t in silk.tracks:
        if math.hypot(t.x2 - t.x1, t.y2 - t.y1) < 1e-6:
            continue
        bufs.append(LineString([(t.x1, t.y1), (t.x2, t.y2)]).buffer(max(t.width / 2, 0.05) + 0.03,
                                                                     quad_segs=2))
    if not bufs:
        return []
    area = unary_union(bufs)
    polys = getattr(area, "geoms", [area])
    faces = []
    from shapely import Polygon

    for poly in polys:
        for ring in getattr(poly, "interiors", []):
            f = Polygon(ring)
            minx, miny, maxx, maxy = f.bounds
            if f.area < 0.8 or max(maxx - minx, maxy - miny) > max_dim:
                continue
            if board_area and f.area > max_frac * board_area:
                continue
            faces.append(f)
    return faces


def _paste_xy(paste: dict | None) -> np.ndarray:
    pts = [(q.x, q.y) for side_pads in (paste or {}).values() for q in (side_pads or [])]
    return np.array(pts) if pts else np.zeros((0, 2))


def _merge_outer_bodies(holes, groups, released, owner, faces, drawings, paste, board_area):
    """Contorno externo de um componente grande que contém várias "baias" de pinos (transformador
    com uma moldura por fileira, indutor com divisórias entre os terminais) = 1 componente.

    Só une quando as baias ocupam pouco do contorno externo (< 60 % da área): conectores encostados,
    cujos contornos preenchem todo o desenho, continuam separados. Contornos com pads SMD dentro
    (molduras de região) não unem nada.
    """
    if not HAS_SHAPELY or not drawings:
        return groups, released
    PX = _paste_xy(paste)
    bodies = []
    for g, side in drawings:
        for poly in getattr(g, "geoms", [g]):
            if not getattr(poly, "interiors", None) or not len(poly.interiors):
                continue                      # desenho aberto: não é contorno
            E = shapely.Polygon(poly.exterior)
            minx, miny, maxx, maxy = E.bounds
            if E.area < 25 or max(maxx - minx, maxy - miny) > 80 or (board_area and E.area > 0.08 * board_area):
                continue
            bodies.append((E, side))
    bodies.sort(key=lambda b: -b[0].area)
    rel = list(released)
    used_groups: set[int] = set()
    out_groups = list(groups)
    for E, side in bodies:
        Eb = E.buffer(0.3)
        if len(PX) and shapely.contains_xy(Eb, PX[:, 0], PX[:, 1]).any():
            continue
        inside, partial = [], False
        for gi, (g, _fs) in enumerate(out_groups):
            if gi in used_groups:
                continue
            ins = shapely.contains_xy(Eb, np.array([holes[i].x for i in g]), np.array([holes[i].y for i in g]))
            if ins.all():
                inside.append(gi)
            elif ins.any():
                partial = True
                break
        if partial:
            continue
        loose = [i for i in rel if Eb.contains(shapely.Point(holes[i].x, holes[i].y))]
        if len(inside) + len(loose) < 2 or (len(inside) < 2 and not loose) or not inside and len(loose) < 2:
            continue
        bay_area = 0.0
        for gi in inside:
            fi = owner.get(out_groups[gi][0][0])
            bay_area += faces[fi][0].area if fi is not None else 4.0
        for i in loose:
            fi = owner.get(i)
            bay_area += faces[fi][0].area if fi is not None else 4.0
        if bay_area > 0.6 * E.area:
            continue
        merged = [i for gi in inside for i in out_groups[gi][0]] + loose
        used_groups |= set(inside)
        rel = [i for i in rel if i not in loose]
        out_groups.append((merged, side))
    out_groups = [g for k, g in enumerate(out_groups) if k not in used_groups]
    return out_groups, rel


def _pair_by_drawing(holes, leftovers, drawings, paste):
    """Desenho da serigrafia que encosta em exatamente dois furos livres e fica ENTRE eles:
    resistor montado em pé (círculo sobre um terminal + traço até o outro), capacitor em cápsula
    (furos nas pontas), corpo de diodo/resistor axial desenhado entre os terminais."""
    if not HAS_SHAPELY or not drawings or len(leftovers) < 2:
        return [], leftovers
    PX = _paste_xy(paste)
    free = set(leftovers)
    pairs: list[tuple[list[int], str | None]] = []
    cand_draw = []
    for g, side in drawings:
        minx, miny, maxx, maxy = g.bounds
        sp = max(maxx - minx, maxy - miny)
        if sp < 2.5 or sp > 40:
            continue
        filled = shapely.Polygon(g.exterior) if hasattr(g, "exterior") else g
        cand_draw.append((filled.area, g, filled, side))
    cand_draw.sort(key=lambda t: t[0])
    for _a, g, filled, side in cand_draw:
        minx, miny, maxx, maxy = g.bounds
        near = []
        for i in free:
            h = holes[i]
            if not (minx - 3 <= h.x <= maxx + 3 and miny - 3 <= h.y <= maxy + 3):
                continue
            d = filled.distance(shapely.Point(h.x, h.y))
            if d <= h.diameter / 2 + 2.0:
                near.append((d, i))
        if len(near) < 2 or len(near) > 6:
            continue
        best = None
        fb = filled.buffer(0.5)
        for x in range(len(near)):
            for y in range(x + 1, len(near)):
                (da, a), (db, b) = near[x], near[y]
                ha, hb = holes[a], holes[b]
                dist = math.hypot(ha.x - hb.x, ha.y - hb.y)
                if not (2.0 <= dist <= 30.0) or abs(ha.diameter - hb.diameter) > 0.35:
                    continue
                seg = shapely.LineString([(ha.x, ha.y), (hb.x, hb.y)])
                if not seg.intersects(fb):
                    continue
                if len(PX) and shapely.contains_xy(seg.buffer(1.0), PX[:, 0], PX[:, 1]).any():
                    continue
                if best is None or da + db < best[0]:
                    best = (da + db, a, b)
        if best is None:
            continue
        dmax = max(d for d, i in near if i in (best[1], best[2]))
        if any(d < dmax + 0.8 for d, i in near if i not in (best[1], best[2])):
            continue          # outros furos tão perto quanto: corpo de 4+ terminais (chave táctil)
        pairs.append(([best[1], best[2]], side))
        free -= {best[1], best[2]}
    return pairs, [i for i in leftovers if i in free]


def _open_boxes(drawings, windows_ok: bool = False) -> list[tuple[tuple[float, float, float, float], str]]:
    """Corpos desenhados com contorno ABERTO: um desenho em "U"/caixa com vão (3+ lados) ou um
    par de colchetes "[ ]" frente a frente (ex.: indutor SMD L3, conector de borda com vão)."""
    if not HAS_SHAPELY or not drawings:
        return []
    opened = []
    for g, side in drawings:
        minx, miny, maxx, maxy = g.bounds
        if getattr(g, "interiors", None) and len(g.interiors):
            if not windows_ok:
                continue
            # contorno fechado de verdade fica para silk_faces; janelinhas pequenas dentro do desenho
            # (marcação do pino 1, barra lateral do conector) não fecham o corpo
            big = max(shapely.Polygon(r).area for r in g.interiors)
            if big > 0.25 * (maxx - minx) * (maxy - miny):
                continue
        if max(maxx - minx, maxy - miny) > 60:
            continue
        opened.append((g, side, (minx, miny, maxx, maxy)))
    boxes = []
    for g, side, (minx, miny, maxx, maxy) in opened:
        w, h = maxx - minx, maxy - miny
        if min(w, h) < 3.0:
            continue
        n = 0
        for a, b in (((minx, miny), (maxx, miny)), ((maxx, miny), (maxx, maxy)),
                     ((maxx, maxy), (minx, maxy)), ((minx, maxy), (minx, miny))):
            e = shapely.LineString([a, b])
            if g.intersection(e.buffer(0.3)).area > 0.06 * e.length:
                n += 1
        if n >= 3:
            boxes.append(((minx, miny, maxx, maxy), side))
    # pares de colchetes frente a frente (nas duas orientações)
    for axis in (0, 1):
        o = 1 - axis
        for g, side, bb in opened:
            lo, hi = bb[axis], bb[axis + 2]
            olo, ohi = bb[o], bb[o + 2]
            if ohi - olo < 2.0 or (hi - lo) > 0.6 * (ohi - olo) + 1.0:
                continue                                   # precisa ser alongado no outro eixo
            c = g.centroid.x if axis == 0 else g.centroid.y
            if c > (lo + hi) / 2 + 0.05 * (hi - lo) + 1e-6:
                continue                                   # não abre para o lado +
            best = None
            for g2, side2, bb2 in opened:
                if g2 is g or side2 != side:
                    continue
                lo2, hi2, olo2, ohi2 = bb2[axis], bb2[axis + 2], bb2[o], bb2[o + 2]
                if (hi2 - lo2) > 0.6 * (ohi2 - olo2) + 1.0:
                    continue
                c2 = g2.centroid.x if axis == 0 else g2.centroid.y
                if c2 < (lo2 + hi2) / 2 - 0.05 * (hi2 - lo2) - 1e-6:
                    continue                               # não abre para o lado -
                gap = lo2 - hi
                ov = min(ohi, ohi2) - max(olo, olo2)
                if not (0.3 <= gap <= 20.0) or ov < 0.7 * min(ohi - olo, ohi2 - olo2):
                    continue
                if abs((ohi - olo) - (ohi2 - olo2)) > 0.3 * max(ohi - olo, ohi2 - olo2):
                    continue
                if best is None or gap < best[0]:
                    best = (gap, bb2)
            if best:
                bb2 = best[1]
                boxes.append(((min(bb[0], bb2[0]), min(bb[1], bb2[1]), max(bb[2], bb2[2]), max(bb[3], bb2[3])), side))
    return boxes


def _group_in_open_boxes(holes, leftovers, drawings, paste, grouped: set):
    """Furos livres (2+) dentro de um corpo de contorno aberto, sem outros furos/pads SMD = 1 PTH."""
    if len(leftovers) < 2:
        return [], leftovers
    PX = _paste_xy(paste)
    free = set(leftovers)
    out = []
    for (minx, miny, maxx, maxy), side in sorted(_open_boxes(drawings, windows_ok=True),
                                                 key=lambda b: (b[0][2] - b[0][0]) * (b[0][3] - b[0][1])):
        inner = (minx + 0.2, miny + 0.2, maxx - 0.2, maxy - 0.2)
        ins = [i for i in range(len(holes))
               if inner[0] <= holes[i].x <= inner[2] and inner[1] <= holes[i].y <= inner[3]]
        if len(ins) < 2 or any(i not in free for i in ins) or any(i in grouped for i in ins):
            continue
        if len(PX) and ((PX[:, 0] > inner[0]) & (PX[:, 0] < inner[2]) & (PX[:, 1] > inner[1]) & (PX[:, 1] < inner[3])).any():
            continue
        out.append((ins, side))
        free -= set(ins)
    return out, [i for i in leftovers if i in free]


def _merge_comps(a: Component, b: Component) -> Component:
    bb = (min(a.bbox[0], b.bbox[0]), min(a.bbox[1], b.bbox[1]), max(a.bbox[2], b.bbox[2]), max(a.bbox[3], b.bbox[3]))
    a.bbox = bb
    a.x, a.y = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
    a.terminals += b.terminals
    a.signature = f"SMD-{a.terminals}"
    return a


def _merge_power_tabs(comps: list[Component]) -> list[Component]:
    """DPAK / D2PAK / SOT-223: aba grande (1 pad) + 2 ou 3 terminais pequenos alinhados no eixo da
    aba, logo além de uma das bordas = 1 componente (ex.: regulador VR1)."""
    smd = [c for c in comps if c.kind == "SMD"]
    gone: set[int] = set()
    for a in smd:
        if a.terminals != 1 or id(a) in gone:
            continue
        ax0, ay0, ax1, ay1 = a.bbox
        aw, ah = ax1 - ax0, ay1 - ay0
        if aw * ah < 12.0:
            continue
        for b in smd:
            if b is a or id(b) in gone or b.terminals not in (2, 3):
                continue
            bx0, by0, bx1, by1 = b.bbox
            bw, bh = bx1 - bx0, by1 - by0
            # terminais acima/abaixo da aba (alinhados em x) ou à esquerda/direita (alinhados em y)
            vert = abs((bx0 + bx1) / 2 - (ax0 + ax1) / 2) <= 0.25 * aw and bw <= 1.4 * aw + 1.0 and \
                (0 <= by0 - ay1 <= 3.5 or 0 <= ay0 - by1 <= 3.5) and bh < 0.6 * ah
            hor = abs((by0 + by1) / 2 - (ay0 + ay1) / 2) <= 0.25 * ah and bh <= 1.4 * ah + 1.0 and \
                (0 <= bx0 - ax1 <= 3.5 or 0 <= ax0 - bx1 <= 3.5) and bw < 0.6 * aw
            if vert or hor:
                _merge_comps(a, b)
                gone.add(id(b))
                break
    return [c for c in comps if id(c) not in gone]


def _merge_bracketed_smd(comps: list[Component], drawings) -> list[Component]:
    """Componentes SMD dentro do mesmo corpo de contorno aberto (colchetes "[ ]" frente a frente)
    formam 1 componente (ex.: indutor de 4 pads L3)."""
    boxes = _open_boxes(drawings)
    if not boxes:
        return comps
    gone: set[int] = set()
    for (minx, miny, maxx, maxy), _side in sorted(boxes, key=lambda b: (b[0][2] - b[0][0]) * (b[0][3] - b[0][1])):
        ins = [c for c in comps if c.kind == "SMD" and id(c) not in gone
               and c.bbox[0] >= minx - 0.3 and c.bbox[2] <= maxx + 0.3 and c.bbox[1] >= miny - 0.3 and c.bbox[3] <= maxy + 0.3]
        part = [c for c in comps if c.kind == "SMD" and id(c) not in gone and c not in ins
                and c.bbox[2] > minx and c.bbox[0] < maxx and c.bbox[3] > miny and c.bbox[1] < maxy]
        if len(ins) < 2 or part:
            continue
        # outro desenho (corpo de outro componente) dentro da caixa: não une
        inner = shapely.box(minx + 0.4, miny + 0.4, maxx - 0.4, maxy - 0.4)
        if any(inner.contains(g) for g, _ in drawings):
            continue
        base = ins[0]
        for c in ins[1:]:
            _merge_comps(base, c)
            gone.add(id(c))
    return [c for c in comps if id(c) not in gone]


def _bounds_within(a, b, tol: float = 0.05) -> bool:
    return a[0] >= b[0] - tol and a[1] >= b[1] - tol and a[2] <= b[2] + tol and a[3] <= b[3] + tol


def _single_pin_body(face, h) -> bool:
    """Contorno com UM furo que é corpo de componente (Faston/terminal de 1 pino): retângulo
    alongado bem maior que o furo. Não vale para anel redondo em volta de furo de fixação nem para o
    quadradinho/octógono de um pino."""
    if h.diameter < 0.9 or h.diameter >= 2.5:
        return False
    minx, miny, maxx, maxy = face.bounds
    w, l = sorted((maxx - minx, maxy - miny))
    if l < 2.8 * h.diameter or w < 1.2 * h.diameter:
        return False
    rect = face.area / max(w * l, 1e-9)
    return rect > 0.85 and l / w >= 1.6


def _pth_components(holes, side_of, silk_top, silk_bot, isolated: list | None = None,
                    board_area: float = 0.0, paste: dict | None = None) -> list[Component]:
    """PTH: o contorno da serigrafia define quais furos formam cada componente.

    1. Furos dentro do mesmo contorno fechado (o menor que os contém) = 1 componente.
       Contornos com 1 só furo ou com pads SMD (corpo de componente SMD) não geram PTH:
       os furos ali são vias de passagem / pinos de fixação.
    2. Furos fora de contornos: fileiras de passo padrão (≥ 3 furos) e DIP.
    3. Pares de furos sem contorno: só contam se houver o corpo de um axial na serigrafia entre
       eles; caso contrário são tratados como furos de passagem (não contam).
    """
    if not holes:
        return []
    faces = [(f, "TOP") for f in silk_faces(silk_top, board_area)]
    faces += [(f, "BOT") for f in silk_faces(silk_bot, board_area)]
    paste = paste or {}
    owner: dict[int, int] = {}
    if faces:
        tree = shapely.STRtree([f for f, _ in faces])
        for i, h in enumerate(holes):
            cand = tree.query(shapely.Point(h.x, h.y), predicate="within")
            if len(cand):
                owner[i] = int(min(cand, key=lambda k: faces[int(k)][0].area))
    comps: list[Component] = []
    by_face: dict[int, list[int]] = {}
    for i, f in owner.items():
        by_face.setdefault(f, []).append(i)
    # quadradinho do pino 1 DENTRO do corpo do conector: o furo é do corpo (contorno maior)
    for fi, g in list(by_face.items()):
        if len(g) != 1:
            continue
        f0 = faces[fi][0]
        parents = [k for k in by_face if k != fi and faces[k][1] == faces[fi][1]
                   and faces[k][0].area > f0.area
                   and _bounds_within(f0.bounds, faces[k][0].bounds)]
        if parents:
            k = min(parents, key=lambda k: faces[k][0].area)
            by_face[k].append(g[0])
            owner[g[0]] = k
            del by_face[fi]
    ignored: list[int] = []
    released: list[int] = []
    groups: list[tuple[list[int], str | None]] = []
    for fi, g in by_face.items():
        face, fside = faces[fi]
        smd_inside = 0
        for side_pads in paste.values():
            if side_pads:
                xs = np.array([q.x for q in side_pads])
                ys = np.array([q.y for q in side_pads])
                smd_inside += int(shapely.contains_xy(face, xs, ys).sum())
        if smd_inside >= len(g):
            ignored += g            # contorno de componente SMD: furos são vias/pinos de fixação
        elif len(g) < 2 and _single_pin_body(face, holes[g[0]]):
            groups.append((g, fside))   # terminal único com corpo próprio (Faston, borne de 1 via)
        elif len(g) < 2:
            released.append(g[0])   # contorno de 1 furo (ex.: octógono por pino) -> agrupa por passo
        else:
            groups.append((g, fside))
    groups = _merge_continuous_grids(holes, groups)
    span = max(math.sqrt(board_area), 1.0) if board_area else 1000.0
    drawings = [(g, "TOP") for g in _silk_drawings(silk_top, board_area or 1e9, span * 1.5)]
    drawings += [(g, "BOT") for g in _silk_drawings(silk_bot, board_area or 1e9, span * 1.5)]
    # 1b) corpo externo: contorno grande (transformador, indutor, módulo) com várias "baias" de pinos
    loose_cand = released + [i for i in range(len(holes)) if i not in owner]
    groups, loose_left = _merge_outer_bodies(holes, groups, loose_cand, owner, faces, drawings, paste,
                                             board_area)
    released = [i for i in released if i in loose_left]
    # furos fora de qualquer contorno
    grouped = {i for g, _ in groups for i in g}
    free = [i for i in range(len(holes)) if i not in owner and i not in grouped] + \
        [i for i in released if i not in grouped]
    # 1) fileiras de passo padrão (barras de pinos, DIP) - padrão inequívoco
    leftovers: list[int] = []
    for g in _link_pth_by_pitch(holes, free):
        if len(g) >= 3:
            groups.append((g, None))
        else:
            leftovers += g
    # 2) corpo desenhado ENTRE os terminais (chave táctil, buzzer, relé, LED): furos logo em volta
    #    de um contorno fechado pertencem a ele
    taken: set[int] = set()
    order = sorted(range(len(faces)), key=lambda k: faces[k][0].area)
    for k in order:
        face, fside = faces[k]
        minx, miny, maxx, maxy = face.bounds
        fw, fh = maxx - minx, maxy - miny
        if min(fw, fh) < 2.0 or max(fw, fh) > 40.0 or k in by_face:
            continue
        smd_inside = 0
        for side_pads in paste.values():
            if side_pads:
                smd_inside += int(shapely.contains_xy(face, np.array([q.x for q in side_pads]),
                                                      np.array([q.y for q in side_pads])).sum())
        if smd_inside:
            continue
        m = min(2.0, max(1.0, 0.3 * min(fw, fh)))
        grab = [i for i in leftovers if i not in taken
                and minx - m <= holes[i].x <= maxx + m and miny - m <= holes[i].y <= maxy + m]
        if len(grab) >= 2:
            groups.append((grab, fside))
            taken |= set(grab)
    leftovers = [i for i in leftovers if i not in taken]
    # 2b) desenho que encosta em dois furos e fica entre eles (resistor em pé: círculo + traço;
    #     capacitor em cápsula; corpo de axial entre os terminais) = 1 componente de 2 terminais
    pairs, leftovers = _pair_by_drawing(holes, leftovers, drawings, paste)
    groups += pairs
    # 2c) contorno aberto em forma de caixa (conector na borda, com vão no desenho): furos livres
    #     dentro da caixa = 1 componente
    boxed, leftovers = _group_in_open_boxes(holes, leftovers, drawings, paste, {i for g, _ in groups for i in g})
    groups += boxed
    # 3) axiais: corpo alongado na serigrafia com um furo em cada ponta
    paired: set[int] = set()
    empty_faces = [faces[k] for k in range(len(faces)) if k not in by_face]
    for f, fside in empty_faces:
        lp = np.array(f.exterior.coords)
        d, _, _, _ = _row_info(lp)
        c = np.array([f.centroid.x, f.centroid.y])
        w = float(np.ptp(lp @ np.array([-d[1], d[0]])))
        half = float(np.ptp(lp @ d)) / 2
        if half * 2 > 30 or half * 2 < 2.4 * max(w, 0.1):
            continue
        ends = {1: None, -1: None}
        for i in leftovers:
            if i in paired:
                continue
            o = np.array([holes[i].x, holes[i].y]) - c
            along, perp = float(o @ d), abs(float(o @ np.array([-d[1], d[0]])))
            if perp <= max(1.0, w / 2) and half - 0.5 <= abs(along) <= half + 5.0:
                sg = 1 if along > 0 else -1
                if ends[sg] is None or abs(along) < abs(float((np.array([holes[ends[sg]].x,
                                                                          holes[ends[sg]].y]) - c) @ d)):
                    ends[sg] = i
        a, b = ends[1], ends[-1]
        if a is not None and b is not None and abs(holes[a].diameter - holes[b].diameter) <= 0.06:
            groups.append(([a, b], fside))
            paired |= {a, b}
    # 4) sem contorno: 4 furos iguais formando retângulo de 3 a 13 mm (chave táctil 6x6 / 12x12)
    used: set[int] = set()
    L = sorted([i for i in leftovers if i not in paired], key=lambda i: (round(holes[i].y, 2), holes[i].x))
    for a in L:
        if a in used:
            continue
        ha = holes[a]
        for b in L:
            hb = holes[b]
            if b in used or b == a or abs(hb.y - ha.y) > 0.05 or not (3.0 <= hb.x - ha.x <= 13.0):
                continue
            if abs(hb.diameter - ha.diameter) > 0.06:
                continue
            found = None
            for c_ in L:
                hc = holes[c_]
                if c_ in used or c_ in (a, b) or abs(hc.x - ha.x) > 0.05 or not (3.0 <= hc.y - ha.y <= 13.0):
                    continue
                for d_ in L:
                    hd = holes[d_]
                    if d_ in used or d_ in (a, b, c_):
                        continue
                    if abs(hd.x - hb.x) <= 0.05 and abs(hd.y - hc.y) <= 0.05 and abs(hd.diameter - ha.diameter) <= 0.06:
                        found = (c_, d_)
                        break
                if found:
                    break
            if found:
                groups.append(([a, b, *found], None))
                used |= {a, b, *found}
                break
    leftovers = [i for i in leftovers if i not in used]
    ignored += [i for i in leftovers if i not in paired]
    dens = {"TOP": _silk_segments(silk_top), "BOT": _silk_segments(silk_bot)}
    all_paste = [q for side_pads in paste.values() for q in (side_pads or [])]
    PX = np.array([(q.x, q.y) for q in all_paste]) if all_paste else np.zeros((0, 2))
    kept: list[tuple[list[int], str | None]] = []
    has_silk = bool(len(dens["TOP"]) or len(dens["BOT"]))
    for g, fside in groups:
        hs = [holes[i] for i in g]
        bb = _bbox([(h.x, h.y, h.diameter * 1.9, h.diameter * 1.9) for h in hs])
        # pads SMD entre os furos: vias térmicas / de escape de um componente SMD
        if len(PX):
            inside = ((PX[:, 0] > bb[0] - 0.3) & (PX[:, 0] < bb[2] + 0.3)
                      & (PX[:, 1] > bb[1] - 0.3) & (PX[:, 1] < bb[3] + 0.3)).sum()
            if inside and (fside is None or max(h.diameter for h in hs) <= 0.6):
                ignored += g
                continue
        if fside is None and has_silk:
            # sem contorno próprio: componente só existe se houver corpo desenhado na serigrafia
            box = (bb[0] - 1.5, bb[1] - 1.5, bb[2] + 1.5, bb[3] + 1.5)
            per = 2 * ((bb[2] - bb[0]) + (bb[3] - bb[1]))
            lt, lb = _silk_len(dens["TOP"], box), _silk_len(dens["BOT"], box)
            if max(lt, lb) < max(2.0, 0.4 * per):
                ignored += g
                continue
        kept.append((g, fside))
    for g, fside in kept:
        hs = [holes[i] for i in g]
        bb = _bbox([(h.x, h.y, h.diameter * 1.9, h.diameter * 1.9) for h in hs])
        cx, cy = (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2
        P = np.array([(h.x, h.y) for h in hs])
        _, length, pitch, _ = _row_info(P)
        silk_side = fside
        if silk_side is None:   # sem contorno: lado com mais serigrafia em volta do componente
            box = (bb[0] - 2.0, bb[1] - 2.0, bb[2] + 2.0, bb[3] + 2.0)
            lt, lb = _silk_len(dens["TOP"], box), _silk_len(dens["BOT"], box)
            if lb > 1.5 * lt and lb > 1.0:
                silk_side = "BOT"
            elif lt > 1.5 * lb and lt > 1.0:
                silk_side = "TOP"
        side = side_of(cx, cy, silk_side)
        sig = f"PTH-{len(g)}-{round(hs[0].diameter, 1)}-{round(pitch, 1)}"
        comps.append(Component("PTH", side, cx, cy, bb, len(g), signature=sig,
                               holes=tuple((round(h.x, 4), round(h.y, 4)) for h in hs)))
    if isolated is not None:
        used = {i for g, _ in kept for i in g}
        isolated.clear()
        isolated += [h for i, h in enumerate(holes) if i not in used]
    return comps


_RE_THT = re.compile(r"(^|[^a-z])(dip|pdip|to-?92|to-?220|to-?247|to-?3p|axial|radial|tht|pth|"
                     r"pinheader|pin_header|pin-header|hdr|header|terminal|borne|relay|rele|cp_radial|"
                     r"c_disc|sip|jack|banana|trimpot|potentiometer|hc-?49u?\b|_th\b|-th\b)", re.I)
_RE_SMD = re.compile(r"(0201|0402|0603|0805|1206|1210|1812|2010|2512|sot|soic|so-?\d|ssop|tssop|msop|"
                     r"qfn|qfp|lqfp|tqfp|dfn|bga|lga|sod|\bsma\b|\bsmb\b|\bsmc\b|melf|smd|smt|plcc|dpak|"
                     r"d2pak|d2pack|d-?pack|powerpak|son\b|wson|vson|uson|tant|case_[a-e]\b)", re.I)


def _paste_pair_at(p: Placement, pads: list, tol: float = 0.15, reach: float = 12.0) -> bool:
    """Há pasta de solda no footprint: um pad sobre o centro ou um PAR SIMÉTRICO de pads de mesmo
    tamanho em volta dele (o centro do footprint fica no meio dos terminais)."""
    near = [q for q in pads if math.hypot(q.x - p.x, q.y - p.y) <= reach]
    for q in near:
        if abs(q.x - p.x) <= q.w / 2 and abs(q.y - p.y) <= q.h / 2 and max(q.w, q.h) <= 12:
            return True
    for a in near:
        mx, my = 2 * p.x - a.x, 2 * p.y - a.y
        for b in near:
            if b is a or math.hypot(b.x - mx, b.y - my) > tol:
                continue
            if abs(a.w - b.w) <= 0.12 and abs(a.h - b.h) <= 0.12:
                return True
    return False


def drop_colocated(placements: list[Placement], tol: float = 1.0) -> tuple[list[Placement], list[str]]:
    """Footprints alternativos no MESMO lugar e lado (ex.: D124 duas vezes no centroide, D130 SMD sob o
    D14 PTH): só um é montado. Fica o primeiro; os outros voltam como "alternativo"."""
    kept: list[Placement] = []
    alt: list[str] = []
    for p in placements:
        q = next((k for k in kept if k.side == p.side and abs(k.x - p.x) <= tol and abs(k.y - p.y) <= tol), None)
        if q is not None:
            alt.append(f"{p.designator} ({p.footprint}, no lugar de {q.designator})")
            continue
        kept.append(p)
    return kept, alt


def _geo_kind(p: Placement, paste_pads: dict, HP) -> str:
    """Tecnologia pelo footprint e pelo Gerber. A pasta de solda manda: se a camada Paste tem os pads
    do footprint (par simétrico em volta do centro), o componente é SMD, mesmo que o nome do footprint
    diga PTH (footprint duplo SMD/PTH, ex.: "CAPACITOR_CASE_F_E_PTH", "resistor..._sw2" com furos
    para a versão PTH)."""
    fp = f"{p.footprint} {p.value}"
    if _paste_pair_at(p, paste_pads.get(p.side, [])):
        return "SMD"
    if _RE_THT.search(p.footprint or ""):
        return "PTH"
    if _RE_SMD.search(fp):
        return "SMD"
    pads = paste_pads.get(p.side, [])
    d_pad = min((math.hypot(q.x - p.x, q.y - p.y) for q in pads), default=math.inf)
    d_hole = float(np.min(np.hypot(HP[:, 0] - p.x, HP[:, 1] - p.y))) if len(HP) else math.inf
    return "PTH" if d_hole < d_pad and d_hole < 15 else "SMD"


_RE_2T = re.compile(r"(0201|0402|0603|0805|1206|1210|1812|2010|2512|2312|3216|2012|4030|led|sod|case_?[a-e]\b|"
                    r"do-?214|sma\b|smb\b|smc\b|melf|^c[cr]\d|resistor|capacitor|capc|indutor|inductor)", re.I)


def _smd_pads_by_symmetry(placements, idx: list[int], pads: list) -> dict[int, list[int]]:
    """Pads SMD de cada posição do centroide.

    O centro do footprint (centroide) fica no meio dos pads: os pads vêm em PARES SIMÉTRICOS em relação
    a ele (2 pads de um passivo, as duas fileiras de um SOIC, os 4 lados de um QFP), com o mesmo tamanho.
    Os pares são distribuídos do mais curto para o mais longo, cada pad uma vez só: assim um resistor
    numa fileira de resistores iguais não pega o pad do vizinho, e um CI não perde pinos para o capacitor
    ao lado. Pads que sobram (SOT-23, aba de DPAK, LED com pad único) vão para o centro mais próximo
    (até 12 mm) que ainda esteja próximo do corpo já formado (até 8 mm)."""
    out: dict[int, list[int]] = {i: [] for i in idx}
    if not pads or not idx:
        return out
    P = np.array([(q.x, q.y) for q in pads])
    S = np.array([(max(q.w, q.h), min(q.w, q.h)) for q in pads])
    WH = np.array([(q.w, q.h) for q in pads])      # par simétrico (rotação de 180°) tem o MESMO w × h
    cands = []
    for i in idx:
        c = placements[i]
        d = np.hypot(P[:, 0] - c.x, P[:, 1] - c.y)
        near = np.where(d <= 16.0)[0]
        if not len(near):
            continue
        for a in near:
            mx, my = 2 * c.x - P[a, 0], 2 * c.y - P[a, 1]
            dd = np.hypot(P[near, 0] - mx, P[near, 1] - my)
            k = int(np.argmin(dd))
            b = int(near[k])
            if b <= a or dd[k] > 0.15:
                continue
            if abs(WH[a, 0] - WH[b, 0]) > 0.12 or abs(WH[a, 1] - WH[b, 1]) > 0.12:
                continue
            cands.append((float(d[a]), i, int(a), b))
    cands.sort()
    owner = {}
    def edge_gap(a, mine):
        return float(np.min(np.hypot(P[mine, 0] - P[a, 0], P[mine, 1] - P[a, 1]) - S[mine, 0] / 2 - S[a, 0] / 2))

    for _dist, i, a, b in cands:
        if a in owner or b in owner:
            continue
        # depois do 1º par, só pares encostados no que já é do componente (fileiras de um CI);
        # um par "simétrico por coincidência" formado pelos pads de dois vizinhos fica de fora
        if out[i] and min(edge_gap(a, out[i]), edge_gap(b, out[i])) > 2.0:
            continue
        owner[a] = owner[b] = i
        out[i] += [a, b]
    # sobras: centro mais próximo ainda "aberto" (passivo/LED/diodo de 2 terminais que já tem o par
    # está completo e não recebe pad de sobra, que costuma ser de footprint alternativo ou do CI ao lado)
    def closed(i):
        fp = f"{placements[i].footprint} {getattr(placements[i], 'value', '')}"
        return len(out[i]) >= 2 and bool(_RE_2T.search(fp))
    C = np.array([(placements[i].x, placements[i].y) for i in idx])
    shut = np.array([closed(i) for i in idx])
    # do pad mais perto de um centro para o mais longe: os pinos do próprio componente entram antes de
    # um pad solto mais distante (ex.: pad de footprint alternativo sob um diodo PTH), que então fica
    # longe do corpo já formado e é recusado
    rest = [a for a in range(len(pads)) if a not in owner]
    rest.sort(key=lambda a: float(np.min(np.where(shut, np.inf, np.hypot(C[:, 0] - P[a, 0], C[:, 1] - P[a, 1])))))
    for a in rest:
        d = np.hypot(C[:, 0] - P[a, 0], C[:, 1] - P[a, 1])
        d = np.where(shut, np.inf, d)
        k = int(np.argmin(d))
        if d[k] > 12.0:
            continue
        i = idx[k]
        mine = out[i]
        if mine:
            # distância de borda a borda até o corpo já formado (aba grande de D2PAK fica "longe" de centro)
            gap = float(np.min(np.hypot(P[mine, 0] - P[a, 0], P[mine, 1] - P[a, 1])
                               - S[mine, 0] / 2 - S[a, 0] / 2))
            if gap > 4.0:
                continue
        owner[a] = i
        out[i].append(a)
    return out


def _from_pnp(placements: list[Placement], paste_pads: dict, pth_holes, kinds_in: list | None = None) -> list[Component]:
    comps: list[Component] = []
    HP = np.array([(h.x, h.y) for h in pth_holes]).reshape(-1, 2)
    kinds = []
    for p in ([] if kinds_in is not None else placements):
        kind = _geo_kind(p, paste_pads, HP)
        kinds.append(kind)
    if kinds_in is not None:
        kinds = list(kinds_in)
    # terminais: cada pad/furo é atribuído ao componente mais próximo do mesmo tipo/lado
    term = [0] * len(placements)
    hole_xy: list[list] = [[] for _ in placements]
    boxes = [[p.x - 0.5, p.y - 0.5, p.x + 0.5, p.y + 0.5] for p in placements]

    def assign(points, cand, limit, keep=False):
        if not cand:
            return
        C = np.array([(placements[i].x, placements[i].y) for i in cand])
        for (x, y, w, h) in points:
            d = np.hypot(C[:, 0] - x, C[:, 1] - y)
            k = int(np.argmin(d))
            if d[k] <= limit:
                i = cand[k]
                term[i] += 1
                if keep:
                    hole_xy[i].append((round(x, 4), round(y, 4)))
                b = boxes[i]
                b[0], b[1] = min(b[0], x - w / 2), min(b[1], y - h / 2)
                b[2], b[3] = max(b[2], x + w / 2), max(b[3], y + h / 2)

    for side in ("TOP", "BOT"):
        cand = [i for i, p in enumerate(placements) if kinds[i] == "SMD" and p.side == side]
        pads_s = paste_pads.get(side, [])
        for i, owned in _smd_pads_by_symmetry(placements, cand, pads_s).items():
            if not owned:
                continue
            term[i] = len(owned)
            b = boxes[i]
            for a in owned:
                q = pads_s[a]
                b[0], b[1] = min(b[0], q.x - q.w / 2), min(b[1], q.y - q.h / 2)
                b[2], b[3] = max(b[2], q.x + q.w / 2), max(b[3], q.y + q.h / 2)
    cand = [i for i in range(len(placements)) if kinds[i] == "PTH"]
    assign([(h.x, h.y, h.diameter * 1.9, h.diameter * 1.9) for h in pth_holes], cand, 40.0,
           keep=kinds_in is not None)
    for i, p in enumerate(placements):
        t = term[i] or 2
        sig = f"{p.value}|{p.footprint}" if (p.value or p.footprint) else f"{kinds[i]}-{t}"
        comps.append(Component(kinds[i], p.side, p.x, p.y, tuple(boxes[i]), t, p.designator, p.footprint,
                               p.value, sig, holes=tuple(hole_xy[i])))
    return comps


def _mark_dual(res: "ComponentCount") -> None:
    """Footprint com pads SMD e furos PTH no mesmo lugar (ex.: chave/conector que aceita as duas
    montagens): é contado como SMD e como PTH e sinalizado ao orçamentista."""
    smd = [c for c in res.components if c.kind == "SMD"]
    pth = [c for c in res.components if c.kind == "PTH"]
    found = []
    for a in smd:
        for b in pth:
            if a.side != b.side:
                continue
            ix = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
            iy = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
            if ix <= 0 or iy <= 0:
                continue
            small = min((a.bbox[2] - a.bbox[0]) * (a.bbox[3] - a.bbox[1]),
                        (b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1]))
            if ix * iy >= 0.3 * max(small, 1e-6):
                a.dual = b.dual = True
                found.append(a)
    if found:
        where = ", ".join(f"{c.side} ({c.x:.0f}; {c.y:.0f} mm)" for c in found[:6])
        res.warnings.append(
            f"{len(found)} componente(s) com pads SMD e furos PTH no mesmo footprint (duas opções de "
            f"montagem): contado(s) como SMD e como PTH — confirme com o cliente. Posição: {where}.")


def count_components(board, pth_top: bool | None = None, pth_bot: bool | None = None) -> ComponentCount:
    """Conta componentes SMD (por lado) e PTH. ``board.holes`` já deve estar resolvido.

    Lado de montagem PTH: ``pth_top``/``pth_bot`` = ``None`` -> AUTOMÁTICO pela serigrafia do
    footprint (contorno/desenho no .GTO = TOP, no .GBO = BOT). Com valores booleanos (checkboxes
    confirmados pelo orçamentista), componentes detectados num lado desmarcado vão para o lado marcado.
    """
    paste = {"TOP": _pads(board.paste_top), "BOT": _pads(board.paste_bot)}
    pth_holes = [h for h in board.holes if h.plated and not h.is_via]
    res = ComponentCount()
    placements = getattr(board, "placements", [])
    if placements:
        placements, _alt = drop_colocated(placements)
        res.components = _from_pnp(placements, paste, pth_holes)
        res.exact = True
        res.source = "Pick & Place (" + ", ".join(getattr(board, "pnp_names", [])) + ")"
        res.excluded = list(getattr(board, "pnp_excluded", []))
        if pth_top is not None or pth_bot is not None:   # lado confirmado manualmente
            for c in res.components:
                if c.kind == "PTH":
                    if c.side == "BOT" and not pth_bot and pth_top:
                        c.side = "TOP"
                    elif c.side == "TOP" and not pth_top and pth_bot:
                        c.side = "BOT"
        return res

    res.source = "Estimativa geométrica (pads Paste + furos PTH + contornos da serigrafia)"
    nfid = 0
    for side, mask in (("TOP", getattr(board, "mask_top", None)), ("BOT", getattr(board, "mask_bot", None))):
        paste[side], k = _fiducials(paste[side], mask)
        nfid += k
    if nfid:
        res.warnings.append(f"{nfid} fiducial(is) na camada de pasta (pad redondo isolado com máscara "
                            "ampliada) não contado(s) como componente.")
    for side, silk in (("TOP", board.silk_top), ("BOT", board.silk_bot)):
        copper = board.copper_top if side == "TOP" else board.copper_bot
        sc = _smd_components(paste[side], side, silk, board.width * board.height,
                             max(board.width, board.height), copper)
        drw = [(g, side) for g in _silk_drawings(silk, board.width * board.height, max(board.width, board.height))]
        sc = _merge_power_tabs(sc)
        sc = _merge_connector_anchors(sc)
        sc = _merge_bracketed_smd(sc, drw)
        res.components += sc

    auto = pth_top is None and pth_bot is None
    allow_top = True if auto else bool(pth_top)
    allow_bot = True if auto else bool(pth_bot)

    def side_of(x, y, silk_side=None):
        side = silk_side or "TOP"
        if auto:
            return side
        if side == "BOT" and not allow_bot and allow_top:
            return "TOP"
        if side == "TOP" and not allow_top and allow_bot:
            return "BOT"
        return side

    if allow_top or allow_bot:
        isolated: list = []
        res.components += _pth_components(pth_holes, side_of, board.silk_top, board.silk_bot, isolated,
                                          board.width * board.height, paste)
        if isolated:
            big = sum(1 for h in isolated if h.diameter >= 2.5)
            res.warnings.append(
                f"{len(isolated)} furo(s) PTH sem componente (vias de passagem, fixação ou pontos de teste) "
                "não contado(s)" + (f", {big} com Ø ≥ 2,5 mm" if big else "")
                + ": confira no desenho de montagem.")
    _mark_dual(res)
    if not HAS_SHAPELY:
        res.warnings.append("Biblioteca 'shapely' não instalada: contornos da serigrafia não usados na "
                            "contagem PTH. Execute: pip install -r requirements.txt")
    if res.components:
        res.warnings.append("Contagem de componentes ESTIMADA pela geometria. Para contagem exata, "
                            "inclua o arquivo Pick & Place (centroide) do cliente.")
    return res
