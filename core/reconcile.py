"""Contagem de componentes cruzando BOM + centroide (Pick & Place) + Gerber (pads, furos e serigrafia).

Regras (quando há BOM com designadores e centroide):
* Cada designador do centroide é procurado na BOM. A TECNOLOGIA vem da BOM (SMD/PTH escrito pelo
  cliente/engenharia); a POSIÇÃO e o LADO vêm do centroide.
* Designador do centroide que não está na BOM = não montado (DNP / variante) — listado, não contado.
  (Só quando a BOM cobre bem a placa; com BOM parcial, vale a classificação pelo footprint.)
* Mesmo designador duas vezes no centroide (footprint duplo, ex.: D124 SMD + D124 PTH): fica o
  footprint compatível com a tecnologia da BOM; o outro é "footprint alternativo".
* Mesmo designador em duas linhas da BOM com tecnologias diferentes (ex.: N2 relé e N2 LED): cada
  posição do centroide fica com a linha compatível com o seu footprint.
* Designador da BOM sem posição no centroide: conta (pela BOM) e é listado para conferência.
* Linha da BOM sem designadores ("CONF. LISTA"): conta pela quantidade.
* Conferência com o Gerber: PTH da BOM sem furo metalizado por perto, ou SMD sem pad de pasta por
  perto, vira aviso (a BOM ou o centroide pode estar desatualizado).
"""
from __future__ import annotations

import math
import re

import numpy as np

from core.bom import TECH_PTH, TECH_SMD, Bom
from core.bom_protheus import norm_des
from core.components import Component, ComponentCount, _from_pnp, _geo_kind, _pads

MIN_COVERAGE = 0.6        # fração do centroide coberta pela BOM para tratar "fora da BOM" como não montado


def _lst(xs, n=12) -> str:
    xs = list(xs)
    return ", ".join(xs[:n]) + (f" e mais {len(xs) - n}" if len(xs) > n else "")


def _close(a: str, b: str) -> bool:
    """Diferença de uma letra (inserida, removida ou trocada) com o mesmo número."""
    if a == b or abs(len(a) - len(b)) > 1 or re.sub(r"\D", "", a) != re.sub(r"\D", "", b) or \
            not re.sub(r"\D", "", a):
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    s, t = (a, b) if len(a) < len(b) else (b, a)
    return any(t[:i] + t[i + 1:] == s for i in range(len(t)))


def bom_designator_map(bom: Bom) -> dict[str, list]:
    m: dict[str, list] = {}
    for ln in bom.lines:
        if ln.tech not in (TECH_SMD, TECH_PTH):
            continue
        for d in ln.designators:
            m.setdefault(norm_des(d), []).append(ln)
    return m


PIN_MIN_D = 0.8          # furo de terminal típico; furos menores dentro do corpo são vias de potência


def _pin_filter(holes: list) -> list:
    """Dentro de um mesmo componente, furos bem menores que os terminais são vias (ex.: 0,76 mm de
    via de potência dentro do corpo de um relé com pinos de 1,8 mm)."""
    if not holes:
        return holes
    big = [h for h in holes if h.diameter >= PIN_MIN_D - 1e-6]
    return big if big else holes


def _main_group(c, holes: list) -> list:
    """Corpo com furos de dois diâmetros em lugares diferentes (ex.: C166 + furos de 1,0 mm de outra
    peça sem designador dentro do mesmo contorno): fica o grupo cujo centro está mais perto do
    centroide; furos de mesmo diâmetro espalhados pelo corpo (relés, conectores) não mudam."""
    groups: dict[float, list] = {}
    for h in holes:
        groups.setdefault(round(h.diameter, 1), []).append(h)
    if len(groups) < 2:
        return holes

    def dist(g):
        return math.hypot(sum(h.x for h in g) / len(g) - c.x, sum(h.y for h in g) / len(g) - c.y)
    best = min(groups.values(), key=dist)
    others = [g for g in groups.values() if g is not best]
    if all(dist(g) > dist(best) + 3.0 for g in others):
        return best
    return holes


