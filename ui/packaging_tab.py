"""Aba 5 · Embalagem: caixa individual (saco bolha + caixa do cadastro ou dedicada, desenho para o
fabricante) e expedição do lote (colmeia com andares ou caixas individuais + master), usando as caixas
cadastradas (planilha do Protheus + incluídas à mão) e sugerindo caixa dedicada quando nenhuma serve."""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QSpinBox, QSplitter, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget, QHeaderView)

from core.box_catalog import BoxCatalog
from core.packaging import MATERIALS, box_dimensions
from core.shipping import MODE_LABEL, STANDING_CHOICES, ShippingParams, plan_for_result

BRAND = "#000099"


def _dspin(lo, hi, dec=1, step=1.0, suffix=""):
    w = QDoubleSpinBox(minimum=lo, maximum=hi, decimals=dec, singleStep=step, suffix=suffix)
    w.setKeyboardTracking(False)
    return w


def _ispin(lo, hi, step=1, suffix=""):
    w = QSpinBox(minimum=lo, maximum=hi, singleStep=step, suffix=suffix)
    w.setKeyboardTracking(False)
    return w


class PackagingTab(QWidget):
    changed = Signal()                     # sugestão/plano recalculados (resumo, PDF)

    def __init__(self, box_widgets: dict | None = None, drawing_view: QWidget | None = None, parent=None):
        self.drawing_view = drawing_view
        """``box_widgets``: controles do desenho da caixa individual criados pela janela principal
        (modelo, material, quantidade, botão de exportar); ``drawing_view``: aba do desenho da caixa."""
        super().__init__(parent)
        self.params = ShippingParams.load()
        self.catalog = BoxCatalog.load()
        self.stock_items: list = []
        self.product_ids: list[str] = []
        self.preferred: set = set()
        self.suggestion = None
        self.result = None
        self.lot = 1
        self.indiv_material = MATERIALS[0]
        self.plan = None
        self._loading = False
        self._timer = QTimer(self, singleShot=True, interval=150, timeout=self.recompute)

        split = QSplitter(Qt.Horizontal, self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(split)

        # ---------------------------------------------------------- parâmetros
        form_w = QWidget()
        fl = QVBoxLayout(form_w)
        fl.setContentsMargins(4, 4, 4, 4)

        bw = box_widgets or {}
        g = QGroupBox("Caixa individual (1 placa)")
        f = QFormLayout(g)
        self.lbl_sug = QLabel("Importe um projeto.")
        self.lbl_sug.setWordWrap(True)
        self.lbl_sug.setTextFormat(Qt.RichText)
        f.addRow(self.lbl_sug)
        for label, key in (("Modelo da caixa:", "model"), ("Material:", "material"), ("Qtd. de caixas:", "qty")):
            if key in bw:
                f.addRow(label, bw[key])
        if "export" in bw:
            f.addRow(bw["export"])
        fl.addWidget(g)

        g = QGroupBox("Caixas cadastradas")
        f = QVBoxLayout(g)
        self.lbl_cat = QLabel("")
        self.lbl_cat.setWordWrap(True)
        f.addWidget(self.lbl_cat)
        self.btn_cat = QPushButton("📦  Caixas cadastradas (incluir, excluir, alterar)…")
        self.btn_cat.clicked.connect(self.edit_catalog)
        f.addWidget(self.btn_cat)
        fl.addWidget(g)

        g = QGroupBox("Lote e placa")
        f = QFormLayout(g)
        self.lbl_lot = QLabel("—")
        self.lbl_lot.setToolTip("Quantidade do lote (seção 5 do painel lateral)")
        f.addRow("Lote:", self.lbl_lot)
        row = QHBoxLayout()
        self.sp_weight = _dspin(0, 20000, 0, 5, " g")
        self.sp_weight.setSpecialValueText("Estimado")
        self.sp_weight.setToolTip("Peso de uma placa montada. 0 = estimado pelo laminado e pela quantidade de "
                                  "componentes. Pese uma placa (ou a amostra) e digite o valor real.")
        self.btn_weight_auto = QPushButton("↺ estimar")
        self.btn_weight_auto.clicked.connect(lambda: self.sp_weight.setValue(0))
        row.addWidget(self.sp_weight, 1)
        row.addWidget(self.btn_weight_auto)
        f.addRow("Peso por placa:", row)
        fl.addWidget(g)

        g = QGroupBox("Expedição do lote — forma de embalar")
        f = QFormLayout(g)
        self.cmb_mode = QComboBox()
        for k, v in MODE_LABEL.items():
            self.cmb_mode.addItem(v, k)
        self.sp_col_from = _ispin(1, 1_000_000, 5, " placas")
        self.sp_col_from.setToolTip("No modo automático, usa colmeia a partir desta quantidade de placas no lote")
        self.sp_master_from = _ispin(1, 100_000, 1, " caixas")
        self.sp_master_from.setToolTip("Caixas individuais: a partir desta quantidade elas vão juntas numa "
                                       "caixa master (caixa de entrega ao cliente)")
        f.addRow("Modo:", self.cmb_mode)
        f.addRow("Colmeia a partir de:", self.sp_col_from)
        f.addRow("Caixa master a partir de:", self.sp_master_from)
        fl.addWidget(g)

        g = QGroupBox("Saco bolha antiestático e folgas")
        f = QFormLayout(g)
        self.sp_bubble = _dspin(0, 30, 1, 0.5, " mm")
        self.sp_bubble.setToolTip("Espessura do plástico bolha em cada face da placa")
        self.sp_gap = _dspin(0, 50, 1, 1, " mm")
        self.sp_gap.setToolTip("Folga da placa ensacada dentro da célula da colmeia")
        f.addRow("Bolha por face:", self.sp_bubble)
        f.addRow("Folga na célula:", self.sp_gap)
        fl.addWidget(g)

        g = QGroupBox("Colmeia")
        f = QFormLayout(g)
        self.cmb_stand = QComboBox()
        for k, v in STANDING_CHOICES.items():
            self.cmb_stand.addItem(v, k)
        self.sp_layers = _ispin(1, 10, 1, " andar(es)")
        self.sp_layers.setToolTip("Máximo de andares de colmeia na caixa (separados por chapa de papelão)")
        self.sp_div = _dspin(0, 10, 1, 0.5, " mm")
        self.sp_sep = _dspin(0, 15, 1, 0.5, " mm")
        self.chk_pad = QCheckBox("chapa também no fundo e no topo")
        self.sp_col_kg = _dspin(0.5, 50, 1, 0.5, " kg")
        self.sp_col_kg.setToolTip("Peso máximo da caixa cheia: acima disso as placas de baixo podem ser "
                                  "danificadas e o manuseio fica difícil")
        self.sp_col_dims = [_dspin(50, 2000, 0, 10, " mm") for _ in range(3)]
        self.cmb_col_mat = QComboBox()
        self.cmb_col_mat.addItems(MATERIALS)
        f.addRow("Placas:", self.cmb_stand)
        f.addRow("Máx. de andares:", self.sp_layers)
        f.addRow("Parede da colmeia:", self.sp_div)
        f.addRow("Chapa entre andares:", self.sp_sep)
        f.addRow("", self.chk_pad)
        f.addRow("Peso máx. por caixa:", self.sp_col_kg)
        dims = QHBoxLayout()
        for w in self.sp_col_dims:
            dims.addWidget(w)
        f.addRow("Caixa máx. (C x L x A):", dims)
        f.addRow("Papelão da caixa:", self.cmb_col_mat)
        fl.addWidget(g)

        g = QGroupBox("Caixa master (entrega ao cliente)")
        f = QFormLayout(g)
        self.sp_m_kg = _dspin(0.5, 50, 1, 0.5, " kg")
        self.sp_m_dims = [_dspin(50, 2000, 0, 10, " mm") for _ in range(3)]
        self.sp_m_gap = _dspin(0, 50, 1, 1, " mm")
        self.cmb_m_mat = QComboBox()
        self.cmb_m_mat.addItems(MATERIALS)
        f.addRow("Peso máx. por master:", self.sp_m_kg)
        dims = QHBoxLayout()
        for w in self.sp_m_dims:
            dims.addWidget(w)
        f.addRow("Master máx. (C x L x A):", dims)
        f.addRow("Folga interna:", self.sp_m_gap)
        f.addRow("Papelão da master:", self.cmb_m_mat)
        fl.addWidget(g)

        row = QHBoxLayout()
        self.btn_default = QPushButton("Restaurar padrões")
        self.btn_default.clicked.connect(self.reset_defaults)
        self.btn_save = QPushButton("Salvar como padrão")
        self.btn_save.setToolTip("Os limites e folgas desta tela passam a valer para os próximos orçamentos")
        self.btn_save.clicked.connect(lambda: (self._read_ui(), self.params.save(),
                                               self.lbl_saved.setText("Padrões salvos.")))
        row.addWidget(self.btn_default)
        row.addWidget(self.btn_save)
        fl.addLayout(row)
        self.lbl_saved = QLabel("")
        self.lbl_saved.setStyleSheet("color:#0B6B2E;")
        fl.addWidget(self.lbl_saved)
        fl.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidget(form_w)
        scroll.setWidgetResizable(True)
        scroll.setMinimumWidth(480)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        split.addWidget(scroll)

        # ---------------------------------------------------------- resultado
        from PySide6.QtWidgets import QTabWidget
        self.inner = QTabWidget()
        if drawing_view is not None:
            self.inner.addTab(drawing_view, "Caixa individual (desenho p/ fabricante)")
        right = QWidget()
        self.inner.addTab(right, "Expedição do lote")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(4, 4, 4, 4)
        self.lbl_head = QLabel("Importe um projeto para calcular a expedição do lote.")
        self.lbl_head.setWordWrap(True)
        self.lbl_head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_head.setStyleSheet(f"font-size:15px; font-weight:bold; color:{BRAND}; padding:6px;"
                                    f"border:2px solid {BRAND}; border-radius:6px;")
        rl.addWidget(self.lbl_head)
        self.lbl_warn = QLabel("")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setStyleSheet("color:#8A5A00;")
        rl.addWidget(self.lbl_warn)
        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Material", "Qtd", "Medida"])
        self.tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.tbl.verticalHeader().hide()
        self.tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl.setMaximumHeight(150)
        rl.addWidget(self.tbl)
        from ui.main_window import ImageView
        self.view = ImageView()
        rl.addWidget(self.view, 1)
        split.addWidget(self.inner)
        split.setStretchFactor(1, 1)
        split.setSizes([400, 1100])

        self._load_ui()
        self._cat_label()
        for w in (self.sp_weight, self.sp_col_from, self.sp_master_from, self.sp_bubble, self.sp_gap,
                  self.sp_layers, self.sp_div, self.sp_sep, self.sp_col_kg, *self.sp_col_dims,
                  self.sp_m_kg, *self.sp_m_dims, self.sp_m_gap):
            w.valueChanged.connect(self._schedule)
        for w in (self.cmb_mode, self.cmb_stand, self.cmb_col_mat, self.cmb_m_mat):
            w.currentIndexChanged.connect(self._schedule)
        self.chk_pad.toggled.connect(self._schedule)

    # ------------------------------------------------------------------
    def _load_ui(self):
        p = self.params
        self._loading = True
        try:
            self.sp_weight.setValue(p.board_weight_g)
            self.cmb_mode.setCurrentIndex(max(0, self.cmb_mode.findData(p.mode)))
            self.sp_col_from.setValue(p.colmeia_from)
            self.sp_master_from.setValue(p.master_from)
            self.sp_bubble.setValue(p.bubble_mm)
            self.sp_gap.setValue(p.cell_gap_mm)
            self.cmb_stand.setCurrentIndex(max(0, self.cmb_stand.findData(p.standing)))
            self.sp_layers.setValue(p.max_layers)
            self.sp_div.setValue(p.divider_mm)
            self.sp_sep.setValue(p.separator_mm)
            self.chk_pad.setChecked(p.pad_top_bottom)
            self.sp_col_kg.setValue(p.col_max_weight_kg)
            for w, v in zip(self.sp_col_dims, p.col_max_dims):
                w.setValue(v)
            self.cmb_col_mat.setCurrentIndex(max(0, self.cmb_col_mat.findText(p.col_material)))
            self.sp_m_kg.setValue(p.master_max_weight_kg)
            for w, v in zip(self.sp_m_dims, p.master_max_dims):
                w.setValue(v)
            self.sp_m_gap.setValue(p.master_gap_mm)
            self.cmb_m_mat.setCurrentIndex(max(0, self.cmb_m_mat.findText(p.master_material)))
        finally:
            self._loading = False

    def _read_ui(self):
        p = self.params
        p.board_weight_g = self.sp_weight.value()
        p.mode = self.cmb_mode.currentData()
        p.colmeia_from = self.sp_col_from.value()
        p.master_from = self.sp_master_from.value()
        p.bubble_mm = self.sp_bubble.value()
        p.cell_gap_mm = self.sp_gap.value()
        p.standing = self.cmb_stand.currentData()
        p.max_layers = self.sp_layers.value()
        p.divider_mm = self.sp_div.value()
        p.separator_mm = self.sp_sep.value()
        p.pad_top_bottom = self.chk_pad.isChecked()
        p.col_max_weight_kg = self.sp_col_kg.value()
        p.col_max_dims = tuple(w.value() for w in self.sp_col_dims)
        p.col_material = self.cmb_col_mat.currentText()
        p.master_max_weight_kg = self.sp_m_kg.value()
        p.master_max_dims = tuple(w.value() for w in self.sp_m_dims)
        p.master_gap_mm = self.sp_m_gap.value()
        p.master_material = self.cmb_m_mat.currentText()

    def _schedule(self, *_):
        if not self._loading:
            self.lbl_saved.setText("")
            self._timer.start()

    def reset_defaults(self):
        w = self.params.board_weight_g
        self.params = ShippingParams()
        self.params.board_weight_g = w
        self._load_ui()
        self.recompute()

    def set_params(self, params: ShippingParams):
        self.params = params
        self._load_ui()
        self.recompute()

    def set_context(self, result, lot: int, indiv_material: str | None = None, product_ids=None,
                    preferred: set | None = None):
        if result is not self.result:
            # placa nova: o peso digitado era da outra placa
            if self.result is not None and result is not None and \
                    (round(result.board_x, 1), round(result.board_y, 1)) != \
                    (round(self.result.board_x, 1), round(self.result.board_y, 1)):
                self.params.board_weight_g = 0
                self._load_ui()
        self.result, self.lot = result, max(1, int(lot))
        if indiv_material:
            self.indiv_material = indiv_material
        if product_ids is not None:
            self.product_ids = [p for p in product_ids if p]
        if preferred is not None:
            self.preferred = set(preferred)
        self.recompute()

    def set_stock(self, items):
        """Planilha do Protheus carregada (aba 7): sacos bolha e caixas novas entram no cadastro."""
        self.stock_items = list(items or [])
        if self.catalog.sync_protheus(self.stock_items):
            self.catalog.save()
        else:
            self.catalog.save()           # saldo atualizado
        self._cat_label()
        self.recompute()

    def _cat_label(self):
        n = len(self.catalog.entries)
        npro = sum(1 for e in self.catalog.entries if e.source == "protheus")
        nded = sum(1 for e in self.catalog.entries if e.dedicated)
        self.lbl_cat.setText(f"{n} caixa(s) no cadastro ({npro} do Protheus, {n - npro} incluída(s) à mão; "
                             f"{nded} dedicada(s) a produto)." if n else
                             "Nenhuma caixa cadastrada. Carregue a planilha do Protheus na aba 7 · Preços ou "
                             "inclua as caixas à mão.")

    def edit_catalog(self):
        from ui.box_catalog_dialog import BoxCatalogDialog
        dlg = BoxCatalogDialog(self.catalog, self.stock_items, self)
        if dlg.exec():
            self.catalog = dlg.catalog
            self.catalog.save()
            self._cat_label()
            self.recompute()

    def _suggest(self):
        """Saco bolha (planilha) e caixa individual (cadastro de caixas ou dedicada)."""
        from core.pack_catalog import choose_box, suggest
        r = self.result
        bd = box_dimensions(r)
        inner = (bd.length, bd.width, bd.height)
        boxes = self.catalog.pack_items("individual")
        if self.stock_items:
            return suggest(self.stock_items, r.board_x, r.board_y, r.assembly_height, inner, self.preferred,
                           boxes, self.product_ids)
        from core.pack_catalog import PackChoice, PackSuggestion, bag_need, _ceil
        w, l_ = bag_need(r.board_x, r.board_y, r.assembly_height)
        bag = PackChoice("bag", (w, l_), buy=(_ceil(w, 10), _ceil(l_, 10)),
                         note="planilha do Protheus não carregada (aba 7)")
        return PackSuggestion(bag, choose_box(boxes, inner, self.preferred, self.product_ids))

    def recompute(self):
        self._read_ui()
        self.lbl_lot.setText(f"{self.lot} placas")
        if self.result is None:
            self.plan = None
            return
        self.suggestion = self._suggest()
        box = self.suggestion.box
        indiv = box.item if (box.item is not None and box.buy is None) else None
        html = []
        for ch, icon in ((self.suggestion.bag, "🫧"), (box, "📦")):
            color = "#0B6B2E" if ch.item else "#B00020"
            txt = ch.text if ch.item or ch.kind == "bag" else ch.text.replace("COMPRAR", "DEDICADA (comprar)")
            html.append(f"{icon} <b style='color:{color}'>{txt}</b>"
                        + (f"<br><span style='color:#8A5A00'>{ch.note}</span>" if ch.note else ""))
        self.lbl_sug.setText("<br>".join(html))
        own = indiv is not None and ("estrutura" in box.note or "este produto" in box.note)
        self.plan = plan_for_result(self.result, self.lot, self.params, self.indiv_material,
                                    self.catalog.pack_items(), self.product_ids, indiv, own)
        if self.drawing_view is not None and hasattr(self.drawing_view, "show_banner"):
            self.drawing_view.show_banner(
                f"Caixa individual do estoque: {indiv.code} ({indiv.dims_text}). Este desenho só é "
                "necessário para comprar uma caixa dedicada." if indiv is not None else None)
        pl = self.plan
        sug = "" if self.params.mode == "auto" else \
            f"  (o automático sugeriria {'colmeia' if pl.suggested == 'colmeia' else 'caixa individual'})"
        self.lbl_head.setText(f"📦 {pl.summary}<br><span style='font-size:12px;color:#333;font-weight:normal'>"
                              f"Peso total do lote: {pl.total_weight_kg:.1f} kg · placa "
                              f"{pl.board_weight_g:.0f} g{' (estimado)' if pl.board_weight_estimated else ''}"
                              f"{sug}</span>")
        notes = list(pl.warnings)
        for alt in ((pl.colmeia.alt_note if pl.colmeia and pl.mode == "colmeia" else ""),
                    (pl.master.alt_note if pl.master and pl.mode != "colmeia" else "")):
            if alt:
                notes.append("Outra opção: " + alt)
        self.lbl_warn.setText("\n".join(f"• {w}" for w in notes))
        mats = pl.materials
        self.tbl.setRowCount(len(mats))
        for i, (a, q, d) in enumerate(mats):
            for j, v in enumerate((a, str(q), d)):
                it = QTableWidgetItem(v)
                if j == 1:
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl.setItem(i, j, it)
        self.tbl.resizeColumnsToContents()
        from render.shipping_renderer import render_shipping
        self.view.set_png(render_shipping(pl, dpi=110))
        self.changed.emit()
