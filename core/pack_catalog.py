"""Sugestão de saco bolha antiestático e caixa de papelão do CADASTRO da VRI (planilha do Protheus).

* Lê, entre os itens importados na aba 7 (estoque ou cadastro), os sacos/embalagens bolha
  antiestáticos ("SACO BOLHA ANTI-ESTÁTICO 15X18CM", "EMBALAGEM BOLHA BLINDADA 150MM X 180MM") e as
  caixas de papelão com as 3 medidas ("CAIXA DE PAPELAO LOG.VRI-NO.6 ... Comp.33cm; Larg. 27cm e
  Alt.18cm", "CAIXA PAPELAO 200 X 100 X 80").
* Saco: a placa montada (X x Y x altura Z) precisa caber com folga: largura útil >= lado menor + Z + 10
  mm e comprimento útil >= lado maior + Z/2 + 25 mm (fechamento). Escolhe o MENOR que cabe.
* Caixa: medidas internas calculadas pela regra de embalagem (placa + 20/20/10 mm). Escolhe a de menor
  volume que cabe em qualquer orientação; caixas genéricas (VRI Nº...) antes das exclusivas de produto.
* Sem item que sirva: indica a medida a comprar (arredondada para cima em 10 mm / 5 mm).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

BAG_W_EXTRA = 10.0      # mm além de lado menor + Z
BAG_L_EXTRA = 25.0      # mm além de lado maior + Z/2 (fechamento / aba)
OVERSIZE_WARN = 2.5     # área/volume acima disso: avisar folga grande

_NUM = r"(\d+(?:[.,]\d+)?)"
_BAG = re.compile(r"(SACO|EMBALAGEM|ENVELOPE)\b.*\bBOLHA|\bBOLHA\b.*\b(SACO|BLINDAD|EMBALAGEM)", re.I)
_ANTISTATIC = re.compile(r"ANTI[\s-]?EST[AÁ]TIC|ANTIESTATIC|BLINDAD|\bA/?E\b|\bESD\b|METALIZAD", re.I)
_BOX = re.compile(r"\b(CAIXA|CX\.?)\b.*\bPAPEL[AÃ]O\b|\bPAPEL[AÃ]O\b.*\bCAIXA\b|CAIXA\s+DE\s+PAPEL", re.I)
_NOT_PACK = re.compile(r"DIVIS[OÓ]RIA|TABULEIRO|TAMPA\b|SUPORTE|BOBINA|ETIQUETA|AMOSTRA|BER[CÇ]O|FITA\b", re.I)
_DEDICATED = re.compile(r"\bP/\s*\w|\bPARA\s+(PRODUTO|USO|O\b|A\b|\w*\d)|USADO|ESPEC[IÍ]FICA|INVERSOR|\bPLACA\b|"
                        r"EXCLUSIV|\(DC\d|\bDC\d{4}|\bJV\d|\bTHOR\b|CORTE\s*E\s*VINCO", re.I)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def _to_mm(vals: list[float], unit: str | None) -> list[float]:
    u = (unit or "").upper()
    if u == "MM":
        k = 1.0
    elif u == "CM":
        k = 10.0
    elif u == "M":
        k = 1000.0
    elif max(vals) < 1.5:                  # "0,30 X 0,21" -> metros
        k = 1000.0
    elif max(vals) <= 100:                 # "57 X 51 X 43,5" -> cm
        k = 10.0
    else:
        k = 1.0
    return [v * k for v in vals]


def parse_dims(text: str) -> list[float]:
    """Medidas em mm (2 ou 3 valores) citadas no texto, na ordem em que aparecem."""
    t = " ".join(str(text or "").split()).upper()
    # 1) com rótulos: Comp./Compr. 33cm, Larg. 27cm, Alt. 18cm (em qualquer ordem)
    lab = {}
    for key, pat in (("c", r"COMP(?:R(?:IMENTO)?)?\.?"), ("l", r"LARG(?:URA)?\.?"), ("a", r"ALT(?:URA)?\.?")):
        m = re.search(pat + r"\s*[:=]?\s*" + _NUM + r"\s*(MM|CM|M)?\b", t) or \
            re.search(_NUM + r"\s*(MM|CM|M)?\s*\.?,?\s*\(?\s*" + pat, t)
        if m:
            lab[key] = (_f(m.group(1)), m.group(2))
    if len(lab) == 3:
        unit = next((u for _v, u in lab.values() if u), None)
        return _to_mm([lab["c"][0], lab["l"][0], lab["a"][0]], unit)
    # 1b) "C44XL28X11,5A" (comprimento x largura x altura, cm)
    m = re.search(r"\bC\s*" + _NUM + r"\s*X\s*L\s*" + _NUM + r"\s*X\s*" + _NUM + r"\s*A\b", t)
    if m:
        return _to_mm([_f(m.group(1)), _f(m.group(2)), _f(m.group(3))], None)
    # 2) sequência "a X b (X c)" com unidade em qualquer termo (15X18CM, 30CM X 40CM, 150MM X 180MM)
    seq = re.search(_NUM + r"\s*(MM|CM|M)?\s*[X×*]\s*" + _NUM + r"\s*(MM|CM|M)?"
                    r"(?:\s*[X×*]\s*" + _NUM + r"\s*(MM|CM|M)?)?", t)
    if not seq:
        return []
    vals = [_f(seq.group(1)), _f(seq.group(3))]
    units = [seq.group(2), seq.group(4)]
    if seq.group(5):
        vals.append(_f(seq.group(5)))
        units.append(seq.group(6))
    unit = next((u for u in reversed(units) if u), None)
    if unit is None:
        after = t[seq.end():seq.end() + 6]
        m = re.match(r"\s*(MM|CM|M)\b", after)
        unit = m.group(1) if m else None
    return _to_mm(vals, unit)


@dataclass
class PackItem:
    code: str
    desc: str
    kind: str                         # "bag" | "box"
    dims: tuple                       # mm: (largura, comprimento) ou (C, L, A)
    dedicated: bool = False
    available: float | None = None    # None = cadastro sem saldo

    @property
    def dims_text(self) -> str:
        return " x ".join(f"{d:.0f}" for d in self.dims) + " mm"


def packaging_items(items) -> list[PackItem]:
    """Sacos bolha antiestáticos e caixas de papelão do cadastro/estoque (core.erp.StockItem)."""
    out = []
    for it in items:
        desc = it.desc or ""
        txt = f"{desc} {getattr(it, 'eng_text', '')}"
        if _NOT_PACK.search(desc):
            continue
        avail = it.available if getattr(it, "has_qty", False) else None
        if _BAG.search(desc) and _ANTISTATIC.search(txt):
            d = parse_dims(desc) or parse_dims(txt)
            if len(d) >= 2 and min(d[:2]) >= 30:
                out.append(PackItem(it.code, desc, "bag", tuple(d[:2]), False, avail))
        elif _BOX.search(desc) or (re.match(r"\s*EMBALAGEM\b", desc, re.I) and re.search(r"PAPEL[AÃ]O", txt, re.I)):
            d = parse_dims(desc)
            if len(d) < 3:
                d = parse_dims(txt)
            if len(d) >= 3 and min(d[:3]) >= 10:
                generic = bool(re.search(r"VRI[\s.-]*N[º°O0]?\.?\s*\d|\bN[º°.]\s*\d+\b", desc, re.I))
                ded = not generic and bool(_DEDICATED.search(txt))
                out.append(PackItem(it.code, desc, "box", tuple(d[:3]), ded, avail))
    return out


@dataclass
class PackChoice:
    kind: str
    need: tuple                         # medida mínima (mm)
    item: PackItem | None = None
    buy: tuple | None = None            # medida a comprar quando não há item
    note: str = ""
    alternatives: list = field(default_factory=list)

    @property
    def text(self) -> str:
        nome = "Saco bolha antiestático" if self.kind == "bag" else "Caixa de papelão"
        if self.item:
            st = "" if self.item.available is None else f" · saldo {self.item.available:,.0f}".replace(",", ".")
            return f"{nome}: {self.item.code} ({self.item.dims_text}){st}"
        dims = " x ".join(f"{d:.0f}" for d in self.buy) + " mm"
        return f"{nome}: COMPRAR {dims}" + (" (medidas internas)" if self.kind == "box" else "")


def _ceil(v: float, step: float) -> float:
    return math.ceil(v / step - 1e-9) * step


def bag_need(board_x: float, board_y: float, height: float) -> tuple[float, float]:
    a, b = sorted((board_x, board_y))
    return (a + height + BAG_W_EXTRA, b + height / 2 + BAG_L_EXTRA)


def choose_bag(items: list[PackItem], board_x: float, board_y: float, height: float,
               preferred: set | None = None) -> PackChoice:
    w, l = bag_need(board_x, board_y, height)
    fits = []
    for it in items:
        if it.kind != "bag":
            continue
        bw, bl = it.dims
        if (bw >= w and bl >= l) or (bl >= w and bw >= l):
            fits.append(it)
    # mesmo tamanho: o "SACO BOLHA ANTI-ESTÁTICO" padrão da VRI antes de embalagens blindadas/metalizadas
    std = lambda it: 0 if re.search(r"SACO\s+BOLHA\s+ANTI", it.desc, re.I) else 1  # noqa: E731
    fits.sort(key=lambda it: (it.available == 0, round(it.dims[0] * it.dims[1], -2), std(it)))
    ch = PackChoice("bag", (w, l))
    pref = [it for it in fits if preferred and it.code in preferred]
    if pref:
        ch.item, ch.alternatives, ch.note = pref[0], [x for x in fits if x is not pref[0]][:3], "da estrutura do produto"
        return ch
    if fits:
        ch.item, ch.alternatives = fits[0], fits[1:4]
        ratio = fits[0].dims[0] * fits[0].dims[1] / (w * l)
        if ratio > OVERSIZE_WARN:
            ch.buy = (_ceil(w, 10), _ceil(l, 10))
            ch.note = (f"o menor saco que cabe é {ratio:.1f}x maior que o necessário; sob medida: "
                       f"{ch.buy[0]:.0f} x {ch.buy[1]:.0f} mm")
        if fits[0].available == 0:
            ch.note = (ch.note + "; " if ch.note else "") + "sem saldo em estoque"
    else:
        ch.buy = (_ceil(w, 10), _ceil(l, 10))
        ch.note = "nenhum saco bolha antiestático do cadastro serve"
    return ch


def choose_box(items: list[PackItem], inner: tuple[float, float, float], preferred: set | None = None,
               product_ids=()) -> PackChoice:
    """``preferred``: códigos da estrutura do produto; ``product_ids``: nomes do produto (projeto, BOM)
    para reconhecer a caixa DEDICADA a ele no cadastro (ex.: VC90035 "EMBALAGEM P/ JV0131/151/193/270")."""
    from core.box_catalog import matches_product
    need = sorted(inner, reverse=True)
    fits = []
    for it in items:
        if it.kind != "box":
            continue
        have = sorted(it.dims, reverse=True)
        if all(h >= n for h, n in zip(have, need)):
            fits.append(it)
    vol = lambda it: it.dims[0] * it.dims[1] * it.dims[2]  # noqa: E731
    fits.sort(key=lambda it: (it.available == 0, vol(it) * (1.3 if it.dedicated else 1.0)))
    ch = PackChoice("box", tuple(inner))
    pref = [it for it in fits if preferred and it.code in preferred]
    if pref:
        ch.item, ch.alternatives, ch.note = pref[0], [x for x in fits if x is not pref[0]][:3], "da estrutura do produto"
        return ch
    mine = [it for it in fits if getattr(it, "dedicated_to", "") and matches_product(it.dedicated_to, product_ids)]
    if mine:
        ch.item, ch.alternatives = mine[0], [x for x in fits if x is not mine[0]][:3]
        ch.note = f"caixa dedicada a este produto ({mine[0].dedicated_to})"
        return ch
    # dedicada a OUTRO produto só depois das genéricas
    fits.sort(key=lambda it: (bool(getattr(it, "dedicated_to", "")) or it.dedicated, it.available == 0,
                              vol(it)))
    if fits:
        ch.item, ch.alternatives = fits[0], fits[1:4]
        ratio = vol(fits[0]) / max(inner[0] * inner[1] * inner[2], 1.0)
        notes = []
        if fits[0].dedicated:
            notes.append("caixa cadastrada para outro produto: confirmar uso")
        if ratio > OVERSIZE_WARN:
            ch.buy = tuple(_ceil(v, 5) for v in inner)
            notes.append(f"folga grande ({ratio:.1f}x o volume): usar calço/divisória ou comprar sob medida "
                         + " x ".join(f"{v:.0f}" for v in ch.buy) + " mm (internas)")
        if fits[0].available == 0:
            notes.append("sem saldo em estoque")
        ch.note = "; ".join(notes)
    else:
        ch.buy = tuple(_ceil(v, 5) for v in inner)
        ch.note = "nenhuma caixa do cadastro serve"
    return ch


@dataclass
class PackSuggestion:
    bag: PackChoice
    box: PackChoice

    @property
    def lines(self) -> list[str]:
        out = []
        for ch in (self.bag, self.box):
            out.append(ch.text + (f" — {ch.note}" if ch.note else ""))
        return out


def suggest(items, board_x: float, board_y: float, height: float,
            box_inner: tuple[float, float, float], preferred: set | None = None,
            boxes: list[PackItem] | None = None, product_ids=()) -> PackSuggestion:
    """``preferred``: códigos VRI que já estão na estrutura do produto (usados se couberem);
    ``boxes``: caixas do cadastro de caixas (substituem as caixas lidas da planilha)."""
    pk = packaging_items(items) if items and not isinstance(items[0], PackItem) else list(items or [])
    box_items = boxes if boxes is not None else [it for it in pk if it.kind == "box"]
    return PackSuggestion(choose_bag(pk, board_x, board_y, height, preferred),
                          choose_box(box_items, box_inner, preferred, product_ids))
