"""Equivalência entre um item da BOM e um item do estoque da VRI (TOTVS Protheus).

Três níveis, sempre com compatibilidade MECÂNICA primeiro (mesmo footprint/encapsulamento):

* ``IGUAL``     - mesmo part number.
* ``EMBALAGEM`` - mesmo part number com outra embalagem/acabamento (rolo, tubo, corte de fita,
  sem chumbo): LM358DR x LM358D, IRF540NPBF x IRF540N, LM336M-2.5/NOPB x LM336M-2.5, -TR, ,115...
* ``SIMILAR``   - outro part number, mas mesma função e mecanicamente compatível; só para passivos,
  onde a função é definida pelos parâmetros:
    - resistor: mesmo valor ôhmico, mesmo encapsulamento; tolerância igual ou melhor; potência igual
      ou maior;
    - capacitor: mesma capacitância, mesmo tipo (cerâmico, eletrolítico, tântalo, filme) e
      encapsulamento (PTH: mesmo passo e mesmo diâmetro quando informados); tensão igual ou maior;
      tolerância igual ou melhor; dielétrico igual ou superior (C0G > X7R > X5R > Y5V);
    - indutor: mesma indutância e encapsulamento; corrente igual ou maior.
  CIs, semicondutores, conectores e demais itens só são aceitos pelo part number (IGUAL/EMBALAGEM),
  porque "mesma função" para eles depende de pinagem e características que a descrição não garante.

Todo SIMILAR sai marcado "confirmar com a engenharia".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

IGUAL, EMBALAGEM, SIMILAR = "igual", "embalagem", "similar"
LEVEL_ORDER = {IGUAL: 0, EMBALAGEM: 1, SIMILAR: 2}
LEVEL_LABEL = {IGUAL: "Igual (mesmo PN)", EMBALAGEM: "Mesmo PN, outra embalagem",
               SIMILAR: "Similar compatível (confirmar engenharia)"}


# --------------------------------------------------------------------------- #
# Part number
# --------------------------------------------------------------------------- #
_PKG_SUFFIX = re.compile(
    r"(?:TRPBF|PBF|NOPB|TR|T&R|REEL7?|REEL13|E3|GE3|NOPBF)$")
_TI_REEL = re.compile(r"^(.*\d[A-Z]*?(?:D|DG|DGK|DGN|PW|DBV|DCK|DRL|DBZ|DGS|DRB|DSG|DCN|DDC|DGV|DB|NS|PS|"
                      r"RGT|RTE|RGE|RGW|RHB|DCU|DYY|DQN))R(\d*(?:-[0-9A-Z.]+)?)$")
_ST_TAPE = re.compile(r"^(.*\d[A-Z]*?(?:D|S|PT|QT))T(\d*(?:-[0-9A-Z.]+)?)$")


def norm_pn(pn: str) -> str:
    s = str(pn or "").upper().strip().rstrip("*")
    s = re.sub(r",\d{3}$", "", s)                 # NXP: BC847,215
    return re.sub(r"[^0-9A-Z&]", "", s)


def base_pn(pn: str) -> str:
    """Part number sem sufixos de embalagem/acabamento (para o nível EMBALAGEM)."""
    raw = str(pn or "").upper().strip().rstrip("*")
    raw = re.sub(r",\d{3}$", "", raw)
    raw = re.sub(r"[/#-](?:NOPB|PBF|TR|T&R|REEL7?|REEL13|CT|ND|E3|GE3|G4|LF)$", "", raw)
    m = _TI_REEL.match(raw) or _ST_TAPE.match(raw)
    if m:
        raw = m.group(1) + m.group(2)
    s = re.sub(r"[^0-9A-Z&]", "", raw)
    for _ in range(3):
        t = _PKG_SUFFIX.sub("", s)
        if t == s or len(t) < 4:
            break
        s = t
    return s


def pn_level(bom_pn: str, erp_pn: str) -> str | None:
    if not bom_pn or not erp_pn:
        return None
    a, b = norm_pn(bom_pn), norm_pn(erp_pn)
    if len(a) < 3 or len(b) < 3:
        return None
    if a == b:
        return IGUAL
    if str(bom_pn).strip().endswith("*") and b.startswith(a):
        return EMBALAGEM
    ba, bb = base_pn(bom_pn), base_pn(erp_pn)
    if len(ba) >= 4 and ba == bb:
        return EMBALAGEM
    return None


def pn_in_text(bom_pn: str, text: str) -> str | None:
    """Part number da BOM escrito na descrição do item do ERP (quando o ERP não tem campo de PN)."""
    if not bom_pn or len(norm_pn(bom_pn)) < 5:
        return None
    best = None
    for tok in re.split(r"[\s;,|()\[\]:]+", str(text or "")):
        lv = pn_level(bom_pn, tok)
        if lv and (best is None or LEVEL_ORDER[lv] < LEVEL_ORDER[best]):
            best = lv
    return best


# --------------------------------------------------------------------------- #
# Parâmetros a partir da descrição / footprint
# --------------------------------------------------------------------------- #
@dataclass
class PartSpec:
    kind: str = ""                # RES, CAP_CER, CAP_ELE, CAP_TAN, CAP_FILM, CAP, IND, SEMI, IC, OTHER
    package: str = ""
    value: float | None = None    # ohm / F / H
    volt: float | None = None
    tol: float | None = None
    power: float | None = None
    current: float | None = None
    dielectric: str = ""
    pitch: float | None = None
    diameter: float | None = None

    @property
    def passive(self) -> bool:
        return self.kind.startswith(("RES", "CAP", "IND"))


_KIND = [
    ("RES", r"\bres(?:istor|istencia|ist[eê]ncia)?\b|\bresistor|\bres\.|\bshunt\b(?!.*vref)|\bsmd\s*res|\br_\d"),
    ("CAP_ELE", r"eletrol|electrol|\bel[eé]t\b|alum(?:inum|[ií]nio)?\s*elec|\bcp_|\bcap\.?\s*elet"),
    ("CAP_TAN", r"t[aâ]ntalo|tantal"),
    ("CAP_FILM", r"poli[eé]ster|polyester|polipropileno|polypropylene|\bfilm[e]?\b|\bmkt\b|\bmkp\b|\bx2\b|\by2\b"),
    ("CAP_CER", r"cer[aâ]mic|ceramic|\bmlcc\b|\bcer\b|\bc0g\b|\bnp0\b|\bx7r\b|\bx5r\b|\by5v\b"),
    ("CAP", r"capacitor|\bcap\b|\bcap\.|\bc_\d"),
    ("IND", r"indutor|inductor|\bchoke\b|\bbobina\b|\bferrite\s*bead\b|\bind\b"),
    ("IC", r"\bci\b|\bc\.i\.|\bic\b|integrated|regulador|regulator|microcontrol|amplificador\s*operacional|"
           r"op-?amp|vref|refer[eê]ncia\s*de\s*tens|driver|optoacoplador|optocoupler|comparador|memoria|memória"),
    ("SEMI", r"diodo|diode|zener|schottky|retificador|rectifier|transistor|mosfet|\bbjt\b|\bigbt\b|\bled\b|"
             r"tiristor|scr\b|triac|ponte"),
]
_DIEL_RANK = {"C0G": 4, "NP0": 4, "X7R": 3, "X7S": 3, "X6S": 2.5, "X5R": 2, "Y5V": 1, "Z5U": 1}


def _f(s: str) -> float:
    return float(s.replace(",", "."))


_PKG_NAMED = [
    (r"SOT-?223", "SOT223"), (r"SOT-?23-?6|SOT-?26\b", "SOT23-6"), (r"SOT-?23-?5|SOT-?25\b", "SOT23-5"),
    (r"SOT-?23|TO-?236", "SOT23"), (r"SOT-?89", "SOT89"), (r"SOT-?323|SC-?70", "SOT323"),
    (r"SOD-?123F?", "SOD123"), (r"SOD-?323", "SOD323"), (r"SOD-?523", "SOD523"),
    (r"\bSMA\b|DO-?214AC", "SMA"), (r"\bSMB\b|DO-?214AA", "SMB"), (r"\bSMC\b|DO-?214AB", "SMC"),
    (r"MINI-?MELF|SOD-?80", "MINIMELF"), (r"\bMELF\b", "MELF"),
    (r"D2-?PAK|TO-?263", "D2PAK"), (r"\bDPAK|TO-?252", "DPAK"),
    (r"TO-?220", "TO220"), (r"TO-?247", "TO247"), (r"TO-?92", "TO92"), (r"TO-?126", "TO126"),
    (r"DO-?41", "DO41"), (r"DO-?15\b", "DO15"), (r"DO-?201", "DO201"), (r"DO-?35", "DO35"),
]
_METRIC = {"1005": "0402", "1608": "0603", "2012": "0805", "3216": "1206", "3225": "1210",
           "4532": "1812", "5025": "2010", "6332": "2512"}


def _package(t: str) -> str:
    """Encapsulamento citado PRIMEIRO no texto (o resto costuma ser lista de fabricantes/alternativos;
    ex.: 'DO-41 ... 1N4007TA SMC' é DO-41, não SMC)."""
    u = t.upper()
    found: list[tuple[int, str]] = []
    m = re.search(r"(?<![\d.])(0201|0402|0603|0805|1206|1210|1812|2010|2220|2512)(?![\d.])", u)
    if m:
        found.append((m.start(), m.group(1)))
    m = re.search(r"(?<![\d.])(1005|1608|2012|3216|3225|4532|5025|6332)(?:\s*|_)METRIC", u)
    if m:
        found.append((m.start(), _METRIC[m.group(1)]))
    for p, n in _PKG_NAMED:
        m = re.search(p, u)
        if m:
            found.append((m.start(), n))
    m = re.search(r"\b(SOIC|SOP|SO|TSSOP|MSOP|SSOP|QFN|DFN|LQFP|TQFP|QFP|DIP|PDIP|SIP)[-_ ]?(\d{1,3})\b", u)
    if m:
        fam = {"SOP": "SOIC", "SO": "SOIC", "PDIP": "DIP"}.get(m.group(1), m.group(1))
        found.append((m.start(), f"{fam}{m.group(2)}"))
    m = re.search(r"\b(\d{1,2})-?(SIP|DIP)\b", u)
    if m:
        found.append((m.start(), f"{m.group(2)}{m.group(1)}"))
    m = re.search(r"RADIAL|\bRAD\b", u)
    if m:
        found.append((m.start(), "RADIAL"))
    m = re.search(r"AXIAL", u)
    if m:
        found.append((m.start(), "AXIAL"))
    return min(found)[1] if found else ""


def parse_spec(*texts: str) -> PartSpec:
    t = " ".join(x for x in texts if x)
    low = t.lower()
    sp = PartSpec()
    for k, pat in _KIND:
        if re.search(pat, low):
            sp.kind = k
            break
    if sp.kind == "":
        sp.kind = "OTHER"
    sp.package = _package(t)
    u = t.upper().replace("Ω", " OHM").replace("µ", "U").replace("μ", "U")
    # valor
    if sp.kind == "RES":
        m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(K|M|R|G)?\s*(?:OHMS?)\b", u) or \
            re.search(r"(?<![\w.,])(\d+)([RKM])(\d+)(?![\w.])", u) or \
            re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)([RKM])(?![\w])", u) or \
            re.search(r"(?<![\w.,])()R(\d+)(?![\w.])", u)
        if m:
            g = m.groups()
            mult = {"R": 1, "K": 1e3, "M": 1e6, "G": 1e9, None: 1, "": 1}
            if len(g) == 3 and g[2] is not None and g[1] in ("R", "K", "M") and re.match(r"^\d+$", g[0] or "") \
                    and g[2] != "":
                sp.value = float(f"{g[0]}.{g[2]}") * mult[g[1]]                 # 4K7, 2R2
            elif len(g) == 2 and g[0] == "":
                sp.value = float(f"0.{g[1]}")                                     # R47
            else:
                sp.value = _f(g[0]) * mult.get(g[1], 1)
    elif sp.kind.startswith("CAP"):
        m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(P|N|U)F\b", u)
        if m:
            sp.value = _f(m.group(1)) * {"P": 1e-12, "N": 1e-9, "U": 1e-6}[m.group(2)]
    elif sp.kind == "IND":
        m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(N|U|M)H\b", u)
        if m:
            sp.value = _f(m.group(1)) * {"N": 1e-9, "U": 1e-6, "M": 1e-3}[m.group(2)]
        m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(M)?A\b", u)
        if m:
            sp.current = _f(m.group(1)) * (1e-3 if m.group(2) else 1)
    m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*(K)?V(?:DC|AC|CC|CA)?\b", u)
    if m:
        sp.volt = _f(m.group(1)) * (1000 if m.group(2) else 1)
    m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*%", u)
    if m:
        sp.tol = _f(m.group(1))
    m = re.search(r"(?<![\w.,])(\d+)\s*/\s*(\d+)\s*W\b", u)
    if m:
        sp.power = int(m.group(1)) / max(int(m.group(2)), 1)
    else:
        m = re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*W\b", u)
        if m:
            sp.power = _f(m.group(1))
    m = re.search(r"\b(C0G|COG|NP0|NPO|X7R|X7S|X6S|X5R|Y5V|Z5U)\b", u)
    if m:
        sp.dielectric = {"COG": "C0G", "NPO": "NP0"}.get(m.group(1), m.group(1))
    m = re.search(r"\(\s*(\d+(?:[.,]\d+)?)\s*MM\s*\)|(?:PASSO|PITCH|\bP)\s*[=:]?\s*(\d+(?:[.,]\d+)?)\s*MM", u)
    if m:
        sp.pitch = _f(m.group(1) or m.group(2))
    m = re.search(r"(?:\bD|\bDIAM?\.?|Ø)\s*(\d+(?:[.,]\d+)?)\s*(?:MM|X)", u) or \
        re.search(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s*X\s*\d+(?:[.,]\d+)?\s*MM", u)
    if m and sp.kind.startswith("CAP"):
        sp.diameter = _f(m.group(1))
    return sp


def _close(a: float, b: float, rel: float = 0.01) -> bool:
    return abs(a - b) <= rel * max(abs(a), abs(b), 1e-15)


def spec_compatible(need: PartSpec, have: PartSpec) -> tuple[bool, str]:
    """Item do estoque (have) pode substituir o da BOM (need)? Só passivos."""
    if not need.passive or not have.passive:
        return False, "só passivos aceitam similar"
    fam = lambda k: "CAP" if k.startswith("CAP") else k  # noqa: E731
    if fam(need.kind) != fam(have.kind):
        return False, "tipo diferente"
    if need.kind.startswith("CAP") and need.kind != "CAP" and have.kind != "CAP" and need.kind != have.kind:
        return False, "tipo de capacitor diferente"
    if not need.package or not have.package:
        return False, "encapsulamento não identificado"
    if need.package != have.package:
        return False, "encapsulamento diferente"
    if need.value is None or have.value is None or not _close(need.value, have.value):
        return False, "valor diferente"
    if need.package in ("RADIAL", "AXIAL"):
        if need.pitch is None or have.pitch is None or not _close(need.pitch, have.pitch, 0.02):
            return False, "passo (furação) não confirmado"
        if need.diameter and have.diameter and have.diameter > need.diameter + 0.1:
            return False, "diâmetro maior"
    if need.volt and (have.volt is None or have.volt < need.volt - 1e-9):
        return False, "tensão menor ou não informada"
    if need.tol and have.tol and have.tol > need.tol + 1e-9:
        return False, "tolerância pior"
    if need.power and (have.power is None or have.power < need.power - 1e-9):
        return False, "potência menor ou não informada"
    if need.current and (have.current is None or have.current < need.current - 1e-9):
        return False, "corrente menor ou não informada"
    if need.dielectric and have.dielectric and \
            _DIEL_RANK.get(have.dielectric, 0) < _DIEL_RANK.get(need.dielectric, 0):
        return False, "dielétrico inferior"
    if need.dielectric and not have.dielectric and need.kind in ("CAP_CER", "CAP"):
        return False, "dielétrico não informado"
    return True, "parâmetros compatíveis"


def match_level(bom_pns: list[str], bom_text: str, erp_pn: str, erp_text: str,
                allow_similar: bool = True) -> tuple[str | None, str]:
    """(nível, motivo) do item do ERP para a linha da BOM."""
    best = None
    for pn in bom_pns:
        lv = pn_level(pn, erp_pn) if erp_pn else None
        if lv is None:
            lv = pn_in_text(pn, erp_text)
        if lv and (best is None or LEVEL_ORDER[lv] < LEVEL_ORDER[best]):
            best = lv
    if best:
        return best, LEVEL_LABEL[best]
    if not allow_similar:
        return None, ""
    need = parse_spec(bom_text)
    have = parse_spec(erp_text)
    ok, why = spec_compatible(need, have)
    return (SIMILAR, why) if ok else (None, why)
