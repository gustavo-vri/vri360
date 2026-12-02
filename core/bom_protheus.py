"""Estrutura de produto do TOTVS Protheus ("Consulta das Estruturas") como BOM.

Colunas usadas: Pai, Alt. (alternativa da estrutura), Filho (código VRI do componente), Qtde Ligação,
Posição Desenho (SMD/PTH), Comentário (designadores), Descrição Filho e Texto Engenharia Filho (1ª
linha = descrição; demais linhas = "PART_NUMBER Fabricante").

A planilha costuma trazer várias estruturas do mesmo produto (alternativas 1, 2, protótipo...). Todas
são lidas; a escolhida é a de maior coincidência de designadores com o centroide (quando houver) ou a
mais completa, e o orçamentista pode trocar.

Designadores no formato escrito à mão no Protheus: "Q26 À 70, Q104", "ci1 à 19, 28, 29,63",
"R5,9 Á 13,15 Á 26", "RR2(A~H)", "RR3-A, RR3E, RR3G~H", "D51,51a", "MP NIVAUX", "LD113~LD120",
"RJTG1 à RJTG4", "CT, PP/RMC, PC". "CONF. LISTA" = sem designadores (vale a quantidade).
"""
from __future__ import annotations

import re
import unicodedata

from core.bom import (TECH_MEC, TECH_NAO, TECH_PTH, TECH_SMD, Bom, BomLine, classify_line, estimate_height,
                      estimate_pins)


def _plain(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).strip().lower()


def find_structure_header(rows: list[list]) -> tuple[int | None, dict[str, int]]:
    for i, r in enumerate(rows[:30]):
        names = [_plain(c) for c in r]
        if "filho" in names and "pai" in names:
            cols = {}
            for j, n in enumerate(names):
                key = {"pai": "pai", "alt.": "alt", "alt": "alt", "filho": "filho", "tipo": "tipo",
                       "qtde ligacao": "qty", "posicao desenho": "tech", "comentario": "des",
                       "descricao filho": "desc", "descricao pai": "desc_pai",
                       "texto engenharia filho": "eng", "ativo inativo filho": "ativo",
                       "validade fim": "val_fim"}.get(n)
                if key and key not in cols:
                    cols[key] = j
            if "filho" in cols and ("des" in cols or "tech" in cols):
                return i, cols
    return None, {}


# --------------------------------------------------------------------------- #
# Designadores
# --------------------------------------------------------------------------- #
_RANGE_WORD = re.compile(r"^(?:a|à|á|ate|até|~|-|–|to)$", re.I)
_SPLIT = re.compile(r"\s*(?:,|;|\s(?:à|á|a|ate|até|to)\s|~|\s+)\s*", re.I)


def norm_des(d: str) -> str:
    """Chave de comparação: maiúsculas, sem espaços/sublinhados e sem hífen interno (RR3-E = RR3E)."""
    s = re.sub(r"[\s_]", "", str(d or "").upper())
    lead = s.startswith("-")
    s = s.replace("-", "")
    return ("-" + s) if lead else s


def _letters(d: str) -> str:
    m = re.match(r"^([A-Za-z]+)", d)
    return m.group(1) if m else ""


def expand_br(text: str) -> list[str]:
    t = str(text or "").replace("\n", " ").strip()
    if not t or re.search(r"conf\.?\s*lista|conforme\s*lista|ver\s*lista", t, re.I):
        return []
    # grupos de rede resistiva: RR2(A~H) / RR8(A-G) -> RR2-A..RR2-H
    def group(m):
        base, a, b = m.group(1), m.group(2).upper(), m.group(3).upper()
        return " " + " ".join(f"{base}-{chr(k)}" for k in range(ord(a), ord(b) + 1)) + " "
    t = re.sub(r"([A-Za-z]+\d+)\s*\(\s*([A-Za-z])\s*[~\-–]\s*([A-Za-z])\s*\)", group, t)
    # RR3G~H -> RR3-G RR3-H
    t = re.sub(r"\b([A-Za-z]{2,}\d+)-?([A-Za-z])\s*~\s*([A-Za-z])\b", group, t)
    # tokens e separadores de faixa
    toks = re.findall(r"[A-Za-z0-9/+\-_.]+|[~–]", re.sub(r"\s(à|á|a|ate|até|to)\s", r" ~ ", " " + t + " ",
                                                         flags=re.I))
    out: list[str] = []
    prefix = ""
    i = 0
    while i < len(toks):
        tok = toks[i].strip(".").strip()
        if not tok or tok in ("~", "–"):
            i += 1
            continue
        # faixa "X ~ Y"
        if i + 2 < len(toks) and toks[i + 1] in ("~", "–"):
            a, b = tok, toks[i + 2].strip(".")
            ma = re.match(r"^([A-Za-z]*)(\d+)$", a)
            mb = re.match(r"^([A-Za-z]*)(\d+)$", b)
            if ma and mb:
                pa = ma.group(1) or prefix
                if pa and (not mb.group(1) or mb.group(1).upper() == pa.upper()):
                    lo, hi = int(ma.group(2)), int(mb.group(2))
                    if 0 <= hi - lo <= 300:
                        out += [f"{pa.upper()}{k}" for k in range(lo, hi + 1)]
                        prefix = pa
                        i += 3
                        continue
        if re.match(r"^\d+[A-Za-z]{0,2}$", tok) and prefix and not re.match(r"^\d+V\d*$", tok, re.I):
            out.append(f"{prefix.upper()}{tok.upper()}")       # "9" depois de "R5" -> R9 ; "51a" -> D51A
        else:
            out.append(tok.upper())
            # nomes livres que começam com número (5V, 12V, 3V3, 20F) encerram a sequência de prefixo
            prefix = _letters(tok) if _letters(tok) else ""
        i += 1
    seen, res = set(), []
    for d in out:
        k = norm_des(d)
        if k and k not in seen:
            seen.add(k)
            res.append(d)
    return res