def _assign_pth_by_faces(board, pth, pth_holes) -> bool:
    """Furos de cada PTH pelo CORPO DESENHADO NA SERIGRAFIA (como na placa):
    1. o menor contorno fechado da serigrafia que contém o centro do componente (centroide) é o corpo;
       os furos dentro dele são os terminais (corpos menores primeiro, para não "roubar" do vizinho);
    2. corpo sem furo dentro (resistor/diodo axial: furos nas pontas, fora do corpo): furos a até 4,5 mm
       do contorno, do lado de fora, que não estão no corpo de outro componente;
    3. sem corpo fechado: furos mais próximos deste centro do que de qualquer outro PTH (até 10 mm).
    Furos pequenos dentro do corpo (vias) são descartados quando há furos de terminal maiores.
    Retorna False quando não há serigrafia (o chamador usa o método antigo)."""
    from core.components import HAS_SHAPELY, silk_faces
    if not HAS_SHAPELY:
        return False
    from shapely import Point
    x0, y0, x1, y1 = board.bbox
    area = (x1 - x0) * (y1 - y0)
    faces = {"TOP": silk_faces(board.silk_top, area), "BOT": silk_faces(board.silk_bot, area)}
    if not faces["TOP"] and not faces["BOT"]:
        return False
    holes = [h for h in pth_holes if h.diameter >= 0.6 - 1e-6]
    key = lambda h: (round(h.x, 4), round(h.y, 4))  # noqa: E731
    pts = [Point(h.x, h.y) for h in holes]
    claimed: dict = {}
    body: dict[int, object] = {}
    for i, c in enumerate(pth):
        fs = faces.get(c.side) or faces["TOP"] or faces["BOT"]
        pc = Point(c.x, c.y)
        cont = sorted((f for f in fs if f.area < 4000 and f.contains(pc)), key=lambda f: f.area)
        with_holes = [f for f in cont if any(f.contains(q) for q in pts)]
        if with_holes and (not cont or with_holes[0].area <= cont[0].area * 6):
            body[i] = with_holes[0]
        elif cont:
            body[i] = cont[0]
    found: dict[int, list] = {i: [] for i in range(len(pth))}

    def symmetric(c, cand, maxr):
        """Pares de furos simétricos em relação ao centro (o centroide fica no meio dos terminais:
        axiais, barras de pinos, conectores)."""
        cand = [h for h in cand if math.hypot(h.x - c.x, h.y - c.y) <= maxr]
        out, seen = [], set()
        for a in cand:
            if key(a) in seen:
                continue
            for b2 in cand:
                if b2 is a or key(b2) in seen:
                    continue
                if abs(a.x + b2.x - 2 * c.x) < 0.35 and abs(a.y + b2.y - 2 * c.y) < 0.35 and \
                        abs(a.diameter - b2.diameter) < 0.06:
                    out += [a, b2]
                    seen.update({key(a), key(b2)})
                    break
        return out
    # 1) furos dentro do corpo
    for i in sorted(body, key=lambda k: body[k].area):
        f = body[i]
        for h, q in zip(holes, pts):
            if key(h) not in claimed and f.contains(q):
                found[i].append(h)
        found[i] = _pin_filter(found[i])
        pth[i].holes_in_body = len(found[i])
        for h in found[i]:
            claimed[key(h)] = i
    # corpos de todos os PTH (um furo dentro do corpo de outro não é terminal "de fora")
    bodies = list(body.items())
    # 2) corpo sem furo: terminais logo fora do contorno (axiais)
    for i, f in sorted(body.items(), key=lambda kv: kv[1].area):
        if found[i]:
            continue
        free = [h for h, q in zip(holes, pts) if key(h) not in claimed
                and not any(j != i and g.contains(q) for j, g in bodies)]
        near = symmetric(pth[i], free, 25.0) or \
            [h for h in free if f.exterior.distance(Point(h.x, h.y)) <= 4.5]
        found[i] = _pin_filter(near)
        for h in found[i]:
            claimed[key(h)] = i
    # 3) sem corpo: furo mais próximo deste centro que de outro PTH
    C = np.array([(c.x, c.y) for c in pth])
    for i, c in enumerate(pth):
        if i in body or found[i]:
            continue
        free = [h for h, q in zip(holes, pts) if key(h) not in claimed
                and not any(g.contains(q) for _j, g in bodies)]
        near = symmetric(c, free, 40.0)
        if not near:
            for h in free:
                d = np.hypot(C[:, 0] - h.x, C[:, 1] - h.y)
                if int(np.argmin(d)) == i and d[i] <= 10.0:
                    near.append(h)
        found[i] = _pin_filter(near)
        for h in found[i]:
            claimed[key(h)] = i
    for i, c in enumerate(pth):
        hs = _main_group(c, found[i])
        c.holes = tuple(key(h) for h in hs)
        c.terminals = len(hs) or c.terminals
        xs, ys = [], []
        if i in body:
            bx0, by0, bx1, by1 = body[i].bounds
            xs += [bx0, bx1]
            ys += [by0, by1]
        for h in hs:
            r = h.diameter * 0.95
            xs += [h.x - r, h.x + r]
            ys += [h.y - r, h.y + r]
        if xs:
            c.bbox = (min(xs), min(ys), max(xs), max(ys))
        else:
            c.bbox = (c.x - 1.5, c.y - 1.5, c.x + 1.5, c.y + 1.5)
    return True


