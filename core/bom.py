"""Lista de materiais (BOM) opcional.

Lê a BOM do cliente (Excel .xlsx/.xls, CSV ou TXT - Altium, KiCad, Eagle, OrCAD ou planilha
própria), expande os designadores (R1-R5, R6,R7) e classifica cada linha pelo part number,
footprint e descrição em:

* ``SMD``  - montado na Fuji AIM (pick & place + refusão)
* ``PTH``  - inserção manual
* ``MEC``  - item mecânico (parafuso, espaçador, dissipador...) - não entra na contagem
* ``NAO``  - não montado (DNP / não montar, fiducial, furo de fixação, a própria PCI)

A BOM também informa a altura de cada componente (coluna de altura, medida na descrição como
"6,3x11 mm" ou tabela de encapsulamentos), usada para dimensionar a altura (Z) da embalagem.
"""
from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

TECH_SMD, TECH_PTH, TECH_MEC, TECH_NAO = "SMD", "PTH", "MEC", "NAO"
TECH_LABELS = {TECH_SMD: "SMD", TECH_PTH: "PTH", TECH_MEC: "Mecânico", TECH_NAO: "Não montar"}
BOARD_THICKNESS_MM = 1.6
PTH_LEAD_PROTRUSION_MM = 2.0      # sobra de terminal após corte (IPC-A-610: até 2,5 mm)

BOM_EXTENSIONS = {".xlsx", ".xlsm", ".xls", ".csv", ".txt", ".tsv", ".bom"}


# --------------------------------------------------------------------------- #
# Modelo
# --------------------------------------------------------------------------- #
@dataclass
class BomLine:
    designators: list[str]
    qty: int
    part_number: str = ""
    alt_part_numbers: list = field(default_factory=list)   # "Código Fab. [2]", "[3]"... (2ª/3ª fonte)
    description: str = ""
    footprint: str = ""
    value: str = ""
    manufacturer: str = ""
    side: str = ""                 # "TOP" | "BOT" | "TOP+BOT" | "" (desconhecido)
    side_source: str = ""          # "BOM", "Pick & Place", "Gerber", "Gerber (estimado)", "Manual"
    des_side: dict = field(default_factory=dict)   # lado por designador (quando definido item a item)
    ambiguous: set = field(default_factory=set)    # designadores com lado incerto (pior caso na altura)
    tech: str = TECH_SMD
    tech_reason: str = ""
    tech_manual: bool = False
    height: float | None = None    # mm acima da placa
    height_source: str = ""
    pins: int = 2
    row: int = 0
    vri_code: str = ""             # código do item no ERP da VRI (estrutura do Protheus)
    eng_text: str = ""             # texto de engenharia completo (medidas, fabricantes)
    bom_qty: float = 0.0           # quantidade original da estrutura (pode ser fracionária: barra de pinos)

    @property
    def text(self) -> str:
        return " ".join(t for t in (self.part_number, self.footprint, self.description, self.value) if t)

    @property
    def uncertain(self) -> bool:
        return self.tech_reason.startswith("?")


@dataclass
class Bom:
    path: str
    lines: list[BomLine] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)   # campo -> nome da coluna na BOM
    warnings: list[str] = field(default_factory=list)
    structures: dict = field(default_factory=dict)          # estruturas alternativas (Protheus)
    structure: str = ""

    @property
    def name(self) -> str:
        return Path(self.path).name

    def count(self, tech: str, side: str | None = None) -> int:
        if side is None:
            return sum(ln.qty for ln in self.lines if ln.tech == tech)
        return sum(1 for ln in self.lines if ln.tech == tech for _d, s_ in line_sides(ln) if s_ == side)

    def lines_of(self, tech: str) -> list[BomLine]:
        return [ln for ln in self.lines if ln.tech == tech]


# --------------------------------------------------------------------------- #
# Leitura de arquivo
# --------------------------------------------------------------------------- #
_HEADERS = {
    "designator": ["designator", "designators", "designador", "designadores", "reference", "references",
                   "referencia", "referência", "referencias", "referências", "ref", "refs", "ref des",
                   "refdes", "ref. des.", "reference designator", "posicao", "posição", "posições",
                   "posicoes", "localizacao", "localização", "part", "parts", "partreference", "pos"],
    "qty": ["quantity", "qty", "qtd", "qtde", "quantidade", "quant", "qnt", "count"],
    "part_number": ["manufacturer part number", "manufacturer part number 1", "mfr part number",
                    "mfr. part number", "mfg part number", "mfr part #", "mpn", "part number",
                    "partnumber", "part no", "part no.", "part #", "p/n", "pn", "codigo fabricante",
                    "código fabricante", "cod. fabricante", "partnumber fabricante", "part number fabricante",
                    "numero da peca", "número da peça", "codigo", "código", "item code", "libref",
                    "lib ref", "device", "vendor pn", "vendor p/n", "vendor part number", "supplier pn"],
    "manufacturer": ["manufacturer", "manufacturer 1", "mfr", "mfg", "fabricante", "marca", "vendor"],
    "description": ["description", "descricao", "descrição", "desc", "especificacao", "especificação"],
    "footprint": ["footprint", "package", "pattern", "pcb footprint", "encapsulamento", "case",
                  "case/package", "package / case", "pacote", "footprint name"],
    "value": ["value", "valor", "val", "comment", "comentario", "comentário"],
    "side": ["layer", "side", "lado", "camada", "mount side", "placement side", "tb"],
    "height": ["height", "altura", "component height", "max height", "height (mm)", "altura (mm)"],
    "dnp": ["fitted", "dnp", "do not populate", "not fitted", "montar", "populate", "mount", "assembly",
            "status", "nao montar", "não montar", "no mount"],
}


def _norm(s) -> str:
    s = str(s or "").strip().lower()
    s = re.sub(r"\s+", " ", s)
    return s.strip(" :")


