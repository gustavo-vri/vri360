"""Interface desktop (PySide6) do VRI360."""
from __future__ import annotations

import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from core.analyzer import (AnalysisOptions, AnalysisResult, BoardData, ProjectAnalyzer, attach_pnp, evaluate,
                           find_project_bom, fmt_mm)
from core.bom import BOM_EXTENSIONS, Bom, parse_bom
from core.classifier import DRILL_TYPES, GERBER_TYPES, PNP_TYPES, ClassifiedFile, LayerType, classify_files
from core.extractor import ExtractedProject, extract_project
from core.packaging import BOX_MODELS, MATERIALS, PackagingSpec
from core.paths import resource_path
from core.timing import MACHINES, OVENS, PRINTERS, PTH_PROCESSES, fmt_time, load_params, save_params, time_rows
from core.version import __version__
from export.pdf_generator import generate_package_pdf, generate_pdf
from render.gerber_renderer import render_all

# resolução dos desenhos na tela (com zoom, a serigrafia e os designadores ficam legíveis)
VIEW_DPI = 400
from ui.bom_dialog import BomDialog
from ui.import_dialog import ImportDialog
from ui.pricing_tab import PricingTab
from ui.time_params_dialog import TimeParamsDialog

LOGO_PATH = resource_path("assets/logo_vri.png")
BRAND = "#000099"
LOGO_BG = "#020094"   # cor de fundo do logotipo oficial (faixa do logo sem emenda)

STYLE = f"""
QMainWindow, QWidget#central {{ background: #F4F6FB; }}
QFrame#sidebar, QFrame#summary {{ background: white; border-right: 1px solid #D9DDE8; }}
QFrame#summary {{ border-left: 1px solid #D9DDE8; border-right: none; }}
QLabel.section {{ color: white; background: {BRAND}; font-weight: bold; padding: 6px 8px;
                 border-radius: 3px; }}
QPushButton {{ padding: 6px 10px; border: 1px solid #B8BFD6; border-radius: 4px; background: #FFFFFF; }}
QPushButton:hover {{ background: #EEF0FA; }}
QPushButton#primary {{ background: {BRAND}; color: white; font-weight: bold; font-size: 13px;
                      padding: 11px; border: none; }}
QPushButton#primary:hover {{ background: #1A1AB8; }}
QPushButton#primary:disabled {{ background: #9A9AC8; }}
QTabWidget::pane {{ border: 1px solid #D9DDE8; background: white; }}
QTabBar::tab {{ padding: 7px 14px; background: #E6E9F3; border: 1px solid #D9DDE8; border-bottom: none;
               margin-right: 2px; }}
QTabBar::tab:selected {{ background: {BRAND}; color: white; font-weight: bold; }}
QHeaderView::section {{ background: {BRAND}; color: white; padding: 4px; border: none; font-weight: bold; }}
QSpinBox[manual="true"], QDoubleSpinBox[manual="true"] {{ background: #FFF3CD; }}
"""


# --------------------------------------------------------------------------- #
# Execução em segundo plano
# --------------------------------------------------------------------------- #
class _Signals(QObject):
    done = Signal(int, object)
    failed = Signal(int, str)


class _Task(QRunnable):
    def __init__(self, gen: int, fn):
        super().__init__()
        self.gen, self.fn, self.signals = gen, fn, _Signals()

    def run(self):
        try:
            self.signals.done.emit(self.gen, self.fn())
        except BaseException as exc:  # noqa: BLE001 - erro exibido ao usuário
            from core.crashlog import log_exception
            log_exception(exc)
            self.signals.failed.emit(self.gen, f"{type(exc).__name__}: {exc}")


