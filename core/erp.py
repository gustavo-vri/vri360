"""Estoque da VRI no TOTVS Protheus e casamento com a BOM.

Duas formas de ler o estoque:

1. **Planilha exportada do Protheus** (xlsx/xls/csv) - qualquer relatório/consulta que traga código,
   descrição, part number (se houver) e saldo. As colunas são reconhecidas pelo nome do campo
   (B1_COD, B1_DESC, B2_QATU, B2_RESERVA, B2_QEMP, B2_LOCAL, A5_CODPRF...) ou pelo título
   ("Código", "Descrição", "Saldo Atual", "Part Number"...).
2. **Conexão direta ao banco do Protheus** (ODBC, somente leitura) - consulta SB1 (produtos), SB2
   (saldos por armazém) e, opcionalmente, SA5 (produto x fornecedor, onde costuma ficar o código
   do fabricante). Precisa do pacote ``pyodbc`` e do driver ODBC do banco (SQL Server ou Oracle).

Saldo disponível = B2_QATU - B2_RESERVA - B2_QEMP (atual - reservado - empenhado em OP).
"""
from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from core.bom import TECH_NAO, Bom
from core.similar import (EMBALAGEM, IGUAL, LEVEL_LABEL, LEVEL_ORDER, SIMILAR, base_pn, match_level, norm_pn,
                          parse_spec, pn_in_text, spec_compatible)

CONFIG_DIR = Path.home() / ".vri_gerberquote"
ERP_FILE = CONFIG_DIR / "protheus.json"


@dataclass
class StockItem:
    code: str
    desc: str = ""
    pn: str = ""                       # part number do fabricante (campo do SB1 ou SA5), se houver
    alt_pns: list[str] = field(default_factory=list)
    manufacturer: str = ""
    qty: float = 0.0                   # saldo atual (B2_QATU)
    reserved: float = 0.0              # B2_RESERVA
    committed: float = 0.0             # B2_QEMP
    unit: str = ""
    locals: list[str] = field(default_factory=list)
    eng_text: str = ""                 # texto de engenharia / especificação (part numbers e parâmetros)
    has_qty: bool = True               # False: planilha só de cadastro (sem saldo)

    @property
    def available(self) -> float:
        return max(self.qty - self.reserved - self.committed, 0.0) if self.has_qty else 0.0

    @property
    def text(self) -> str:
        return f"{self.desc} {self.eng_text}".strip()


@dataclass
class ErpConfig:
    """Parâmetros da conexão (o usuário e a senha ficam no arquivo de credenciais)."""
    company: str = "010"               # sufixo das tabelas: SB1010, SB2010...
    branch: str = ""                   # B2_FILIAL (vazio = todas as filiais)
    warehouses: str = ""               # armazéns B2_LOCAL separados por vírgula (vazio = todos)
    pn_field: str = ""                 # campo do SB1 com o part number (ex.: B1_XPARTNU, B1_CODFAB); vazio = só descrição
    use_sa5: bool = True               # buscar o código do fabricante em SA5 (A5_CODPRF)
    db_kind: str = "mssql"             # "mssql" ou "oracle"
    allow_similar: bool = True         # aceitar similares compatíveis (passivos)
    deduct_similar: bool = True        # abater o similar do que precisa comprar (marcado "confirmar")
    last_sheet: str = ""


def load_erp_config(path: Path = ERP_FILE) -> ErpConfig:
    c = ErpConfig()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for f in fields(ErpConfig):
            if f.name in data:
                setattr(c, f.name, type(getattr(c, f.name))(data[f.name]))
    except (OSError, ValueError, TypeError):
        pass
    return c