def _rows_from_file(path: Path) -> list[list[str]]:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        try:
            import openpyxl
        except ImportError as exc:  # pragma: no cover
            raise ValueError("Leitura de Excel requer a biblioteca 'openpyxl'. Execute: "
                             "pip install -r requirements.txt (ou salve a BOM como CSV).") from exc
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        best: list[list[str]] = []
        for ws in wb.worksheets:   # usa a aba que tiver cabeçalho de BOM reconhecível
            rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True)]
            if _find_header(rows)[0] is not None:
                return rows
            if not best:
                best = rows
        return best
    if ext == ".xls":
        try:
            import xlrd
        except ImportError as exc:  # pragma: no cover
            raise ValueError("Leitura de .xls requer a biblioteca 'xlrd'. Salve a BOM como .xlsx ou CSV.") from exc
        book = xlrd.open_workbook(str(path))
        best = []
        for sh in book.sheets():
            rows = [[_xls_cell(sh.cell_value(r, c)) for c in range(sh.ncols)] for r in range(sh.nrows)]
            if _find_header(rows)[0] is not None or _is_structure(rows):
                return rows
            if not best:
                best = rows
        return best
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    return _rows_from_text(text)


def _is_structure(rows) -> bool:
    from core.bom_protheus import find_structure_header
    return find_structure_header(rows)[0] is not None


def _xls_cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _rows_from_text(text: str) -> list[list[str]]:
    lines = [ln for ln in text.splitlines()]
    sample = "\n".join(lines[:60])
    counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
    delim = max(counts, key=counts.get)
    if counts[delim] == 0:
        # colunas alinhadas por espaços (relatórios texto): separa por 2+ espaços
        return [re.split(r"\s{2,}", ln.strip()) for ln in lines if ln.strip()]
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim)]


def _match_header(cell: str) -> str | None:
    c = _norm(cell)
    if not c:
        return None
    for key, names in _HEADERS.items():
        if c in names:
            return key
    # cabeçalhos compostos ("Manufacturer Part Number 1", "Código Fab. [1]", "Descrição do item")
    if "part" in c and ("number" in c or "num" in c or "#" in c) or c.startswith("mpn"):
        return "part_number"
    if re.match(r"^c[oó]d(?:igo|\.)?\s*(?:do\s*)?fab", c) or re.match(r"^p/?n\s*fab", c):
        return "part_number"
    if c.startswith("designat") or c.startswith("ref"):
        return "designator"
    if c.startswith("descri"):
        return "description"
    if c.startswith("quant") or c.startswith("qt"):
        return "qty"
    if c.startswith("footprint") or c.startswith("encapsul"):
        return "footprint"
    if c.startswith("fabricante") or c.startswith("manufacturer"):
        return "manufacturer"
    return None


def _find_header(rows: list[list[str]]) -> tuple[int | None, dict[str, int]]:
    best: tuple[int | None, dict[str, int], int] = (None, {}, 0)
    for i, row in enumerate(rows[:60]):
        cols: dict[str, int] = {}
        prio: dict[str, int] = {}
        for j, cell in enumerate(row):
            key = _match_header(cell)
            if not key:
                continue
            names = _HEADERS.get(key, [])
            c = _norm(cell)
            rank = names.index(c) if c in names else len(names) // 2
            mnum = re.search(r"\[?\s*(\d)\s*\]?\s*$", c)
            if mnum and c not in names:
                rank += int(mnum.group(1))          # "[1]" antes de "[2]" e "[3]"
            if key not in cols or rank < prio[key]:
                cols[key], prio[key] = j, rank
        # "Part" (Eagle) só é designador se não houver outra coluna de designador
        score = len(cols)
        if ("designator" in cols or "qty" in cols) and score >= 2 and score > best[2]:
            best = (i, cols, score)
    return best[0], best[1]


# --------------------------------------------------------------------------- #
# Designadores
# --------------------------------------------------------------------------- #
_RE_DESIG = re.compile(r"^(?:[A-Za-z_]{1,6}\d{1,5}[A-Za-z]?|PCI|PCB|PCBA)$", re.I)
_RE_RANGE = re.compile(r"^([A-Za-z_]+)(\d+)\s*(?:-|–|\.\.|:|~)\s*(?:([A-Za-z_]+))?(\d+)$")


def expand_designators(text: str) -> list[str]:
    out: list[str] = []
    for tok in re.split(r"[,;\s/]+", str(text or "").strip()):
        tok = tok.strip().strip('"')
        if not tok:
            continue
        m = _RE_RANGE.match(tok)
        if m and (m.group(3) is None or m.group(3).upper() == m.group(1).upper()):
            a, b = int(m.group(2)), int(m.group(4))
            if 0 < b - a <= 500:
                out += [f"{m.group(1)}{k}" for k in range(a, b + 1)]
                continue
        out.append(tok)
    # junta faixas escritas com espaço ("R1 - R5")
    res: list[str] = []
    i = 0
    while i < len(out):
        if i + 2 < len(out) and out[i + 1] in ("-", "–", "..", "a", "to"):
            m1, m2 = re.match(r"^([A-Za-z_]+)(\d+)$", out[i]), re.match(r"^([A-Za-z_]+)?(\d+)$", out[i + 2])
            if m1 and m2:
                a, b = int(m1.group(2)), int(m2.group(2))
                if 0 < b - a <= 500:
                    res += [f"{m1.group(1)}{k}" for k in range(a, b + 1)]
                    i += 3
                    continue
        res.append(out[i])
        i += 1
    return res


# --------------------------------------------------------------------------- #
# Classificação SMD / PTH / mecânico / não montar
# --------------------------------------------------------------------------- #
_RE_NAO = re.compile(r"(\bdnp\b|\bdnf\b|\bnm\b|n[aã]o\s*montar|n[aã]o\s*monta|not\s*fitted|do\s*not\s*(?:populate|place|mount)|"
                     r"\bno\s*mount|fiducia|\bfid\d*\b|mounting\s*hole|mountinghole|furo\s*de\s*fixa|"
                     r"test\s*point|testpoint|ponto\s*de\s*teste|\blogo\b|net\s*tie|solder\s*jumper|"
                     r"jumper\s*de\s*solda|placa\s*de\s*circuito|circuito\s*impresso|bare\s*board)",
                     re.I)
_RE_MEC = re.compile(r"(parafuso|\bparaf\b|porca|arruela|espa[cç]ador|separador|distanciador|dissipador|\bdissip\b|"
                     r"suporte\s*(?:de\s*)?fixa|suporte\b|isolador|silglass|bucha\s*isolante|heat\s*sink|"
                     r"heatsink|\bscrew|\bnut\b|washer|spacer|standoff|rebite|rivet|etiqueta|label|adesivo|"
                     r"gabinete|enclosure|caixa\s*pl[aá]stica|abra[cç]adeira|cable\s*tie|pasta\s*t[eé]rmica|"
                     r"thermal\s*(?:pad|paste)|isolador\s*(?:de\s*)?mica|mica\b)", re.I)