def _assign_pth_holes(board, comps, pth_holes) -> None:
    """Furos de cada PTH: grupos de furos que a serigrafia/geometria reconhece como corpo de componente
    (mesma regra da estimativa sem centroide) são entregues ao PTH da BOM que está dentro do grupo;
    furos soltos (vias/passagem) não viram terminal. PTH sem grupo: furos a até 8 mm do centro."""
    from core.components import count_components
    pth = [c for c in comps if c.kind == "PTH"]
    if not pth:
        return
    if _assign_pth_by_faces(board, pth, pth_holes):
        return
    saved = getattr(board, "placements", [])
    try:
        board.placements = []
        geo = [g for g in count_components(board).components if g.kind == "PTH" and g.holes]
    finally:
        board.placements = saved
    for c in pth:
        c.holes = ()
    C = np.array([(c.x, c.y) for c in pth])
    for g in geo:
        x0, y0, x1, y1 = g.bbox
        inside = [i for i, c in enumerate(pth) if x0 - 3 <= c.x <= x1 + 3 and y0 - 3 <= c.y <= y1 + 3]
        if inside:
            gx, gy = (x0 + x1) / 2, (y0 + y1) / 2
            i = min(inside, key=lambda k: math.hypot(pth[k].x - gx, pth[k].y - gy))
        else:
            d = np.hypot(C[:, 0] - g.x, C[:, 1] - g.y)
            i = int(np.argmin(d))
            if d[i] > 15.0:
                continue
        pth[i].holes = tuple(pth[i].holes) + tuple(g.holes)
    used = {xy for c in pth for xy in c.holes}
    for c in pth:
        if not c.holes:
            near = [(round(h.x, 4), round(h.y, 4)) for h in pth_holes
                    if (round(h.x, 4), round(h.y, 4)) not in used and math.hypot(h.x - c.x, h.y - c.y) <= 8.0]
            c.holes = tuple(near)
            used.update(near)
        if c.holes:
            xs = [x for x, _ in c.holes] + [c.bbox[0], c.bbox[2]]
            ys = [y for _, y in c.holes] + [c.bbox[1], c.bbox[3]]
            c.bbox = (min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1)
            c.terminals = len(c.holes)


