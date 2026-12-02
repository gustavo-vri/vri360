"""Expedição do lote: quantas placas por caixa e quantas caixas.

Duas formas de embalar, sempre com cada placa no seu **saco bolha antiestático**:

* **Colmeia** — caixa com divisórias de papelão (colmeia) em que as placas ficam EM PÉ, uma por
  célula. A colmeia pode ter vários **andares**, separados por uma chapa de papelão. O número de
  placas por caixa é limitado pelo **peso máximo** (excesso de peso danifica as placas de baixo),
  pelas medidas máximas da caixa e pelo número máximo de andares.
* **Caixa individual + caixa master** — cada placa na sua caixa (medida da regra de embalagem:
  X+20 x Y+20 x Z+10 mm); a partir de uma quantidade de caixas, elas vão juntas numa caixa grande
  (master), que é a caixa de entrega ao cliente.

Todos os valores são sugestões e podem ser alterados na aba 8 · Expedição. Medidas internas em mm,
pesos em kg.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, fields

from core.datastore import CONFIG_DIR

PARAMS_FILE = CONFIG_DIR / "expedicao.json"

MODES = ("auto", "colmeia", "individual")
MODE_LABEL = {"auto": "Automático (sugerido)", "colmeia": "Colmeia", "individual": "Caixa individual (+ master)"}
STANDING = {"long": "em pé sobre o lado MAIOR", "short": "em pé sobre o lado MENOR"}
STANDING_CHOICES = {"auto": "Automático (a que levar mais placas)", **STANDING}

# parede do papelão (mm) e gramatura (kg/m²) por material — mesmos nomes de core.packaging.MATERIALS
WALL = {"onda B": 3.0, "onda C": 4.0, "onda E": 1.5, "onda BC": 7.0}
GSM = {"onda B": 0.55, "onda C": 0.65, "onda E": 0.45, "onda BC": 0.95}
DIVIDER_GSM = 0.45           # colmeia/separador em microondulado (kg/m²)
BAG_GSM = 0.06               # saco bolha (kg/m², as duas faces)
FR4_DENSITY = 1.85e-3        # g/mm³


def _wave(material: str) -> str:
    for k in ("onda BC", "onda B", "onda C", "onda E"):
        if k in (material or ""):
            return k
    return "onda B"


@dataclass
class ShippingParams:
    mode: str = "auto"
    colmeia_from: int = 20             # modo automático: colmeia a partir de N placas
    board_weight_g: float = 0.0        # 0 = estimado
    # saco bolha / folgas
    bubble_mm: float = 4.0             # espessura do plástico bolha por face
    cell_gap_mm: float = 5.0           # folga da placa ensacada na célula (cada medida)
    # colmeia
    standing: str = "auto"
    divider_mm: float = 3.0            # parede da colmeia
    separator_mm: float = 4.0          # chapa entre andares
    pad_top_bottom: bool = True        # chapa também no fundo e no topo
    max_layers: int = 3
    col_max_weight_kg: float = 12.0
    col_max_dims: tuple = (600.0, 400.0, 400.0)
    col_material: str = "Papelão ondulado parede dupla - onda BC (~7 mm)"
    # caixa individual + master
    master_from: int = 5               # usa caixa master a partir de N caixas individuais
    master_max_weight_kg: float = 15.0
    master_max_dims: tuple = (600.0, 400.0, 400.0)
    master_gap_mm: float = 5.0         # folga interna da master
    master_material: str = "Papelão ondulado parede dupla - onda BC (~7 mm)"

    @classmethod
    def load(cls) -> "ShippingParams":
        p = cls()
        try:
            data = json.loads(PARAMS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return p
        for f in fields(cls):
            if f.name in data and f.name != "board_weight_g":   # peso é da placa, não padrão
                v = data[f.name]
                setattr(p, f.name, tuple(v) if isinstance(getattr(p, f.name), tuple) else v)
        return p

    def save(self) -> None:
        try:
            PARAMS_FILE.parent.mkdir(parents=True, exist_ok=True)
            d = asdict(self)
            d.pop("board_weight_g", None)
            PARAMS_FILE.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "ShippingParams":
        p = cls()
        for f in fields(cls):
            if d and f.name in d:
                v = d[f.name]
                setattr(p, f.name, tuple(v) if isinstance(getattr(p, f.name), tuple) else v)
        return p


# ----------------------------------------------------------------- peso --
def estimate_board_weight_g(board_x: float, board_y: float, n_smd: int, n_pth: int,
                            thickness: float = 1.6) -> float:
    """Peso estimado da placa montada: laminado FR-4 + 0,05 g por SMD + 1,5 g por PTH, + 10 %.
    É uma referência: pese uma placa (ou a amostra) e digite o valor real."""
    pcb = board_x * board_y * thickness * FR4_DENSITY
    return round((pcb + 0.05 * n_smd + 1.5 * n_pth) * 1.10, 1)


def _box_weight_kg(L: float, W: float, H: float, gsm: float) -> float:
    """Caixa FEFCO 0201: chapa ≈ (2C + 2L + 30) x (A + L)."""
    return (2 * L + 2 * W + 30) * (H + W) * 1e-6 * gsm


def _bag_weight_kg(bx: float, by: float, z: float) -> float:
    a, b = sorted((bx, by))
    return (a + z + 10) * (b + z / 2 + 25) * 1e-6 * BAG_GSM


# ---------------------------------------------------------------- planos --
@dataclass
class ColmeiaPlan:
    cell: tuple                 # célula interna: medida no sentido do C da caixa, no sentido do L, altura
    nx: int                     # células no comprimento (C) da caixa
    ny: int                     # células na largura (L)
    layers: int
    per_box: int
    inner: tuple                # caixa (C, L, A) interna
    outer: tuple
    boxes: int
    last_box: int               # placas na última caixa
    box_weight_kg: float        # caixa cheia
    dividers: int               # colmeias (1 por andar por caixa)
    separators: int             # chapas entre andares (+ fundo/topo)
    standing: str
    limit: str                  # o que limitou a capacidade
    material: str
    fill: int = 0               # placas por caixa (lote dividido por igual entre as caixas)
    base_along_L: bool = True   # a placa fica com a face no sentido do C da caixa
    stock_code: str = ""        # caixa do cadastro VRI usada ("" = caixa dedicada, a comprar)
    stock_desc: str = ""
    alt_note: str = ""          # a outra opção (dedicada x estoque)

    @property
    def text(self) -> str:
        return (f"Colmeia {self.nx} x {self.ny} x {self.layers} andar(es) = {self.per_box} placas/caixa · "
                f"{self.boxes} caixa(s) " + " x ".join(f"{v:.0f}" for v in self.inner) + " mm (internas)")


@dataclass
class MasterPlan:
    indiv_inner: tuple
    indiv_outer: tuple
    a: int
    b: int
    c: int
    per_master: int
    inner: tuple
    outer: tuple
    masters: int
    last_master: int
    master_weight_kg: float
    limit: str
    material: str
    fill: int = 0
    stock_code: str = ""
    stock_desc: str = ""
    alt_note: str = ""

    @property
    def text(self) -> str:
        return (f"Master {self.a} x {self.b} x {self.c} = {self.per_master} caixas · {self.masters} master(s) "
                + " x ".join(f"{v:.0f}" for v in self.inner) + " mm (internas)")


@dataclass
class ShippingPlan:
    lot: int
    mode: str                         # modo usado ("colmeia" / "individual")
    suggested: str                    # o que o automático escolheria
    board_weight_g: float
    board_weight_estimated: bool
    bagged: tuple                     # placa ensacada (C, L, espessura)
    colmeia: ColmeiaPlan | None
    individual_boxes: int
    indiv_inner: tuple
    indiv_outer: tuple
    indiv_weight_kg: float
    master: MasterPlan | None         # None = abaixo do mínimo para usar master
    total_weight_kg: float
    warnings: list = field(default_factory=list)
    indiv_code: str = ""              # caixa individual do cadastro ("" = dedicada)
    indiv_desc: str = ""

    @property
    def materials(self) -> list[tuple[str, int, str]]:
        """(item, quantidade, medida) para compra/separação."""
        b = self.bagged
        out = [("Saco bolha antiestático", self.lot, f"para placa de {b[0]:.0f} x {b[1]:.0f} mm")]
        if self.mode == "colmeia" and self.colmeia:
            c = self.colmeia
            dims = " x ".join(f"{v:.0f}" for v in c.inner)
            name = f"Caixa {c.stock_code} (estoque)" if c.stock_code else "Caixa de papelão p/ colmeia (dedicada, comprar)"
            out += [(name, c.boxes, f"{dims} mm internas"),
                    ("Colmeia de papelão", c.dividers, f"{c.nx} x {c.ny} células, altura {c.cell[2]:.0f} mm"),
                    ("Chapa separadora", c.separators, f"{c.inner[0]:.0f} x {c.inner[1]:.0f} mm")]
        else:
            dims = " x ".join(f"{v:.0f}" for v in self.indiv_inner)
            out.append((f"Caixa individual {self.indiv_code} (estoque)" if self.indiv_code
                        else "Caixa individual (dedicada, comprar)", self.individual_boxes, f"{dims} mm internas"))
            if self.master:
                m = self.master
                out.append((f"Caixa master {m.stock_code} (estoque)" if m.stock_code
                            else "Caixa master (dedicada, comprar)", m.masters,
                            " x ".join(f"{v:.0f}" for v in m.inner) + " mm internas"))
        return out

    @property
    def summary(self) -> str:
        if self.mode == "colmeia" and self.colmeia:
            c = self.colmeia
            where = f" {c.stock_code}" if c.stock_code else " dedicada(s)"
            return (f"{c.boxes} caixa(s){where} com colmeia {c.nx}x{c.ny}, {c.layers} andar(es), "
                    f"{c.fill} placas/caixa · até {c.box_weight_kg:.1f} kg/caixa")
        if self.master:
            m = self.master
            return (f"{self.individual_boxes} caixas individuais{' ' + self.indiv_code if self.indiv_code else ''} "
                    f"em {m.masters} master(s){' ' + m.stock_code if m.stock_code else ''} "
                    f"com {m.fill} · até {m.master_weight_kg:.1f} kg/master")
        return f"{self.individual_boxes} caixa(s) individual(is){' ' + self.indiv_code if self.indiv_code else ' dedicada(s)'}"


def _fits(dims: tuple, maxd: tuple) -> bool:
    a = sorted(dims, reverse=True)[:2]
    m = sorted(maxd[:2], reverse=True)
    return a[0] <= m[0] + 1e-6 and a[1] <= m[1] + 1e-6 and dims[2] <= maxd[2] + 1e-6


def _shape_penalty(L: float, W: float, H: float) -> float:
    """Volume com penalidade para caixa comprida e estreita (instável, difícil de empilhar)."""
    a, b = max(L, W), min(L, W)
    return L * W * H * (1 + 0.5 * max(0.0, a / max(b, 1.0) - 2.0) + 0.3 * max(0.0, H / max(b, 1.0) - 1.5))


def plan_colmeia(lot: int, bx: float, by: float, z: float, board_kg: float, p: ShippingParams) -> ColmeiaPlan | None:
    first = _colmeia_search(lot, bx, by, z, board_kg, p, None)
    if first is None:
        return None
    boxes = math.ceil(lot / first[6])
    target = math.ceil(lot / boxes)          # caixas iguais: distribui o lote por igual
    best = _colmeia_search(lot, bx, by, z, board_kg, p, target) or first
    return _colmeia_plan(best, lot, bx, by, z, board_kg, p)


def _colmeia_search(lot, bx, by, z, board_kg, p, target):
    long_, short = max(bx, by), min(bx, by)
    t = z + 2 * p.bubble_mm                          # espessura da placa ensacada
    wave = _wave(p.col_material)
    bag_kg = _bag_weight_kg(bx, by, z)
    best = None
    standings = list(STANDING) if p.standing not in STANDING else [p.standing]
    for k, stand in enumerate(standings):
        base, up = (long_, short) if stand == "long" else (short, long_)
        cl, cw, ch = base + 2 * p.cell_gap_mm + 10, t + p.cell_gap_mm, up + p.cell_gap_mm + 10
        for layers in range(1, max(1, int(p.max_layers)) + 1):
            H = layers * ch + (layers - 1) * p.separator_mm + (2 * p.separator_mm if p.pad_top_bottom else 0)
            if H > p.col_max_dims[2]:
                break
            for nx in range(1, 21):
                L = nx * cl + (nx - 1) * p.divider_mm
                if L > max(p.col_max_dims[:2]):
                    break
                for ny in range(1, 101):
                    W = ny * cw + (ny - 1) * p.divider_mm
                    if not _fits((L, W, H), p.col_max_dims):
                        break
                    n = nx * ny * layers
                    seps = (layers - 1) + (2 if p.pad_top_bottom else 0)
                    pack_kg = (_box_weight_kg(L, W, H, GSM[wave])
                               + layers * ((nx - 1) * W + (ny - 1) * L + 2 * (L + W)) * ch * 1e-6 * DIVIDER_GSM
                               + seps * L * W * 1e-6 * DIVIDER_GSM)
                    kg = n * (board_kg + bag_kg) + pack_kg
                    if kg > p.col_max_weight_kg:
                        break
                    if target is None:          # 1ª passada: a maior caixa possível
                        key = (-n, _shape_penalty(L, W, H), k)
                    else:                       # 2ª: a menor que leva a cota de cada caixa
                        if n < target or (layers > 1 and nx * ny * (layers - 1) >= target):
                            continue            # não cabe, ou sobra um andar inteiro vazio
                        key = (n - target, _shape_penalty(L, W, H), layers, k)
                    if best is None or key < best[0]:
                        best = (key, stand, (cl, cw, ch), nx, ny, layers, n, (L, W, H), kg)
    return best


def _colmeia_plan(best, lot, bx, by, z, board_kg, p) -> ColmeiaPlan:
    wave = _wave(p.col_material)
    wall = WALL[wave]
    bag_kg = _bag_weight_kg(bx, by, z)
    _, stand, cell, nx, ny, layers, n, inner, kg = best
    L, W, H = inner
    base_L = True
    if W > L:                         # C sempre a maior: gira a grade junto
        base_L = False
        L, W = W, L
        nx, ny = ny, nx
        cell = (cell[1], cell[0], cell[2])
    boxes = math.ceil(lot / n)
    fill = math.ceil(lot / boxes)
    last = lot - (boxes - 1) * fill
    seps = (layers - 1) + (2 if p.pad_top_bottom else 0)
    # o que limitou: andares, peso ou medidas
    if boxes == 1:
        lim = ["quantidade do lote"]
    elif kg + nx * ny * (board_kg + bag_kg) > p.col_max_weight_kg:
        lim = [f"peso máximo ({p.col_max_weight_kg:.0f} kg)"]
    elif layers >= p.max_layers:
        lim = [f"nº máximo de andares ({p.max_layers})"]
    else:
        lim = ["medidas máximas da caixa"]
    outer = (L + 2 * wall, W + 2 * wall, H + 4 * wall)
    return ColmeiaPlan(cell, nx, ny, layers, n, (math.ceil(L), math.ceil(W), math.ceil(H)),
                       tuple(math.ceil(v) for v in outer), boxes, last, round(kg, 2), boxes * layers,
                       boxes * seps, stand, ", ".join(lim), p.col_material, fill, base_L)


def plan_master(n_boxes: int, indiv_inner: tuple, indiv_outer: tuple, indiv_kg: float, p: ShippingParams) -> MasterPlan | None:
    first = _master_search(n_boxes, indiv_outer, indiv_kg, p, None)
    if first is None:
        return None
    masters = math.ceil(n_boxes / first[4])
    best = _master_search(n_boxes, indiv_outer, indiv_kg, p, math.ceil(n_boxes / masters)) or first
    return _master_plan(best, n_boxes, indiv_inner, indiv_outer, indiv_kg, p)


def _master_search(n_boxes, indiv_outer, indiv_kg, p, target):
    eL, eW, eH = indiv_outer
    wave = _wave(p.master_material)
    wall = WALL[wave]
    g = p.master_gap_mm
    best = None
    for rot, (u, v) in enumerate(((eL, eW), (eW, eL))):
        for c in range(1, 41):
            H = c * eH + g
            if H > p.master_max_dims[2]:
                break
            for a in range(1, 41):
                L = a * u + g
                if L > max(p.master_max_dims[:2]):
                    break
                for b in range(1, 41):
                    W = b * v + g
                    if not _fits((L, W, H), p.master_max_dims):
                        break
                    n = a * b * c
                    kg = n * indiv_kg + _box_weight_kg(L, W, H, GSM[wave])
                    if kg > p.master_max_weight_kg:
                        break
                    if target is None:
                        key = (-n, _shape_penalty(L, W, H), rot)
                    else:
                        if n < target or (c > 1 and a * b * (c - 1) >= target):
                            continue
                        key = (n - target, _shape_penalty(L, W, H), rot)
                    if best is None or key < best[0]:
                        best = (key, a, b, c, n, (L, W, H), kg)
    return best


def _master_plan(best, n_boxes, indiv_inner, indiv_outer, indiv_kg, p) -> MasterPlan:
    wall = WALL[_wave(p.master_material)]
    _, a, b, c, n, (L, W, H), kg = best
    if W > L:
        L, W, a, b = W, L, b, a
    masters = math.ceil(n_boxes / n)
    fill = math.ceil(n_boxes / masters)
    lim = f"peso máximo ({p.master_max_weight_kg:.0f} kg)" if kg + indiv_kg > p.master_max_weight_kg \
        else ("medidas máximas da master" if masters > 1 else "quantidade do lote")
    return MasterPlan(tuple(indiv_inner), tuple(indiv_outer), a, b, c, n,
                      (math.ceil(L), math.ceil(W), math.ceil(H)),
                      (math.ceil(L + 2 * wall), math.ceil(W + 2 * wall), math.ceil(H + 4 * wall)),
                      masters, n_boxes - (masters - 1) * fill, round(kg, 2), lim, p.master_material, fill)


# ----------------------------------------------------- caixas do cadastro --
def colmeia_in_box(box, lot: int, bx: float, by: float, z: float, board_kg: float,
                   p: ShippingParams) -> ColmeiaPlan | None:
    """Quantas placas cabem em colmeia dentro de uma caixa que JÁ EXISTE (medidas internas C x L x A;
    A é a altura, a caixa não é deitada). Respeita o peso máximo e o máximo de andares."""
    C, Lw, A = (float(v) for v in box.dims)
    long_, short = max(bx, by), min(bx, by)
    t = z + 2 * p.bubble_mm
    wave = _wave(p.col_material)
    bag_kg = _bag_weight_kg(bx, by, z)
    pads = 2 * p.separator_mm if p.pad_top_bottom else 0.0
    best = None
    for stand in (list(STANDING) if p.standing not in STANDING else [p.standing]):
        base, up = (long_, short) if stand == "long" else (short, long_)
        cl, cw, ch = base + 2 * p.cell_gap_mm + 10, t + p.cell_gap_mm, up + p.cell_gap_mm + 10
        layers_max = min(int(p.max_layers), int((A - pads + p.separator_mm) // (ch + p.separator_mm)))
        if layers_max < 1:
            continue
        for along_C in (True, False):
            a, b = (cl, cw) if along_C else (cw, cl)
            nx = int((C + p.divider_mm) // (a + p.divider_mm))
            ny = int((Lw + p.divider_mm) // (b + p.divider_mm))
            if nx < 1 or ny < 1:
                continue
            for layers in range(layers_max, 0, -1):
                seps = (layers - 1) + (2 if p.pad_top_bottom else 0)
                pack_kg = (_box_weight_kg(C, Lw, A, GSM[wave])
                           + layers * ((nx - 1) * Lw + (ny - 1) * C + 2 * (C + Lw)) * ch * 1e-6 * DIVIDER_GSM
                           + seps * C * Lw * 1e-6 * DIVIDER_GSM)
                n = nx * ny * layers
                kg = n * (board_kg + bag_kg) + pack_kg
                if kg > p.col_max_weight_kg:
                    if layers == 1:
                        n = int((p.col_max_weight_kg - pack_kg) // (board_kg + bag_kg))
                        if n < 1:
                            break
                        kg = n * (board_kg + bag_kg) + pack_kg
                    else:
                        continue
                if best is None or n > best[0]:
                    best = (n, stand, (a, b, ch), nx, ny, layers, kg, along_C,
                            "peso máximo" if n < nx * ny * layers_max else "medidas da caixa")
                break
    if best is None:
        return None
    n, stand, cell, nx, ny, layers, kg, along_C, lim = best
    boxes = math.ceil(lot / n)
    fill = math.ceil(lot / boxes)
    seps = (layers - 1) + (2 if p.pad_top_bottom else 0)
    wall = WALL[wave]
    return ColmeiaPlan(cell, nx, ny, layers, n, (math.ceil(C), math.ceil(Lw), math.ceil(A)),
                       (math.ceil(C + 2 * wall), math.ceil(Lw + 2 * wall), math.ceil(A + 4 * wall)), boxes,
                       lot - (boxes - 1) * fill, round(kg, 2), boxes * layers, boxes * seps, stand,
                       lim if boxes > 1 else "quantidade do lote", p.col_material, fill, along_C,
                       box.code, box.desc)


def master_in_box(box, n_boxes: int, indiv_inner: tuple, indiv_outer: tuple, indiv_kg: float,
                  p: ShippingParams) -> MasterPlan | None:
    C, Lw, A = (float(v) for v in box.dims)
    eL, eW, eH = indiv_outer
    g = p.master_gap_mm
    wave = _wave(p.master_material)
    c = int((A - g) // eH)
    best = None
    for u, v in ((eL, eW), (eW, eL)):
        a, b = int((C - g) // u), int((Lw - g) // v)
        if a < 1 or b < 1 or c < 1:
            continue
        box_kg = _box_weight_kg(C, Lw, A, GSM[wave])
        n = min(a * b * c, int((p.master_max_weight_kg - box_kg) // indiv_kg))
        if n < 1:
            continue
        if best is None or n > best[0]:
            best = (n, a, b, min(c, math.ceil(n / (a * b))), n * indiv_kg + box_kg)
    if best is None:
        return None
    n, a, b, cc, kg = best
    masters = math.ceil(n_boxes / n)
    fill = math.ceil(n_boxes / masters)
    wall = WALL[wave]
    return MasterPlan(tuple(indiv_inner), tuple(indiv_outer), a, b, cc, n,
                      (math.ceil(C), math.ceil(Lw), math.ceil(A)),
                      (math.ceil(C + 2 * wall), math.ceil(Lw + 2 * wall), math.ceil(A + 4 * wall)),
                      masters, n_boxes - (masters - 1) * fill, round(kg, 2),
                      "peso máximo" if n < a * b * c else ("medidas da caixa" if masters > 1 else "quantidade do lote"),
                      p.master_material, fill, box.code, box.desc)


def _usable(box, product_ids) -> bool:
    """Caixa genérica, ou dedicada a ESTE produto."""
    from core.box_catalog import matches_product
    ded = getattr(box, "dedicated_to", "") or ""
    if not getattr(box, "dedicated", False) and not ded:
        return True
    return bool(ded) and matches_product(ded, product_ids)


def _pick_stock(custom, options, count_attr: str):
    """Caixa do estoque se ela não aumentar o nº de caixas além de 25 % (mín. +1 só a partir de 4
    caixas) em relação à dedicada; senão fica a dedicada e a do estoque vira observação."""
    options = [o for o in options if o is not None]
    if not options:
        return custom, None
    best = min(options, key=lambda o: (getattr(o, count_attr), o.inner[0] * o.inner[1] * o.inner[2]))
    if custom is None:
        return best, None
    nc, ns = getattr(custom, count_attr), getattr(best, count_attr)
    tol = nc if nc < 4 else math.ceil(nc * 1.25)
    if ns <= tol:
        dims = " x ".join(f"{v:.0f}" for v in custom.inner)
        best.alt_note = f"dedicada sob medida: {nc} caixa(s) de {dims} mm"
        return best, None
    dims = " x ".join(f"{v:.0f}" for v in best.inner)
    custom.alt_note = (f"caixa do estoque mais próxima: {best.stock_code} ({dims} mm) daria {ns} caixa(s) "
                       f"contra {nc} da dedicada")
    return custom, best


def plan_shipping(lot: int, board_x: float, board_y: float, assembly_height: float,
                  indiv_inner: tuple, n_smd: int = 0, n_pth: int = 0,
                  params: ShippingParams | None = None, indiv_material: str = "onda B",
                  boxes=None, product_ids=(), indiv_box=None, indiv_is_product_box: bool = False) -> ShippingPlan:
    """``boxes``: caixas do cadastro (core.box_catalog) — usadas na colmeia e na master quando servem;
    ``indiv_box``: caixa individual do cadastro já escolhida (suas medidas valem para a master)."""
    p = params or ShippingParams()
    lot = max(1, int(lot))
    est = p.board_weight_g <= 0
    bw = estimate_board_weight_g(board_x, board_y, n_smd, n_pth) if est else float(p.board_weight_g)
    board_kg = bw / 1000.0
    z = assembly_height
    warnings = []

    # caixa individual (medida da regra de embalagem)
    wave_i = _wave(indiv_material)
    wi = WALL[wave_i]
    if indiv_box is not None:
        indiv_inner = tuple(float(v) for v in indiv_box.dims)
    iL, iW, iH = indiv_inner
    indiv_outer = (iL + 2 * wi, iW + 2 * wi, iH + 4 * wi)
    indiv_kg = board_kg + _bag_weight_kg(board_x, board_y, z) + _box_weight_kg(iL, iW, iH, GSM[wave_i])
    usable = [b for b in (boxes or []) if _usable(b, product_ids)]
    master = None
    if lot >= max(1, p.master_from):
        master = plan_master(lot, indiv_inner, indiv_outer, indiv_kg, p)
        opts = [master_in_box(b, lot, indiv_inner, indiv_outer, indiv_kg, p)
                for b in usable if getattr(b, "use", "qualquer") in ("qualquer", "master")]
        master, _ = _pick_stock(master, opts, "masters")
        if master is None:
            warnings.append("Caixa individual maior que a master máxima (ou mais pesada): revise os limites da master.")

    col = plan_colmeia(lot, board_x, board_y, z, board_kg, p)
    opts = [colmeia_in_box(b, lot, board_x, board_y, z, board_kg, p)
            for b in usable if getattr(b, "use", "qualquer") in ("qualquer", "colmeia")]
    col, _ = _pick_stock(col, opts, "boxes")
    if col is None:
        warnings.append("A placa não cabe na colmeia com as medidas/peso máximos: use caixa individual "
                        "ou aumente os limites.")
    suggested = "colmeia" if (col is not None and lot >= max(1, p.colmeia_from)) else "individual"
    if indiv_is_product_box and indiv_box is not None:
        suggested = "individual"      # o produto já tem caixa individual própria (estrutura/cadastro)
    mode = suggested if p.mode == "auto" else p.mode
    if mode == "colmeia" and col is None:
        mode = "individual"
    if mode != "colmeia" and master is not None and master.stock_code:
        occ = master.fill * indiv_outer[0] * indiv_outer[1] * indiv_outer[2] / max(
            master.inner[0] * master.inner[1] * master.inner[2], 1)
        if occ < 0.45:
            warnings.append(f"A master do estoque {master.stock_code} fica só {occ:.0%} ocupada: calçar bem "
                            "o espaço vazio ou avaliar a dedicada (veja Outra opção).")
    if est:
        warnings.append(f"Peso da placa ESTIMADO em {bw:.0f} g (laminado + componentes): pese uma placa e "
                        "digite o valor real.")
    if col is not None and mode == "colmeia" and min(col.last_box, col.fill) < col.per_box:
        warnings.append(f"Células vazias (caixa para {col.per_box} placas com {col.fill}"
                        + (f", a última com {col.last_box}" if col.last_box != col.fill else "")
                        + "): completar com calço de papelão para as placas não tombarem.")
    if mode == "individual" and master is not None and min(master.last_master, master.fill) < master.per_master:
        warnings.append(f"Espaço vazio na master (cabem {master.per_master} caixas, vão {master.fill}"
                        + (f", a última com {master.last_master}" if master.last_master != master.fill else "")
                        + "): calçar.")

    if mode == "colmeia":
        bag = _bag_weight_kg(board_x, board_y, z)
        empty = col.box_weight_kg - col.per_box * (board_kg + bag)
        total = col.boxes * empty + lot * (board_kg + bag)
    elif master:
        empty = master.master_weight_kg - master.per_master * indiv_kg
        total = master.masters * empty + lot * indiv_kg
    else:
        total = indiv_kg * lot
    t = z + 2 * p.bubble_mm
    return ShippingPlan(lot, mode, suggested, bw, est, (max(board_x, board_y), min(board_x, board_y), t),
                        col, lot, tuple(math.ceil(v) for v in indiv_inner),
                        tuple(math.ceil(v) for v in indiv_outer), round(indiv_kg, 3), master,
                        round(total, 1), warnings,
                        getattr(indiv_box, "code", "") if indiv_box is not None else "",
                        getattr(indiv_box, "desc", "") if indiv_box is not None else "")


def plan_for_result(result, lot: int, params: ShippingParams | None = None, indiv_material: str = "onda B",
                    boxes=None, product_ids=(), indiv_box=None, indiv_is_product_box: bool = False):
    """Atalho a partir do resultado da análise (contagens e medidas da placa)."""
    from core.packaging import box_dimensions
    bd = box_dimensions(result)
    n_smd = int(getattr(result, "comp_smd_top", 0) or 0) + int(getattr(result, "comp_smd_bot", 0) or 0)
    n_pth = int(getattr(result, "comp_pth", 0) or 0)
    return plan_shipping(lot, result.board_x, result.board_y, result.assembly_height,
                         (bd.length, bd.width, bd.height), n_smd, n_pth, params, indiv_material,
                         boxes, product_ids, indiv_box, indiv_is_product_box)
