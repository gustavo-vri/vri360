"""Clientes, projetos e orçamentos salvos no PC (ou na pasta de dados da rede).

* Cliente: nome da empresa e contato.
* Projeto: pertence a um cliente; nome, contato e quantidade do lote. Um cliente pode ter vários.
* Orçamento: cada "Salvar orçamento" grava uma versão em
  ``dados/projetos/<id>/orcamentos/<AAAAMMDD-HHMMSS>/`` com a planilha (.xlsx), os parâmetros da aba 7
  (orcamento.json), os preços manuais e o resumo (preço do lote e total da nota). Os arquivos de entrada
  (Gerber/Drill, BOM e centroide) são copiados para ``dados/projetos/<id>/arquivos/`` na primeira vez,
  para o projeto poder ser reaberto mesmo que o cliente mande os arquivos por e-mail e eles sejam
  apagados da pasta de downloads."""
from __future__ import annotations

import datetime
import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from core import datastore


@dataclass
class Client:
    id: int
    empresa: str
    contato: str


@dataclass
class Project:
    id: int
    cliente_id: int
    empresa: str
    nome: str
    contato: str
    lote: int
    criado_por: str = ""
    criado_em: str = ""


@dataclass
class SavedQuote:
    id: int
    projeto_id: int
    data: str
    usuario: str
    lote: int
    preco_lote: float
    total_nf: float
    pasta: str
    resumo: dict = field(default_factory=dict)

    @property
    def xlsx(self) -> Path | None:
        p = Path(self.pasta)
        files = sorted(p.glob("*.xlsx")) if p.exists() else []
        return files[0] if files else None


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s).strip("_")[:60] or "projeto"


