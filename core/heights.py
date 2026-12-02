"""Altura dos componentes pelo PART NUMBER (datasheet), para a altura Z da embalagem.

Ordem de prioridade (feita em ``core.bom.estimate_height``):
1. Base de alturas por part number / código VRI (``~/.vri_gerberquote/alturas.json``): o que o
   orçamentista confirmou na janela "Revisar BOM" e o que os distribuidores informaram (DigiKey
   "Height - Seated (Max)", Octopart/Nexar "height", Mouser "Height") na busca de preços.
2. Tabela embutida com séries comuns conferidas no datasheet (abaixo).
3. Medidas escritas na descrição / texto de engenharia (6,3x11 mm, "CANECA 12,5x25", "(16X31,5)").
4. Estimativa (eletrolítico pela capacitância x tensão, tabela de encapsulamentos) — marcada como
   ESTIMADA para o orçamentista confirmar.

Uma linha da BOM pode ter vários part numbers (fabricantes alternativos); qualquer um pode ser
montado, então vale a MAIOR altura conhecida entre eles (pior caso para a caixa).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

DB_FILE = Path.home() / ".vri_gerberquote" / "alturas.json"

# (regex do part number, altura acima da placa em mm, fonte)
BUILTIN: list[tuple[str, float, str]] = [
    (r"^MY[234](?:Z|N|IN|K|S)?[-\s]?(?:02|0)?\b", 36.06, "datasheet Omron MY (36,06 mm)"),
    (r"^G5V-?2", 11.5, "datasheet Omron G5V-2 (20,5 x 10,1 x 11,5 mm)"),
    (r"^G5V-?1", 10.0, "datasheet Omron G5V-1 (12,5 x 7,5 x 10 mm)"),
    (r"^B41821-?A5478", 31.5, "datasheet TDK/EPCOS B41821 4700 µF 25 V (16 x 31,5 mm)"),
    (r"^ECA-?1EM472", 31.5, "datasheet Panasonic ECA-1EM472 (16 x 31,5 mm)"),
    (r"^B41821-?A9227", 25.0, "datasheet TDK/EPCOS B41821 220 µF 100 V (12,5 x 25 mm)"),
]

_cache: dict | None = None


def _key(pn: str) -> str:
    return re.sub(r"[\s]", "", str(pn or "")).upper()


_cache_path: Path | None = None


def load_db(path: Path | None = None) -> dict:
    global _cache, _cache_path
    path = Path(path or DB_FILE)
    if _cache is None or _cache_path != path:
        try:
            _cache = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {}
        _cache_path = path
    return _cache


def save_db(db: dict, path: Path | None = None) -> None:
    global _cache, _cache_path
    path = Path(path or DB_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(db, indent=1, ensure_ascii=False), encoding="utf-8")
    _cache, _cache_path = db, path


def remember(keys, height: float, source: str, path: Path | None = None, overwrite: bool = True) -> None:
    """Guarda a altura para os part numbers / código VRI (confirmada pelo orçamentista ou distribuidor)."""
    db = dict(load_db(path))
    for k in keys:
        k = _key(k)
        if not k or len(k) < 3:
            continue
        if not overwrite and k in db and db[k].get("src", "").startswith("orçamentista"):
            continue                                  # dado do orçamentista não é sobrescrito
        db[k] = {"h": round(float(height), 2), "src": source}
    save_db(db, path)


def lookup(pns, path: Path | None = None) -> tuple[float, str] | None:
    """Maior altura conhecida entre os part numbers (base do usuário/distribuidores, depois embutida)."""
    db = load_db(path)
    best = None
    for pn in pns:
        k = _key(pn)
        if not k:
            continue
        hit = db.get(k)
        if hit is None:
            for pat, h, src in BUILTIN:
                if re.match(pat, k, re.I):
                    hit = {"h": h, "src": src}
                    break
        if hit and (best is None or hit["h"] > best[0]):
            best = (float(hit["h"]), f"{hit['src']} — {pn}")
    return best


# --------------------------------------------------------------------------- #
# Altura informada pelos distribuidores
# --------------------------------------------------------------------------- #
def height_from_text(v: str) -> float | None:
    """'1.260" (32.00mm)' / '36.06 mm' / '11.5mm' / '0.453" (11.50mm)' -> mm."""
    s = str(v or "")
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*mm", s, re.I)
    if m:
        return float(m.group(1).replace(",", "."))
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:\"|in\b|inch)", s, re.I)
    if m:
        return round(float(m.group(1).replace(",", ".")) * 25.4, 2)
    return None


_HEIGHT_ATTR = re.compile(r"^(height(\s*-\s*seated)?(\s*\(max\))?|altura|seated height|height above board)$", re.I)


def height_from_attrs(attrs) -> float | None:
    """Lista de (nome, valor) de atributos do distribuidor -> altura acima da placa (mm)."""
    best = None
    size_h = None
    for name, value in attrs:
        n = str(name or "").strip()
        if _HEIGHT_ATTR.match(n):
            h = height_from_text(value)
            if h and 0.1 <= h <= 150:
                best = max(best or 0, h)
        elif re.match(r"^(size\s*/\s*dimension|dimensions?)$", n, re.I):
            # "0.630\" Dia (16.00mm)" sozinho não é altura; "L x W x H" usa o 3º valor
            mm = re.findall(r"(\d+(?:\.\d+)?)\s*mm", str(value))
            if len(mm) >= 3:
                size_h = float(mm[2])
    return best if best is not None else size_h
