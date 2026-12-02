"""Tela inicial de orçamentos: clientes, projetos e último orçamento de cada projeto; cadastro de um novo
orçamento (empresa, contato, nome do projeto e quantidade do lote)."""
from __future__ import annotations

import os
import subprocess
import sys

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QSpinBox,
                               QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from core.projects import Project, ProjectStore
from core.users import User
from ui.login_dialog import _CSS, BLUE


def brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def open_file(path) -> None:
    if sys.platform == "win32":
        os.startfile(str(path))                       # noqa: S606 - abre a planilha no Excel
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class StartDialog(QDialog):
    """Resultado: ``self.project`` (projeto escolhido/criado) ou None para seguir sem projeto."""

    def __init__(self, user: User | None, store: ProjectStore | None = None, parent=None):
        super().__init__(parent)
        self.user, self.store = user, store or ProjectStore()
        self.project: Project | None = None
        self.setWindowTitle("VRI360 — clientes, projetos e orçamentos")
        self.setStyleSheet(_CSS)
        self.resize(1320, 660)
        lay = QVBoxLayout(self)
        if user:
            who = f"{user.nome} ({user.perfil})"
        else:
            import getpass
            try:
                who = getpass.getuser()
            except Exception:      # noqa: BLE001
                who = "—"
        self.who = user.login if user else (who if who != "—" else "")
        top = QLabel(f"<span style='color:{BLUE}; font-size:14pt'><b>Orçamentos</b></span>"
                     f"&nbsp;&nbsp;·&nbsp;&nbsp;usuário: <b>{who}</b>")
        lay.addWidget(top)

        # ------------------------------------------------ novo orçamento --
        g = QGroupBox("Novo orçamento")
        g.setMinimumWidth(380)
        f = QFormLayout(g)
        self.n_emp = QComboBox()
        self.n_emp.setEditable(True)
        self.n_emp.setInsertPolicy(QComboBox.NoInsert)
        self.n_emp.lineEdit().setPlaceholderText("nome da empresa (cliente)")
        self.n_emp.currentTextChanged.connect(self._emp_changed)
        self.n_cont = QLineEdit()
        self.n_cont.setPlaceholderText("nome do contato no cliente")
        self.n_proj = QLineEdit()
        self.n_proj.setPlaceholderText("nome/código do projeto (ex.: JV0151)")
        self.n_lot = QSpinBox(minimum=1, maximum=10_000_000, singleStep=50, suffix=" placas")
        self.n_lot.setValue(100)
        f.addRow("Empresa:", self.n_emp)
        f.addRow("Contato:", self.n_cont)
        f.addRow("Projeto:", self.n_proj)
        f.addRow("Quantidade do lote:", self.n_lot)
        b = QPushButton("Adicionar e salvar", objectName="primary")
        b.clicked.connect(self._add)
        f.addRow("", b)

        # ------------------------------------------------ clientes / projetos --
        split = QSplitter()
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText("buscar cliente ou projeto…")
        self.search.textChanged.connect(self.refresh)
        lv.addWidget(self.search)
        self.lst = QListWidget()
        self.lst.currentItemChanged.connect(lambda *_: self._fill_projects())
        lv.addWidget(self.lst)
        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        self.tbl = QTableWidget(0, 7)
        self.tbl.setHorizontalHeaderLabels(["Projeto", "Cliente", "Contato", "Lote", "Último orçamento",
                                            "Preço do lote", "Por"])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl.doubleClicked.connect(lambda *_: self._open())
        rv.addWidget(self.tbl)
        hb = QHBoxLayout()
        bo = QPushButton("Abrir projeto", objectName="primary")
        bo.clicked.connect(self._open)
        bx = QPushButton("Abrir planilha do último orçamento")
        bx.clicked.connect(self._open_xlsx)
        hb.addWidget(bo)
        hb.addWidget(bx)
        hb.addStretch()
        rv.addLayout(hb)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 1)
        split.setStretchFactor(1, 4)
        split.setSizes([220, 760])

        body = QHBoxLayout()
        body.addWidget(g, 0)
        body.addWidget(split, 1)
        lay.addLayout(body, 1)
        bottom = QHBoxLayout()
        bottom.addStretch()
        skip = QPushButton("Continuar sem projeto")
        skip.clicked.connect(self.reject)
        bottom.addWidget(skip)
        lay.addLayout(bottom)
        self.refresh()

    # ---------------------------------------------------------------------------
    def refresh(self):
        s = self.search.text()
        cur = self.n_emp.currentText()
        self.n_emp.blockSignals(True)
        self.n_emp.clear()
        self.n_emp.addItems([c.empresa for c in self.store.clients()])
        self.n_emp.setEditText(cur)
        self.n_emp.blockSignals(False)
        self.lst.blockSignals(True)
        self.lst.clear()
        it = QListWidgetItem("Todos os clientes")
        it.setData(Qt.UserRole, None)
        self.lst.addItem(it)
        ids = {p.cliente_id for p in self.store.projects(search=s)} if s else None
        for c in self.store.clients():
            if ids is not None and c.id not in ids and s.lower() not in c.empresa.lower():
                continue
            it = QListWidgetItem(c.empresa + (f"  ·  {c.contato}" if c.contato else ""))
            it.setData(Qt.UserRole, c.id)
            self.lst.addItem(it)
        self.lst.setCurrentRow(0)
        self.lst.blockSignals(False)
        self._fill_projects()

    def _fill_projects(self):
        it = self.lst.currentItem()
        cid = it.data(Qt.UserRole) if it else None
        projs = self.store.projects(cid, self.search.text())
        self.tbl.setRowCount(len(projs))
        for r, p in enumerate(projs):
            q = self.store.last_quote(p.id)
            vals = [p.nome, p.empresa, p.contato, str(p.lote), q.data if q else "—",
                    brl(q.preco_lote) if q and q.preco_lote else "—", q.usuario if q else ""]
            for c, v in enumerate(vals):
                ti = QTableWidgetItem(v)
                ti.setData(Qt.UserRole, p.id)
                self.tbl.setItem(r, c, ti)

    def _emp_changed(self, text):
        c = self.store.client_by_name(text) if text.strip() else None
        if c and not self.n_cont.text().strip():
            self.n_cont.setText(c.contato)

    def _selected(self) -> Project | None:
        r = self.tbl.currentRow()
        if r < 0:
            QMessageBox.information(self, "VRI360", "Selecione um projeto na lista.")
            return None
        return self.store.project(self.tbl.item(r, 0).data(Qt.UserRole))

    def _add(self):
        try:
            p = self.store.add_project(self.n_emp.currentText(), self.n_cont.text(), self.n_proj.text(),
                                       self.n_lot.value(), self.who)
        except ValueError as e:
            QMessageBox.warning(self, "VRI360", str(e))
            return
        self.project = p
        self.accept()

    def _open(self):
        p = self._selected()
        if p is not None:
            self.project = p
            self.accept()

    def _open_xlsx(self):
        p = self._selected()
        if p is None:
            return
        q = self.store.last_quote(p.id)
        if q is None or q.xlsx is None:
            QMessageBox.information(self, "VRI360", "Este projeto ainda não tem orçamento salvo.")
            return
        open_file(q.xlsx)
