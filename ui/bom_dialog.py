"""Janela de revisão da BOM: o orçamentista confirma tecnologia (SMD/PTH/mecânico/não montar),
lado de montagem e altura de cada item."""
from __future__ import annotations

import copy

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QHBoxLayout, QHeaderView, QLabel, QTableWidget,
                               QTableWidgetItem, QVBoxLayout)

from core.bom import TECH_LABELS, TECH_MEC, TECH_NAO, TECH_PTH, TECH_SMD, Bom, compress_designators, refresh_line

_SIDES = [("Auto", ""), ("TOP", "TOP"), ("BOT", "BOT")]
_YELLOW = QColor("#FFF3CD")


class BomDialog(QDialog):
    COLS = ["Designadores", "Qtd", "Part number", "Descrição / Footprint", "Tecnologia", "Lado", "Altura (mm)",
            "Critério"]

    def __init__(self, bom: Bom, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Revisar BOM — {bom.name}")
        self.resize(1250, 680)
        self.bom = copy.deepcopy(bom)
        lay = QVBoxLayout(self)
        names = {"designator": "designadores", "qty": "quantidade", "part_number": "part number",
                 "manufacturer": "fabricante", "description": "descrição", "footprint": "footprint",
                 "value": "valor", "side": "lado", "height": "altura", "dnp": "montar/DNP"}
        cols = ", ".join(f"{names.get(k, k)} = “{v}”" for k, v in self.bom.columns.items())
        info = QLabel(f"<b>{bom.name}</b> — colunas reconhecidas: {cols}<br>"
                      "Linhas em <span style='background:#FFF3CD'>amarelo</span> não têm indicação clara de "
                      "SMD/PTH na BOM: confirme a tecnologia. Lado “Auto” = coluna da BOM, Pick &amp; Place ou casamento "
                      "com o Gerber (“?” = estimado).")
        info.setWordWrap(True)
        lay.addWidget(info)
        top = QHBoxLayout()
        if len(getattr(self.bom, "structures", {}) or {}) > 1:
            top.addWidget(QLabel("<b>Estrutura:</b>"))
            self.cmb_struct = QComboBox()
            for k in self.bom.structures:
                self.cmb_struct.addItem(k, k)
            self.cmb_struct.setCurrentIndex(self.cmb_struct.findData(self.bom.structure))
            self.cmb_struct.setToolTip("A planilha do Protheus tem mais de uma estrutura (alternativas/protótipo). "
                                       "A escolhida automaticamente é a que mais coincide com o centroide.")
            self.cmb_struct.currentIndexChanged.connect(self._struct_changed)
            top.addWidget(self.cmb_struct)
            top.addSpacing(20)
        self.chk_only = QCheckBox("Mostrar só itens a revisar")
        self.chk_only.toggled.connect(self._filter)
        top.addWidget(self.chk_only)
        top.addStretch(1)
        self.lbl_tot = QLabel()
        top.addWidget(self.lbl_tot)
        lay.addLayout(top)

        self.tbl = QTableWidget(len(self.bom.lines), len(self.COLS))
        self.tbl.setHorizontalHeaderLabels(self.COLS)
        self.tbl.verticalHeader().hide()
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setAlternatingRowColors(False)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        for c, w in enumerate((150, 45, 160, 320, 120, 100, 95, 220)):
            self.tbl.setColumnWidth(c, w)
        hh.setStretchLastSection(True)
        self._widgets = []
        for r, ln in enumerate(self.bom.lines):
            des = compress_designators(ln.designators) or "—"
            vals = [des, f"{ln.qty:g}" if isinstance(ln.qty, float) else str(ln.qty),
                    " · ".join(x for x in (getattr(ln, "vri_code", ""), ln.part_number) if x),
                    " · ".join(t for t in (ln.value, ln.footprint, ln.description) if t)]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setToolTip(v)
                self.tbl.setItem(r, c, it)
            cb = QComboBox()
            for t in (TECH_SMD, TECH_PTH, TECH_MEC, TECH_NAO):
                cb.addItem(TECH_LABELS[t], t)
            cb.setCurrentIndex(cb.findData(ln.tech))
            cb.currentIndexChanged.connect(lambda _i, row=r: self._tech_changed(row))
            sd = QComboBox()
            for label, val in _SIDES:
                if not val and ln.side and ln.side_source not in ("BOM", "Manual"):
                    label = f"Auto ({ln.side}{'?' if ln.ambiguous else ''})"
                sd.addItem(label, val)
            sd.setCurrentIndex(sd.findData(ln.side if ln.side_source in ("BOM", "Manual") else ""))
            sd.setToolTip(f"Origem: {ln.side_source or '—'}")
            sd.currentIndexChanged.connect(lambda _i, row=r: self._side_changed(row))
            hs = QDoubleSpinBox(minimum=0.0, maximum=200.0, decimals=1, singleStep=0.5)
            hs.setValue(ln.height or 0.0)
            hs.setToolTip(f"Origem: {ln.height_source}")
            hs.valueChanged.connect(lambda _v, row=r: self._height_changed(row))
            self.tbl.setCellWidget(r, 4, cb)
            self.tbl.setCellWidget(r, 5, sd)
            self.tbl.setCellWidget(r, 6, hs)
            crit = QTableWidgetItem(ln.tech_reason.lstrip("? ") + f"  |  altura: {ln.height_source}")
            crit.setToolTip(crit.text())
            self.tbl.setItem(r, 7, crit)
            self._widgets.append((cb, sd, hs))
            self._paint(r)
        lay.addWidget(self.tbl, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Aplicar")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._totals()

    def _paint(self, r: int):
        ln = self.bom.lines[r]
        color = _YELLOW if (ln.uncertain and not ln.tech_manual) else None
        for c in range(4):
            it = self.tbl.item(r, c)
            if it is not None:
                it.setBackground(color if color is not None else QColor("white"))
                if ln.tech in (TECH_MEC, TECH_NAO):
                    it.setForeground(QColor("#8A8FA3"))
                else:
                    it.setForeground(QColor("#1d1d1f"))

    def _tech_changed(self, r: int):
        ln = self.bom.lines[r]
        ln.tech = self._widgets[r][0].currentData()
        ln.tech_manual = True
        ln.tech_reason = "definido pelo orçamentista"
        refresh_line(ln)
        hs = self._widgets[r][2]
        hs.blockSignals(True)
        hs.setValue(ln.height or 0.0)
        hs.blockSignals(False)
        self._paint(r)
        self._totals()

    def _side_changed(self, r: int):
        ln = self.bom.lines[r]
        val = self._widgets[r][1].currentData()
        ln.side, ln.side_source = (val, "Manual") if val else ("", "")

    def _height_changed(self, r: int):
        ln = self.bom.lines[r]
        ln.height = self._widgets[r][2].value()
        ln.height_source = "Manual"

    def _filter(self, only: bool):
        for r, ln in enumerate(self.bom.lines):
            self.tbl.setRowHidden(r, only and not (ln.uncertain and not ln.tech_manual))

    def _totals(self):
        b = self.bom
        self.lbl_tot.setText(f"SMD: <b>{b.count(TECH_SMD)}</b> &nbsp; PTH: <b>{b.count(TECH_PTH)}</b> &nbsp; "
                             f"Mecânicos: {b.count(TECH_MEC)} &nbsp; Não montar: {b.count(TECH_NAO)}")

    STRUCT_CHANGED = 3

    def _struct_changed(self, _i):
        from core.bom_protheus import select_structure
        select_structure(self.bom, self.cmb_struct.currentData(), "escolhida pelo orçamentista")
        self.bom.structure_manual = True
        self.done(self.STRUCT_CHANGED)       # reabre com as linhas da estrutura escolhida

    def result_bom(self) -> Bom:
        from core.heights import remember
        for ln in self.bom.lines:
            if ln.height_source == "Manual" and ln.height:
                # aprende: a próxima BOM com este part number / código VRI já vem com a altura confirmada
                remember([getattr(ln, "vri_code", ""), ln.part_number, *ln.alt_part_numbers], ln.height,
                         "orçamentista (Revisar BOM)")
        for ln in self.bom.lines:
            if ln.tech_manual and ln.tech_reason.startswith("?"):
                ln.tech_reason = "definido pelo orçamentista"
        return self.bom