# --------------------------------------------------------------------------- #
# Widgets de visualização
# --------------------------------------------------------------------------- #
class ImageView(QGraphicsView):
    """Visualizador com zoom (roda do mouse), arraste e duplo clique para ajustar."""

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self._item = QGraphicsPixmapItem()
        self._item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self._item)
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor("white")))
        self.setFrameShape(QFrame.NoFrame)
        self._auto_fit = True

    def set_png(self, png: bytes) -> None:
        pm = QPixmap()
        pm.loadFromData(png, "PNG")
        self._item.setPixmap(pm)
        self.scene().setSceneRect(self._item.boundingRect())
        self._auto_fit = True
        self.fit()

    def fit(self) -> None:
        if not self._item.pixmap().isNull():
            self.fitInView(self._item, Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._auto_fit:
            self.fit()

    def wheelEvent(self, event):
        factor = 1.2 if event.angleDelta().y() > 0 else 1 / 1.2
        self._auto_fit = False
        self.scale(factor, factor)

    def mouseDoubleClickEvent(self, event):
        self._auto_fit = True
        self.fit()


class ViewTab(QWidget):
    """Aba com banner de aviso + desenho, ou painel de 'SEM MONTAGEM'."""

    def __init__(self, placeholder: str = "Importe um projeto (.zip ou pasta) para visualizar."):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.banner = QLabel()
        self.banner.setAlignment(Qt.AlignCenter)
        self.banner.setWordWrap(True)
        self.banner.hide()
        lay.addWidget(self.banner)
        self.stack = QStackedWidget()
        self.view = ImageView()
        self.empty = QLabel(placeholder)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setWordWrap(True)
        self.empty.setStyleSheet("color:#777; font-size:14px;")
        self.stack.addWidget(self.empty)
        self.stack.addWidget(self.view)
        lay.addWidget(self.stack, 1)

    def show_banner(self, text: str | None, alert: bool = False) -> None:
        if not text:
            self.banner.hide()
            return
        if alert:
            css = "background:#FDE2E1;color:#B00020;border:2px solid #B00020;"
        else:
            css = "background:#FFF3CD;color:#8A5A00;border:2px solid #C99A2E;"
        self.banner.setStyleSheet(css + "font-weight:bold;font-size:15px;padding:8px;border-radius:4px;")
        self.banner.setText(text)
        self.banner.show()

    def set_image(self, png: bytes | None, message: str | None = None, alert: bool = False) -> None:
        if png is None:
            self.empty.setText(message or "")
            self.empty.setStyleSheet(
                "color:#B00020;font-size:26px;font-weight:bold;" if alert else "color:#777;font-size:14px;")
            self.stack.setCurrentWidget(self.empty)
            self.show_banner(message, alert) if alert else self.show_banner(None)
        else:
            self.view.set_png(png)
            self.stack.setCurrentWidget(self.view)

    def reset(self) -> None:
        self.show_banner(None)
        self.empty.setText("Importe um projeto (.zip ou pasta) para visualizar.")
        self.empty.setStyleSheet("color:#777; font-size:14px;")
        self.stack.setCurrentWidget(self.empty)


def _section(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("class", "section")
    return lbl


# --------------------------------------------------------------------------- #
# Janela principal
# --------------------------------------------------------------------------- #
class MainWindow(QMainWindow):
    def __init__(self, user=None):
        super().__init__()
        self.user = user                        # core.users.User que entrou (None = sem login, ex.: testes)
        self.current_project = None             # core.projects.Project aberto
        self._src: tuple | None = None          # (gerber, bom, centroide) carregados
        self.setWindowTitle(f"VRI360 {__version__} — VRI Indústria Eletrônica S.A.")
        if LOGO_PATH.exists():
            self.setWindowIcon(QIcon(str(LOGO_PATH)))
        self.resize(1600, 960)
        self.setStyleSheet(STYLE)
        self.setAcceptDrops(True)

        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)          # tarefas em série: sem condição de corrida
        self._gen = 0
        self._tasks: list[_Task] = []
        self.project: ExtractedProject | None = None
        self.classified: list[ClassifiedFile] = []
        self.analyzer = ProjectAnalyzer()
        self.time_params = load_params()
        self.board: BoardData | None = None
        self.result: AnalysisResult | None = None
        self._layers_manual = False
        self._height_manual = False
        self.bom: Bom | None = None
        self._debounce = QTimer(self, singleShot=True, interval=200)
        self._debounce.timeout.connect(self._reevaluate)

        central = QWidget(objectName="central")
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())
        root.addWidget(self._build_center(), 1)
        self.summary_panel = self._build_summary()
        root.addWidget(self.summary_panel)
        self.setCentralWidget(central)
        self._build_menu()
        self.statusBar().showMessage("Pronto. Importe um .zip ou uma pasta de projeto "
                                     "(ou arraste-os para a janela).")
        self._set_enabled(False)
        from core.components import HAS_SHAPELY
        if not HAS_SHAPELY:
            QTimer.singleShot(300, lambda: QMessageBox.warning(
                self, "VRI360",
                "A biblioteca 'shapely' não está instalada.\n\nSem ela a serigrafia NÃO é usada na contagem "
                "de componentes (SMD e PTH ficam errados).\n\nExecute na pasta do programa:\n"
                "    pip install -r requirements.txt"))

    # ------------------------------------------------------------------ UI --
    def _build_menu(self):
        """Barra de menus no padrão Windows (Arquivo, Editar, Exibir, Ferramentas, Ajuda) e barra de
        ferramentas com os comandos mais usados."""
        from PySide6.QtWidgets import QStyle, QToolBar
        st = self.style()
        self.actions_by_name: dict[str, QAction] = {}

        def act(name, text, slot, sc=None, icon=None, tip=None):
            a = QAction(text, self)
            if sc:
                a.setShortcut(sc)
            if icon is not None:
                a.setIcon(st.standardIcon(icon))
            if tip:
                a.setStatusTip(tip)
            a.triggered.connect(slot)
            self.actions_by_name[name] = a
            return a

        mb = self.menuBar()
        # ---- Arquivo
        m = mb.addMenu("&Arquivo")
        m.addAction(act("novo", "&Novo orçamento", self.new_quote, "Ctrl+N", QStyle.SP_FileIcon,
                        "Fecha o orçamento atual e começa outro do zero"))
        m.addAction(act("abrir", "&Abrir projeto salvo…", self.open_start, "Ctrl+O", QStyle.SP_DialogOpenButton,
                        "Clientes, projetos e último orçamento salvo"))
        self.menu_recent = m.addMenu("Projetos &recentes")
        self.menu_recent.aboutToShow.connect(self._fill_recent)
        m.addSeparator()
        m.addAction(act("importar", "&Importar arquivos (Gerber + BOM + centroide)…", self.import_zip, "Ctrl+I",
                        QStyle.SP_DirOpenIcon, "Carrega Gerber/Drill, BOM e Pick & Place"))
        m.addSeparator()
        m.addAction(act("salvar", "&Salvar orçamento", self.save_quote, "Ctrl+S", QStyle.SP_DialogSaveButton,
                        "Salva no projeto aberto (arquivos, parâmetros, preços e planilha)"))
        m.addAction(act("salvar_como", "Salvar orçamento &como (outro projeto/cliente)…", self.save_quote_as,
                        "Ctrl+Shift+S"))
        m.addAction(act("fechar", "&Fechar projeto", self.close_project, "Ctrl+W"))
        m.addSeparator()
        m.addAction(act("pdf", "Exportar &PDF técnico…", self.export_pdf, "Ctrl+E", QStyle.SP_FileDialogDetailedView))
        m.addAction(act("pdf_emb", "Exportar desenho de &embalagem…", self.export_package_pdf))
        m.addAction(act("xlsx", "Exportar planilha do &orçamento (Excel)…", self.pricing_tab.export, "Ctrl+Shift+E"))
        m.addSeparator()
        m.addAction(act("sair", "Sai&r", self.close, "Alt+F4"))
        # ---- Editar
        me = mb.addMenu("&Editar")
        me.addAction(act("bom_load", "Carregar &BOM…", self.load_bom, "Ctrl+B"))
        me.addAction(act("bom_review", "&Revisar BOM…", self.review_bom, "Ctrl+R"))
        me.addAction(act("bom_clear", "Remover BOM", self.clear_bom))
        me.addSeparator()
        me.addAction(act("tempos", "&Parâmetros de tempo…", self.edit_time_params, "Ctrl+T"))
        # ---- Exibir
        mv = mb.addMenu("E&xibir")
        for i in range(self.tabs.count()):
            name = self.tabs.tabText(i)
            a = act(f"aba{i}", name, (lambda _=False, k=i: self.tabs.setCurrentIndex(k)), f"Ctrl+{i + 1}")
            mv.addAction(a)
        mv.addSeparator()
        mv.addAction(act("painel", "Painel de &resumo", lambda: self.summary_panel.setVisible(
            not self.summary_panel.isVisible())))
        mv.addAction(act("tela_cheia", "&Tela cheia", lambda: self.showNormal() if self.isFullScreen()
                         else self.showFullScreen(), "F11"))
        # ---- Ferramentas
        mf = mb.addMenu("&Ferramentas")
        mf.addAction(act("precos", "Buscar &preços (aba 7)", lambda: self.tabs.setCurrentWidget(self.pricing_tab)))
        mf.addAction(act("pasta", "Abrir &pasta de dados e configurações", self.open_data_folder))
        if self.user is not None and self.user.is_admin:
            mf.addSeparator()
            mf.addAction(act("usuarios", "Administrar &usuários…", self.open_admin))
        # ---- Ajuda
        mh = mb.addMenu("Aj&uda")
        mh.addAction(act("log", "Abrir registro de &erros (erros.log)", self.open_error_log))
        mh.addSeparator()
        mh.addAction(act("sobre", "&Sobre o VRI360", self.show_about, "F1"))

        tb = QToolBar("Barra de ferramentas", self, objectName="toolbar")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        for k in ("novo", "abrir", "salvar", None, "importar", None, "pdf"):
            if k is None:
                tb.addSeparator()
            else:
                tb.addAction(self.actions_by_name[k])
        self.addToolBar(Qt.TopToolBarArea, tb)

        if self.user is not None:
            lab = QLabel(f"  Usuário: <b>{self.user.nome}</b> ({self.user.perfil})  ")
            self.statusBar().addPermanentWidget(lab)
        self.lbl_proj = QLabel()
        self.statusBar().addPermanentWidget(self.lbl_proj)
        self._update_actions()

    def _update_actions(self):
        """Habilita o que depende de um projeto/análise carregado."""
        loaded = self.result is not None
        for k in ("pdf", "pdf_emb", "bom_load", "tempos"):
            self.actions_by_name[k].setEnabled(loaded)
        for k in ("bom_review", "bom_clear"):
            self.actions_by_name[k].setEnabled(loaded and self.bom is not None)
        self.actions_by_name["fechar"].setEnabled(loaded or self.current_project is not None)

    def _build_sidebar(self) -> QWidget:
        frame = QFrame(objectName="sidebar")
        frame.setFixedWidth(400)
        outer = QVBoxLayout(frame)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        logo_box = QLabel()
        logo_box.setAlignment(Qt.AlignCenter)
        logo_box.setStyleSheet(f"background:{LOGO_BG}; padding:10px;")
        logo_box.setFixedHeight(120)
        pm = QPixmap(str(LOGO_PATH)) if LOGO_PATH.exists() else QPixmap()
        if not pm.isNull():
            logo_box.setPixmap(pm.scaled(360, 100, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            logo_box.setText("VRI")
            logo_box.setStyleSheet(f"background:{BRAND}; color:white; font-size:40px; font-weight:bold;")
        logo_box.setCursor(Qt.PointingHandCursor)
        logo_box.setToolTip("Sobre o VRI360")
        logo_box.mousePressEvent = lambda _e: self.show_about()
        outer.addWidget(logo_box)
        sub = QLabel(f"VRI360 {__version__} · Análise Técnica para Orçamento")
        sub.setAlignment(Qt.AlignCenter)
        sub.setStyleSheet(f"background:{LOGO_BG}; color:#C9CCFF; padding-bottom:8px; font-size:11px;")
        outer.addWidget(sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        lay.addWidget(_section("1. Importação"))
        row = QHBoxLayout()
        b_zip = QPushButton("📂  Importar projeto (Gerber + BOM + centroide)…")
        b_zip.setObjectName("primary")
        b_zip.setToolTip("Escolha o Gerber/Drill (.zip, .rar, .7z ou pasta) e, se tiver, a BOM e o "
                         "Pick & Place; depois clique em Processar.")
        b_zip.clicked.connect(self.import_zip)
        row.addWidget(b_zip)
        lay.addLayout(row)
        self.lbl_source = QLabel("Nenhum projeto carregado.")
        self.lbl_source.setWordWrap(True)
        self.lbl_source.setStyleSheet("color:#555; font-size:11px;")
        lay.addWidget(self.lbl_source)

        lay.addWidget(_section("2. Arquivos detectados (confirme o tipo)"))
        self.tbl_files = QTableWidget(0, 2)
        self.tbl_files.setHorizontalHeaderLabels(["Arquivo", "Tipo de camada"])
        self.tbl_files.verticalHeader().hide()
        self.tbl_files.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tbl_files.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tbl_files.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl_files.setTextElideMode(Qt.ElideLeft)   # mostra o final do nome (extensão/tipo)
        self.tbl_files.setMinimumHeight(250)
        lay.addWidget(self.tbl_files, 1)

        lay.addWidget(_section("3. Parâmetros do orçamento"))
        grid = QGridLayout()
        self.chk_pth_top = QCheckBox("PTH no Top")
        self.chk_pth_top.setChecked(True)
        self.chk_pth_bot = QCheckBox("PTH no Bot")
        for c in (self.chk_pth_top, self.chk_pth_bot):
            c.setStyleSheet("font-weight:bold;")
            c.toggled.connect(self._pth_side_edited)
            c.setToolTip("Preenchido automaticamente pela serigrafia de cada footprint (.GTO = TOP, "
                         ".GBO = BOT). Ao alterar, o lado fica confirmado manualmente.")
        self._pth_manual = False
        self.btn_pth_auto = self._auto_button(self._reset_pth_side)
        grid.addWidget(QLabel("Lado de inserção PTH:"), 0, 0, 1, 3)
        grid.addWidget(self.chk_pth_top, 1, 0)
        grid.addWidget(self.chk_pth_bot, 1, 1)
        grid.addWidget(self.btn_pth_auto, 1, 2)

        self.spin_layers = QSpinBox(minimum=1, maximum=64)
        self.spin_layers.valueChanged.connect(self._layers_edited)
        self.btn_layers_auto = self._auto_button(self._reset_layers)
        grid.addWidget(QLabel("Número de Layers:"), 2, 0)
        grid.addWidget(self.spin_layers, 2, 1)
        grid.addWidget(self.btn_layers_auto, 2, 2)

        self.spin_height = QDoubleSpinBox(minimum=1.0, maximum=500.0, decimals=1, singleStep=1.0, suffix=" mm")
        self.spin_height.valueChanged.connect(self._height_edited)
        self.btn_height_auto = self._auto_button(self._reset_height)
        grid.addWidget(QLabel("Altura Est. Montagem (mm):"), 3, 0)
        grid.addWidget(self.spin_height, 3, 1)
        grid.addWidget(self.btn_height_auto, 3, 2)

        self.spin_via = QDoubleSpinBox(minimum=0.0, maximum=2.0, decimals=2, singleStep=0.05, suffix=" mm")
        self.spin_via.setValue(AnalysisOptions().via_max_diameter)
        self.spin_via.setToolTip("Furos metalizados com diâmetro menor ou igual a este valor são "
                                 "considerados vias (não contam como montagem PTH).\nFuros sem abertura na máscara de "
                                 "solda (vias cobertas) e furos sem corpo de componente na serigrafia "
                                 "nunca contam como PTH, qualquer que seja este valor.")
        self.spin_via.valueChanged.connect(self._schedule)
        grid.addWidget(QLabel("Ø máx. de via (mm):"), 4, 0)
        grid.addWidget(self.spin_via, 4, 1)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)

        # controles da caixa individual: ficam na aba 5 · Embalagem
        self.cmb_box = QComboBox()
        for name, desc in BOX_MODELS.items():
            self.cmb_box.addItem(name, name)
            self.cmb_box.setItemData(self.cmb_box.count() - 1, desc, Qt.ToolTipRole)
        self.cmb_material = QComboBox()
        self.cmb_material.addItems(MATERIALS)
        for cb in (self.cmb_box, self.cmb_material):
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(18)
        self.spin_qty = QSpinBox(minimum=0, maximum=10_000_000, singleStep=100)
        self.spin_qty.setSpecialValueText("A definir")
        for w in (self.cmb_box, self.cmb_material):
            w.currentIndexChanged.connect(self._schedule)
        self.spin_qty.valueChanged.connect(self._schedule)
        self.btn_export_pkg = QPushButton("📦  Exportar desenho da caixa individual (PDF)")
        self.btn_export_pkg.setToolTip("PDF avulso, em A4 paisagem, para enviar ao fabricante de caixas "
                                       "(com a página de expedição do lote)")
        self.btn_export_pkg.clicked.connect(self.export_package_pdf)

        lay.addWidget(_section("4. Lista de materiais — BOM (opcional)"))
        self.lbl_bom = QLabel("Sem BOM: contagem pela geometria do Gerber + serigrafia.")
        self.lbl_bom.setWordWrap(True)
        self.lbl_bom.setStyleSheet("color:#555;")
        lay.addWidget(self.lbl_bom)
        bb = QHBoxLayout()
        self.btn_bom_load = QPushButton("📋  Carregar BOM…")
        self.btn_bom_load.setToolTip("Excel (.xlsx/.xls), CSV ou TXT com designadores e part numbers. "
                                     "Define SMD/PTH pelos part numbers/footprints e a altura da caixa "
                                     "pelo componente mais alto.")
        self.btn_bom_load.clicked.connect(self.load_bom)
        self.btn_bom_review = QPushButton("Revisar")
        self.btn_bom_review.clicked.connect(self.review_bom)
        self.btn_bom_clear = QPushButton("Remover")
        self.btn_bom_clear.clicked.connect(self.clear_bom)
        bb.addWidget(self.btn_bom_load, 2)
        bb.addWidget(self.btn_bom_review, 1)
        bb.addWidget(self.btn_bom_clear, 1)
        lay.addLayout(bb)
        self.chk_use_bom = QCheckBox("Usar contagem da BOM no resumo e nos tempos")
        self.chk_use_bom.setToolTip("Desmarcado (padrão): contagem pelos desenhos (Gerber/centroide) e a BOM "
                                    "serve só de conferência e para a altura da caixa.\nMarque apenas se a BOM "
                                    "for da mesma revisão da placa e estiver completa.")
        self.chk_use_bom.toggled.connect(self._schedule)
        lay.addWidget(self.chk_use_bom)

        lay.addWidget(_section("5. Componentes e tempos de montagem"))
        tg = QGridLayout()
        self.spin_lot = QSpinBox(minimum=1, maximum=10_000_000, singleStep=50, suffix=" placas")
        self.spin_lot.setValue(100)
        self.spin_lot.valueChanged.connect(self._schedule)
        tg.addWidget(QLabel("Tamanho do lote:"), 0, 0)
        tg.addWidget(self.spin_lot, 0, 1)
        self.count_spins = {}
        self._count_manual = {}
        for row, (key, label) in enumerate((("smd_top", "Comp. SMD Top:"), ("smd_bot", "Comp. SMD Bot:"),
                                            ("pth_top", "Comp. PTH Top:"), ("pth_bot", "Comp. PTH Bot:")),
                                           start=1):
            sp = QSpinBox(minimum=0, maximum=100000)
            sp.valueChanged.connect(lambda _v, k=key: self._count_edited(k))
            bt = self._auto_button(lambda _=False, k=key: self._reset_count(k))
            tg.addWidget(QLabel(label), row, 0)
            tg.addWidget(sp, row, 1)
            tg.addWidget(bt, row, 2)
            self.count_spins[key] = sp
            self._count_manual[key] = False
        tg.setColumnStretch(1, 1)
        lay.addLayout(tg)
        # máquinas da VRI (IPC-1720A): cada uma com os seus tempos (editáveis em "Parâmetros de tempo")
        mg = QGridLayout()
        tp = self.time_params

        def _combo(names, cur, tip, slot):
            cb = QComboBox()
            cb.addItems(names)
            cb.setCurrentText(cur if cur in names else names[0])
            cb.setToolTip(tip)
            cb.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            cb.setMinimumContentsLength(16)
            cb.currentTextChanged.connect(slot)
            return cb

        self.cmb_printer = _combo(PRINTERS, tp.printer, "Impressora de pasta (EKRA E1, EKRA X3, Larese)",
                                  lambda n: self._equipment_changed("printer", n))
        self.cmb_machine = _combo(MACHINES, tp.machine, "Os tempos SMD são recalculados com os parâmetros da "
                                  "máquina escolhida (editáveis em 'Parâmetros de tempo').", self._machine_changed)
        self.cmb_oven = _combo(OVENS, tp.oven, "Forno de refusão (Heller 1809EXL, Vitronics Soltec MR1243+)",
                               lambda n: self._equipment_changed("oven", n))
        self.cmb_pth_proc = _combo(PTH_PROCESSES, tp.pth_process, "Como os PTH são soldados: onda, seletiva, "
                                   "refusão pin-in-paste ou manual", lambda n: self._equipment_changed("pth", n))
        for r, (label, cb) in enumerate((("Impressora:", self.cmb_printer), ("Pick & place:", self.cmb_machine),
                                         ("Forno:", self.cmb_oven), ("Solda PTH:", self.cmb_pth_proc))):
            mg.addWidget(QLabel(label), r, 0)
            mg.addWidget(cb, r, 1)
        mg.setColumnStretch(1, 1)
        lay.addLayout(mg)
        self.btn_time_params = QPushButton("⚙  Parâmetros de tempo das máquinas…")
        self.btn_time_params.clicked.connect(self.edit_time_params)
        lay.addWidget(self.btn_time_params)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        btn_box = QWidget()
        bl = QVBoxLayout(btn_box)
        bl.setContentsMargins(12, 8, 12, 12)
        self.btn_export = QPushButton("📄  EXPORTAR PDF TÉCNICO CONSOLIDADO", objectName="primary")
        self.btn_export.clicked.connect(self.export_pdf)
        bl.addWidget(self.btn_export)
        outer.addWidget(btn_box)
        return frame

    def _auto_button(self, slot) -> QToolButton:
        b = QToolButton(text="↺ auto")
        b.setToolTip("Voltar ao valor calculado automaticamente")
        b.clicked.connect(slot)
        return b

    def _build_center(self) -> QWidget:
        self.tabs = QTabWidget()
        self.tab_overview = ViewTab()
        self.tab_top = ViewTab()
        self.tab_bot = ViewTab()
        self.tab_dimdrill = ViewTab()
        self.tab_pkg = ViewTab()
        self.tabs.addTab(self.tab_overview, "1 · Vista Geral")
        self.tabs.addTab(self.tab_top, "2 · Montagem TOP")
        self.tabs.addTab(self.tab_bot, "3 · Montagem BOT")
        self.tabs.addTab(self.tab_dimdrill, "4 · Dimensional e Furação")
        from ui.packaging_tab import PackagingTab
        self.packaging_tab = PackagingTab({"model": self.cmb_box, "material": self.cmb_material,
                                           "qty": self.spin_qty, "export": self.btn_export_pkg},
                                          self.tab_pkg, self)
        self.packaging_tab.changed.connect(self._fill_shipping)
        self.shipping_tab = self.packaging_tab              # nome antigo
        self.tabs.addTab(self.packaging_tab, "5 · Embalagem")
        self.tabs.addTab(self._build_times_tab(), "6 · Componentes e Tempos")
        self.pricing_tab = PricingTab(self)
        self.pricing_tab.stock_changed.connect(self._stock_changed)
        self.pricing_tab.heights_updated.connect(self._refresh_bom_heights)
        self.pricing_tab.params_changed.connect(lambda: self.result is not None and self._fill_times(self.result))
        self.tabs.addTab(self.pricing_tab, "7 · Preços")
        # as abas de preços e de embalagem precisam de largura: o Resumo Comercial some enquanto abertas
        self.tabs.currentChanged.connect(
            lambda i: self.summary_panel.setVisible(self.tabs.widget(i) not in (self.pricing_tab, self.packaging_tab))
            if hasattr(self, "summary_panel") else None)
        wrap = QWidget()
        l = QVBoxLayout(wrap)
        l.setContentsMargins(8, 8, 8, 8)
        l.addWidget(self.tabs)
        hint = QLabel("Roda do mouse: zoom · arrastar: mover · duplo clique: ajustar à tela")
        hint.setStyleSheet("color:#888; font-size:11px;")
        l.addWidget(hint)
        return wrap

    def _build_summary(self) -> QWidget:
        outer = QScrollArea(objectName="summary")
        outer.setWidgetResizable(True)
        outer.setFixedWidth(345)
        outer.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        frame = QFrame(objectName="summary")
        outer.setWidget(frame)
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(12, 12, 12, 12)
        head = QLabel("RESUMO COMERCIAL")
        head.setAlignment(Qt.AlignCenter)
        head.setStyleSheet(f"background:{BRAND}; color:white; font-weight:bold; font-size:15px; padding:10px;"
                           "border-radius:4px;")
        lay.addWidget(head)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft)
        form.setVerticalSpacing(9)
        self.sum = {}
        for key, label in (("layers", "Número de layers"), ("shape", "Formato"), ("dims", "Dimensões X × Y"),
                           ("area", "Área"), ("c_smd_top", "Comp. SMD Top"), ("c_smd_bot", "Comp. SMD Bot"),
                           ("c_pth_top", "Comp. PTH Top"), ("c_pth_bot", "Comp. PTH Bot"),
                           ("bom_chk", "Conferência BOM"),
                           ("smd_top", "Pads SMD Top"), ("smd_bot", "Pads SMD Bot"),
                           ("pth", "Furos PTH"), ("npth", "Furos NPTH"), ("height", "Altura est. (Z)"),
                           ("t_smd", "Tempo SMD/placa"), ("t_pth", "Tempo PTH/placa"), ("t_lot", "Tempo do lote")):
            v = QLabel("—")
            v.setStyleSheet("font-weight:bold; font-size:13px;")
            v.setTextInteractionFlags(Qt.TextSelectableByMouse)
            v.setWordWrap(True)
            form.addRow(QLabel(label + ":"), v)
            self.sum[key] = v
        lay.addLayout(form)
        lay.addSpacing(6)
        lay.addWidget(QLabel("<b>Status de montagem</b>"))
        self.lbl_status_top = QLabel("—")
        self.lbl_status_bot = QLabel("—")
        for l in (self.lbl_status_top, self.lbl_status_bot):
            l.setWordWrap(True)
            l.setStyleSheet("padding:6px; border-radius:4px; background:#EEE;")
            lay.addWidget(l)
        lay.addSpacing(6)
        pk_head = QLabel("EMBALAGEM SUGERIDA (X × Y × Z)")
        pk_head.setStyleSheet(f"color:{BRAND}; font-weight:bold;")
        lay.addWidget(pk_head)
        self.lbl_package = QLabel("—")
        self.lbl_package.setAlignment(Qt.AlignCenter)
        self.lbl_package.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_package.setStyleSheet(f"font-size:22px; font-weight:bold; color:{BRAND}; border:2px solid {BRAND};"
                                       "border-radius:6px; padding:10px; background:#F0F1FF;")
        lay.addWidget(self.lbl_package)
        self.lbl_pack_vri = QLabel("Saco bolha e caixa do cadastro VRI: importe a planilha na aba 7 · Preços.")
        self.lbl_pack_vri.setWordWrap(True)
        self.lbl_pack_vri.setTextFormat(Qt.RichText)
        self.lbl_pack_vri.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_pack_vri.setStyleSheet("font-size:11px; color:#333; padding:4px;")
        lay.addWidget(self.lbl_pack_vri)
        self.lbl_ship = QLabel("")
        self.lbl_ship.setWordWrap(True)
        self.lbl_ship.setTextFormat(Qt.RichText)
        self.lbl_ship.setStyleSheet("font-size:11px; color:#333; padding:4px;")
        self.lbl_ship.setToolTip("Expedição do lote (aba 8): colmeia ou caixa individual + master")
        lay.addWidget(self.lbl_ship)
        note = QLabel("Margem ESD/plástico bolha: +20 mm em X e Y, +10 mm em Z.")
        note.setStyleSheet("color:#666; font-size:10px;")
        note.setWordWrap(True)
        lay.addWidget(note)
        lay.addSpacing(6)
        lay.addWidget(QLabel("<b>Observações</b>"))
        self.lbl_warn = QLabel("—")
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setAlignment(Qt.AlignTop)
        self.lbl_warn.setStyleSheet("color:#8A5A00; font-size:11px;")
        self.lbl_warn.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        lay.addWidget(self.lbl_warn, 1)
        return outer

    def _build_times_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.lbl_comp_source = QLabel("Importe um projeto para estimar componentes e tempos.")
        self.lbl_comp_source.setWordWrap(True)
        self.lbl_comp_source.setStyleSheet("font-size:12px; padding:4px;")
        lay.addWidget(self.lbl_comp_source)
        split = QSplitter(Qt.Vertical)
        self.tbl_times = QTableWidget(0, 3)
        self.tbl_times.setHorizontalHeaderLabels(["Etapa", "Base de cálculo", "Tempo"])
        self.tbl_comps = QTableWidget(0, 7)
        self.tbl_comps.setHorizontalHeaderLabels(["Designador", "Lado", "Tecnologia", "Categoria",
                                                  "Terminais", "X / Y (mm)", "Footprint / Valor"])
        for t in (self.tbl_times, self.tbl_comps):
            t.verticalHeader().hide()
            t.setEditTriggers(QAbstractItemView.NoEditTriggers)
            t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
            t.horizontalHeader().setStretchLastSection(True)
            t.setAlternatingRowColors(True)
        split.addWidget(self.tbl_times)
        split.addWidget(self.tbl_comps)
        split.setSizes([420, 300])
        lay.addWidget(split, 1)
        return w

    # -------------------------------------------------------------- ações --
    def _set_enabled(self, on: bool):
        for w in (self.btn_export, self.btn_export_pkg, self.cmb_box, self.cmb_material, self.spin_qty,
                  self.chk_pth_top, self.chk_pth_bot, self.btn_pth_auto, self.spin_layers,
                  self.spin_height, self.spin_via, self.btn_layers_auto, self.btn_height_auto,
                  self.spin_lot, self.btn_time_params, self.btn_bom_load, *self.count_spins.values()):
            w.setEnabled(on)
        self._bom_buttons()

    def import_zip(self):
        self.open_import_dialog()

    def import_folder(self):
        self.open_import_dialog()

    def open_import_dialog(self, paths: list[str] | None = None):
        dlg = ImportDialog(self)
        if paths:
            dlg.add_paths(paths)
        if dlg.exec() and dlg.gerber:
            self.load_source(dlg.gerber, bom_path=dlg.bom, pnp_path=dlg.pnp)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        paths = [u.toLocalFile() for u in event.mimeData().urls()]
        if paths:
            self.open_import_dialog(paths)

    def _submit(self, fn, on_done, busy: str, supersede: bool = True):
        """Executa ``fn`` em segundo plano. Com ``supersede``, resultados de tarefas
        anteriores ainda pendentes são descartados (só o mais recente é exibido)."""
        if supersede:
            self._gen += 1
        gen = self._gen if supersede else -1
        task = _Task(gen, fn)
        task.setAutoDelete(False)
        self._tasks.append(task)

        def done(g, payload):
            self._tasks.remove(task) if task in self._tasks else None
            if g == self._gen or g == -1:
                on_done(payload)
                self.statusBar().showMessage("Pronto.", 4000)

        def failed(g, msg):
            self._tasks.remove(task) if task in self._tasks else None
            self.statusBar().showMessage("Erro: " + msg)
            if g == self._gen or g == -1:
                QMessageBox.critical(self, "VRI360", f"Falha no processamento:\n{msg}")

        task.signals.done.connect(done)
        task.signals.failed.connect(failed)
        self.statusBar().showMessage(busy)
        self.pool.start(task)

    def _options(self) -> AnalysisOptions:
        return AnalysisOptions(
            pth_top=self.chk_pth_top.isChecked() if self._pth_manual else None,
            pth_bot=self.chk_pth_bot.isChecked() if self._pth_manual else None,
            layers_override=self.spin_layers.value() if self._layers_manual else None,
            height_override=self.spin_height.value() if self._height_manual else None,
            via_max_diameter=self.spin_via.value(),
            time_params=self.time_params, lot_qty=self.spin_lot.value(),
            smd_top_override=self.count_spins["smd_top"].value() if self._count_manual["smd_top"] else None,
            smd_bot_override=self.count_spins["smd_bot"].value() if self._count_manual["smd_bot"] else None,
            pth_top_override=self.count_spins["pth_top"].value() if self._count_manual["pth_top"] else None,
            pth_bot_override=self.count_spins["pth_bot"].value() if self._count_manual["pth_bot"] else None,
            bom=self.bom, use_bom_counts=self.chk_use_bom.isChecked())

    def _pack_spec(self, project: str | None = None) -> PackagingSpec:
        name = project if project is not None else (self.project.project_name if self.project else "")
        return PackagingSpec(model=self.cmb_box.currentData(), material=self.cmb_material.currentText(),
                             quantity=self.spin_qty.value(), project=name)

    def load_source(self, path: str, bom_path: str | None = None, pnp_path: str | None = None):
        self._src = (path, bom_path, pnp_path)
        old = self.project
        self._layers_manual = self._height_manual = False
        self._reset_pth_side_silent()
        for k in self._count_manual:
            self._count_manual[k] = False
            self._mark(self.count_spins[k], False)
        self.analyzer = ProjectAnalyzer()
        analyzer = self.analyzer
        self.bom = None
        opts = self._options()
        pack = self._pack_spec(Path(path).stem if Path(path).suffix else Path(path).name)

        def job():
            project = extract_project(path)
            classified = classify_files(project.files)
            if pnp_path:
                classified = attach_pnp(classified, pnp_path)
            board = analyzer.load(classified)
            board.source_names.append(Path(path).name)
            # BOM informada na importação; sem ela, a que vier junto com os Gerbers
            opts.bom = parse_bom(bom_path) if bom_path else find_project_bom(project)
            result = evaluate(board, opts)
            return project, classified, board, result, render_all(board, result, dpi=VIEW_DPI, packaging=pack)

        def done(payload):
            if old is not None and old is not payload[0]:
                old.cleanup()
            self.project, self.classified, self.board, self.result, images = payload
            self.bom = self.result.bom
            self._bom_label()
            self._fill_files()
            self._show(images)
            self._set_enabled(True)
            self._dirty = not getattr(self, "_clean_after_load", False)   # projeto recém-aberto = salvo
            self._clean_after_load = False
            self._update_actions()
            n_ign = len(self.project.ignored)
            has_pnp = any(c.layer_type == LayerType.PICK_PLACE for c in self.classified)
            extra = " · BOM: " + (self.bom.name if self.bom else "—") + \
                " · centroide: " + ("sim" if has_pnp else "—")
            self.lbl_source.setText(f"<b>{self.project.project_name}</b><br>{len(self.classified)} arquivos "
                                    f"Gerber/Drill detectados · {n_ign} ignorados{extra}"
                                    + (f"<br><span style='color:#999'>Ignorados: "
                                       f"{', '.join(Path(i).name for i in self.project.ignored[:8])}"
                                       f"{' …' if n_ign > 8 else ''}</span>" if n_ign else ""))
            if not self.classified:
                QMessageBox.warning(self, "VRI360",
                                    "Nenhum arquivo Gerber ou Excellon foi encontrado nesta origem.")

        self._submit(job, done, f"Importando e analisando {Path(path).name}…")

    def _fill_files(self):
        self.tbl_files.setRowCount(0)
        for row, cf in enumerate(self.classified):
            self.tbl_files.insertRow(row)
            item = QTableWidgetItem(self._short_name(cf))
            item.setToolTip(f"{cf.source.relpath}\nCritério: {cf.reason}")
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.tbl_files.setItem(row, 0, item)
            combo = QComboBox()
            options = {"excellon": DRILL_TYPES, "pnp": PNP_TYPES}.get(cf.source.fmt, GERBER_TYPES)
            for t in options:
                combo.addItem(t.value, t.name)       # nome do enum (o Qt converte LayerType em str)
            combo.setCurrentIndex(options.index(cf.layer_type) if cf.layer_type in options else 0)
            combo.currentIndexChanged.connect(lambda _i, r=row, c=combo: self._type_changed(r, c))
            self.tbl_files.setCellWidget(row, 1, combo)

    def _short_name(self, cf) -> str:
        """Nome exibido na lista: sem o prefixo comum a todos os arquivos (ex.: 'PROJETO-PCB'),
        para aparecer o que diferencia cada um (.GTL, -Plated.TXT...). O nome completo fica na dica."""
        import os

        names = [c.source.relpath for c in self.classified]
        pre = os.path.commonprefix(names) if len(names) > 1 else ""
        # não corta no meio da extensão: recua até um separador
        while pre and pre[-1] not in "-_./ ":
            pre = pre[:-1]
        short = cf.source.relpath[len(pre):] if len(pre) > 6 else cf.source.relpath
        return ("…" + short) if short != cf.source.relpath else short

    def _type_changed(self, row: int, combo: QComboBox):
        data = combo.currentData()
        self.classified[row].layer_type = LayerType[data] if isinstance(data, str) and data in LayerType.__members__ \
            else (data if isinstance(data, LayerType) else LayerType(combo.currentText()))
        self.classified[row].reason = "definido manualmente"
        self._layers_manual = False
        classified, analyzer, opts = list(self.classified), self.analyzer, self._options()
        pack = self._pack_spec()

        def job():
            board = analyzer.load(classified)
            result = evaluate(board, opts)
            return board, result, render_all(board, result, dpi=VIEW_DPI, packaging=pack)

        def done(payload):
            self.board, self.result, images = payload
            self._show(images)

        self._submit(job, done, "Reprocessando camadas…")

    def _schedule(self, *_):
        if self.board is not None:
            self._debounce.start()

    def _reevaluate(self):
        self._dirty = True
        board, opts, pack = self.board, self._options(), self._pack_spec()

        def job():
            result = evaluate(board, opts)
            return result, render_all(board, result, dpi=VIEW_DPI, packaging=pack)

        def done(payload):
            self.result, images = payload
            self._show(images)

        self._submit(job, done, "Recalculando…")

    def _layers_edited(self, _v):
        if self.spin_layers.signalsBlocked():
            return
        self._layers_manual = True
        self._mark(self.spin_layers, True)
        self._schedule()

    def _height_edited(self, _v):
        if self.spin_height.signalsBlocked():
            return
        self._height_manual = True
        self._mark(self.spin_height, True)
        self._schedule()

    def _reset_layers(self):
        self._layers_manual = False
        self._mark(self.spin_layers, False)
        self._schedule()

    def _pth_side_edited(self, _checked):
        if self.chk_pth_top.signalsBlocked():
            return
        self._pth_manual = True
        for c in (self.chk_pth_top, self.chk_pth_bot):
            c.setStyleSheet("font-weight:bold; background:#FFF3CD;")
        self._schedule()

    def _reset_pth_side_silent(self):
        self._pth_manual = False
        for c in (self.chk_pth_top, self.chk_pth_bot):
            c.setStyleSheet("font-weight:bold;")

    def _reset_pth_side(self):
        self._pth_manual = False
        for c in (self.chk_pth_top, self.chk_pth_bot):
            c.setStyleSheet("font-weight:bold;")
        self._schedule()

    def _count_edited(self, key: str):
        if self.count_spins[key].signalsBlocked():
            return
        self._count_manual[key] = True
        self._mark(self.count_spins[key], True)
        self._schedule()

    def _reset_count(self, key: str):
        self._count_manual[key] = False
        self._mark(self.count_spins[key], False)
        self._schedule()

    def edit_time_params(self):
        dlg = TimeParamsDialog(self.time_params, self)
        if dlg.exec():
            self.time_params = dlg.params
            for cb, val in ((self.cmb_machine, self.time_params.machine), (self.cmb_printer, self.time_params.printer),
                            (self.cmb_oven, self.time_params.oven), (self.cmb_pth_proc, self.time_params.pth_process)):
                cb.blockSignals(True)
                cb.setCurrentText(val)
                cb.blockSignals(False)
            self._schedule()

    def _equipment_changed(self, kind: str, name: str):
        """Troca impressora, forno ou processo de solda PTH e recalcula."""
        tp = self.time_params
        if kind == "printer" and name != tp.printer:
            self.time_params = tp.with_printer(name)
        elif kind == "oven" and name != tp.oven:
            self.time_params = tp.with_oven(name)
        elif kind == "pth" and name != tp.pth_process:
            tp.pth_process = name
        else:
            return
        try:
            save_params(self.time_params)
        except OSError:
            pass
        self._schedule()

    def _machine_changed(self, name: str):
        """Troca a máquina SMD: carrega os tempos dela e recalcula."""
        if not name or name == self.time_params.machine:
            return
        self.time_params = self.time_params.with_machine(name)
        try:
            save_params(self.time_params)          # lembra a última máquina usada
        except OSError:
            pass
        self._schedule()

    def _reset_height(self):
        self._height_manual = False
        self._mark(self.spin_height, False)
        self._schedule()

    @staticmethod
    def _mark(w, manual: bool):
        w.setProperty("manual", "true" if manual else "false")
        w.style().unpolish(w)
        w.style().polish(w)

    # ------------------------------------------------------------ exibição --
    def _show(self, images: dict):
        try:
            self.pricing_tab.set_context(self.bom, self.result, self.spin_lot.value(), self._quote_name())
        except Exception:      # a aba de preços nunca pode impedir a exibição da análise
            pass
        r = self.result
        if r is None:
            return
        for spin, val, manual in ((self.spin_layers, r.layers, self._layers_manual),
                                  (self.spin_height, r.assembly_height, self._height_manual)):
            if not manual:
                spin.blockSignals(True)
                spin.setValue(val)
                spin.blockSignals(False)
                self._mark(spin, False)

        if not self._pth_manual:   # lado PTH detectado pela serigrafia
            for chk, val in zip((self.chk_pth_top, self.chk_pth_bot), r.pth_sides_detected):
                chk.blockSignals(True)
                chk.setChecked(val)
                chk.blockSignals(False)
        cc = r.bom_components if r.use_bom_counts else r.components
        auto_counts = {"smd_top": cc.smd_top if cc else 0,
                       "smd_bot": cc.smd_bot if cc else 0,
                       "pth_top": cc.count("PTH", "TOP") if cc else 0,
                       "pth_bot": cc.count("PTH", "BOT") if cc else 0}
        for k, sp in self.count_spins.items():
            if not self._count_manual[k]:
                sp.blockSignals(True)
                sp.setValue(auto_counts[k])
                sp.blockSignals(False)
                self._mark(sp, False)
        self._fill_times(r)

        # destaca na lista o arquivo de onde veio a borda da placa
        report = "\n".join(self.board.outline_report) if self.board else ""
        for row, cf in enumerate(self.classified):
            it = self.tbl_files.item(row, 0)
            if it is None:
                continue
            is_edge = bool(r.outline_file) and cf.name == r.outline_file
            f = it.font()
            f.setBold(is_edge)
            it.setFont(f)
            it.setText(("📐 " if is_edge else "") + self._short_name(cf))
            tip = f"{cf.source.relpath}\nCritério: {cf.reason}"
            if is_edge:
                tip += "\n\nBORDA DA PLACA (escolhida automaticamente)\nCandidatos avaliados:\n" + report
            it.setToolTip(tip)

        self.tab_overview.set_image(images["overview"])
        for tab, status, key in ((self.tab_top, r.top, "top"), (self.tab_bot, r.bot, "bot")):
            if images[key] is None:
                tab.set_image(None, status.message, alert=True)
            else:
                tab.set_image(images[key])
                tab.show_banner(status.message if status.is_partial else None, alert=False)
        self.tab_dimdrill.set_image(images["dimdrill"])
        self.tab_pkg.set_image(images["package"])
        self.tabs.setTabText(1, "2 · Montagem TOP" + ("" if r.top.has_view else " ⚠"))
        self.tabs.setTabText(2, "3 · Montagem BOT" + ("" if r.bot.has_view else " ⚠"))

        s = self.sum
        s["layers"].setText(str(r.layers) + ("" if r.layers == r.layers_auto else f"  (auto: {r.layers_auto})"))
        s["shape"].setText(r.shape)
        tag = ("  (BOM)" if r.use_bom_counts else
               "" if (r.components and r.components.exact) else "  (estimado)")
        if r.bom_components is not None:
            bc, g = r.bom_components, r.components
            same = bc.count("SMD") == g.count("SMD") and bc.count("PTH") == g.count("PTH")
            s["bom_chk"].setText(f"SMD {bc.count('SMD')} · PTH {bc.count('PTH')}"
                                 + ("  ✓ confere" if same else "  ≠ desenhos"))
            s["bom_chk"].setStyleSheet("font-weight:bold; font-size:13px; color:%s;"
                                       % ("#1B7F3B" if same else "#B00020"))
            s["bom_chk"].setToolTip("Contagem pela BOM, só para conferência. O resumo segue os desenhos "
                                    "(Gerber/centroide), a não ser que 'Usar contagem da BOM' esteja marcado.")
        else:
            s["bom_chk"].setText("— (sem BOM)")
            s["bom_chk"].setStyleSheet("font-weight:normal; font-size:13px; color:#666;")
        s["c_smd_top"].setText(f"{r.comp_smd_top}{tag}")
        s["c_smd_bot"].setText(f"{r.comp_smd_bot}{tag}")
        s["c_pth_top"].setText(f"{r.comp_pth_top}{tag}")
        s["c_pth_bot"].setText(f"{r.comp_pth_bot}{tag}")
        if r.times:
            s["t_smd"].setText(fmt_time(r.times.smd_unit_s) + (f"  ({r.times.machine})" if r.times.machine else ""))
            s["t_pth"].setText(fmt_time(r.times.pth_unit_s))
            s["t_lot"].setText(f"{r.times.lot_total_h:.2f} h ({r.times.lot_qty} placas)".replace(".", ",", 1))
        s["dims"].setText(r.board_text)
        s["area"].setText(f"{fmt_mm(r.area_cm2)} cm²" + (f"\n(real {fmt_mm(r.real_area_cm2)} cm²)"
                                                          if abs(r.real_area_cm2 - r.area_cm2) > 0.05 else ""))
        s["smd_top"].setText(f"{r.smd_top}" + (f"  ({r.smd_top_source})" if r.smd_top_source != "Paste" else ""))
        s["smd_bot"].setText(f"{r.smd_bot}" + (f"  ({r.smd_bot_source})" if r.smd_bot_source != "Paste" else ""))
        s["pth"].setText(f"{r.pth_total}  (comp. {r.pth_component} · vias {r.via_count}"
                         + (f" · sem comp. {r.pth_free}" if r.pth_free else "") + ")")
        s["pth"].setToolTip("comp. = furos que pertencem a componentes PTH (os mesmos dos desenhos de "
                            "montagem); sem comp. = furos metalizados de fixação, teste ou passagem")
        s["npth"].setText(str(r.npth_count))
        s["height"].setText(f"{fmt_mm(r.assembly_height, 1)} mm" + ("  (manual)" if self._height_manual else ""))
        for lbl, st in ((self.lbl_status_top, r.top), (self.lbl_status_bot, r.bot)):
            lbl.setText(st.message)
            if not st.has_assembly:
                css = "background:#FDE2E1;color:#B00020;border:1px solid #B00020;"
            elif st.is_partial:
                css = "background:#FFF3CD;color:#8A5A00;border:1px solid #C99A2E;"
            else:
                css = "background:#E7F5EC;color:#0B6B2E;border:1px solid #0B8F3A;"
            lbl.setStyleSheet(css + "padding:6px;border-radius:4px;font-weight:bold;")
        self.lbl_package.setText(r.package_text)
        self._fill_pack_vri()
        self.packaging_tab.set_context(r, self.spin_lot.value(), self.cmb_material.currentText(),
                                       self._product_ids(), self._structure_codes())
        self.lbl_warn.setText("\n".join(f"• {w}" for w in r.warnings) or "Nenhuma.")

    def show_about(self):
        from ui.about_dialog import AboutDialog
        AboutDialog(self).exec()

    def _refresh_bom_heights(self):
        """Alturas novas na base (distribuidores): recalcula as que não foram digitadas à mão."""
        if self.bom is None:
            return
        from core.bom import estimate_height
        changed = False
        for ln in self.bom.lines:
            if ln.height_source in ("Manual",) or ln.height_source.startswith("BOM"):
                continue
            h, src = estimate_height(ln)
            if (h, src) != (ln.height, ln.height_source):
                ln.height, ln.height_source = h, src
                changed = True
        if changed:
            self._schedule()

    def _product_ids(self) -> list[str]:
        """Nomes do produto para reconhecer caixas dedicadas (ex.: JV0151): projeto salvo, pasta do
        Gerber, arquivo e estrutura da BOM."""
        ids = []
        if self.current_project is not None:
            ids += [self.current_project.nome, self.current_project.empresa]
        if self.project is not None:
            ids.append(self.project.project_name)
        bom = self.result.bom if self.result is not None else None
        if bom is not None:
            ids += [Path(bom.path).stem, getattr(bom, "structure", "")]
        return [i for i in ids if i]

    def _structure_codes(self) -> set:
        r = self.result
        return {getattr(ln, "vri_code", "") for ln in (r.bom.lines if r is not None and r.bom else [])} - {""}

    def _stock_changed(self):
        self.packaging_tab.set_stock(self.pricing_tab.stock_items())
        self._fill_pack_vri()

    def _pack_suggestion(self):
        """Saco bolha e caixa individual sugeridos na aba Embalagem (None sem projeto)."""
        return self.packaging_tab.suggestion if self.result is not None else None

    def _fill_shipping(self):
        pl = self.packaging_tab.plan
        self.lbl_ship.setText("" if pl is None else f"🚚 <b>Expedição:</b> {pl.summary} · total {pl.total_weight_kg:.1f} kg")
        self._fill_pack_vri()

    def _fill_pack_vri(self):
        if not hasattr(self, "lbl_pack_vri"):
            return
        sug = self._pack_suggestion()
        if sug is None:
            self.lbl_pack_vri.setText("")
            return
        html = []
        for ch, icon in ((sug.bag, "🫧"), (sug.box, "📦")):
            color = "#0B6B2E" if ch.item else "#B00020"
            html.append(f"{icon} <b style='color:{color}'>{ch.text}</b>"
                        + (f"<br><span style='color:#8A5A00'>{ch.note}</span>" if ch.note else ""))
        self.lbl_pack_vri.setText("<br>".join(html))

    # ------------------------------------------------------------- export --
    def export_pdf(self):
        if self.result is None or self.board is None:
            QMessageBox.information(self, "VRI360", "Importe um projeto antes de exportar.")
            return
        name = self.project.project_name if self.project else "projeto"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar PDF Técnico Consolidado",
                                              str(Path.home() / f"{name}_Analise_VRI.pdf"), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        board, result, classified = self.board, self.result, list(self.classified)
        sides = (self.chk_pth_top.isChecked(), self.chk_pth_bot.isChecked())
        pack = self._pack_spec()
        tparams = self.time_params
        sug = self._pack_suggestion()
        extra = self._process_rows(result)
        ship = self.packaging_tab.plan

        def job():
            return generate_pdf(path, board, result, classified, name, pth_sides=sides, packaging=pack,
                                time_params=tparams, pack_suggestion=sug, extra_time_rows=extra,
                                shipping=ship)

        def done(report):
            QMessageBox.information(self, "VRI360",
                                    f"PDF exportado com sucesso ({report.pages} páginas):\n{report.path}")

        self._submit(job, done, "Gerando PDF…", supersede=False)

    def _process_rows(self, r) -> list:
        """Conformal coating, teste, burn-in e run-in marcados na aba 7 (tempos informados)."""
        from core.processes import process_time_rows
        pt = getattr(self, "pricing_tab", None)
        if pt is None or r is None:
            return []
        return process_time_rows(pt.params, pt.lot, (r.board_x, r.board_y) if r.board_x else None)

    def _fill_times(self, r):
        t = r.times
        comps = r.bom_components if r.use_bom_counts else r.components
        if comps is None or t is None:
            return
        src = ("<b>Fonte da contagem:</b> " + r.count_source
               + ("" if comps.exact else " — <span style='color:#8A5A00'>confira as caixas tracejadas nas abas "
                  "de montagem; corrija os totais no painel lateral se necessário.</span>"))
        if comps.excluded:
            src += f"<br>Não montados (excluídos): {', '.join(comps.excluded[:15])}"
        self.lbl_comp_source.setText(src)
        rows = time_rows(t, self.time_params) + self._process_rows(r)
        self.tbl_times.setRowCount(len(rows))
        for i, row in enumerate(rows):
            bold = "tempo por placa" in row[0] or row[0].startswith("TOTAL")
            for j, txt in enumerate(row):
                it = QTableWidgetItem(txt)
                if bold:
                    f = it.font()
                    f.setBold(True)
                    it.setFont(f)
                if row[0].startswith("TOTAL"):
                    it.setForeground(QColor(BRAND))
                self.tbl_times.setItem(i, j, it)
        items = sorted(comps.components, key=lambda c: (c.kind, c.side, c.designator or "~", c.x))
        self.tbl_comps.setRowCount(len(items))
        for i, c in enumerate(items):
            vals = [c.designator or f"#{i + 1}", c.side, c.kind + (" (SMD+PTH: 2 opções)" if c.dual else ""),
                    c.category, str(c.terminals),
                    (f"{c.x:.2f} / {c.y:.2f}" if any(c.bbox) else "— (BOM)"),
                    " ".join(v for v in (c.footprint, c.value) if v)]
            for j, txt in enumerate(vals):
                self.tbl_comps.setItem(i, j, QTableWidgetItem(txt))

    # ------------------------------------------------------------- BOM --
    def load_bom(self):
        exts = " ".join(f"*{e}" for e in sorted(BOM_EXTENSIONS))
        path, _ = QFileDialog.getOpenFileName(self, "Carregar lista de materiais (BOM)", "",
                                              f"BOM ({exts});;Todos os arquivos (*)")
        if not path:
            return
        try:
            bom = parse_bom(path)
        except Exception as exc:   # arquivo fora do padrão: explica ao orçamentista
            QMessageBox.warning(self, "VRI360", f"Não foi possível ler a BOM:\n{exc}")
            return
        self.bom = bom
        self._bom_label()
        self._schedule()
        if any(ln.uncertain for ln in bom.lines if ln.tech in ("SMD", "PTH")):
            self.review_bom()

    def review_bom(self):
        if self.bom is None:
            return
        dlg = BomDialog(self.bom, self)
        rc = dlg.exec()
        while rc == BomDialog.STRUCT_CHANGED:          # trocou a estrutura do Protheus: reabre com as linhas novas
            self.bom = dlg.bom
            dlg = BomDialog(self.bom, self)
            rc = dlg.exec()
            if rc != BomDialog.STRUCT_CHANGED:
                self._bom_label()
                self._schedule()
        if rc:
            self.bom = dlg.result_bom()
            self._bom_label()
            self._schedule()

    def clear_bom(self):
        self.bom = None
        self._bom_label()
        self._schedule()

    def _bom_buttons(self):
        has = self.bom is not None and self.board is not None
        self.btn_bom_review.setEnabled(has)
        self.btn_bom_clear.setEnabled(has)
        self.chk_use_bom.setEnabled(has)
        if hasattr(self, "actions_by_name"):
            self._update_actions()
        if self.bom is None and self.chk_use_bom.isChecked():
            self.chk_use_bom.blockSignals(True)
            self.chk_use_bom.setChecked(False)
            self.chk_use_bom.blockSignals(False)

    def _bom_label(self):
        b = self.bom
        if b is None:
            self.lbl_bom.setText("Sem BOM: contagem pela geometria do Gerber + serigrafia.")
            self.lbl_bom.setStyleSheet("color:#555;")
        else:
            unsure = sum(1 for ln in b.lines if ln.uncertain and ln.tech in ("SMD", "PTH"))
            self.lbl_bom.setText(
                f"<b>{b.name}</b><br>SMD {b.count('SMD')} · PTH {b.count('PTH')} · mecânicos {b.count('MEC')}"
                f" · não montar {b.count('NAO')}"
                + (f"<br><span style='color:#8A5A00'>{unsure} item(ns) a revisar</span>" if unsure else ""))
            self.lbl_bom.setStyleSheet("color:#1d1d1f; background:#EEF0FA; padding:4px; border-radius:4px;")
        self._bom_buttons()

    def export_package_pdf(self):
        if self.result is None:
            QMessageBox.information(self, "VRI360", "Importe um projeto antes de exportar.")
            return
        name = self.project.project_name if self.project else "projeto"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar Desenho de Embalagem",
                                              str(Path.home() / f"{name}_Embalagem_VRI.pdf"), "PDF (*.pdf)")
        if not path:
            return
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        result, spec = self.result, self._pack_spec()

        def done(report):
            QMessageBox.information(self, "VRI360", f"Desenho de embalagem exportado:\n{report.path}")

        sug = self._pack_suggestion()
        ship = self.packaging_tab.plan
        self._submit(lambda: generate_package_pdf(path, result, spec, pack_suggestion=sug, shipping=ship), done, "Gerando desenho de embalagem…",
                     supersede=False)

    # ------------------------------------------------------ projetos / orçamentos --
    def _quote_name(self) -> str:
        if self.current_project is not None:
            return self.current_project.nome
        return self.project.project_name if self.project else ""

    def _who(self) -> str:
        """Quem salvou: usuário do login (quando ligado) ou o usuário do Windows."""
        if self.user is not None:
            return self.user.login
        import getpass
        try:
            return getpass.getuser()
        except Exception:      # noqa: BLE001
            return ""

    def _project_store(self):
        from core.projects import ProjectStore
        return ProjectStore()

    def open_start(self):
        from ui.start_dialog import StartDialog
        dlg = StartDialog(self.user, self._project_store(), self)
        if dlg.exec() and dlg.project is not None:
            self.open_project(dlg.project)

    def open_admin(self):
        from ui.admin_dialog import AdminDialog
        AdminDialog(self.user, parent=self).exec()

    def open_project(self, proj):
        """Abre um projeto: lote, parâmetros e preços manuais do último orçamento e os arquivos salvos."""
        store = self._project_store()
        self.current_project = proj
        self._remember_recent(proj)
        self._update_actions()
        self.spin_lot.setValue(max(1, int(proj.lote)))
        self.setWindowTitle(f"VRI360 {__version__} — {proj.empresa} · {proj.nome}")
        self.lbl_proj.setText(f"  Projeto: <b>{proj.empresa} · {proj.nome}</b> (lote {proj.lote})  ")
        last = store.last_quote(proj.id)
        if last is not None:
            params, manual = store.quote_state(last)
            self.pricing_tab.restore_state(params, manual, defer=True)   # preços manuais: para a BOM a carregar
            if params.get("_expedicao"):
                from core.shipping import ShippingParams
                self.packaging_tab.params = ShippingParams.from_dict(params["_expedicao"])
                self.packaging_tab._load_ui()
            self.spin_lot.setValue(max(1, int(last.lote)))
        files = store.inputs(proj.id)
        if files.get("gerber"):
            self._clean_after_load = True
            self.load_source(files["gerber"], bom_path=files.get("bom"), pnp_path=files.get("pnp"))
            msg = f"Projeto {proj.nome} aberto" + (f" — último orçamento de {last.data} ({last.usuario})."
                                                   if last else ".")
            self.statusBar().showMessage(msg, 10000)
        else:
            self.statusBar().showMessage(f"Projeto {proj.nome}: importe o Gerber, a BOM e o centroide "
                                         "(eles serão guardados no projeto ao salvar o orçamento).", 15000)
            self.open_import_dialog()
        self.pricing_tab.set_context(self.bom, self.result, self.spin_lot.value(), self._quote_name())

    def save_quote(self):
        """Salva o orçamento atual no projeto: arquivos de entrada, parâmetros, preços manuais, planilha e
        resumo. Sem projeto aberto, pede para escolher ou criar um."""
        if self.current_project is None:
            QMessageBox.information(self, "VRI360", "Escolha ou crie o projeto (cliente, contato, nome e "
                                    "lote) para salvar o orçamento.")
            self.open_start()
            if self.current_project is None:
                return
        from dataclasses import asdict
        from core.pricing import export_xlsx
        store = self._project_store()
        proj, pt = self.current_project, self.pricing_tab
        try:
            if self._src:
                store.store_inputs(proj.id, *self._src)
            write = None
            if pt.quote is not None:
                write = (lambda path: export_xlsx(path, pt.quote, pt.params, proj.nome))
            stamp_name = f"Orcamento_{proj.nome}_lote{self.spin_lot.value()}.xlsx".replace(" ", "_")
            params = asdict(pt.params)
            params["_expedicao"] = self.packaging_tab.params.to_dict()
            q = store.save_quote(proj.id, self._who(), self.spin_lot.value(),
                                 params, pt.manual, pt.summary(), write_xlsx=write, xlsx_name=stamp_name)
        except Exception as e:      # disco cheio, pasta da rede fora do ar...
            QMessageBox.warning(self, "VRI360", f"Não foi possível salvar o orçamento: {e}")
            return
        self.current_project = store.project(proj.id)
        self._dirty = False
        self._remember_recent(self.current_project)
        self.setWindowTitle(f"VRI360 {__version__} — {proj.empresa} · {proj.nome}")
        self.lbl_proj.setText(f"  Projeto: <b>{proj.empresa} · {proj.nome}</b> (lote {self.spin_lot.value()})  ")
        self.statusBar().showMessage(f"Orçamento salvo no projeto {proj.nome} ({q.data})"
                                     + ("" if pt.quote is not None else " — sem planilha: carregue a BOM na aba 7")
                                     + ".", 10000)

    # ------------------------------------------------- arquivo: novo/fechar --
    def _has_work(self) -> bool:
        return self.result is not None or self.current_project is not None

    def _unsaved(self) -> bool:
        return self.result is not None and getattr(self, "_dirty", False)

    def _ask_save(self) -> bool:
        """Pergunta se salva o orçamento atual. False = o usuário cancelou."""
        if not self._unsaved():
            return True
        r = QMessageBox.question(self, "VRI360", "Salvar o orçamento atual antes de fechar?",
                                 QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Save)
        if r == QMessageBox.Cancel:
            return False
        if r == QMessageBox.Save:
            self.save_quote()
        return True

    def _fresh_window(self) -> "MainWindow":
        """Troca esta janela por uma nova, vazia, na mesma posição (o jeito mais seguro de zerar tudo)."""
        win = MainWindow(self.user)
        win.setGeometry(self.geometry())
        if self.isMaximized():
            win.showMaximized()
        else:
            win.show()
        app = QApplication.instance()
        app._vri_main = win                   # mantém a nova janela viva
        self._skip_close_question = True
        self.close()
        return win

    def new_quote(self):
        """Arquivo › Novo orçamento: fecha o atual (perguntando se salva) e abre a importação."""
        if not self._ask_save():
            return
        win = self._fresh_window() if self._has_work() else self
        QTimer.singleShot(0, win.open_import_dialog)

    def close_project(self):
        if self._ask_save():
            self._fresh_window()

    def save_quote_as(self):
        """Salva o orçamento atual em outro projeto (ou cliente novo)."""
        keep = self.current_project
        self.current_project = None
        self.save_quote()
        if self.current_project is None:      # cancelou
            self.current_project = keep

    def _remember_recent(self, proj):
        from PySide6.QtCore import QSettings
        s = QSettings("VRI", "VRI360")
        ids = [int(i) for i in (s.value("recentes") or []) if str(i).isdigit()]
        ids = [proj.id] + [i for i in ids if i != proj.id]
        s.setValue("recentes", [str(i) for i in ids[:8]])

    def _fill_recent(self):
        from PySide6.QtCore import QSettings
        self.menu_recent.clear()
        ids = [int(i) for i in (QSettings("VRI", "VRI360").value("recentes") or []) if str(i).isdigit()]
        store = self._project_store()
        n = 0
        for pid in ids:
            proj = store.project(pid)
            if proj is None:
                continue
            n += 1
            a = self.menu_recent.addAction(f"&{n}  {proj.empresa} · {proj.nome}")
            a.triggered.connect(lambda _=False, p=proj: self._open_recent(p))
        if not n:
            a = self.menu_recent.addAction("(nenhum)")
            a.setEnabled(False)

    def _open_recent(self, proj):
        if self.current_project is not None and self.current_project.id == proj.id:
            return
        if not self._ask_save():
            return
        win = self._fresh_window() if self._has_work() else self
        win.open_project(proj)

    def open_data_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from core.datastore import CONFIG_DIR
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(CONFIG_DIR)))

    def open_error_log(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        from core.crashlog import LOG as log
        if not log.exists():
            QMessageBox.information(self, "VRI360", "Nenhum erro registrado até agora.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log)))

    def closeEvent(self, event):
        if not getattr(self, "_skip_close_question", False) and self._unsaved():
            if not self._ask_save():
                event.ignore()
                return
        self.pool.waitForDone(5000)
        if self.project:
            self.project.cleanup()
        super().closeEvent(event)