_RE_SMD_TXT = re.compile(r"(\bsmd\b|\bsmt\b|\bsmd[-_]|[-_]smd\b|surface\s*mount|montagem\s*superficial|"
                         r"(?<![\d.])(?:0201|0402|0603|0805|1008|1206|1210|1812|2010|2220|2512)(?![\d.])|_smd|"
                         r"\bsot-?\d|\bsod-?\d|\bsoic|\bso-?\d+\b|\bsop-?\d|\bssop|\btssop|\bmsop|\bqfn|\bdfn|"
                         r"\bqfp|\blqfp|\btqfp|\bbga|\blga|\bplcc|\bdpak|d2pak|to-?252|to-?263|to-?277|powerpak|"
                         r"\bsma\b|\bsmb\b|\bsmc\b|do-?214|melf|minimelf|\bsod\b|to-?236|\bwson|\bvson|\buson|\bson-?\d|"
                         r"case\s*[a-e]\b|chip\s*(?:resistor|capacitor|led|inductor)|\bchip\b|plcc-?\d|"
                         r"hc-?49\s*/?\s*s?\s*smd|hc49smd|smd\s*hc|\b(?:3225|2520|2016|5032|7050)\b|"
                         r"\bv-?chip|\bsmd\s*elec)", re.I)
_RE_PTH_TXT = re.compile(r"(\btht\b|\bpth\b|through\s*hole|throughhole|thru\s*hole|\bdip-?\d*|\bpdip|"
                         r"\bsip-?\d|\bzip-?\d|to-?92|to-?220|to-?247|to-?3p|to-?126|to-?218|\bto-?3\b|"
                         r"\baxial|\bradial|cp_radial|c_disc|disco\b|cer[aâ]mico\s*disco|hc-?49\s*/?\s*u\b|hc-?49(?!.*smd)|"
                         r"pin\s*header|pinheader|pin_header|barra\s*de\s*pinos|\bheader\b|\bhdr\b|"
                         r"\bborne|terminal\s*block|\bkre\b|\bmolex\b(?!.*smd)|\bkk\b|idc|"
                         r"rel[eé]\b|\brelay|buzzer|transformador|transformer|trimpot|potenci[oô]metro|"
                         r"potentiometer|\bjack\b|banana|fus[ií]vel\s*(?:de\s*)?vidro|porta\s*fus[ií]vel|"
                         r"fuse\s*holder|\bled\s*(?:3|5|8|10)\s*mm|\b(?:3|5)\s*mm\s*led|display\s*7|7\s*seg|"
                         r"\bp2\b|\bp4\b|\bdb-?(?:9|15|25)\b|\brj-?(?:11|12|45)\b(?!.*smd)|\busb\s*(?:tipo|type)\s*b\b|"
                         r"\bvaristor|\bvdr\b|\bntc\b(?!.*(?:0402|0603|0805|smd))|\bptc\b(?!.*(?:0603|0805|1206|1812|smd))|"
                         r"eletrol[ií]tico(?!.*smd)|electrolytic(?!.*smd)|\b[_\-]th\b|[_\-]tht\b|_thd\b|"
                         r"\d-?sip\b|\bdo-?(?:41|15|35|201|204)\b|\btrafo\b|jumper\s*(?:de\s*)?fio|fio\s*nu|"
                         r"wire\s*jumper|conector(?!.*(?:smd|smt))|connector(?!.*(?:smd|smt))|termistor(?!.*smd)|thermistor(?!.*smd)|ponte\s*retificadora(?!.*smd))", re.I)

# prefixos de part number (fabricantes comuns no Brasil)
_PN_SMD = re.compile(r"^(grm|gcm|gcj|grt|lqh|lqm|lqw|blm|nfm|cl\d\d|cga|c\d{4}[a-z]|cc\d{4}|cl05|cl10|cl21|cl31|"
                     r"rc\d{4}|rt\d{4}|ac\d{4}|erj|erb|crcw|rmcf|rncf|crg|cr\d{4}|wr\d{2}|mcr\d|esr\d|"
                     r"mmbt|mmbd|mmbz|mmsz|bzt52|bav99|bas\d|bat54|1n4148w|ll4148|ll41|s1[a-m]\b|s2[a-m]|"
                     r"ss\d{2}|sm\d{4}|smbj|smaj|smcj|es[123][a-j]|us1|m[1-7]\b|mbrs|stps\d+[a-z]*u|"
                     r"bc8[0-9]{2}|bc85|bc86|bss\d|2n7002|ao\d{4}|si\d{4}|irlml|fdn|ndt|dmg\d|"
                     r"lm\d+(?:[a-z]*)?(?:dr|dt|m|ma|mx|dbv|dgk|pw|d)\b|tl431[a-z]*(?:dbz|cdbz)|ams1117|ap\d{4}|"
                     r"stm32|esp32|atmega\d+[a-z]*-(?:au|mu)|pic\d+[a-z]*-?i/(?:sl|so|ss|ml|pt)|"
                     r"74(?:hc|hct|lvc|ahc|lv)\d+[a-z]*(?:d|pw|dr|bq)\b|tps\d|lt\d+.*#?pbf|ncp\d|mic\d|"
                     r"tcr\d|xc6206|rt9\d|kss|ws2812b|apa102|lte?d?-?s|19-217|kp-?\d+|apt\d{4}|"
                     r"tsm|abm\d|fa-?\d{3}|7m\d|ecs-?\d+.*-?(?:cdx|mv)|tlv\d|opa\d+.*(?:dbv|d|dgk)\b)",
                     re.I)
# sufixo de encapsulamento SMD (TI: DBV/DCK/DGK/PW...; ADI: ARMZ/ARZ/BRMZ; Maxim: ESA/EUA/EUT...)
_PN_SMD_SUFFIX = re.compile(r"(?:i?dbv|dck|dgk|dgs|drl|dsg|dbz|pw|ddc|dcu|yzp)r?t?$|"
                            r"\d(?:a|b)(?:rm|rz|rmz|ujz|cpz|cp)z?(?:-r7|-rl|-reel7?)?$|"
                            r"\d[ce](?:sa|ua|ut|ka|ee|ue|tb)\+?t?$", re.I)
