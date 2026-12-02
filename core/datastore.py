"""Banco de dados local do VRI360 (SQLite): usuários, clientes, projetos e orçamentos.

Fica em ``~/.vri_gerberquote/dados/vri.db``, junto com as pastas dos projetos
(``dados/projetos/<id>``). A pasta pode ser trocada pelo TI para uma pasta da rede, para que vários
computadores usem os mesmos cadastros: ``~/.vri_gerberquote/dados.json`` → {"pasta": "\\\\servidor\\..."}.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

CONFIG_DIR = Path.home() / ".vri_gerberquote"
LOCATION_FILE = CONFIG_DIR / "dados.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    login TEXT NOT NULL UNIQUE COLLATE NOCASE,
    nome TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    senha_hash TEXT NOT NULL,
    perfil TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pendente_email',
    codigo_hash TEXT NOT NULL DEFAULT '',
    codigo_expira REAL NOT NULL DEFAULT 0,
    codigo_tipo TEXT NOT NULL DEFAULT '',
    tentativas INTEGER NOT NULL DEFAULT 0,
    bloqueado_ate REAL NOT NULL DEFAULT 0,
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    liberado_por TEXT NOT NULL DEFAULT '',
    ultimo_acesso TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS clientes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    empresa TEXT NOT NULL UNIQUE COLLATE NOCASE,
    contato TEXT NOT NULL DEFAULT '',
    criado_por TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS projetos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL REFERENCES clientes(id),
    nome TEXT NOT NULL,
    contato TEXT NOT NULL DEFAULT '',
    lote INTEGER NOT NULL DEFAULT 1,
    criado_por TEXT NOT NULL DEFAULT '',
    criado_em TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (cliente_id, nome COLLATE NOCASE)
);
CREATE TABLE IF NOT EXISTS orcamentos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    projeto_id INTEGER NOT NULL REFERENCES projetos(id),
    data TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    usuario TEXT NOT NULL DEFAULT '',
    lote INTEGER NOT NULL DEFAULT 1,
    preco_lote REAL NOT NULL DEFAULT 0,
    total_nf REAL NOT NULL DEFAULT 0,
    pasta TEXT NOT NULL DEFAULT '',
    resumo TEXT NOT NULL DEFAULT '{}'
);
"""


def data_dir() -> Path:
    try:
        p = json.loads(LOCATION_FILE.read_text(encoding="utf-8")).get("pasta", "")
        if p:
            return Path(p)
    except (OSError, ValueError, AttributeError):
        pass
    return CONFIG_DIR / "dados"


def set_data_dir(path: str) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    LOCATION_FILE.write_text(json.dumps({"pasta": str(path)}, ensure_ascii=False), encoding="utf-8")


def connect(folder: Path | None = None) -> sqlite3.Connection:
    folder = Path(folder) if folder is not None else data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(folder / "vri.db"), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    return con