def save_erp_config(c: ErpConfig, path: Path = ERP_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(c), indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Planilha exportada
# --------------------------------------------------------------------------- #
_COLS = {
    "code": [r"^b1_cod$", r"^b2_cod$", r"^produto$", r"^c[oó]d(igo)?(\.|\s)*(do\s*)?(produto|item|vri|interno)?$",
             r"^c[oó]d\.?\s*prod", r"^item$"],
    "desc": [r"^b1_desc$", r"descri[cç][aã]o|^desc\.?$|^descr"],
    "pn": [r"^a5_codprf$", r"part\s*-?\s*n(umber|o\.?|º)?$|^p/?n$|^mpn$|c[oó]d(igo)?\.?\s*(do\s*)?fab|"
           r"ref(er[eê]ncia)?\.?\s*(do\s*)?fab|^b1_(x|z)?(partnu|pn|codfab|fabric)|c[oó]d.*fornecedor|"
           r"^refer[eê]ncia\s*\d*$|^ref\.?\s*\d+$"],
    "eng": [r"texto\s*(de\s*)?engenharia|^b5_ceme$|^especifica[cç][aã]o\s*t[eé]cnica"],
    "tipo": [r"^tipo$|^b1_tipo$"],
    "status": [r"^ativo|inativo|^bloquead|^b1_msblql$"],
    "manufacturer": [r"^fabricante$|^manufacturer$|^marca$|^b1_fabric$"],
    "qty": [r"^b2_qatu$", r"saldo\s*(atual|f[ií]sico|em\s*estoque)?$|^qtd\.?\s*(atual|estoque|em\s*estoque)?$|"
            r"^quantidade|^estoque$|^saldo"],
    "available": [r"dispon[ií]vel|^saldo\s*disp"],
    "reserved": [r"^b2_reserva$|^reserva(do|da)?$|^qtd\.?\s*reserv"],
    "committed": [r"^b2_qemp$|empenh"],
    "local": [r"^b2_local$|^armaz[eé]m$|^local$|^almox"],
    "unit": [r"^b1_um$|^u\.?m\.?$|^unidade$"],
}


def _match_col(name: str, key: str) -> bool:
    n = re.sub(r"\s+", " ", str(name or "").strip().lower())
    return any(re.search(p, n) for p in _COLS[key])


def _read_rows(path: Path) -> list[list]:
    ext = path.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        best: list[list] = []
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            if len(rows) > len(best):
                best = rows
        return best
    if ext == ".xls":
        import xlrd
        wb = xlrd.open_workbook(str(path))
        best = []
        for sh in wb.sheets():
            rows = [sh.row_values(i) for i in range(sh.nrows)]
            if len(rows) > len(best):
                best = rows
        return best
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
    except csv.Error:
        dialect = csv.excel
        dialect.delimiter = ";" if sample.count(";") > sample.count(",") else ","
    return [r for r in csv.reader(text.splitlines(), dialect)]


def _qty(v) -> float:
    if v is None or v == "":
        return 0.0
    if isinstance(v, (int, float)):
        return float(v)
    s = re.sub(r"[^\d,.\-]", "", str(v))
    if "," in s and "." in s:
        s = s.replace(".", "").replace(",", ".") if s.rfind(",") > s.rfind(".") else s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0.0


def _cell(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v if v is not None else "").strip()


def _clean_code(v) -> str:
    c = _cell(v).lstrip(":; ").strip()
    if not c or c.upper() in ("#N/D", "#N/A", "#REF!", "#VALOR!", "#VALUE!", "-"):
        return ""
    return c


def load_stock_sheet(path: str | Path, warehouses: str = "") -> tuple[list[StockItem], list[str]]:
    """Lê a planilha de estoque ou de cadastro (qualquer nome de arquivo). Devolve (itens agregados por
    código, avisos). Sem coluna de saldo, vira um CADASTRO: os códigos VRI equivalentes aparecem na
    cotação, mas nada é abatido da compra."""
    path = Path(path)
    rows = _read_rows(path)
    warns: list[str] = []
    hdr_i, cols, pn_cols = -1, {}, []
    for i, r in enumerate(rows[:40]):
        found, pns = {}, []
        for j, c in enumerate(r):
            for key in _COLS:
                if _match_col(c, key):
                    if key == "pn":
                        pns.append(j)
                    elif key not in found:
                        found[key] = j
                    break
        if "code" in found and ({"qty", "available", "desc", "eng"} & set(found) or pns):
            hdr_i, cols, pn_cols = i, found, pns
            break
    if hdr_i < 0:
        raise ValueError("Não encontrei a coluna de código (ex.: Produto, B1_COD, Código) com descrição, "
                         "part number ou saldo.")
    has_qty = "qty" in cols or "available" in cols
    if not has_qty:
        warns.append("Planilha sem saldo de estoque: usada como CADASTRO (mostra o código VRI equivalente; "
                      "nada é abatido da compra).")
    if "desc" not in cols and "eng" not in cols and not pn_cols:
        warns.append("A planilha não tem descrição nem part number: só dá para casar por código.")
    elif not pn_cols and "eng" not in cols:
        warns.append("Sem coluna de part number: a busca usa o part number escrito na descrição.")
    allowed = {w.strip().upper() for w in warehouses.split(",") if w.strip()}
    items: dict[str, StockItem] = {}
    skipped = 0
    for r in rows[hdr_i + 1:]:
        get = lambda k: r[cols[k]] if k in cols and cols[k] < len(r) else None  # noqa: E731
        code = _clean_code(get("code"))
        if not code:
            continue
        tipo = _cell(get("tipo")).lower()
        st = _cell(get("status")).lower()
        if tipo.startswith(("fabricado", "fantasma", "pa")) or st.startswith(("inativo", "bloq", "1")):
            skipped += 1                   # produto acabado / inativo: não é componente de compra
            continue
        loc = _cell(get("local")).upper()
        if allowed and loc and loc not in allowed:
            continue
        pns = []
        for j in pn_cols:
            if j < len(r):
                for part in re.split(r"[\r\n]+", _cell(r[j])):
                    part = part.strip()
                    if part and part not in pns:
                        pns.append(part)
        it = items.get(code)
        if it is None:
            it = items[code] = StockItem(code, _cell(get("desc")), pns[0] if pns else "", pns[1:],
                                         manufacturer=_cell(get("manufacturer")), unit=_cell(get("unit")),
                                         eng_text=_cell(get("eng")), has_qty=has_qty)
        else:
            for pn in pns:
                if pn != it.pn and pn not in it.alt_pns:
                    it.alt_pns.append(pn)
        if has_qty:
            if "available" in cols and "qty" not in cols:
                it.qty += _qty(get("available"))
            else:
                it.qty += _qty(get("qty"))
                it.reserved += _qty(get("reserved"))
                it.committed += _qty(get("committed"))
        if loc and loc not in it.locals:
            it.locals.append(loc)
    if skipped:
        warns.append(f"{skipped} produto(s) fabricado(s)/inativo(s) ignorado(s).")
    return list(items.values()), warns


# --------------------------------------------------------------------------- #
# Conexão direta (ODBC, somente leitura)
# --------------------------------------------------------------------------- #
_IDENT = re.compile(r"^[A-Za-z0-9_]{1,30}$")


def build_sql(cfg: ErpConfig) -> tuple[str, list]:
    """SELECT de produtos (SB1) com saldo (SB2) agregado. Parâmetros com '?' (pyodbc)."""
    sfx = cfg.company.strip() or "010"
    if not _IDENT.match(sfx):
        raise ValueError("Sufixo de empresa inválido")
    pnf = cfg.pn_field.strip().upper()
    if pnf and not _IDENT.match(pnf):
        raise ValueError("Campo de part number inválido")
    pn_sel = f"MAX(B1.{pnf})" if pnf else "''"
    params: list = []
    b2_cond = "B2.D_E_L_E_T_ = ' ' AND B2.B2_COD = B1.B1_COD"
    if cfg.branch.strip():
        b2_cond += " AND B2.B2_FILIAL = ?"
        params.append(cfg.branch.strip())
    whs = [w.strip() for w in cfg.warehouses.split(",") if w.strip()]
    if whs:
        b2_cond += " AND B2.B2_LOCAL IN (" + ",".join("?" * len(whs)) + ")"
        params += whs
    sql = (f"SELECT B1.B1_COD, MAX(B1.B1_DESC), {pn_sel}, MAX(B1.B1_UM), "
           f"COALESCE(SUM(B2.B2_QATU),0), COALESCE(SUM(B2.B2_RESERVA),0), COALESCE(SUM(B2.B2_QEMP),0) "
           f"FROM SB1{sfx} B1 LEFT JOIN SB2{sfx} B2 ON {b2_cond} "
           f"WHERE B1.D_E_L_E_T_ = ' ' AND B1.B1_MSBLQL <> '1' "
           f"GROUP BY B1.B1_COD")
    return sql, params


def build_sql_sa5(cfg: ErpConfig) -> str:
    sfx = cfg.company.strip() or "010"
    if not _IDENT.match(sfx):
        raise ValueError("Sufixo de empresa inválido")
    return f"SELECT A5_PRODUTO, A5_CODPRF, A5_NOMEFOR FROM SA5{sfx} WHERE D_E_L_E_T_ = ' ' AND A5_CODPRF <> ' '"


def load_stock_db(cfg: ErpConfig, conn_str: str, user: str = "", password: str = "",
                  connect=None) -> tuple[list[StockItem], list[str]]:
    """Lê SB1/SB2 (e SA5) direto do banco. ``connect``: substituível nos testes."""
    warns: list[str] = []
    if connect is None:
        try:
            import pyodbc  # type: ignore
        except ImportError as e:
            raise RuntimeError("Conexão direta precisa do pacote pyodbc (pip install pyodbc) e do driver "
                               "ODBC do banco. Enquanto isso, use 'Importar planilha'.") from e
        connect = pyodbc.connect
    cs = conn_str.strip()
    if user and "UID=" not in cs.upper():
        cs += f";UID={user}"
    if password and "PWD=" not in cs.upper():
        cs += f";PWD={password}"
    con = connect(cs, timeout=15) if connect.__name__ == "connect" else connect(cs)
    try:
        cur = con.cursor()
        sql, params = build_sql(cfg)
        cur.execute(sql, params)
        items = {}
        for code, desc, pn, um, qatu, res, emp in cur.fetchall():
            code = _cell(code)
            items[code] = StockItem(code, _cell(desc), _cell(pn), unit=_cell(um), qty=float(qatu or 0),
                                    reserved=float(res or 0), committed=float(emp or 0))
        if cfg.use_sa5:
            try:
                cur.execute(build_sql_sa5(cfg))
                for prod, codprf, _for in cur.fetchall():
                    it = items.get(_cell(prod))
                    pn = _cell(codprf)
                    if it and pn and pn != it.pn and pn not in it.alt_pns:
                        it.alt_pns.append(pn)
            except Exception as e:      # SA5 é opcional
                warns.append(f"SA5 não lida ({type(e).__name__}): casamento só por SB1.")
    finally:
        try:
            con.close()
        except Exception:
            pass
    return list(items.values()), warns


# --------------------------------------------------------------------------- #
# Casamento BOM x estoque
# --------------------------------------------------------------------------- #
@dataclass
class StockMatch:
    item: StockItem
    level: str
    reason: str
    where: int = 0                     # 0 = PN na descrição, 1 = no texto de engenharia, 2 = só nas referências


@dataclass
class StockAlloc:
    matches: list[StockMatch] = field(default_factory=list)
    used: int = 0
    available: float = 0.0
    note: str = ""

    @property
    def codes(self) -> str:
        return ", ".join(m.item.code for m in self.matches[:4]) + ("..." if len(self.matches) > 4 else "")

    def codes_of(self, *levels: str, limit: int = 12) -> str:
        sel = [m.item.code for m in self.matches if m.level in levels]
        return ", ".join(sel[:limit]) + ("..." if len(sel) > limit else "")

    @property
    def desc(self) -> str:
        return self.matches[0].item.desc if self.matches else ""

    @property
    def level(self) -> str:
        return self.matches[0].level if self.matches else ""

    @property
    def has_qty(self) -> bool:
        return any(m.item.has_qty for m in self.matches)

    @property
    def level_label(self) -> str:
        return LEVEL_LABEL.get(self.level, "")


class StockIndex:
    """Índices para casar milhares de itens de estoque rapidamente."""

    def __init__(self, items: list[StockItem]):
        self.items = items
        self.by_norm: dict[str, set[int]] = {}
        self.by_base: dict[str, set[int]] = {}
        self.by_spec: dict[tuple, list[int]] = {}
        self.specs = {}
        self.by_code = {it.code.upper(): i for i, it in enumerate(items)}
        for i, it in enumerate(items):
            toks = [it.pn, *it.alt_pns]
            toks += [t for t in re.split(r"[\s;,|()\[\]:]+", it.text) if len(norm_pn(t)) >= 5]
            for t in toks:
                if not t:
                    continue
                n, b = norm_pn(t), base_pn(t)
                if len(n) >= 3:
                    self.by_norm.setdefault(n, set()).add(i)
                if len(b) >= 4:
                    self.by_base.setdefault(b, set()).add(i)
            sp = parse_spec(it.text)
            if sp.passive and sp.value is not None and sp.package:
                self.specs[i] = sp
                fam = "CAP" if sp.kind.startswith("CAP") else sp.kind
                self.by_spec.setdefault((fam, sp.package, round(sp.value, 15)), []).append(i)

    def candidates(self, pns: list[str], text: str, allow_similar: bool, code: str = "",
                   ref: str = "", tech: str = "") -> list[StockMatch]:
        """``ref``: descrição + texto de engenharia da linha da estrutura (sem código VRI): desempata
        entre cadastros do mesmo PN pelo texto mais parecido. ``tech``: SMD/PTH da linha; cadastro da
        outra tecnologia (ex.: "C.I. PTH ULN2803A" para o ULN2803 SMD) vai para o fim."""
        seen: dict[int, StockMatch] = {}

        def add(i: int, lv: str, why: str):
            if i not in seen or LEVEL_ORDER[lv] < LEVEL_ORDER[seen[i].level]:
                seen[i] = StockMatch(self.items[i], lv, why)

        for pn in pns:
            if not pn:
                continue
            n, b = norm_pn(pn), base_pn(pn)
            for i in self.by_norm.get(n, ()):
                add(i, IGUAL, LEVEL_LABEL[IGUAL])
            for i in self.by_base.get(b, ()) if len(b) >= 4 else ():
                if i not in seen:
                    add(i, EMBALAGEM, LEVEL_LABEL[EMBALAGEM])
            if pn.strip().endswith("*") and len(n) >= 4:
                for key, ids in self.by_norm.items():
                    if key.startswith(n):
                        for i in ids:
                            add(i, EMBALAGEM, LEVEL_LABEL[EMBALAGEM])
        # confirma o nível pelo par exato (evita falso "igual" vindo de outra palavra da descrição)
        for i, m in list(seen.items()):
            lv, why = match_level(pns, "", m.item.pn, " ".join([*m.item.alt_pns, m.item.text]), allow_similar=False)
            if lv:
                seen[i] = StockMatch(m.item, lv, why)
        # mesmo com o PN igual/parecido, o encapsulamento tem que bater (LM358* SOIC8 x LM358N DIP8;
        # "1N4007 SMD SOD80" x 1N4007 DO-41)
        bom_pkg = parse_spec(text).package if seen else ""
        for i, m in list(seen.items()):
            pkg = parse_spec(m.item.text, m.item.pn).package
            if bom_pkg and pkg and pkg != bom_pkg:
                del seen[i]
                continue
            # onde o PN aparece no cadastro: descrição > texto de engenharia > só nas referências
            if any(pn_in_text(p, m.item.desc) for p in pns if p):
                m.where = 0
            elif any(pn_in_text(p, m.item.eng_text) for p in pns if p):
                m.where = 1
            else:
                m.where = 2
            if m.level == EMBALAGEM and bom_pkg and not pkg and any(p.strip().endswith("*") for p in pns):
                m.reason += " — conferir encapsulamento"
        if not seen and allow_similar:
            need = parse_spec(text)
            if need.passive and need.value is not None and need.package:
                fam = "CAP" if need.kind.startswith("CAP") else need.kind
                for i in self.by_spec.get((fam, need.package, round(need.value, 15)), []):
                    ok, why = spec_compatible(need, self.specs[i])
                    if ok:
                        seen[i] = StockMatch(self.items[i], SIMILAR, why)
        # PN só numa coluna de referência, contradito pela descrição (ex.: zener com "1N4007" na
        # Referência 1): descartado quando há cadastro em que o PN aparece na descrição/texto
        for lv in (IGUAL, EMBALAGEM):
            same = [i for i, m in seen.items() if m.level == lv]
            if any(seen[i].where < 2 for i in same):
                for i in same:
                    if seen[i].where == 2:
                        del seen[i]
        if code and code.upper() in self.by_code:          # estrutura do Protheus: o próprio código VRI
            i = self.by_code[code.upper()]
            seen[i] = StockMatch(self.items[i], IGUAL, "mesmo código VRI (estrutura)", -1)
        if not seen and ref:                 # sem part number (embalagem, selo, PCI): pela descrição igual
            if not hasattr(self, "_by_desc"):
                self._by_desc = {}
                for j, it in enumerate(self.items):
                    self._by_desc.setdefault(" ".join(_plain_up(it.desc).split()), []).append(j)
            for j in self._by_desc.get(" ".join(_plain_up(ref.split("\n")[0]).split()), []):
                seen[j] = StockMatch(self.items[j], IGUAL, "mesma descrição no cadastro")
        rt = _tokens(ref)

        def other_tech(m) -> int:
            t = _plain_up(" ".join([m.item.desc, m.item.eng_text or ""]))
            if tech == "SMD":
                return int(bool(re.search(r"\bPTH\b", t)) and not re.search(r"\bSMD\b", t))
            if tech == "PTH":
                return int(bool(re.search(r"\bSMD\b", t)) and not re.search(r"\bPTH\b", t))
            return 0

        def likeness(m) -> float:
            if not rt:
                return 0.0
            it = _tokens(" ".join([m.item.desc, m.item.eng_text or ""]))
            j = len(rt & it) / max(len(rt | it), 1)
            return j + (1.0 if _plain_up(m.item.desc).strip() == _plain_up(ref.split("\n")[0]).strip() else 0.0)

        return sorted(seen.values(), key=lambda m: (LEVEL_ORDER[m.level], m.where < 0 and -1 or 0, other_tech(m),
                                                    -m.item.available, -round(likeness(m), 3), m.where))


def _plain_up(t: str) -> str:
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode()
    return t.upper()


def _tokens(t: str) -> set[str]:
    return {w for w in re.split(r"[^A-Z0-9.,/%]+", _plain_up(t)) if len(w) >= 2}


def allocate_stock(bom: Bom, items: "list[StockItem] | StockIndex", need_by_idx: dict[int, int], *,
                   allow_similar: bool = True, deduct_similar: bool = True) -> dict[int, StockAlloc]:
    """Para cada linha da BOM, acha os itens equivalentes no estoque e reserva o saldo disponível
    (o mesmo saldo não é usado duas vezes). Iguais e mesma embalagem primeiro; similar depois."""
    idx = items if isinstance(items, StockIndex) else StockIndex(items)
    items = idx.items
    left = {id(it): it.available for it in items}
    out: dict[int, StockAlloc] = {}
    order = []
    for i, ln in enumerate(bom.lines):
        if ln.tech == TECH_NAO:
            continue
        pns = [x for x in [ln.part_number, *ln.alt_part_numbers] if x and x not in ("-", "—")]
        text = " ".join([ln.description or "", ln.footprint or "", ln.value or "", ln.part_number or ""])
        ref = ""
        if not getattr(ln, "vri_code", "") and getattr(ln, "eng_text", ""):   # estrutura sem o código VRI
            ref = (ln.description or "") + "\n" + ln.eng_text
        ms = idx.candidates(pns, text, allow_similar, getattr(ln, "vri_code", ""), ref=ref, tech=ln.tech)
        if ms:
            out[i] = StockAlloc(ms, 0, sum(m.item.available for m in ms))
            order.append(i)
    # duas passadas: primeiro quem casou por part number, depois similares
    for want_similar in (False, True):
        for i in order:
            a = out[i]
            if (a.level == SIMILAR) != want_similar:
                continue
            if not a.has_qty:
                a.note = "cadastro sem saldo"
                continue
            if a.level == SIMILAR and not deduct_similar:
                a.note = "similar: não abatido (confirmar com a engenharia)"
                continue
            need = need_by_idx.get(i, 0) - a.used
            for m in a.matches:
                if need <= 0:
                    break
                take = int(min(need, left[id(m.item)]))
                if take > 0:
                    left[id(m.item)] -= take
                    a.used += take
                    need -= take
            if a.level == SIMILAR:
                a.note = "confirmar com a engenharia"
            elif any("conferir" in m.reason for m in a.matches):
                a.note = "conferir encapsulamento"
            if a.used == 0 and a.available > 0:
                a.note = (a.note + "; " if a.note else "") + "saldo já usado em outro item"
            elif a.available <= 0:
                a.note = (a.note + "; " if a.note else "") + "sem saldo disponível"
    return out