_PN_PTH = re.compile(r"^(irfb|irfp|irfi|kbu|kbp|gbu|gbj|jnr|mf72|mf73|1n400\d|1n540\d|1n4148(?!w)|1n47\d\d|bzx55|bzx79|bc5[0-9]{2}|bc3\d\d|2n2222|2n3904|"
                     r"2n3906|tip\d|irf[a-z]?\d+(?!.*(?:s|strl|trpbf))|irfz|irl\d+(?!.*s)|lm78\d{2}(?!.*(?:dt|mdt))|"
                     r"l78\d{2}(?!.*(?:dt|cdt|abd))|lm317t|lm7805|7805|7812|ua78|pc817(?!.*(?:s|smd))|"
                     r"4n2\d|moc30|ne555p|lm358n|lm324n|.*-?p\b(?=.*dip)|kf\d{3}|kre|bor[nm]e|"
                     r"b\d+b-xh|xh-|kk-|5566|39-?\d{3}|22-?\d{2}-?\d{4}|ph-|jst\s*xh|"
                     r"b3f-|kmr|tact|ts-?\d{4}|hc-?49u|hc49u|atmega\d+[a-z]*-(?:pu)|pic\d+[a-z]*-?i/p\b)",
                     re.I)
_DESIG_HINT = {"J": TECH_PTH, "P": TECH_PTH, "CN": TECH_PTH, "X": TECH_PTH, "K": TECH_PTH,
               "RL": TECH_PTH, "BZ": TECH_PTH, "LS": TECH_PTH, "T": TECH_PTH, "TR": TECH_PTH, "TF": TECH_PTH,
               "RT": TECH_PTH, "NTC": TECH_PTH,
               "F": TECH_PTH, "RV": TECH_PTH, "VR": TECH_PTH, "SW": TECH_PTH, "S": TECH_PTH}


def _prefix(desig: str) -> str:
    m = re.match(r"^([A-Za-z]+)", desig or "")
    return m.group(1).upper() if m else ""


def classify_line(ln: BomLine) -> tuple[str, str]:
    """Retorna (tecnologia, motivo). Motivo iniciado por '?' = classificação incerta."""
    fp, desc, pn, val = ln.footprint, ln.description, ln.part_number, ln.value
    alltxt = " ".join((pn, fp, desc, val))
    bare_board = bool(re.match(r"^\s*(?:pci|pcb|placa)\b", desc, re.I)) and not re.search(
        r"conector|potenci|capacitor|resistor|transistor|diodo|\bci\b", desc, re.I)
    if (_RE_NAO.search(alltxt) or bare_board or (ln.designators and all(_prefix(d) in ("PCI", "PCB") for d in ln.designators))
            or (ln.designators and all(_prefix(d) in ("FID", "MH", "TP", "H") for d in ln.designators)
                and not pn and not desc.strip())):
        return TECH_NAO, "não montado / não é componente"
    if _RE_MEC.search(" ".join((desc, fp, pn))):
        return TECH_MEC, "item mecânico"
    # 1) footprint (mais confiável) - "smd" explícito ganha de nomes ambíguos
    for src, txt in (("footprint", fp), ("descrição", desc + " " + val), ("part number", pn)):
        if not txt.strip():
            continue
        s_smd, s_pth = _RE_SMD_TXT.search(txt), _RE_PTH_TXT.search(txt)
        if s_smd and s_pth:
            if re.search(r"\bsmd\b|\bsmt\b|surface", txt, re.I):
                return TECH_SMD, f"{src}: {s_smd.group(0).strip()}"
            if re.search(r"\btht\b|\bpth\b|through", txt, re.I):
                return TECH_PTH, f"{src}: {s_pth.group(0).strip()}"
            # ex.: "CAP ELET 100uF 25V 6.3x5.4 SMD" já tratado; senão o tamanho de chip decide
            return TECH_SMD, f"{src}: {s_smd.group(0).strip()}"
        if s_smd:
            return TECH_SMD, f"{src}: {s_smd.group(0).strip()}"
        if s_pth:
            return TECH_PTH, f"{src}: {s_pth.group(0).strip()}"
    # 2) prefixo do part number
    pn_s = pn.strip()
    if pn_s:
        if _PN_SMD.search(pn_s) or _PN_SMD_SUFFIX.search(pn_s):
            return TECH_SMD, f"part number {pn_s}"
        if _PN_PTH.search(pn_s):
            return TECH_PTH, f"part number {pn_s}"
    # 3) designador (fraco)
    pref = _prefix(ln.designators[0]) if ln.designators else ""
    if pref in _DESIG_HINT:
        return _DESIG_HINT[pref], f"? designador {pref} (confirme)"
    return TECH_SMD, "? sem indicação (assumido SMD - confirme)"


# --------------------------------------------------------------------------- #
# Número de terminais e altura
# --------------------------------------------------------------------------- #
def estimate_pins(ln: BomLine) -> int:
    txt = f"{ln.footprint} {ln.description} {ln.part_number}"
    m = re.search(r"(?<![\d.,])([1-4])\s*[xX×]\s*(\d{1,2})(?![\d.,])", txt)
    if m and re.search(r"header|barra|pin|conector|connector|hdr|idc|socket|soquete|box", txt, re.I):
        a, b = int(m.group(1)), int(m.group(2))
        if a <= 4 and b <= 60:
            return a * b
    m = re.search(r"sot-?23(?:[-_](\d))?(?!\d)", txt, re.I)
    if m and not re.search(r"sot-?23[-_]?\d{2}", txt, re.I):
        return int(m.group(1)) if m.group(1) else 3
    if re.search(r"modo\s*comum|common\s*mode|\bdlw\d", txt, re.I):
        return 4                       # choke de modo comum: 2 enrolamentos
    m = re.search(r"\b22-(?:11|23|27|28)-\d(\d{2})\d\b", txt)
    if m and 2 <= int(m.group(1)) <= 40:
        return int(m.group(1))         # Molex KK 254 (22-27-2041 = 4 vias)
    m = re.search(r"(?:dip|soic|so|sop|ssop|tssop|msop|qfn|dfn|qfp|lqfp|tqfp|plcc|sip|zip|bga|lga|son|"
                  r"sot-?23|sot|header|hdr|pinheader|conn|conector|borne|kre|molex)[-_ ]?(\d{1,3})", txt, re.I)
    if m:
        n = int(m.group(1))
        if re.match(r"sot", m.group(0), re.I) and n in (23, 223, 89, 323, 363, 563, 143):
            return {23: 3, 223: 4, 89: 3, 323: 3, 363: 6, 563: 6, 143: 4}[n]
        if 2 <= n <= 400:
            return n
    m = re.search(r"\b(\d{1,3})\s*(?:pinos|pins|pin|p|vias|posi[cç][oõ]es|ways|way|terminais|polos|pólos)\b", txt, re.I)
    if m and 1 <= int(m.group(1)) <= 200:
        return int(m.group(1))
    if re.search(r"to-?220|to-?92|to-?126|to-?247|to-?3p|sot-?23\b|sot-?89|dpak|to-?252", txt, re.I):
        return 3
    if re.search(r"sot-?223|d2pak|to-?263", txt, re.I):
        return 4
    if re.search(r"tact|t[aá]ctil|push\s*button|b3f|ts-?\d{4}", txt, re.I):
        return 4
    if re.search(r"display\s*7|7\s*seg", txt, re.I):
        return 10
    return 2


