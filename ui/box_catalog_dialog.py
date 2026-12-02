"""Janela "Caixas cadastradas": incluir, excluir e alterar as caixas de papelão que a VRI já tem."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from core.box_catalog import USES, BoxCatalog, BoxEntry

COLS = ["Código", "Descrição", "C (mm)", "L (mm)", "A (mm)", "Uso", "Dedicada ao produto", "Origem", "Saldo"]
C_CODE, C_DESC, C_L, C_W, C_H, C_USE, C_DED, C_SRC, C_QTY = range(9)


class BoxCatalogDialog(QDialog):
    def __init__(self, catalog: BoxCatalog, stock_items=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("VRI360 — Caixas cadastradas")
        self.resize(1150, 620)
        self.catalog = BoxCatalog([BoxEntry(**vars(e)) for e in catalog.entries], list(catalog.excluded))
        self.stock_items = stock_items or []
        lay = QVBoxLayout(self)
        info = QLabel("Caixas de papelão que a VRI já tem. As medidas são <b>internas</b> (C x L x A, A = altura). "
                      "As caixas da planilha do Protheus entram sozinhas; aqui você inclui outras, corrige medidas, "
                      "diz para que serve cada caixa e exclui as que não quer sugeridas. "
                      "<b>Dedicada ao produto</b>: deixe vazio para caixa genérica; com o nome do produto "
                      "(ex.: JV0151), a caixa só é sugerida para ele.")
        info.setWordWrap(True)
        lay.addWidget(info)
        row = QHBoxLayout()
        self.ed_find = QLineEdit(placeholderText="Filtrar por código, descrição ou produto…")
        self.ed_find.textChanged.connect(self._filter)
        row.addWidget(self.ed_find, 1)
        b_add = QPushButton("➕ Incluir caixa")
        b_add.clicked.connect(self._add)
        b_del = QPushButton("🗑 Excluir selecionada(s)")
        b_del.clicked.connect(self._delete)
        b_sync = QPushButton("⟳ Buscar caixas na planilha do Protheus")
        b_sync.setToolTip("Acrescenta as caixas da planilha carregada na aba 7 que ainda não estão aqui "
                          "(as excluídas não voltam)")
        b_sync.clicked.connect(self._sync)
        b_sync.setEnabled(bool(self.stock_items))
        for b in (b_add, b_del, b_sync):
            row.addWidget(b)
        lay.addLayout(row)
        self.tbl = QTableWidget(0, len(COLS))
        self.tbl.setHorizontalHeaderLabels(COLS)
        self.tbl.horizontalHeader().setSectionResizeMode(C_DESC, QHeaderView.Stretch)
        self.tbl.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl.verticalHeader().hide()
        self.tbl.setSortingEnabled(False)
        lay.addWidget(self.tbl, 1)
        self.lbl = QLabel("")
        lay.addWidget(self.lbl)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("Salvar")
        bb.button(QDialogButtonBox.Cancel).setText("Cancelar")
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill()

    # ------------------------------------------------------------------
    def _item(self, text, editable=True, num=False):
        it = QTableWidgetItem(text)
        if not editable:
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
            it.setForeground(Qt.darkGray)
        if num:
            it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        return it

    def _add_row(self, e: BoxEntry):
        r = self.tbl.rowCount()
        self.tbl.insertRow(r)
        self.tbl.setItem(r, C_CODE, self._item(e.code, e.source != "protheus"))
        self.tbl.setItem(r, C_DESC, self._item(e.desc))
        for c, v in ((C_L, e.length), (C_W, e.width), (C_H, e.height)):
            self.tbl.setItem(r, c, self._item(f"{v:g}", True, True))
        cb = QComboBox()
        for k, v in USES.items():
            cb.addItem(v, k)
        cb.setCurrentIndex(max(0, cb.findData(e.use)))
        self.tbl.setCellWidget(r, C_USE, cb)
        self.tbl.setItem(r, C_DED, self._item(e.dedicated_to))
        self.tbl.setItem(r, C_SRC, self._item("Protheus" if e.source == "protheus" else "manual", False))
        self.tbl.setItem(r, C_QTY, self._item("" if e.available is None else f"{e.available:g}", False, True))
        self.tbl.item(r, C_CODE).setData(Qt.UserRole, e)

    def _fill(self):
        self.tbl.setRowCount(0)
        for e in sorted(self.catalog.entries, key=lambda e: (e.dims[0] * e.dims[1] * e.dims[2])):
            self._add_row(e)
        self.tbl.resizeColumnsToContents()
        self.tbl.setColumnWidth(C_DESC, 380)
        self._count()

    def _count(self):
        n = self.tbl.rowCount()
        nd = sum(1 for r in range(n) if (self.tbl.item(r, C_DED).text() or "").strip())
        self.lbl.setText(f"{n} caixa(s) · {nd} dedicada(s) a produto · {len(self.catalog.excluded)} do Protheus "
                         "excluída(s) da sugestão")

    def _filter(self, text):
        t = text.strip().upper()
        for r in range(self.tbl.rowCount()):
            hay = " ".join((self.tbl.item(r, c).text() if self.tbl.item(r, c) else "") for c in (C_CODE, C_DESC, C_DED))
            self.tbl.setRowHidden(r, bool(t) and t not in hay.upper())

    def _add(self):
        n = 1
        codes = {self.tbl.item(r, C_CODE).text() for r in range(self.tbl.rowCount())}
        while f"NOVA-{n}" in codes:
            n += 1
        self._add_row(BoxEntry(f"NOVA-{n}", "CAIXA DE PAPELAO ", 0, 0, 0))
        r = self.tbl.rowCount() - 1
        self.tbl.scrollToBottom()
        self.tbl.setCurrentCell(r, C_CODE)
        self.tbl.editItem(self.tbl.item(r, C_CODE))
        self._count()

    def _delete(self):
        rows = sorted({i.row() for i in self.tbl.selectedIndexes()}, reverse=True)
        if not rows:
            return
        if QMessageBox.question(self, "VRI360", f"Excluir {len(rows)} caixa(s) do cadastro?") != QMessageBox.Yes:
            return
        for r in rows:
            e = self.tbl.item(r, C_CODE).data(Qt.UserRole)
            if e is not None and e.source == "protheus" and e.code not in self.catalog.excluded:
                self.catalog.excluded.append(e.code)
            self.tbl.removeRow(r)
        self._count()

    def _sync(self):
        self.catalog = self._read()
        n = self.catalog.sync_protheus(self.stock_items)
        self._fill()
        QMessageBox.information(self, "VRI360", f"{n} caixa(s) nova(s) da planilha do Protheus.")

    def _read(self) -> BoxCatalog:
        cat = BoxCatalog([], list(self.catalog.excluded))
        seen = set()
        for r in range(self.tbl.rowCount()):
            old = self.tbl.item(r, C_CODE).data(Qt.UserRole)
            code = self.tbl.item(r, C_CODE).text().strip()
            if not code:
                raise ValueError(f"Linha {r + 1}: informe o código da caixa.")
            if code in seen:
                raise ValueError(f"Código repetido: {code}")
            seen.add(code)
            try:
                L, W, H = (float(self.tbl.item(r, c).text().replace(",", ".")) for c in (C_L, C_W, C_H))
            except ValueError:
                raise ValueError(f"{code}: medidas C, L e A em mm (números).") from None
            if min(L, W, H) <= 0:
                raise ValueError(f"{code}: informe as 3 medidas internas (mm).")
            e = BoxEntry(code, self.tbl.item(r, C_DESC).text().strip(), L, W, H,
                         self.tbl.cellWidget(r, C_USE).currentData(), self.tbl.item(r, C_DED).text().strip(),
                         old.source if old is not None else "manual", old.note if old is not None else "",
                         old.available if old is not None else None)
            cat.entries.append(e)
            if code in cat.excluded:
                cat.excluded.remove(code)
        return cat

    def _save(self):
        try:
            self.catalog = self._read()
        except ValueError as e:
            QMessageBox.warning(self, "VRI360", str(e))
            return
        self.accept()
