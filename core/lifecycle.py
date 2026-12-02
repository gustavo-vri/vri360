"""Ciclo de vida do componente no fabricante (ativo, NRND, fim de vida, obsoleto).

Cada distribuidor informa o status com nomes próprios:
* Mouser  — ``LifecycleStatus``: "New Product", "New at Mouser", "Not Recommended for New Designs",
  "End of Life", "Obsolete" (vazio = sem informação);
* DigiKey — ``ProductStatus.Status``: "Active", "Not For New Designs", "Last Time Buy", "Obsolete",
  "Discontinued at Digi-Key" (este é do distribuidor, não do fabricante);
* Octopart/Nexar — especificação ``lifecyclestatus``: "Production", "NRND", "EOL", "Obsolete"...

A linha da cotação mostra o PIOR status informado para o part number cotado (visão conservadora:
um distribuidor pode atualizar antes do outro), com a origem de cada informação para conferência."""
from __future__ import annotations

import re

OBSOLETO, FIM, NRND, DIST, ATIVO, NOVO, SEM = "OBS", "EOL", "NRND", "DIST", "ATIVO", "NOVO", ""

LABEL = {OBSOLETO: "Obsoleto", FIM: "Fim de vida / última compra", NRND: "Não recomendado p/ novos projetos",
         DIST: "Descontinuado no distribuidor", ATIVO: "Ativo", NOVO: "Ativo (lançamento)", SEM: "Sem informação"}
SEVERITY = {OBSOLETO: 5, FIM: 4, NRND: 3, DIST: 2, NOVO: 1, ATIVO: 1, SEM: 0}
COLOR = {OBSOLETO: "F4C7C3", FIM: "F9CB9C", NRND: "FFE599", DIST: "FFF2CC", ATIVO: "D9EAD3", NOVO: "D9EAD3"}


def classify(text: str) -> str:
    t = re.sub(r"[\s_\-]+", " ", (text or "").strip().lower())
    if not t:
        return SEM
    if "discontinued at" in t or "descontinuado no distribuidor" in t:
        return DIST
    if "obsolete" in t or "obsoleto" in t:
        return OBSOLETO
    if re.search(r"\b(eol|end of life|last time buy|ltb|discontinued|descontinuado|fim de vida)\b", t):
        return FIM
    if re.search(r"\b(nrnd|not recommended|not for new design|nao recomendado|não recomendado)", t):
        return NRND
    if re.search(r"\b(new product|new at|preliminary|pre release|introduction|novo)\b", t):
        return NOVO
    if re.search(r"\b(active|production|in production|ativo|mature)\b", t):
        return ATIVO
    return SEM


def summarize(offers, mpn: str = "") -> tuple[str, str]:
    """(código, detalhe) do ciclo de vida a partir das ofertas do part number. ``mpn`` filtra as
    ofertas do part number cotado (as dos alternativos ficam de fora)."""
    from core.pricing import _norm_mpn
    want = _norm_mpn(mpn) if mpn else ""
    seen: dict[str, str] = {}
    for o in offers or []:
        if want and _norm_mpn(o.mpn) != want:
            continue
        st = (o.lifecycle or "").strip()
        if st and o.source not in seen:
            seen[o.source] = st
    if not seen:
        return SEM, ""
    codes = {src: classify(st) for src, st in seen.items()}
    mfr = [c for c in codes.values() if c not in (DIST, SEM)]
    worst = max(mfr, key=lambda c: SEVERITY[c]) if mfr else max(codes.values(), key=lambda c: SEVERITY[c])
    detail = "; ".join(f"{src}: {st}" for src, st in sorted(seen.items()))
    return worst, detail


def needs_attention(code: str) -> bool:
    return code in (OBSOLETO, FIM, NRND)