# altura acima da placa (mm) por encapsulamento / família - valores típicos de catálogo
_HEIGHT_TABLE: list[tuple[str, float]] = [
    (r"(?<![\d.])0201(?!\d)", 0.3), (r"(?<![\d.])(?:0402|1005)(?!\d)", 0.5),
    (r"(?<![\d.])(?:0603|1608)(?!\d)", 0.9), (r"(?<![\d.])(?:0805|2012)(?!\d)", 1.3),
    (r"(?<![\d.])(?:1206|3216)(?!\d)", 1.6), (r"(?<![\d.])(?:1210|3225)(?!\d)", 2.0),
    (r"(?<![\d.])(?:1812|2010|2220|2512)(?!\d)", 2.5),
    (r"sot-?23|sot-?323|sod-?323|sod-?523", 1.1), (r"sod-?123", 1.35), (r"sot-?89", 1.6),
    (r"sot-?223", 1.8), (r"\bsma\b|do-?214ac", 2.4), (r"\bsmb\b|do-?214aa", 2.5), (r"\bsmc\b|do-?214ab", 2.6),
    (r"melf", 2.5), (r"d2pak|to-?263", 4.6), (r"dpak|to-?252", 2.4),
    (r"\bqfn|\bdfn|\bson", 1.0), (r"\btssop|\bmsop|\bssop", 1.2), (r"\bsoic|\bso-?\d|\bsop", 1.75),
    (r"lqfp|tqfp", 1.6), (r"\bqfp", 3.4), (r"\bbga", 1.8), (r"plcc", 4.6),
    (r"hc-?49\s*/?\s*s|hc49s", 4.0), (r"hc-?49", 13.5), (r"\b(?:3225|2520|2016|5032|7050)\b", 1.0),
    (r"case\s*[ab]\b", 1.9), (r"case\s*[cd]\b", 2.8),
    (r"to-?220", 19.0), (r"to-?247|to-?3p", 21.0), (r"to-?126", 11.0), (r"to-?92", 10.0),
    (r"\bdip|\bpdip", 5.0), (r"pin\s*header|pinheader|barra\s*de\s*pinos|\bheader|\bhdr", 8.5),
    (r"idc|box\s*header", 9.0), (r"borne|terminal\s*block|\bkre\b", 10.0),
    (r"molex|kk\b|xh-|jst", 7.5), (r"rel[eé]\b|relay", 15.5), (r"buzzer", 10.0),
    (r"\bet-?(?:35|40)\b|\bee-?(?:35|40)\b", 35.0), (r"\b(?:et|ee|ef)-?2\d\b", 25.0),
    (r"transformador|transformer|\btrafo\b", 25.0), (r"modo\s*comum|common\s*mode", 25.0),
    (r"multivoltas|multi-?turn|\b3296|trimpot", 10.0), (r"potenci[oô]metro|potentiometer", 20.0),
    (r"display\s*7|7\s*seg", 8.0), (r"\bled\s*(?:3|5)\s*mm|(?:3|5)\s*mm\s*led", 8.7),
    (r"tact|t[aá]ctil|push\s*button|b3f|ts-?\d{4}", 7.0), (r"\bjack|\bp2\b|\bp4\b", 11.0),
    (r"rj-?45", 13.5), (r"db-?9|db-?15|db-?25", 12.5), (r"usb", 7.0), (r"fus[ií]vel|fuse", 8.0),
    (r"axial", 4.0), (r"disco|c_disc|cer[aâ]mico", 7.0), (r"radial|eletrol|electrol", 13.0),
    (r"varistor|vdr|ntc|ptc", 12.0), (r"(?:indutor|inductor|choke).*\bsmd\b|\bsmd\b.*(?:indutor|inductor)", 7.0),
    (r"indutor|inductor|choke", 15.0),
]


def _num(s: str) -> float:
    return float(s.replace(",", "."))


