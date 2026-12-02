"""Cadastro das caixas de papelão que a VRI já tem (incluir, excluir, alterar).

* A lista nasce da planilha do Protheus (aba 7): toda "CAIXA DE PAPELÃO ..." com as 3 medidas na
  descrição (``CAIXA DE PAPELAO LOG.VRI-NO.13 440X410X440``, ``EMBALAGEM P/ JV0131/151/193/270
  C44XL28X11,5A``...) entra no cadastro com código, medidas internas e, quando a descrição diz, o(s)
  produto(s) a que a caixa é dedicada.
* O orçamentista pode incluir caixas que não estão no Protheus, corrigir medidas, dizer para que a
  caixa serve (individual, colmeia, master ou qualquer) e excluir. Uma caixa do Protheus excluída não
  volta ao recarregar a planilha.
* Fica em ``~/.vri_gerberquote/caixas.json``.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields

from core.datastore import CONFIG_DIR
from core.pack_catalog import PackItem, packaging_items

CATALOG_FILE = CONFIG_DIR / "caixas.json"

USES = {"qualquer": "Qualquer uso", "individual": "Individual (1 placa)", "colmeia": "Colmeia (lote)",
        "master": "Master (entrega)"}


def dedicated_targets(desc: str) -> list[str]:
    """Produtos citados numa caixa dedicada: ``EMBALAGEM P/ JV0131/151/193/270`` → JV0131, JV0151,
    JV0193, JV0270; ``(DC8294G001)`` → DC8294G001; ``(THOR)`` → THOR."""
    t = (desc or "").upper()
    out: list[str] = []
    for m in re.finditer(r"\b([A-Z]{1,4})(\d{2,})([A-Z0-9]*)((?:\s*/\s*\d{2,}[A-Z0-9]*)*)", t):
        pre, num, suf, rest = m.groups()
        if pre in ("X", "C", "L", "A", "MM", "CM", "NO", "N"):
            continue
        out.append(pre + num + suf)
        for extra in re.findall(r"\d{2,}[A-Z0-9]*", rest or ""):
            out.append(pre + extra.rjust(len(num), "0"))
    for m in re.finditer(r"\(([A-Z][A-Z ]{2,20})\)", t):
        out.append(m.group(1).strip())
    seen, res = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            res.append(x)
    return res


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def matches_product(targets: str | list[str], product_ids) -> bool:
    """A caixa dedicada serve para este produto? Compara os produtos da caixa com os nomes do
    projeto/BOM/estrutura (sem pontuação; JV0151 também casa com JV151)."""
    tg = [t for t in (targets if isinstance(targets, list) else re.split(r"[,;/]+", targets or "")) if t.strip()]
    ids = [_norm(p) for p in product_ids or [] if p]
    for t in tg:
        n = _norm(t)
        if len(n) < 3:
            continue
        short = re.sub(r"^([A-Z]+)0+", r"\1", n)          # JV0151 -> JV151
        for p in ids:
            if n in p or (short != n and short in p):
                return True
    return False


@dataclass
class BoxEntry:
    code: str
    desc: str
    length: float                  # medidas INTERNAS (mm)
    width: float
    height: float
    use: str = "qualquer"
    dedicated_to: str = ""         # produtos (separados por vírgula); vazio = caixa genérica
    source: str = "manual"         # "protheus" | "manual"
    note: str = ""
    available: float | None = None # saldo (só quando a planilha tem saldo)

    @property
    def dims(self) -> tuple:
        return (self.length, self.width, self.height)

    @property
    def dedicated(self) -> bool:
        return bool(self.dedicated_to.strip())

    @property
    def dims_text(self) -> str:
        return " x ".join(f"{d:.0f}" for d in self.dims) + " mm"

    def as_pack_item(self) -> PackItem:
        it = PackItem(self.code, self.desc, "box", self.dims, self.dedicated, self.available)
        it.use = self.use                       # type: ignore[attr-defined]
        it.dedicated_to = self.dedicated_to     # type: ignore[attr-defined]
        return it


@dataclass
class BoxCatalog:
    entries: list[BoxEntry] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)      # códigos do Protheus excluídos

    # ------------------------------------------------------------ arquivo --
    @classmethod
    def load(cls, path=None) -> "BoxCatalog":
        p = path or CATALOG_FILE
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        names = {f.name for f in fields(BoxEntry)}
        ents = [BoxEntry(**{k: v for k, v in e.items() if k in names}) for e in data.get("entries", [])]
        return cls(ents, list(data.get("excluded", [])))

    def save(self, path=None) -> None:
        p = path or CATALOG_FILE
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"entries": [asdict(e) for e in self.entries], "excluded": self.excluded},
                                    ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass

    # ------------------------------------------------------------ edição --
    def get(self, code: str) -> BoxEntry | None:
        return next((e for e in self.entries if e.code == code), None)

    def upsert(self, e: BoxEntry) -> None:
        old = self.get(e.code)
        if old is None:
            self.entries.append(e)
        else:
            self.entries[self.entries.index(old)] = e
        if e.code in self.excluded:
            self.excluded.remove(e.code)

    def remove(self, code: str) -> None:
        e = self.get(code)
        if e is None:
            return
        self.entries.remove(e)
        if e.source == "protheus" and code not in self.excluded:
            self.excluded.append(code)

    def sync_protheus(self, stock_items) -> int:
        """Acrescenta as caixas da planilha do Protheus que ainda não estão no cadastro (as já
        cadastradas mantêm o que o orçamentista alterou; só o saldo é atualizado)."""
        added = 0
        for it in packaging_items(stock_items or []):
            if it.kind != "box":
                continue
            cur = self.get(it.code)
            if cur is not None:
                cur.available = it.available
                continue
            if it.code in self.excluded:
                continue
            tg = dedicated_targets(it.desc) if it.dedicated else []
            ded = ", ".join(tg) if tg else ("outro produto" if it.dedicated else "")
            L, W, H = it.dims
            self.entries.append(BoxEntry(it.code, it.desc, L, W, H, "qualquer", ded, "protheus", "",
                                         it.available))
            added += 1
        return added

    def pack_items(self, use: str | None = None) -> list[PackItem]:
        """Caixas para a sugestão; ``use`` filtra (o "qualquer" serve para todos)."""
        out = []
        for e in self.entries:
            if use and e.use not in ("qualquer", use):
                continue
            if min(e.dims) <= 0:
                continue
            out.append(e.as_pack_item())
        return out