def count_with_bom(board, bom: Bom, pth_top=None, pth_bot=None) -> ComponentCount | None:
    placements = list(getattr(board, "placements", []) or [])
    if not placements or bom is None:
        return None
    dmap = bom_designator_map(bom)
    if not dmap:
        return None
    paste = {"TOP": _pads(board.paste_top), "BOT": _pads(board.paste_bot)}
    pth_holes = [h for h in board.holes if h.plated and not h.is_via]
    HP = np.array([(h.x, h.y) for h in pth_holes]).reshape(-1, 2)
    pkeys = [norm_des(p.designator) for p in placements]
    # designador digitado errado na BOM (ex.: "CBP8" para BP8): casa com a posição livre mais parecida
    typos = []
    alias: dict[str, str] = {}
    pset = set(pkeys)
    for bk in [k for k in list(dmap) if k not in pset]:
        cands = [pk for pk in pset if pk not in dmap and _close(bk, pk)]
        if len(cands) == 1:
            dmap[cands[0]] = dmap.pop(bk)
            alias[bk] = cands[0]
            typos.append(f"{bk} → {cands[0]}")
    covered = sum(1 for k in pkeys if k in dmap) / max(len(pkeys), 1)
    strict = covered >= MIN_COVERAGE

    keep, kinds, srcs = [], [], []
    not_in_bom, alternates = [], []
    extra: list = []
    extra_geo: list = []
    used: dict[str, list] = {}                # designador -> linhas já usadas
    # 1ª passada: designadores únicos; 2ª: repetidos (decide pelo footprint)
    order = sorted(range(len(placements)), key=lambda i: pkeys.count(pkeys[i]) > 1)
    for i in order:
        p, k = placements[i], pkeys[i]
        lines = dmap.get(k)
        geo = _geo_kind(p, paste, HP)
        if not lines:
            if strict:
                if k not in used:
                    extra.append(p)
                    extra_geo.append(geo)          # PTH fora da estrutura: conta se tiver corpo + furos próprios
                else:
                    not_in_bom.append(p.designator)
                continue
            keep.append(p), kinds.append(geo), srcs.append("footprint (fora da BOM)")
            continue
        free = [ln for ln in lines if ln not in used.get(k, [])]
        if not free:
            alternates.append(f"{p.designator} ({p.footprint})")
            continue
        match = [ln for ln in free if ln.tech == geo] or free
        ln = match[0]
        if len(lines) == 1 and pkeys.count(k) > 1:
            # D124 duas vezes no centroide e uma vez na BOM: fica o footprint da tecnologia da BOM
            others = [j for j in range(len(placements)) if pkeys[j] == k and j != i]
            if geo != ln.tech and any(_geo_kind(placements[j], paste, HP) == ln.tech for j in others):
                alternates.append(f"{p.designator} ({p.footprint})")
                continue
        used.setdefault(k, []).append(ln)
        keep.append(p), kinds.append(ln.tech), srcs.append(f"{ln.vri_code or ln.part_number} {ln.description}".strip())

    # Posições do centroide que não estão na estrutura: a estrutura do Protheus nem sempre tem tudo o
    # que é montado. Contam como montadas (pelo footprint), listadas para incluir na estrutura:
    # * PTH: se o corpo na serigrafia tiver furos de terminal próprios;
    # * SMD: se houver pads de pasta no lugar;
    # * footprint alternativo no MESMO lugar de um componente contado (ex.: D130 SMD sob o D14 PTH)
    #   não conta (só um dos dois é montado).
    # fora da BOM: footprints alternativos no mesmo lugar (D124 repetido, D130 sob o D14) contam uma vez
    fb = [j for j, src in enumerate(srcs) if src == "footprint (fora da BOM)"]
    if fb:
        drop = set()
        for j in fb:
            p = keep[j]
            q = next((keep[i] for i in range(len(keep)) if i != j and i not in drop and keep[i].side == p.side
                      and abs(keep[i].x - p.x) <= 1.0 and abs(keep[i].y - p.y) <= 1.0
                      and (srcs[i] != "footprint (fora da BOM)" or i < j)), None)
            if q is not None:
                drop.add(j)
                alternates.append(f"{p.designator} ({p.footprint}, no lugar de {q.designator})")
        if drop:
            keep = [x for i, x in enumerate(keep) if i not in drop]
            kinds = [x for i, x in enumerate(kinds) if i not in drop]
            srcs = [x for i, x in enumerate(srcs) if i not in drop]
    base = _from_pnp(keep, paste, pth_holes, kinds)
    extra_c = _from_pnp(extra, paste, pth_holes, [TECH_PTH] * len(extra)) if extra else []
    _assign_pth_holes(board, base + extra_c, pth_holes)
    pth_ok, smd_try = [], []
    for c, g, p in zip(extra_c, extra_geo, extra):
        bx = c.bbox
        crowded = sum(1 for q in placements if q.designator != c.designator
                      and bx[0] <= q.x <= bx[2] and bx[1] <= q.y <= bx[3])
        if len(c.holes) >= 2 and (g == TECH_PTH or (getattr(c, "holes_in_body", 0) >= 2 and crowded <= 1)):
            pth_ok.append(p)
        else:
            smd_try.append(p)
    taken = [(q.x, q.y) for q in keep + pth_ok]
    smd_ok = []
    for p in smd_try:
        over = [q for q in keep + pth_ok if abs(q.x - p.x) < 1.5 and abs(q.y - p.y) < 1.5]
        if over:
            alternates.append(f"{p.designator} ({p.footprint}, no lugar de {over[0].designator})")
            continue
        pads_s = paste.get(p.side, [])
        PL = np.array([(q.x, q.y) for q in placements if q.side == p.side])
        mine = False
        for q in pads_s:
            d = math.hypot(q.x - p.x, q.y - p.y)
            if d <= 8.0 and d <= float(np.min(np.hypot(PL[:, 0] - q.x, PL[:, 1] - q.y))) + 1e-6:
                mine = True
                break
        if mine:
            smd_ok.append(p)
        else:
            not_in_bom.append(p.designator)
    del taken
    allp = keep + pth_ok + smd_ok
    allk = kinds + [TECH_PTH] * len(pth_ok) + [TECH_SMD] * len(smd_ok)
    comps = _from_pnp(allp, paste, pth_holes, allk)
    _assign_pth_holes(board, comps, pth_holes)
    for c, s in zip(comps, srcs + ["fora da estrutura (conferir)"] * (len(pth_ok) + len(smd_ok))):
        c.source = s
    extra_ok = [p.designator for p in pth_ok]
    extra_smd = [p.designator for p in smd_ok]
    res = ComponentCount(components=comps, exact=True)
    struct = f" — estrutura {bom.structure}" if getattr(bom, "structure", "") else ""
    res.source = (f"Centroide ({', '.join(getattr(board, 'pnp_names', []))}) + BOM ({bom.name}{struct}); "
                  "tecnologia pela BOM, posição pelo centroide")
    res.excluded = list(getattr(board, "pnp_excluded", []))

    # BOM sem posição no centroide / linhas sem designadores
    pk = set(pkeys)
    missing = []
    for ln in bom.lines:
        if ln.tech not in (TECH_SMD, TECH_PTH):
            continue
        if not ln.designators:
            n = int(math.ceil(ln.qty)) if ln.qty else 0
            for j in range(n):
                res.components.append(Component(ln.tech, "TOP", 0, 0, (0, 0, 0, 0), max(1, ln.pins),
                                                f"{ln.vri_code or ln.part_number}#{j + 1}", "", ln.value,
                                                f"{ln.vri_code}|{ln.description}", placed=False,
                                                source=ln.description))
            continue
        for d in ln.designators:
            if alias.get(norm_des(d), norm_des(d)) not in pk:
                missing.append(d)
                res.components.append(Component(ln.tech, "TOP", 0, 0, (0, 0, 0, 0), max(1, ln.pins), d, "",
                                                ln.value, f"{ln.vri_code}|{ln.description}", placed=False,
                                                source=ln.description))
    # conferência com o Gerber
    pads_xy = {s: np.array([(q.x, q.y) for q in paste[s]]).reshape(-1, 2) for s in paste}
    pth_no_hole, smd_no_pad = [], []
    for c in comps:
        if c.kind == "PTH":
            if not len(HP) or float(np.min(np.hypot(HP[:, 0] - c.x, HP[:, 1] - c.y))) > 12.0:
                pth_no_hole.append(c.designator)
        else:
            P = pads_xy.get(c.side)
            if P is None or not len(P) or float(np.min(np.hypot(P[:, 0] - c.x, P[:, 1] - c.y))) > 15.0:
                smd_no_pad.append(c.designator)

    n_smd, n_pth = res.count("SMD"), res.count("PTH")
    res.warnings.append(f"Contagem cruzando BOM{struct} e centroide: {n_smd} SMD e {n_pth} PTH "
                        f"(tecnologia pela BOM, posição pelo centroide, conferida com pads/furos do Gerber).")
    if typos:
        res.warnings.append(f"Designador(es) da BOM provavelmente digitado(s) errado(s), associado(s) ao "
                            f"centroide: {_lst(typos, 8)} — corrigir na estrutura.")
    if not_in_bom:
        res.warnings.append(f"{len(not_in_bom)} posição(ões) do centroide fora da BOM, consideradas NÃO "
                            f"MONTADAS: {_lst(not_in_bom)}.")
    if extra_smd:
        res.warnings.append(f"{len(extra_smd)} SMD com pads no Gerber, no centroide mas FORA DA ESTRUTURA, "
                            f"contado(s) como montado(s): {_lst(sorted(extra_smd), 20)} — incluir na estrutura "
                            "(e cotar) ou confirmar que não são montados.")
    if extra_ok:
        res.warnings.append(f"{len(extra_ok)} PTH com corpo e furos na serigrafia, no centroide mas FORA DA "
                            f"ESTRUTURA, contado(s) como montado(s): {_lst(sorted(extra_ok))} — incluir na "
                            "estrutura (e cotar) ou confirmar que não são montados.")
    if alternates:
        res.warnings.append(f"{len(alternates)} footprint(s) alternativo(s) no centroide (mesmo designador, outra "
                            f"tecnologia) não contado(s): {_lst(alternates, 8)}.")
    if missing:
        res.warnings.append(f"{len(missing)} designador(es) da BOM sem posição no centroide (contados pela BOM, "
                            f"sem desenho): {_lst(missing)}.")
    qty_only = [ln for ln in bom.lines if ln.tech in (TECH_SMD, TECH_PTH) and not ln.designators]
    if qty_only:
        res.warnings.append(f"{len(qty_only)} linha(s) da BOM sem designadores contada(s) pela quantidade: "
                            + _lst([f"{ln.vri_code} ({ln.qty:g})" for ln in qty_only], 6) + ".")
    if pth_no_hole:
        res.warnings.append(f"BOM diz PTH, mas não há furo metalizado perto no Gerber: {_lst(pth_no_hole)} "
                            "— conferir.")
    if smd_no_pad:
        res.warnings.append(f"BOM diz SMD, mas não há pad de pasta perto no Gerber: {_lst(smd_no_pad)} — conferir.")
    if not strict:
        res.warnings.append(f"A BOM cobre só {covered:.0%} das posições do centroide: posições fora da BOM "
                            "classificadas pelo footprint.")
    # lado PTH confirmado manualmente
    if pth_top is not None or pth_bot is not None:
        for c in res.components:
            if c.kind == "PTH":
                if c.side == "BOT" and not pth_bot and pth_top:
                    c.side = "TOP"
                elif c.side == "TOP" and not pth_top and pth_bot:
                    c.side = "BOT"
    return res