def estimate_height(ln: BomLine) -> tuple[float, str]:
    # 1) part number (datasheet / base de alturas / distribuidores) - maior entre os alternativos
    from core.heights import lookup
    hit = lookup([ln.part_number, *ln.alt_part_numbers, getattr(ln, "vri_code", "")])
    if hit:
        return hit
    txt = f"{ln.footprint} {ln.description} {ln.value} {ln.part_number} {getattr(ln, 'eng_text', '')}"
    m = re.search(r"(?:\bh\s*[=:]?\s*|altura\s*[=:]?\s*|height\s*[=:]?\s*)(\d+(?:[.,]\d+)?)\s*mm", txt, re.I)
    if m:
        return _num(m.group(1)), "descrição (H)"
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:mm)?\s*[xX×*]\s*(\d+(?:[.,]\d+)?)\s*(?:mm)?\s*[xX×*]\s*(\d+(?:[.,]\d+)?)\s*(?:mm)?", txt, re.I)
    if m and not re.search(r"header|barra|pin|hdr|idc", txt, re.I):
        h = _num(m.group(3))
        if 0.2 <= h <= 60:
            return h, "descrição (C x L x A)"
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)\s*mm", txt) or \
        (re.search(r"eletrol|electrol|\belco\b|caneca|radial", txt, re.I) and
         re.search(r"(?:caneca|\(|di[aâ]m\.?|\dv)\s*(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)", txt, re.I))
    if m and re.search(r"eletrol|electrol|radial|cap|capacitor|alum|\bcp\b|\bcap\b|\belco\b|caneca", txt, re.I):
        h = _num(m.group(2))
        if 2 <= h <= 60:
            return h + (0.3 if ln.tech == TECH_SMD else 1.5), "descrição (Ø x A)"
    m = re.search(r"\bd\s*(\d+(?:[.,]\d+)?)\s*(?:mm)?\s*[_\-]?\s*h\s*(\d+(?:[.,]\d+)?)", txt, re.I)
    if m:
        return _num(m.group(2)) + (0.3 if ln.tech == TECH_SMD else 1.5), "footprint (D/H)"
    # dissipador: "22X20X27" (C x L x A) já tratado acima; "85X70 MM" = comprimento x altura
    if re.search(r"dissip|heat\s*sink", txt, re.I):
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*[xX×]\s*(\d+(?:[.,]\d+)?)", txt)
        if m:
            return _num(m.group(2)), "descrição do dissipador (C x A)"
    # tântalo SMD pelo "case" (EIA 3216/3528/6032/7343)
    if re.search(r"t[aâ]ntal", txt, re.I) and ln.tech == TECH_SMD:
        m = re.search(r"case\s*([a-ehx])\b", txt, re.I)
        hh = {"A": 1.8, "B": 2.1, "C": 2.8, "D": 3.1, "E": 4.3, "X": 4.3, "H": 4.3}
        if m:
            return hh[m.group(1).upper()], f"tântalo case {m.group(1).upper()} (EIA)"
        return 3.1, "ESTIMADA: tântalo SMD (case D)"
    # eletrolítico radial sem medidas: tamanho típico pela capacitância x tensão (CV)
    if re.search(r"eletrol|electrol|radial|\bcap", txt, re.I):
        cap = re.search(r"(\d+(?:[.,]\d+)?)\s*(u|µ|μ)f", txt, re.I)
        volt = re.search(r"(\d+(?:[.,]\d+)?)\s*v(?:dc|cc)?\b", txt, re.I)
        if cap and volt and _num(cap.group(1)) >= 1.0 and ln.tech == TECH_SMD and re.search(r"eletrol|electrol|elco", txt, re.I):
            cv = _num(cap.group(1)) * _num(volt.group(1))
            # SMD (V-chip): 4x5,4 / 6,3x7,7 / 8x10,5 / 10x10,5 / 12,5x13,5 / 16x16,5
            for lim, h in ((100, 5.8), (1000, 7.9), (4000, 10.5), (10000, 10.5), (25000, 13.5)):
                if cv <= lim:
                    return h, f"ESTIMADA: tamanho típico SMD p/ {cap.group(0)} {volt.group(0)} (confirme no datasheet)"
            return 16.5, f"ESTIMADA: tamanho típico SMD p/ {cap.group(0)} {volt.group(0)}"
        if cap and volt and _num(cap.group(1)) >= 1.0:
            cv = _num(cap.group(1)) * _num(volt.group(1))
            # (CV µF·V, altura típica do corpo mm): 6,3x11 / 10x12,5 / 12,5x20 / 18x31,5 / 30x40 / snap-in
            for lim, h in ((150, 7.0), (3000, 11.0), (15000, 13.0), (40000, 20.0), (80000, 25.0),
                           (130000, 31.5), (200000, 40.0)):
                if cv <= lim:
                    return h + 1.5, f"ESTIMADA: tamanho típico p/ {cap.group(0)} {volt.group(0)} (confirme no datasheet)"
            return 45.0 + 1.5, f"ESTIMADA: tamanho típico p/ {cap.group(0)} {volt.group(0)} (snap-in)"
    for pat, h in _HEIGHT_TABLE:
        if re.search(pat, txt, re.I):
            return h, "ESTIMADA: tabela de encapsulamentos"
    return (10.0 if ln.tech == TECH_PTH else 1.5), "ESTIMADA: padrão (sem dado na BOM)"


def _parse_height_cell(v: str) -> float | None:
    s = str(v or "").strip().lower().replace(",", ".")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(mm|mil|in|inch|\")?$", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2) or ("mil" if val > 100 else "mm")
    if unit == "mil":
        val *= 0.0254
    elif unit in ("in", "inch", '"'):
        val *= 25.4
    return val if 0.05 <= val <= 150 else None


def _parse_side(v: str) -> str:
    s = _norm(v)
    if not s:
        return ""
    if re.search(r"bot|bottom|inferior|\bb\b|baixo|solder|verso|lado\s*b", s):
        return "BOT"
    if re.search(r"top|superior|\bt\b|cima|component|lado\s*a", s):
        return "TOP"
    return ""


def _is_dnp(v: str) -> bool:
    s = _norm(v)
    return bool(s) and bool(re.search(r"not\s*fitted|^no$|^n$|^não$|^nao$|dnp|dnf|n[aã]o\s*montar|^false$|^0$|"
                                      r"do\s*not", s))


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
def parse_bom(path: str | Path) -> Bom:
    path = Path(path)
    rows = _rows_from_file(path)
    return parse_bom_rows(rows, str(path))