# --------------------------------------------------------------------------- #
# Part numbers do texto de engenharia
# --------------------------------------------------------------------------- #
_NOT_PN = re.compile(r"^(ref\.?|fabr\.?|ou|or|marking|code|aten[cç][aã]o|obs|conforme|fornecedor|para|"
                     r"rohs|smd|pth|mm|cq|ci|cap\.?|res\.?|diodo|led|rele|resistor|capacitor)$", re.I)


def mpns_from_text(eng: str) -> list[str]:
    lines = [l.strip() for l in str(eng or "").splitlines() if l.strip()]
    out: list[str] = []
    for ln in lines[1:]:
        if re.match(r"^(aten[cç][aã]o|obs|nota|inspecionar|aplicad|usad|conforme|para\b|medidas|me\b)", ln, re.I):
            continue
        ln = re.sub(r"^(\d{4})\s(\d{3})\s(\d{5}[A-Za-z]?)\b", r"\1 \2 \3".replace(" ", ""), ln)   # 2322 730 61181L
        ln = re.sub(r"^([A-Za-z]{2,4})\s+(\d{3}-\d[A-Za-z])\b", r"\1\2", ln)                      # bmo 005-2e
        toks = re.split(r"\s+|\s-\s", ln)
        cand = None
        for tk in toks[:3]:
            tk = tk.strip(" -:;,")
            if _NOT_PN.match(tk) or len(tk) < 3:
                continue
            if re.search(r"\d", tk) and re.search(r"[A-Za-z]", tk) or re.match(r"^\d{5,}(-\d+)?$", tk) or \
                    re.match(r"^\d+-\d+(-\d+)?$", tk):
                cand = tk
                break
        if not cand:
            continue
        alt = None
        m = re.match(r"^(.+?)\((\d+-\d+-\d+)\)$", cand)        # "SMW2100RJT(7-1676966-3)" (código TE)
        if m:
            cand, alt = m.group(1), m.group(2)
        for c in (cand, alt):
            if c and c.upper() not in (x.upper() for x in out):
                out.append(c)
    return out


# --------------------------------------------------------------------------- #
# Leitura
# --------------------------------------------------------------------------- #
_RE_MEC_PROTHEUS = re.compile(r"embalagem|saco|selo|formul[aá]rio|etiqueta|caixa\s+de\s+papel|manual|"
                              r"soquete|parafuso|porca|dissipador|espa[cç]ador", re.I)
_RE_PCB = re.compile(r"^p\.?\s*c\.?\s*i\.?\b|placa\s+de\s+circuito|\bpcb\b|circuito\s+impresso", re.I)


def _qty(v) -> float:
    try:
        return float(str(v).replace(",", "."))
    except ValueError:
        return 0.0


