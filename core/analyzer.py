"""Análise técnico-comercial da placa.

Fluxo em duas fases para a interface responder rápido:

* :meth:`ProjectAnalyzer.load` — faz o *parse* (custoso, com cache por arquivo);
* :func:`evaluate` — aplica as opções do orçamentista (lado PTH, overrides de
  layers/altura) e calcula contagens, status de montagem e embalagem.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from core.classifier import ClassifiedFile, LayerType, classify_files, count_layers
from core.extractor import ExtractedProject, SourceFile, extract_project
from core.bom import TECH_PTH, TECH_SMD, Bom, assembled_height, assign_sides, line_sides
from core.components import Component, ComponentCount, count_components
from core.geometry import OutlineCandidate, OutlineShape, analyze_outline, select_board_outline
from core.pnp import Placement, parse_pnp
from core.timing import TimeEstimate, TimeParams, estimate_times
from core.parsers import DrillFile, GerberLayer, parse_excellon, parse_gerber

# Regras de altura estimada de montagem (Z, em mm)
HEIGHT_BARE = 10.0
HEIGHT_SMD_ONE_SIDE = 15.0
HEIGHT_SMD_TWO_SIDES = 20.0
HEIGHT_PTH_ONE_SIDE = 25.0
HEIGHT_PTH_PLUS_OPPOSITE = 30.0

# Margens de embalagem (proteção ESD / plástico bolha)
PACKAGE_MARGIN_X = 20.0
PACKAGE_MARGIN_Y = 20.0
PACKAGE_MARGIN_Z = 10.0

DEFAULT_VIA_MAX_DIAMETER = 0.5  # mm: furos metalizados <= este valor são vias


# --------------------------------------------------------------------------- #
# Estruturas
# --------------------------------------------------------------------------- #
@dataclass
class AnalysisOptions:
    # Lado de inserção PTH: None = automático pela serigrafia do footprint (.GTO/.GBO);
    # True/False = confirmado manualmente pelo orçamentista (checkboxes)
    pth_top: bool | None = None
    pth_bot: bool | None = None
    layers_override: int | None = None
    height_override: float | None = None
    via_max_diameter: float = DEFAULT_VIA_MAX_DIAMETER
    # Componentes e tempos
    time_params: TimeParams | None = None
    lot_qty: int = 100
    smd_top_override: int | None = None
    smd_bot_override: int | None = None
    pth_override: int | None = None          # total (legado): distribuído entre os lados
    pth_top_override: int | None = None
    pth_bot_override: int | None = None
    bom: Bom | None = None                   # lista de materiais opcional do cliente
    use_bom_counts: bool = False             # True: contagem/tempos pela BOM (padrão: pelos desenhos)


@dataclass
class Hole:
    x: float
    y: float
    diameter: float
    plated: bool
    is_via: bool
    slot: bool = False
    tented: bool = False      # via coberta pela máscara (sem abertura de solda)
    via_tag: bool = False     # marcada como via no próprio arquivo de furação (X2 ViaDrill)

    @property
    def kind(self) -> str:
        if not self.plated:
            return "NPTH"
        return "VIA" if self.is_via else "PTH"


@dataclass
class DrillGroup:
    diameter: float
    kind: str          # "PTH" | "VIA" | "NPTH"
    count: int
    slot: bool = False

    @property
    def label(self) -> str:
        return {"PTH": "PTH (componente)", "VIA": "PTH (via)", "NPTH": "NPTH (mecânico)"}[self.kind]

    # --- colunas no padrão "Drill Table" do Altium -------------------------
    @property
    def plated_text(self) -> str:
        return "NPTH" if self.kind == "NPTH" else "PTH"

    @property
    def hole_size_text(self) -> str:
        return f"{self.diameter:.3f}mm ({self.diameter / 0.0254:.2f}mil)"

    @property
    def hole_type_text(self) -> str:
        return "Slot" if self.slot else "Round"


@dataclass
class BoardData:
    """Geometria já interpretada, usada pelos renderizadores."""

    outline: GerberLayer | None = None
    outline_name: str = ""
    source_names: list = field(default_factory=list)   # nomes dos arquivos Gerber/Drill (revisão)
    outline_report: list[str] = field(default_factory=list)
    copper_top: GerberLayer | None = None
    copper_bot: GerberLayer | None = None
    inner: list[GerberLayer] = field(default_factory=list)
    silk_top: GerberLayer | None = None
    silk_bot: GerberLayer | None = None
    paste_top: GerberLayer | None = None
    paste_bot: GerberLayer | None = None
    mask_top: GerberLayer | None = None
    mask_bot: GerberLayer | None = None
    drills: list[tuple[DrillFile, LayerType]] = field(default_factory=list)
    bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    bbox_from_outline: bool = False
    copper_layer_count: int = 0
    warnings: list[str] = field(default_factory=list)
    holes: list[Hole] = field(default_factory=list)  # preenchido em evaluate()
    shape: OutlineShape | None = None                 # polígono, formato e cotas
    placements: list[Placement] = field(default_factory=list)   # Pick & Place (se houver)
    pnp_names: list[str] = field(default_factory=list)
    pnp_excluded: list[str] = field(default_factory=list)
    tented_vias: int = 0
    via_rescued: int = 0

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]


@dataclass
class SideStatus:
    side: str            # "TOP" | "BOT"
    smd_pads: int
    pth_holes: int       # PTH de componentes inseridos por este lado
    message: str

    @property
    def has_smd(self) -> bool:
        return self.smd_pads > 0

    @property
    def has_pth(self) -> bool:
        return self.pth_holes > 0

    @property
    def has_assembly(self) -> bool:
        return self.has_smd or self.has_pth

    @property
    def has_view(self) -> bool:
        """Desenho de montagem só é gerado se o lado tiver algum componente."""
        return self.has_assembly

    @property
    def is_partial(self) -> bool:
        return self.has_assembly and not (self.has_smd and self.has_pth)


@dataclass
class AnalysisResult:
    layers: int
    layers_auto: int
    board_x: float
    board_y: float
    area_cm2: float
    smd_top: int
    smd_bot: int
    smd_top_source: str
    smd_bot_source: str
    pth_total: int
    pth_component: int
    via_count: int
    npth_count: int
    drill_groups: list[DrillGroup]
    top: SideStatus
    bot: SideStatus
    assembly_height_auto: float
    assembly_height: float
    package: tuple[float, float, float]
    warnings: list[str]
    shape: str = "Indefinido"
    real_area_cm2: float = 0.0
    components: ComponentCount | None = None
    times: TimeEstimate | None = None
    outline_file: str = ""
    pth_free: int = 0              # furos metalizados (não via) que não pertencem a componente
    pth_sides_detected: tuple[bool, bool] = (False, False)
    bom: Bom | None = None
    bom_components: ComponentCount | None = None   # contagem pela BOM (conferência)
    use_bom_counts: bool = False                    # contagem/tempos seguem a BOM (opção do orçamentista)
    height_source: str = "Regra por tecnologia"
    height_detail: str = ""

    @property
    def count_source(self) -> str:
        if self.bom is not None and self.use_bom_counts:
            return f"BOM ({self.bom.name})"
        return self.components.source if self.components else ""

    @property
    def comp_smd_top(self) -> int:
        return self.times.smd_sides[0].components if self.times else 0

    @property
    def comp_smd_bot(self) -> int:
        return self.times.smd_sides[1].components if self.times else 0

    @property
    def comp_pth(self) -> int:
        return self.times.pth_components if self.times else 0

    @property
    def comp_pth_top(self) -> int:
        return self.times.pth_sides[0].components if self.times and self.times.pth_sides else 0

    @property
    def comp_pth_bot(self) -> int:
        return self.times.pth_sides[1].components if self.times and self.times.pth_sides else 0

    @property
    def status_top(self) -> str:
        return self.top.message

    @property
    def status_bot(self) -> str:
        return self.bot.message

    @property
    def package_text(self) -> str:
        x, y, z = (math.ceil(v - 0.01) for v in self.package)  # nunca arredonda para menos
        return f"{x} x {y} x {z} mm"

    @property
    def board_text(self) -> str:
        return f"{fmt_mm(self.board_x)} x {fmt_mm(self.board_y)} mm"


def fmt_mm(value: float, decimals: int = 2) -> str:
    """Formata número no padrão brasileiro (vírgula decimal)."""
    txt = f"{value:,.{decimals}f}"
    return txt.replace(",", "§").replace(".", ",").replace("§", ".")


# --------------------------------------------------------------------------- #
# Regras de negócio
# --------------------------------------------------------------------------- #
def side_message(side: str, smd: int, pth: int) -> str:
    if not smd and not pth:
        return f"LADO {side}: SEM MONTAGEM"
    if smd and not pth:
        return f"LADO {side}: SEM MONTAGEM PTH (APENAS SMD)"
    if pth and not smd:
        return f"LADO {side}: SEM MONTAGEM SMD (APENAS PTH)"
    return f"LADO {side}: MONTAGEM SMD + PTH"


def estimate_height(top: SideStatus, bot: SideStatus) -> float:
    """Altura estimada (Z) conforme a tecnologia detectada."""
    if not top.has_assembly and not bot.has_assembly:
        return HEIGHT_BARE
    if top.has_pth or bot.has_pth:
        opposite = (top.has_pth and bot.has_assembly) or (bot.has_pth and top.has_assembly)
        return HEIGHT_PTH_PLUS_OPPOSITE if opposite else HEIGHT_PTH_ONE_SIDE
    sides = int(top.has_smd) + int(bot.has_smd)
    return HEIGHT_SMD_TWO_SIDES if sides == 2 else HEIGHT_SMD_ONE_SIDE


def package_dimensions(board_x: float, board_y: float, height: float) -> tuple[float, float, float]:
    return (board_x + PACKAGE_MARGIN_X, board_y + PACKAGE_MARGIN_Y, height + PACKAGE_MARGIN_Z)


# --------------------------------------------------------------------------- #
# Carga / parse
# --------------------------------------------------------------------------- #
def _merge(layers: list[GerberLayer]) -> GerberLayer | None:
    if not layers:
        return None
    if len(layers) == 1:
        return layers[0]
    out = GerberLayer(name=" + ".join(l.name for l in layers))
    for l in layers:
        out.flashes += l.flashes
        out.tracks += l.tracks
        out.regions += l.regions
    return out


def _union_bbox(boxes):
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _outline_priority(name: str) -> int:
    """Desempate entre contornos do mesmo tamanho: Keep-Out/Edge Cuts > GML/GM1 > demais mecânicos."""
    low = name.lower()
    ext = low.rsplit(".", 1)[-1] if "." in low else ""
    if ext == "gko" or re.search(r"edge[\s_\-.]*cuts|outline|profile|contorno", low):
        return 0
    if ext in ("gml", "gm1"):
        return 1
    if ext == "gm":
        return 2
    if re.fullmatch(r"gm\d+", ext):
        return 3
    return 4


def _area(b):
    return (b[2] - b[0]) * (b[3] - b[1])


class ProjectAnalyzer:
    """Mantém cache de arquivos já interpretados (troca de tipo na UI é instantânea)."""

    def __init__(self) -> None:
        self._cache: dict[tuple[str, str], object] = {}

    def _parse(self, cf: ClassifiedFile):
        key = (str(cf.source.path), cf.source.fmt)
        if key not in self._cache:
            if cf.source.fmt == "pnp" and cf.source.path.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
                text = pnp_text_from_spreadsheet(cf.source.path)
            else:
                text = cf.source.read_text()
            if cf.source.fmt == "pnp":
                self._cache[key] = parse_pnp(text, cf.name)
            elif cf.source.fmt == "excellon":
                self._cache[key] = parse_excellon(text, cf.name)
            else:
                self._cache[key] = parse_gerber(text, cf.name)
        return self._cache[key]

    def load(self, classified: list[ClassifiedFile]) -> BoardData:
        board = BoardData()
        board.source_names = [cf.source.path.name for cf in classified]
        by_type: dict[LayerType, list[GerberLayer]] = {}
        outline_cands: list[OutlineCandidate] = []
        for cf in classified:
            lt = cf.layer_type
            if lt == LayerType.IGNORE:
                continue
            if lt == LayerType.MECHANICAL and cf.source.fmt != "gerber":
                continue
            parsed = self._parse(cf)
            if lt in (LayerType.OUTLINE, LayerType.MECHANICAL) and isinstance(parsed, GerberLayer):
                outline_cands.append(OutlineCandidate(cf.name, parsed, _outline_priority(cf.name),
                                                      manual=(lt == LayerType.OUTLINE
                                                              and cf.reason == "definido manualmente")))
                if lt == LayerType.MECHANICAL:
                    continue
            if lt == LayerType.PICK_PLACE:
                if hasattr(parsed, "placements"):
                    board.placements += parsed.placements
                    board.pnp_names.append(cf.name)
                    board.pnp_excluded += parsed.excluded
                    board.warnings += [f"{cf.name}: {w}" for w in parsed.warnings]
                continue
            if lt.is_drill:
                if isinstance(parsed, DrillFile):
                    board.drills.append((parsed, lt))
                else:
                    board.warnings.append(f"{cf.name}: marcado como Drill mas não é Excellon.")
                continue
            if not isinstance(parsed, GerberLayer):
                board.warnings.append(f"{cf.name}: arquivo não-Gerber marcado como camada Gerber.")
                continue
            by_type.setdefault(lt, []).append(parsed)
            for w in parsed.warnings:
                board.warnings.append(f"{cf.name}: {w}")

        board.copper_top = _merge(by_type.get(LayerType.TOP_COPPER, []))
        board.copper_bot = _merge(by_type.get(LayerType.BOTTOM_COPPER, []))
        board.inner = by_type.get(LayerType.INNER, [])
        board.silk_top = _merge(by_type.get(LayerType.TOP_SILK, []))
        board.silk_bot = _merge(by_type.get(LayerType.BOTTOM_SILK, []))
        board.paste_top = _merge(by_type.get(LayerType.TOP_PASTE, []))
        board.paste_bot = _merge(by_type.get(LayerType.BOTTOM_PASTE, []))
        board.mask_top = _merge(by_type.get(LayerType.TOP_MASK, []))
        board.mask_bot = _merge(by_type.get(LayerType.BOTTOM_MASK, []))
        board.copper_layer_count = count_layers(classified)
        # Camada interna só com pads dos furos (sem trilhas nem planos): é "vazia" (o CAD exportou
        # pads não usados) e não conta como layer de cobre.
        empty_inner = [l for l in board.inner if not l.tracks and not l.regions]
        if empty_inner:
            board.copper_layer_count -= len(empty_inner)
            board.inner = [l for l in board.inner if l not in empty_inner]
            board.warnings.append(
                f"{len(empty_inner)} camada(s) interna(s) só com pads dos furos, sem trilhas nem planos "
                f"({', '.join(l.name.rsplit('.', 1)[-1] for l in empty_inner)}): não contadas como layer. "
                "Confirme o número de camadas com o cliente.")

        copper_bbox = _union_bbox([l.bbox() for l in
                                   [board.copper_top, board.copper_bot, *board.inner] if l])

        # Contorno: entre TODOS os layers candidatos (Outline/Keep-Out/mecânicos), escolhe o menor
        # contorno fechado que contém todos os pads, furos e trilhas da placa.
        # referência = pads (flashes de cobre/pasta) e furos: são os componentes que devem ficar
        # dentro da borda (trilhas/textos em cobre fora da placa não contam)
        ref = []
        layers = [l for l in (board.copper_top, board.copper_bot, board.paste_top, board.paste_bot) if l]
        for l in layers:
            ref += [(f.x, f.y) for f in l.flashes]
        ref += [(h.x, h.y) for d, _ in board.drills for h in d.holes]
        if not ref:
            for l in layers:
                ref += [(t.x1, t.y1) for t in l.tracks] + [(t.x2, t.y2) for t in l.tracks]
        ref_pts = np.array(ref, dtype=float).reshape(-1, 2)
        choice = select_board_outline(outline_cands, ref_pts)
        chosen_poly, chosen_cuts = None, None
        if choice is not None and choice.bbox and _area(choice.bbox) > 0:
            board.outline, board.outline_name, board.bbox = choice.layer, choice.name, choice.bbox
            board.bbox_from_outline = True
            board.outline_report = choice.report
            chosen_poly, chosen_cuts = choice.polygon, choice.cutouts
            if choice.contained < 0.995:
                board.warnings.append(
                    f"Nenhum contorno envolve todos os pads/furos (melhor: {choice.name}, "
                    f"{choice.contained * 100:.1f}%). Confira a borda da placa com o cliente.")
            elif len(outline_cands) > 1:
                board.warnings.append(f"Borda da placa detectada no arquivo {choice.name} "
                                      "(menor contorno fechado que contém todos os pads e furos).")
        else:
            fallback = _union_bbox([copper_bbox] + [l.bbox() for l in
                                   [board.paste_top, board.paste_bot, board.silk_top, board.silk_bot] if l])
            holes_bbox = None
            pts = [(h.x, h.y) for d, _ in board.drills for h in d.holes]
            if pts:
                a = np.array(pts)
                holes_bbox = (a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max())
            fallback = _union_bbox([fallback, holes_bbox])
            board.bbox = fallback or (0.0, 0.0, 0.0, 0.0)
            board.warnings.append("Contorno (Outline) não encontrado: dimensões estimadas "
                                  "pelo envelope do cobre/furação. Confirme com o cliente.")
        board.shape = analyze_outline(board.outline, board.bbox, chosen_poly, chosen_cuts)
        if board.outline is not None and board.shape.polygon is None:
            board.warnings.append("Contorno aberto (traços não fecham): cotas pelo envelope X/Y.")
        return board


# --------------------------------------------------------------------------- #
# Avaliação
# --------------------------------------------------------------------------- #
def _mask_openings(mask: GerberLayer | None) -> np.ndarray:
    """Aberturas da máscara de solda como caixas (xmin, ymin, xmax, ymax)."""
    if mask is None:
        return np.zeros((0, 4))
    boxes = []
    for f in mask.flashes:
        hx, hy = f.aperture.half_size()
        hx, hy = max(hx, 0.15), max(hy, 0.15)
        boxes.append((f.x - hx, f.y - hy, f.x + hx, f.y + hy))
    for r in mask.regions:
        if len(r):
            boxes.append((float(r[:, 0].min()), float(r[:, 1].min()),
                          float(r[:, 0].max()), float(r[:, 1].max())))
    return np.array(boxes) if boxes else np.zeros((0, 4))


def _open_in_mask(holes: list[Hole], boxes: np.ndarray) -> np.ndarray:
    if not len(boxes) or not holes:
        return np.zeros(len(holes), dtype=bool)
    xy = np.array([(h.x, h.y) for h in holes])
    ins = ((xy[:, None, 0] >= boxes[None, :, 0] - 0.05) & (xy[:, None, 0] <= boxes[None, :, 2] + 0.05)
           & (xy[:, None, 1] >= boxes[None, :, 1] - 0.05) & (xy[:, None, 1] <= boxes[None, :, 3] + 0.05))
    return ins.any(axis=1)


def _resolve_holes(board: BoardData, via_max: float) -> list[Hole]:
    holes: list[Hole] = []
    seen: set[tuple] = set()
    for df, lt in board.drills:
        for h in df.holes:
            key = (round(h.x, 2), round(h.y, 2), round(h.diameter, 2), bool(h.slot))
            if key in seen:          # mesmo furo em dois arquivos de furação (cópia, PTH + misto)
                continue
            seen.add(key)
            if lt == LayerType.DRILL_PTH:
                plated = True
            elif lt == LayerType.DRILL_NPTH:
                plated = False
            else:  # misto: ferramenta > cabeçalho > assume metalizado
                plated = h.plated if h.plated is not None else (
                    df.file_plating if df.file_plating is not None else True)
            # ferramenta marcada como via no arquivo (KiCad/Altium X2: "ViaDrill") ou Ø <= limite
            tag = bool(plated and getattr(h, "via", False))
            is_via = plated and (tag or h.diameter <= via_max + 0.005)
            holes.append(Hole(h.x, h.y, h.diameter, plated, is_via, h.slot, via_tag=tag))
    _mark_tented_vias(board, holes)
    return holes


def _mark_tented_vias(board: BoardData, holes: list[Hole]) -> None:
    """Via coberta (tented): furo metalizado SEM abertura na máscara de solda dos dois lados.

    Furo de terminal de componente sempre precisa de abertura na máscara para receber solda;
    vias normalmente ficam cobertas. Só aplicado quando a máscara é coerente (a maioria dos furos
    maiores tem abertura), para não confundir arquivos de máscara incompletos.
    """
    board.tented_vias = 0
    board.via_rescued = 0
    if board.mask_top is None and board.mask_bot is None:
        return
    plated = [h for h in holes if h.plated]
    if not plated:
        return
    opened = _open_in_mask(plated, _mask_openings(board.mask_top)) | \
        _open_in_mask(plated, _mask_openings(board.mask_bot))
    big = np.array([h.diameter >= 0.7 for h in plated])
    if big.sum() == 0 or opened[big].mean() < 0.8:
        return
    n = rescued = 0
    for h, op in zip(plated, opened):
        if not op and not h.is_via:
            h.is_via = True
            h.tented = True
            n += 1
        elif op and h.is_via and not h.via_tag and h.diameter >= 0.7 - 1e-6:
            # furo de terminal (>= 0,7 mm) com abertura de solda: não é via, mesmo com o
            # "Ø máx. de via" alto (ex.: 0,95 mm sumia com DIPs, radiais e axiais)
            h.is_via = False
            rescued += 1
    board.tented_vias = n
    board.via_rescued = rescued


def _smd_from_mask(mask: GerberLayer, holes: list[Hole]) -> int:
    """Estimativa de pads SMD pela máscara: aberturas que não coincidem com furos."""
    centers = mask.pad_centers()
    if not len(centers):
        return 0
    if not holes:
        return len(centers)
    hp = np.array([(h.x, h.y) for h in holes])
    hr = np.array([h.diameter / 2 + 0.05 for h in holes])
    count = 0
    for c in centers:
        d = np.hypot(hp[:, 0] - c[0], hp[:, 1] - c[1])
        if not np.any(d <= hr):
            count += 1
    return count


def evaluate(board: BoardData, options: AnalysisOptions | None = None) -> AnalysisResult:
    opt = options or AnalysisOptions()
    warnings = list(board.warnings)

    holes = _resolve_holes(board, opt.via_max_diameter)
    board.holes = holes
    pth_total = sum(1 for h in holes if h.plated)
    pth_component = sum(1 for h in holes if h.plated and not h.is_via)
    via_count = pth_total - pth_component
    if getattr(board, "via_rescued", 0):
        warnings.append(f"Ø máx. de via em {fmt_mm(opt.via_max_diameter, 2)} mm: {board.via_rescued} furo(s) de "
                        "0,70 mm ou mais têm abertura na máscara de solda (terminal de componente) e continuam "
                        "como PTH. Valor recomendado: 0,50 mm.")
    if board.tented_vias:
        warnings.append(f"{board.tented_vias} furo(s) metalizado(s) sem abertura na máscara de solda "
                        "(vias cobertas) tratado(s) como via, independente do Ø máx. de via.")
    npth_count = len(holes) - pth_total
    if opt.bom is not None and pth_component == 0 and holes is not None and board.drills:
        # sem furo metalizado de componente no Drill não há como montar PTH: o item que a BOM só
        # SUPÔS PTH (ex.: "HEADER" de conector SMD Micro-Lock) é SMD
        moved = []
        for ln in opt.bom.lines:
            if ln.tech == "PTH" and not ln.tech_manual:
                ln.tech, ln.tech_reason = "SMD", "Gerber sem furos PTH de componente: SMD"
                moved += ln.designators or [ln.part_number or "item"]
        if moved:
            warnings.append("BOM: " + ", ".join(moved[:6]) + ("..." if len(moved) > 6 else "")
                            + " indicado(s) como PTH, mas o Drill não tem furos metalizados de componente: "
                            "tratado(s) como SMD. Confira em 'Revisar BOM'.")

    def smd_count(paste, mask, side):
        # Regra: componentes SMD são identificados pelos pads da camada Paste.
        if paste is not None:
            return paste.pad_count, "Paste"
        hint = _smd_from_mask(mask, holes) if mask is not None else 0
        if hint:  # sem Paste e sem indício na máscara: lado provavelmente sem SMD
            warnings.append(
                f"Camada Paste {side} ausente: SMD {side} não contabilizado. A máscara de solda sugere "
                f"~{hint} aberturas fora de furos (possíveis pads SMD): solicite a Paste ao cliente "
                f"ou reclassifique a máscara como Paste {side}.")
        return 0, "Paste ausente"

    smd_top, src_top = smd_count(board.paste_top, board.mask_top, "TOP")
    smd_bot, src_bot = smd_count(board.paste_bot, board.mask_bot, "BOT")

    comps = None
    if opt.bom is not None and getattr(board, "placements", None):
        # BOM + centroide: tecnologia pela BOM, posição pelo centroide, conferência pelo Gerber
        from core.bom_protheus import choose_by_placements
        from core.reconcile import count_with_bom
        choose_by_placements(opt.bom, board.placements)
        comps = count_with_bom(board, opt.bom, opt.pth_top, opt.pth_bot)
    if comps is None:
        comps = count_components(board, opt.pth_top, opt.pth_bot)
    # furos de componente = os que pertencem a um componente PTH (mesma conta do desenho)
    pth_free = 0
    pth_nonvia = pth_component
    if any(c.holes for c in comps.components if c.kind == "PTH") or not comps.exact:
        in_comp = {xy for c in comps.components if c.kind == "PTH" for xy in c.holes}
        pth_free = max(0, pth_component - len(in_comp))
        pth_component = len(in_comp)
    manual = opt.pth_top is not None or opt.pth_bot is not None
    if manual and pth_nonvia and not (opt.pth_top or opt.pth_bot):
        warnings.append(f"{pth_nonvia} furos PTH de componentes detectados, mas nenhum lado "
                        "de inserção PTH foi marcado.")
    # furos PTH de componentes inseridos por cada lado (pelo lado de cada componente)
    top_pth = comps.terminals("PTH", "TOP")
    bot_pth = comps.terminals("PTH", "BOT")

    top = SideStatus("TOP", smd_top, top_pth, side_message("TOP", smd_top, top_pth))
    bot = SideStatus("BOT", smd_bot, bot_pth, side_message("BOT", smd_bot, bot_pth))

    height_auto = estimate_height(top, bot)
    height_source, height_detail = "Regra por tecnologia", ""
    bom_comps = None
    if opt.bom is not None:
        bom_comps = _bom_components(opt.bom, comps, board)
        warnings += _bom_check(opt.bom, comps, opt.use_bom_counts, board.source_names)
        height_auto, height_detail = assembled_height(opt.bom)
        height_source = "BOM (componente mais alto)"
        est = sorted([ln for ln in opt.bom.lines if ln.tech in (TECH_SMD, TECH_PTH)
                      and str(ln.height_source).startswith("ESTIMADA") and (ln.height or 0) >= 8.0],
                     key=lambda l: -(l.height or 0))
        tops = max((ln.height or 0) for ln in opt.bom.lines if ln.tech in (TECH_SMD, TECH_PTH)) if opt.bom.lines else 0
        if est:
            crit = [ln for ln in est if (ln.height or 0) >= tops - 0.01]
            lst = ", ".join(f"{(ln.designators[0] if ln.designators else ln.part_number)} {ln.height:g} mm"
                            for ln in est[:6])
            warnings.append(("ATENÇÃO: o componente mais alto tem altura ESTIMADA (sem datasheet) — confirme. "
                             if crit else "") +
                            f"Alturas estimadas (sem datasheet do part number): {lst}"
                            f"{'...' if len(est) > 6 else ''}. Confirme em 'Revisar BOM' (a altura digitada fica "
                            "guardada para as próximas) ou busque os preços: DigiKey/Octopart informam a altura.")
    height = opt.height_override if opt.height_override is not None else height_auto
    layers_auto = board.copper_layer_count
    layers = opt.layers_override if opt.layers_override is not None else layers_auto
    if layers_auto == 0:
        warnings.append("Nenhuma camada de cobre identificada: informe o número de layers.")

    # Agrupamento por broca, ordenado por diâmetro (como a Drill Table do Altium)
    groups: dict[tuple[float, str, bool], int] = {}
    for h in holes:
        key = (round(h.diameter, 3), h.kind, h.slot)
        groups[key] = groups.get(key, 0) + 1
    order = {"VIA": 0, "PTH": 1, "NPTH": 2}
    drill_groups = [DrillGroup(d, k, n, sl) for (d, k, sl), n in
                    sorted(groups.items(), key=lambda it: (it[0][0], order[it[0][1]], it[0][2]))]

    bx, by = board.width, board.height
    warnings += comps.warnings
    times = estimate_times(bom_comps if (bom_comps is not None and opt.use_bom_counts) else comps, bx, by, opt.time_params or TimeParams(), opt.lot_qty,
                           {"TOP": opt.smd_top_override, "BOT": opt.smd_bot_override},
                           ({"TOP": opt.pth_top_override, "BOT": opt.pth_bot_override}
                            if (opt.pth_top_override is not None or opt.pth_bot_override is not None)
                            else opt.pth_override))
    return AnalysisResult(
        layers=layers, layers_auto=layers_auto,
        board_x=bx, board_y=by, area_cm2=bx * by / 100.0,
        smd_top=smd_top, smd_bot=smd_bot, smd_top_source=src_top, smd_bot_source=src_bot,
        pth_total=pth_total, pth_component=pth_component, via_count=via_count, pth_free=pth_free,
        npth_count=npth_count, drill_groups=drill_groups, top=top, bot=bot,
        assembly_height_auto=height_auto, assembly_height=height,
        package=package_dimensions(bx, by, height), warnings=warnings,
        shape=board.shape.shape if board.shape else "Indefinido",
        real_area_cm2=(board.shape.real_area_mm2 if board.shape else bx * by) / 100.0,
        components=comps, times=times, outline_file=board.outline_name,
        pth_sides_detected=(comps.count("PTH", "TOP") > 0, comps.count("PTH", "BOT") > 0),
        bom=opt.bom, bom_components=bom_comps, use_bom_counts=bool(opt.use_bom_counts and bom_comps),
        height_source=height_source, height_detail=height_detail,
    )


def _bom_components(bom: Bom, geo: ComponentCount, board: BoardData) -> ComponentCount:
    """Componentes a partir da BOM: tecnologia e tipos (part numbers) da BOM; lado da BOM,
    do Pick & Place ou, na falta deles, pela distribuição detectada no Gerber."""
    assign_sides(bom, geo, getattr(board, "placements", []))
    res = ComponentCount(source=f"BOM ({bom.name})", exact=True)
    for ln in bom.lines:
        if ln.tech not in (TECH_SMD, TECH_PTH):
            continue
        sig = (ln.part_number or f"{ln.footprint}|{ln.value}|{ln.description}").strip().upper()
        for d, side in line_sides(ln):
            res.components.append(Component(ln.tech, side, 0.0, 0.0, (0.0, 0.0, 0.0, 0.0),
                                            max(1, ln.pins), designator=d, footprint=ln.footprint,
                                            value=ln.value, signature=sig))
    return res


def _revision(names) -> set[str]:
    revs = set()
    for n in names:
        for m in re.finditer(r"(?:^|[^a-z])rev(?:is[aã]o)?[\s._-]*([0-9]+[a-z]?|[a-z])(?![a-z])", str(n).lower()):
            revs.add(m.group(1).lstrip("0") or "0")
    return revs


def _bom_check(bom: Bom, geo: ComponentCount, use_bom: bool = False, gerber_names=()) -> list[str]:
    """Confere a BOM com o que foi detectado no Gerber e lista o que precisa de atenção."""
    out = []
    rb, rg = _revision([bom.name]), _revision(gerber_names)
    if rb and rg and not (rb & rg):
        out.append(f"ATENÇÃO: revisão da BOM (REV {'/'.join(sorted(rb))}) diferente da dos Gerbers "
                   f"(REV {'/'.join(sorted(rg))}). Confirme com o cliente se é a lista desta placa.")
    b_smd, b_pth = bom.count(TECH_SMD), bom.count(TECH_PTH)
    g_smd, g_pth = geo.count("SMD"), geo.count("PTH")
    if (g_smd != b_smd or g_pth != b_pth) and not geo.source.startswith("Centroide"):
        follow = ("Contagem e tempos seguem a BOM (opção 'Usar contagem da BOM')." if use_bom else
                  "Contagem e tempos seguem os desenhos (Gerber); a BOM é só conferência.")
        out.append(f"Conferência BOM x Gerber: BOM {b_smd} SMD / {b_pth} PTH; Gerber {g_smd} SMD / "
                   f"{g_pth} PTH. {follow}")
    out += [f"BOM {bom.name}: {w}" for w in bom.warnings[:4]]
    if len(bom.warnings) > 4:
        out.append(f"BOM: mais {len(bom.warnings) - 4} linha(s) com quantidade diferente do número de designadores.")
    unsure = [ln for ln in bom.lines if ln.uncertain and ln.tech in (TECH_SMD, TECH_PTH)]
    if unsure:
        ex = ", ".join(ln.designators[0] if ln.designators else ln.part_number for ln in unsure[:8])
        out.append(f"BOM: {len(unsure)} item(ns) sem indicação clara de SMD/PTH ({ex}"
                   f"{'...' if len(unsure) > 8 else ''}): revise em 'Revisar BOM'.")
    amb = [d for ln in bom.lines if ln.tech in (TECH_SMD, TECH_PTH) for d in sorted(ln.ambiguous)]
    if amb:
        out.append(f"BOM sem coluna de lado: {len(amb)} componente(s) com lado estimado ({', '.join(amb[:10])}"
                   f"{'...' if len(amb) > 10 else ''}); na altura da caixa entram nos dois lados (pior caso). "
                   "Inclua o Pick & Place ou a coluna Layer/Lado, ou ajuste em 'Revisar BOM'.")
    return out


# --------------------------------------------------------------------------- #
# Atalho de alto nível (CLI / testes)
# --------------------------------------------------------------------------- #
@dataclass
class ProjectSession:
    project: ExtractedProject
    classified: list[ClassifiedFile]
    analyzer: ProjectAnalyzer
    board: BoardData
    result: AnalysisResult

    def reevaluate(self, options: AnalysisOptions) -> AnalysisResult:
        self.result = evaluate(self.board, options)
        return self.result

    def reload(self, options: AnalysisOptions | None = None) -> AnalysisResult:
        self.board = self.analyzer.load(self.classified)
        return self.reevaluate(options or AnalysisOptions())


def pnp_text_from_spreadsheet(path: Path) -> str:
    """Centroide em Excel -> texto CSV para o leitor de Pick & Place."""
    import csv as _csv
    import io as _io

    from core.bom import _rows_from_file
    buf = _io.StringIO()
    w = _csv.writer(buf)
    for row in _rows_from_file(Path(path)):
        w.writerow(row)
    return buf.getvalue()


def attach_pnp(classified: list[ClassifiedFile], path: str | Path) -> list[ClassifiedFile]:
    """Inclui um Pick & Place / centroide informado à parte (fora do .zip dos Gerbers)."""
    path = Path(path)
    src = SourceFile(path=path, relpath=f"[centroide] {path.name}", fmt="pnp")
    out = [c for c in classified if c.layer_type != LayerType.PICK_PLACE]   # o informado prevalece
    out.append(ClassifiedFile(src, LayerType.PICK_PLACE, "centroide informado na importação"))
    return out


def find_project_bom(project: ExtractedProject):
    """BOM enviada junto com os Gerbers (ex.: 'Projeto BOM.xlsx'), se houver."""
    from core.bom import find_bom_in_project
    rels = list(project.ignored) + [f.relpath for f in project.files]
    return find_bom_in_project(project.root, rels)


def analyze_project(source: str | Path, options: AnalysisOptions | None = None,
                    bom: str | Path | None = None, auto_bom: bool = True,
                    pnp: str | Path | None = None) -> ProjectSession:
    """Importa e analisa. ``bom``: caminho da BOM (sem ele, procura uma BOM dentro do projeto);
    ``pnp``: Pick & Place / centroide informado à parte."""
    project = extract_project(source)
    classified = classify_files(project.files)
    if pnp is not None:
        classified = attach_pnp(classified, pnp)
    analyzer = ProjectAnalyzer()
    board = analyzer.load(classified)
    board.source_names.append(Path(source).name)
    options = options or AnalysisOptions()
    if options.bom is None:
        if bom is not None:
            from core.bom import parse_bom
            options.bom = parse_bom(bom)
        elif auto_bom:
            options.bom = find_project_bom(project)
    result = evaluate(board, options)
    return ProjectSession(project, classified, analyzer, board, result)