def parse_bom_rows(rows: list[list[str]], name: str = "BOM") -> Bom:
    from core.bom_protheus import find_structure_header, parse_structure_rows
    if find_structure_header(rows)[0] is not None:       # "Consulta das Estruturas" do Protheus
        return parse_structure_rows(rows, name)
    bom = Bom(name)
    hdr, cols = _find_header(rows)
    if hdr is None:
        raise ValueError("Cabeçalho da BOM não reconhecido: a planilha precisa de uma coluna de "
                         "designadores (Designator/Referência) ou de quantidade (Qty/Quantidade).")
    header = rows[hdr]
    bom.columns = {k: str(header[j]).strip() for k, j in cols.items()}
    alt_cols = [j for j, c in enumerate(header) if j != cols.get("part_number") and _match_header(c) == "part_number"
                and not re.match(r"^(libref|lib ref|device|c[oó]digo|codigo|item code)$", _norm(c))]

    def cell(row, key) -> str:
        j = cols.get(key)
        if j is None or j >= len(row):
            return ""
        return str(row[j] or "").strip()

    seen_des: set[str] = set()
    for r, row in enumerate(rows[hdr + 1:], start=hdr + 2):
        if not any(str(c or "").strip() for c in row):
            continue
        raw_des = cell(row, "designator")
        des = [d for d in expand_designators(raw_des) if _RE_DESIG.match(d)]
        if raw_des and not des and ("\n" in raw_des or len(raw_des) > 40):
            continue                     # nota/observação no rodapé da lista
        qtxt = cell(row, "qty").replace(",", ".")
        try:
            qty = int(round(float(qtxt))) if qtxt else 0
        except ValueError:
            qty = 0
        if not des and qty <= 0:
            continue
        if not des and not any(cell(row, k) for k in ("part_number", "description", "footprint", "value")):
            continue          # linha de total ("Quantity: 15") no rodapé da lista
        if des and re.match(r"^(designator|reference|ref)", des[0], re.I):
            continue          # cabeçalho repetido
        n = len(des) if des else qty
        alts = []
        for j in alt_cols:
            v = str(row[j] or "").strip() if j < len(row) else ""
            if v and v not in ("-", "—") and v != cell(row, "part_number") and v not in alts:
                alts.append(v)
        ln = BomLine(designators=des, qty=n, part_number=cell(row, "part_number"), alt_part_numbers=alts,
                     description=cell(row, "description"), footprint=cell(row, "footprint"),
                     value=cell(row, "value"), manufacturer=cell(row, "manufacturer"), row=r)
        if des and qty > 0 and qty != len(des) and not set(d.upper() for d in des) <= seen_des:
            bom.warnings.append(f"Linha {r}: quantidade {qty} diferente de {len(des)} designador(es) "
                                f"({', '.join(des[:4])}{'...' if len(des) > 4 else ''}): usado {len(des)}.")
        side = _parse_side(cell(row, "side"))
        if side:
            ln.side, ln.side_source = side, "BOM"
        tech, reason = classify_line(ln)
        if _is_dnp(cell(row, "dnp")):
            tech, reason = TECH_NAO, "marcado como não montar"
        elif qtxt and qty == 0:
            tech, reason = TECH_NAO, "quantidade 0 (não montar)"
        ln.tech, ln.tech_reason = tech, reason
        # acessório de um componente já listado (dissipador, suporte, parafuso, isolador do Q2...):
        # mesmos designadores de uma linha anterior -> item mecânico, não é outro componente
        if des and tech not in (TECH_NAO,) and set(d.upper() for d in des) <= seen_des:
            tech, reason = TECH_MEC, "acessório de " + ", ".join(des[:4]) + ("..." if len(des) > 4 else "")
            ln.tech, ln.tech_reason = tech, reason
        if tech in (TECH_SMD, TECH_PTH):
            seen_des.update(d.upper() for d in des)
        ln.pins = estimate_pins(ln)
        h = _parse_height_cell(cell(row, "height"))
        if h is not None:
            ln.height, ln.height_source = h, "BOM (coluna)"
        else:
            ln.height, ln.height_source = estimate_height(ln)
        bom.lines.append(ln)
    if not bom.lines:
        raise ValueError("Nenhum item encontrado na BOM.")
    return bom


def refresh_line(ln: BomLine) -> None:
    """Recalcula terminais e altura estimada após mudança manual de tecnologia."""
    ln.pins = estimate_pins(ln)
    if not ln.height_source.startswith("BOM") and ln.height_source != "Manual":
        ln.height, ln.height_source = estimate_height(ln)


def line_sides(ln: BomLine) -> list[tuple[str, str]]:
    """(designador, lado) de cada unidade da linha."""
    names = ln.designators or [f"{ln.part_number or 'item'}#{k + 1}" for k in range(ln.qty)]
    return [(d, ln.des_side.get(d) or (ln.side if ln.side in ("TOP", "BOT") else "TOP")) for d in names]


def _set_line_side(ln: BomLine, source: str) -> None:
    sides = {s_ for _d, s_ in line_sides(ln)}
    ln.side = sides.pop() if len(sides) == 1 else "TOP+BOT"
    ln.side_source = source


def assign_sides(bom: Bom, geo=None, placements=None) -> None:
    """Define o lado de montagem dos itens sem lado na BOM.

    Ordem: coluna de lado da BOM / ajuste manual > Pick & Place (designador) > Gerber. No Gerber,
    cada unidade da BOM é casada com um componente detectado de mesma tecnologia e mesmo número de
    terminais (ex.: barra 2x13 = 26 furos). Quando o casamento é ambíguo (vários itens de 2 terminais
    em lados diferentes), o lado é estimado e a altura considera o pior caso.
    """
    pnp_side = {str(p.designator).upper(): p.side for p in (placements or [])}
    for ln in bom.lines:
        ln.ambiguous = set()
        if ln.side_source in ("BOM", "Manual"):
            ln.des_side = {}
            continue
        ln.des_side, ln.side, ln.side_source = {}, "", ""
        found = {d: pnp_side[d.upper()] for d in ln.designators if d.upper() in pnp_side}
        if found and len(found) == len(ln.designators):
            ln.des_side = found
            _set_line_side(ln, "Pick & Place")
    if geo is None:
        for ln in bom.lines:
            if not ln.side_source:
                ln.side, ln.side_source = "TOP", "padrão (TOP)"
        return
    for tech in (TECH_SMD, TECH_PTH):
        lines = [ln for ln in bom.lines if ln.tech == tech]
        # vagas detectadas no Gerber: (lado, terminais); descontam as já definidas pela BOM/P&P
        slots = [(c.side, int(c.terminals)) for c in geo.components if c.kind == tech]
        fixed = [(s_, ln.pins) for ln in lines if ln.side_source for _d, s_ in line_sides(ln)]
        for s_, pins in fixed:
            for k, (gs, gt) in enumerate(slots):
                if gs == s_ and gt == pins:
                    slots.pop(k)
                    break
            else:
                for k, (gs, _gt) in enumerate(slots):
                    if gs == s_:
                        slots.pop(k)
                        break
        pend_lines = [ln for ln in lines if not ln.side_source]
        if not pend_lines:
            continue
        rem = {"TOP": [gt for gs, gt in slots if gs == "TOP"], "BOT": [gt for gs, gt in slots if gs == "BOT"]}

        def place(ln: BomLine, side: str, amb: bool, pins: int | None = None) -> None:
            for d, _s in line_sides(ln):
                ln.des_side[d] = side
                if amb:
                    ln.ambiguous.add(d)
            lst = rem[side]
            for _ in range(ln.qty):      # consome vagas do lado escolhido
                if not lst:
                    break
                p_ = pins if pins is not None else ln.pins
                k = min(range(len(lst)), key=lambda i: abs(lst[i] - p_))
                lst.pop(k)
            _set_line_side(ln, "Gerber (estimado)" if amb else "Gerber")

        if not rem["BOT"] or not rem["TOP"]:
            side = "BOT" if rem["BOT"] and not rem["TOP"] else "TOP"
            for ln in pend_lines:
                place(ln, side, False)
            continue
        # 1) mesmo número de terminais: a linha inteira vai para o lado que comporta a quantidade
        later: list[BomLine] = []
        for ln in sorted(pend_lines, key=lambda x: (-x.qty, -x.pins)):
            nt, nb = rem["TOP"].count(ln.pins), rem["BOT"].count(ln.pins)
            if not nt and not nb:
                later.append(ln)
                continue
            ft, fb = ln.qty <= nt, ln.qty <= nb
            if ft and fb:
                place(ln, "TOP" if nt >= nb else "BOT", True)
            elif ft or fb:
                place(ln, "TOP" if ft else "BOT", False)
            else:   # mais itens na BOM que no Gerber: lado com mais vagas
                place(ln, "TOP" if nt >= nb else "BOT", min(nt, nb) >= 0.5 * ln.qty)
        # 2) sem par exato: lado com a vaga de terminais mais próxima
        for ln in later:
            dist = {s_: (min(abs(t - ln.pins) for t in rem[s_]) if rem[s_] else 10 ** 6) for s_ in ("TOP", "BOT")}
            side = min(dist, key=dist.get)
            other = "BOT" if side == "TOP" else "TOP"
            amb = dist[other] < 10 ** 6 and dist[other] - dist[side] <= max(1, 0.25 * ln.pins)
            place(ln, side, amb)
    for ln in bom.lines:
        if not ln.side_source:
            ln.side, ln.side_source = (ln.side or "TOP"), "padrão (TOP)"