def _line(row, cols, r) -> BomLine | None:
    get = lambda k: (str(row[cols[k]]).strip() if k in cols and cols[k] < len(row) and row[cols[k]] is not None
                     else "")  # noqa: E731
    code = get("filho")
    if not code and not (get("desc") or get("eng") or get("des")):
        return None          # linha vazia; sem código VRI mas com descrição/designadores vale (código buscado no cadastro)
    if get("ativo").lower().startswith("inativo"):
        return None
    desc = get("desc")
    eng = get("eng")
    des = expand_br(get("des"))
    q = _qty(get("qty"))
    mpns = mpns_from_text(eng)
    qty = len(des) if des else (q if q < 1 else int(round(q)))
    ln = BomLine(designators=des, qty=qty, part_number=mpns[0] if mpns else "", alt_part_numbers=mpns[1:],
                 description=desc, value=(eng.splitlines()[0] if eng else ""), row=r)
    ln.vri_code = code
    ln.bom_qty = q
    ln.eng_text = eng
    pos = _plain(get("tech"))
    if _RE_PCB.search(desc):
        ln.tech, ln.tech_reason = TECH_NAO, "placa de circuito impresso (orçada à parte)"
    elif pos in ("smd", "pth") and (des or q >= 1) and not _RE_MEC_PROTHEUS.search(desc):
        ln.tech, ln.tech_reason = (TECH_SMD if pos == "smd" else TECH_PTH), "Posição Desenho da estrutura"
        if re.search(r"soquete", desc, re.I):
            ln.tech, ln.tech_reason = TECH_MEC, "soquete (acessório)"
    elif not des and (not pos or _RE_MEC_PROTHEUS.search(desc)):
        ln.tech, ln.tech_reason = TECH_MEC, "material sem posição na placa (embalagem, selo, acessório)"
    else:
        tech, reason = classify_line(ln)
        if re.search(r"\bsmd\b", desc, re.I):
            tech, reason = TECH_SMD, "descrição (SMD)"
        elif re.search(r"\bpth\b|barra\s+de\s+pinos|b\.\s*de\s+pinos|conector", desc, re.I):
            tech, reason = TECH_PTH, "descrição (PTH)"
        ln.tech, ln.tech_reason = tech, reason
    ln.pins = estimate_pins(ln)
    ln.height, ln.height_source = estimate_height(ln)
    return ln


def parse_structure_rows(rows: list[list], name: str) -> Bom:
    hdr, cols = find_structure_header(rows)
    if hdr is None:
        raise ValueError("Cabeçalho da estrutura do Protheus não reconhecido.")
    bom = Bom(name)
    bom.columns = {k: str(rows[hdr][j]).strip() for k, j in cols.items()}
    structures: dict[str, list[BomLine]] = {}
    for r, row in enumerate(rows[hdr + 1:], start=hdr + 2):
        if not any(str(c or "").strip() for c in row):
            continue
        pai = str(row[cols["pai"]]).strip() if "pai" in cols else ""
        alt = str(row[cols["alt"]]).strip() if "alt" in cols else ""
        key = f"{pai} alt. {alt}" if alt else pai
        ln = _line(row, cols, r)
        if ln is not None:
            structures.setdefault(key, []).append(ln)
    if not structures:
        raise ValueError("Nenhum item encontrado na estrutura.")
    bom.structures = structures
    best = max(structures, key=lambda k: (_coverage(structures[k]), -list(structures).index(k)))
    select_structure(bom, best)
    return bom


def _coverage(lines: list[BomLine]) -> float:
    """Fração das peças montadas (SMD/PTH) com designadores listados."""
    tot = sum(max(int(round(l.bom_qty)), len(l.designators)) for l in lines if l.tech in (TECH_SMD, TECH_PTH))
    des = sum(len(l.designators) for l in lines if l.tech in (TECH_SMD, TECH_PTH))
    return des / tot if tot else 0.0


def select_structure(bom: Bom, key: str, reason: str = "") -> None:
    bom.structure = key
    bom.lines = bom.structures[key]
    bom.warnings = [w for w in bom.warnings if not w.startswith(("Estrutura", "Linha"))]
    others = [k for k in bom.structures if k != key]
    if others:
        bom.warnings.insert(0, f"Estrutura {key}{' (' + reason + ')' if reason else ''}; outras na planilha: "
                               f"{', '.join(others)} (troque em 'Revisar BOM').")
    for ln in bom.lines:
        if ln.designators and ln.bom_qty >= 1 and int(round(ln.bom_qty)) != len(ln.designators):
            bom.warnings.append(f"Linha {ln.row} ({ln.vri_code}): quantidade {ln.bom_qty:g} na estrutura e "
                                f"{len(ln.designators)} designador(es) no comentário: usado {len(ln.designators)}.")
        elif not ln.designators and ln.tech in (TECH_SMD, TECH_PTH):
            bom.warnings.append(f"Linha {ln.row} ({ln.vri_code} {ln.description[:30]}): sem designadores "
                                f"('{ln.qty:g}' peças pela quantidade).")


def choose_by_placements(bom: Bom, placements) -> None:
    """Escolhe a estrutura com mais designadores em comum com o centroide."""
    if not getattr(bom, "structures", None) or len(bom.structures) < 2 or not placements or \
            getattr(bom, "structure_manual", False):
        return
    pk = {norm_des(p.designator) for p in placements}

    def score(k):
        ds = {norm_des(d) for l in bom.structures[k] if l.tech in (TECH_SMD, TECH_PTH) for d in l.designators}
        return (len(ds & pk) - len(ds - pk), _coverage(bom.structures[k]))
    best = max(bom.structures, key=score)
    if best != bom.structure:
        select_structure(bom, best, "maior coincidência com o centroide")
    elif not any("coincidência" in w for w in bom.warnings[:1]):
        select_structure(bom, best, "maior coincidência com o centroide")