class ProjectStore:
    def __init__(self, con=None, folder: Path | None = None):
        self.folder = Path(folder) if folder is not None else datastore.data_dir()
        self.con = con or datastore.connect(self.folder)

    # ---------------------------------------------------------------- clientes --
    def clients(self, search: str = "") -> list[Client]:
        q = f"%{search.strip()}%"
        return [Client(r["id"], r["empresa"], r["contato"]) for r in self.con.execute(
            "SELECT * FROM clientes WHERE empresa LIKE ? OR contato LIKE ? ORDER BY empresa", (q, q))]

    def client_by_name(self, empresa: str) -> Client | None:
        r = self.con.execute("SELECT * FROM clientes WHERE empresa=?", (empresa.strip(),)).fetchone()
        return Client(r["id"], r["empresa"], r["contato"]) if r else None

    def add_client(self, empresa: str, contato: str = "", user: str = "") -> Client:
        empresa = empresa.strip()
        if not empresa:
            raise ValueError("Informe o nome da empresa.")
        c = self.client_by_name(empresa)
        if c is not None:
            if contato.strip() and contato.strip() != c.contato:
                self.con.execute("UPDATE clientes SET contato=? WHERE id=?", (contato.strip(), c.id))
                self.con.commit()
                c.contato = contato.strip()
            return c
        self.con.execute("INSERT INTO clientes (empresa, contato, criado_por) VALUES (?,?,?)",
                         (empresa, contato.strip(), user))
        self.con.commit()
        return self.client_by_name(empresa)

    # ---------------------------------------------------------------- projetos --
    def _project(self, r) -> Project:
        return Project(r["id"], r["cliente_id"], r["empresa"], r["nome"], r["contato"], r["lote"],
                       r["criado_por"], r["criado_em"])

    def projects(self, client_id: int | None = None, search: str = "") -> list[Project]:
        sql = ("SELECT p.*, c.empresa FROM projetos p JOIN clientes c ON c.id=p.cliente_id WHERE "
               "(? IS NULL OR p.cliente_id=?) AND (p.nome LIKE ? OR c.empresa LIKE ?) "
               "ORDER BY c.empresa, p.nome")
        q = f"%{search.strip()}%"
        return [self._project(r) for r in self.con.execute(sql, (client_id, client_id, q, q))]

    def project(self, pid: int) -> Project | None:
        r = self.con.execute("SELECT p.*, c.empresa FROM projetos p JOIN clientes c ON c.id=p.cliente_id "
                             "WHERE p.id=?", (pid,)).fetchone()
        return self._project(r) if r else None

    def add_project(self, empresa: str, contato: str, nome: str, lote: int, user: str = "") -> Project:
        nome = nome.strip()
        if not nome:
            raise ValueError("Informe o nome do projeto.")
        if int(lote) < 1:
            raise ValueError("A quantidade do lote deve ser 1 ou mais.")
        c = self.add_client(empresa, contato, user)
        r = self.con.execute("SELECT id FROM projetos WHERE cliente_id=? AND nome=? COLLATE NOCASE", (c.id, nome)).fetchone()
        if r is not None:
            raise ValueError(f"O cliente {c.empresa} já tem um projeto chamado {nome}: abra-o na lista.")
        self.con.execute("INSERT INTO projetos (cliente_id, nome, contato, lote, criado_por) VALUES (?,?,?,?,?)",
                         (c.id, nome, contato.strip() or c.contato, int(lote), user))
        self.con.commit()
        pid = self.con.execute("SELECT last_insert_rowid()").fetchone()[0]
        return self.project(pid)

    def update_project(self, pid: int, contato: str | None = None, lote: int | None = None) -> None:
        if contato is not None:
            self.con.execute("UPDATE projetos SET contato=? WHERE id=?", (contato.strip(), pid))
        if lote is not None:
            self.con.execute("UPDATE projetos SET lote=? WHERE id=?", (int(lote), pid))
        self.con.commit()

    def project_dir(self, pid: int) -> Path:
        p = self.project(pid)
        d = self.folder / "projetos" / f"{pid:05d}_{_slug(p.empresa if p else '')}_{_slug(p.nome if p else '')}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ------------------------------------------------------- arquivos de entrada --
    def store_inputs(self, pid: int, source: str, bom: str | None = None, pnp: str | None = None) -> dict:
        """Copia Gerber/Drill (arquivo ou pasta), BOM e centroide para a pasta do projeto. Devolve os
        caminhos copiados (relativos à pasta do projeto)."""
        base = self.project_dir(pid) / "arquivos"
        out = {}
        for key, src in (("gerber", source), ("bom", bom), ("pnp", pnp)):
            if not src:
                continue
            s = Path(src)
            if not s.exists():
                continue
            try:
                if s.resolve().is_relative_to(base.resolve()):
                    out[key] = str(s.resolve().relative_to(self.project_dir(pid).resolve()))
                    continue
            except (OSError, ValueError):
                pass
            dst = base / key / s.name
            if dst.exists():
                shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
            dst.parent.mkdir(parents=True, exist_ok=True)
            if s.is_dir():
                shutil.copytree(s, dst)
            else:
                shutil.copy2(s, dst)
            out[key] = str(dst.relative_to(self.project_dir(pid)))
        if out:
            (self.project_dir(pid) / "arquivos.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                                                encoding="utf-8")
        return out

    def inputs(self, pid: int) -> dict:
        """Caminhos absolutos dos arquivos de entrada salvos (gerber, bom, pnp)."""
        d = self.project_dir(pid)
        try:
            rel = json.loads((d / "arquivos.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: str(d / v) for k, v in rel.items() if (d / v).exists()}

    # -------------------------------------------------------------- orçamentos --
    def save_quote(self, pid: int, user: str, lote: int, params: dict, manual: dict, summary: dict,
                   write_xlsx=None, xlsx_name: str = "") -> SavedQuote:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        d = self.project_dir(pid) / "orcamentos" / stamp
        d.mkdir(parents=True, exist_ok=True)
        (d / "orcamento.json").write_text(json.dumps(params, ensure_ascii=False, indent=1), encoding="utf-8")
        (d / "precos_manuais.json").write_text(json.dumps({str(k): v for k, v in manual.items()}, indent=1),
                                               encoding="utf-8")
        (d / "resumo.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        if write_xlsx is not None:
            write_xlsx(d / (xlsx_name or f"Orcamento_lote{lote}.xlsx"))
        self.con.execute("INSERT INTO orcamentos (projeto_id, usuario, lote, preco_lote, total_nf, pasta, resumo) "
                         "VALUES (?,?,?,?,?,?,?)",
                         (pid, user, int(lote), float(summary.get("preco_lote", 0) or 0),
                          float(summary.get("total_nf", 0) or 0), str(d.relative_to(self.folder)),
                          json.dumps(summary, ensure_ascii=False)))
        self.update_project(pid, lote=lote)
        self.con.commit()
        return self.last_quote(pid)

    def _quote(self, r) -> SavedQuote:
        try:
            res = json.loads(r["resumo"])
        except ValueError:
            res = {}
        pasta = Path(r["pasta"])                 # relativa à pasta de dados (pode ir para a rede)
        if not pasta.is_absolute():
            pasta = self.folder / pasta
        return SavedQuote(r["id"], r["projeto_id"], r["data"], r["usuario"], r["lote"], r["preco_lote"],
                          r["total_nf"], str(pasta), res)

    def quotes(self, pid: int) -> list[SavedQuote]:
        return [self._quote(r) for r in self.con.execute(
            "SELECT * FROM orcamentos WHERE projeto_id=? ORDER BY id DESC", (pid,))]

    def last_quote(self, pid: int) -> SavedQuote | None:
        q = self.quotes(pid)
        return q[0] if q else None

    @staticmethod
    def quote_state(q: SavedQuote) -> tuple[dict, dict]:
        """(parâmetros da aba 7, preços manuais {índice da linha: US$}) gravados no orçamento."""
        d = Path(q.pasta)
        try:
            params = json.loads((d / "orcamento.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            params = {}
        try:
            manual = {int(k): float(v) for k, v in json.loads((d / "precos_manuais.json").read_text(
                encoding="utf-8")).items()}
        except (OSError, ValueError):
            manual = {}
        return params, manual