def heights_by_side(bom: Bom) -> dict[str, tuple[float, str]]:
    """Maior altura (mm) e designador do componente mais alto em cada lado. Unidades com lado
    incerto entram nos dois lados (pior caso)."""
    out: dict[str, tuple[float, str]] = {"TOP": (0.0, ""), "BOT": (0.0, "")}
    comp_side = {d.upper(): s_ for ln in bom.lines if ln.tech in (TECH_SMD, TECH_PTH) for d, s_ in line_sides(ln)}
    for ln in bom.lines:
        if ln.height is None:
            continue
        if ln.tech == TECH_MEC and re.search(r"dissip|heat\s*sink", ln.description + ln.footprint, re.I):
            # dissipador montado na placa: mesmo lado do componente que ele refrigera
            for d in ln.designators or ["dissipador"]:
                side = comp_side.get(d.upper(), "TOP")
                if ln.height > out[side][0]:
                    out[side] = (ln.height, f"dissipador de {d}")
            continue
        if ln.tech not in (TECH_SMD, TECH_PTH):
            continue
        for d, side in line_sides(ln):
            for s_ in (("TOP", "BOT") if d in ln.ambiguous else (side,)):
                if ln.height > out[s_][0]:
                    out[s_] = (ln.height, d if ln.designators else (ln.part_number or "item"))
    return out


def assembled_height(bom: Bom) -> tuple[float, str]:
    """Altura total da placa montada (mm): espessura + componente mais alto de cada lado.

    No lado oposto a um PTH sem componentes, considera a sobra de terminal após o corte.
    """
    hs = heights_by_side(bom)
    top, bot = hs["TOP"][0], hs["BOT"][0]
    pth = {s_ for ln in bom.lines if ln.tech == TECH_PTH for _d, s_ in line_sides(ln)}
    if "TOP" in pth:
        bot = max(bot, PTH_LEAD_PROTRUSION_MM)
    if "BOT" in pth:
        top = max(top, PTH_LEAD_PROTRUSION_MM)
    total = BOARD_THICKNESS_MM + top + bot

    def part(side, val):
        who = hs[side][1] if hs[side][1] and hs[side][0] >= val else "sobra de terminal PTH" if val else ""
        return f"{side} {val:.1f}".replace(".", ",") + (f" ({who})" if who else "")

    detail = f"PCI {BOARD_THICKNESS_MM:.1f}".replace(".", ",") + f" + {part('TOP', top)} + {part('BOT', bot)}"
    return float(math.ceil(total - 1e-6)), detail


_RE_BOM_NAME = re.compile(r"(\bbom\b|[_\-\s.]bom[_\-\s.]|^bom|bom$|bill\s*of\s*mat|lista\s*de\s*mat|"
                          r"lista\s*de\s*comp|materiais|partlist|part\s*list|parts\s*list)", re.I)


def find_bom_in_project(root: str | Path, relpaths: list[str]) -> Bom | None:
    """Procura uma BOM entre os arquivos do projeto importado (nome com 'BOM', 'Bill of
    Materials', 'Lista de materiais'...). Retorna a primeira que puder ser lida."""
    root = Path(root)
    cands = [r for r in relpaths if Path(r).suffix.lower() in BOM_EXTENSIONS
             and _RE_BOM_NAME.search(Path(r).stem)]
    cands.sort(key=lambda r: (Path(r).suffix.lower() not in (".xlsx", ".xls", ".csv"), r.lower()))
    for rel in cands:
        try:
            bom = parse_bom(root / rel)
        except Exception:
            continue
        if sum(ln.qty for ln in bom.lines if ln.tech in (TECH_SMD, TECH_PTH)) >= 1:
            bom.path = str(root / rel)
            return bom
    return None


def compress_designators(des: list[str]) -> str:
    """['R1','R2','R3','R7'] -> 'R1-R3, R7'."""
    groups: dict[str, list[int]] = {}
    other: list[str] = []
    order: list[str] = []
    for d in des:
        m = re.match(r"^([A-Za-z_]+)(\d+)$", d)
        if not m:
            other.append(d)
            continue
        if m.group(1) not in groups:
            groups[m.group(1)] = []
            order.append(m.group(1))
        groups[m.group(1)].append(int(m.group(2)))
    out: list[str] = []
    for p in order:
        nums = sorted(set(groups[p]))
        a = prev = nums[0]
        for n in nums[1:] + [None]:
            if n is not None and n == prev + 1:
                prev = n
                continue
            out.append(f"{p}{a}" if a == prev else (f"{p}{a}, {p}{prev}" if prev == a + 1 else f"{p}{a}-{p}{prev}"))
            if n is not None:
                a = prev = n
    return ", ".join(out + other)
