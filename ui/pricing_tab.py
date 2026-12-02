"""Aba 7 · Preços: orçamento de materiais pela BOM com os distribuidores (Mouser, DigiKey, Octopart, LCSC),
estoque da VRI no TOTVS Protheus, PCB com preço manual e custo posto no Brasil por origem
(EUA pela empresa na Flórida, China direto ou via EUA).

Fica separada das demais abas: só lê a BOM, o lote e os tempos já calculados."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
                               QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from core.erp import (StockIndex, allocate_stock, load_erp_config, load_stock_db, load_stock_sheet,
                      save_erp_config)
from core.taxes import ICMS_DEST, import_taxes
from core.lifecycle import COLOR as LC_COLOR, LABEL as LC_LABEL
from core.pricing import (ORIGIN_CN, ORIGIN_LABEL, PROVIDERS, ApiError, Credentials, PriceCache, QuoteParams,
                          QuoteResult, bom_part_numbers, build_quote, export_xlsx, fetch_for_bom, load_credentials,
                          load_quote_params, need_qty, save_credentials, save_quote_params)

BRAND = "#000099"

SIGNUP = {
    "Mouser": "https://www.mouser.com/api-search/",
    "DigiKey": "https://developer.digikey.com/",
    "Octopart": "https://nexar.com/api",
    "LCSC": "https://www.lcsc.com/agent",
    "PCBWay": "https://www.pcbway.com/api_cooperation.html",
    "JLCPCB": "https://api.jlcpcb.com/",
}


def brl(v: float) -> str:
    return ("R$ " + f"{v:,.2f}").replace(",", "X").replace(".", ",").replace("X", ".")


def usd(v: float) -> str:
    return "US$ " + f"{v:,.2f}"


class _Sig(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)


class _Job(QRunnable):
    """Tarefa em segundo plano. A tarefa e o objeto de sinais ficam referenciados até a resposta ser
    entregue na tela: sem isso o Python podia apagar o objeto de sinais enquanto a consulta (lenta,
    na internet) ainda rodava, e o aviso de "terminou" ia para um objeto destruído — no Windows o
    programa fechava sem mensagem (ex.: botão "Testar" dos logins)."""
    _live: set = set()

    def __init__(self, fn):
        super().__init__()
        self.setAutoDelete(False)
        self.fn, self.sig = fn, _Sig()
        _Job._live.add(self)
        self.sig.done.connect(self._release)
        self.sig.failed.connect(self._release)

    def _release(self, *_):
        QTimer.singleShot(2000, lambda j=self: _Job._live.discard(j))

    def run(self):
        try:
            self.sig.done.emit(self.fn(self.sig.progress.emit))
        except BaseException as e:   # mostra o erro na aba em vez de fechar o programa
            from core.pcb_quote import PcbApiError
            if not isinstance(e, (ApiError, PcbApiError)):     # recusa do distribuidor não é erro do programa
                from core.crashlog import log_exception
                log_exception(e)
            self.sig.failed.emit(f"{type(e).__name__}: {e}")


def _dspin(lo, hi, dec, suffix="", step=1.0):
    w = QDoubleSpinBox(minimum=lo, maximum=hi, decimals=dec, singleStep=step)
    w.setMaximumWidth(170)
    if suffix:
        w.setSuffix(suffix)
    w.setKeyboardTracking(False)
    return w


class PricingTab(QWidget):
    stock_changed = Signal()          # cadastro/estoque carregado ou limpo (sugestão de embalagem)
    heights_updated = Signal()        # alturas de componentes informadas pelos distribuidores
    params_changed = Signal()         # parâmetros da aba mudaram (processos adicionais na aba 6 / PDF)
    COLS = ["Designadores", "Qtd/placa", "Tecn.", "Part number", "Descrição", "Necessário", "Código VRI",
            "Correspondência", "Saldo VRI", "Usar estoque", "Comprar (falta)", "Origem", "Distribuidor", "Estoque distrib.",
            "Unit. US$", "Total lote US$", "Prazo", "Situação", "Ciclo de vida", "Preço manual US$"]
    C_MAN = 19

    def __init__(self, parent=None):
        super().__init__(parent)
        self.creds = load_credentials()
        self.params = load_quote_params()
        self.bom = None
        self.times = None
        self.board_mm = None
        self.layers = 2
        self.smd_sides = 1
        self.lot = 100
        self.project = ""
        self.offers: dict = {}
        self.manual: dict[int, float] = {}
        self._pending_manual: dict | None = None
        self.quote: QuoteResult | None = None
        self.fetch_warns: list[str] = []
        self.erp_cfg = load_erp_config()
        self.stock_index: StockIndex | None = None
        self.stock_src = ""
        self.stock_warns: list[str] = []
        self.alloc: dict = {}
        self._pool = QThreadPool.globalInstance()
        self._busy = False
        self._debounce = QTimer(self, singleShot=True, interval=250)
        self._debounce.timeout.connect(self._params_changed)
        self._build()
        self._load_params_into_ui()
        self._refresh_login_status()
        self.recompute()
        if self.erp_cfg.last_sheet and Path(self.erp_cfg.last_sheet).is_file():
            QTimer.singleShot(0, lambda: self._load_sheet(self.erp_cfg.last_sheet))     # recarrega o último cadastro

    # ------------------------------------------------------------------ UI --
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        outer.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        title = QLabel("Orçamento de Materiais — BOM + distribuidores (compra pelos EUA e China)")
        title.setStyleSheet(f"font-size:18px; font-weight:bold; color:{BRAND};")
        lay.addWidget(title)
        self.lbl_ctx = QLabel()
        self.lbl_ctx.setStyleSheet("color:#555;")
        lay.addWidget(self.lbl_ctx)

        top = QHBoxLayout()
        lay.addLayout(top)
        mid = QHBoxLayout()
        # --- logins
        g = QGroupBox("Contas dos distribuidores (cada login a mais = mais ofertas e preços)")
        gl = QGridLayout(g)
        gl.setColumnStretch(5, 1)
        self.ed = {}
        rows = [("Mouser", [("mouser_api_key", "Chave da Search API")]),
                ("DigiKey", [("digikey_client_id", "Client ID"), ("digikey_client_secret", "Client Secret")]),
                ("Octopart", [("nexar_client_id", "Client ID (Nexar)"), ("nexar_client_secret", "Client Secret")]),
                ("LCSC", [("lcsc_api_key", "API key (parceiro LCSC)"), ("lcsc_api_secret", "API secret")]),
                ("PCBWay", [("pcbway_api_key", "api-key (parceiro PCBWay)")]),
                ("JLCPCB", [("jlcpcb_app_id", "App ID"), ("jlcpcb_access_key", "Access key"),
                            ("jlcpcb_secret_key", "Secret key")])]
        r = 0
        self.lbl_status = {}
        for prov, flds in rows:
            name = QLabel("<b>%s</b>" % {"Octopart": "Octopart / Nexar", "LCSC": "LCSC (China)",
                                         "PCBWay": "PCBWay (PCB)", "JLCPCB": "JLCPCB (PCB)"}.get(prov, prov))
            gl.addWidget(name, r, 0)
            for k, (key, ph) in enumerate(flds):
                e = QLineEdit(getattr(self.creds, key))
                e.setPlaceholderText(ph)
                e.setMaximumWidth(300)
                e.setEchoMode(QLineEdit.PasswordEchoOnEdit if "secret" in key or "key" in key else QLineEdit.Normal)
                self.ed[key] = e
                gl.addWidget(e, r, 1 + k)
            if len(flds) == 1:
                gl.addWidget(QLabel(""), r, 2)
            b = QPushButton("Testar")
            b.clicked.connect(lambda _c=False, p=prov: self.test_login(p))
            gl.addWidget(b, r, max(3, 1 + len(flds)))
            st = QLabel()
            st.setWordWrap(True)
            self.lbl_status[prov] = st
            link = QLabel(f'<a href="{SIGNUP[prov]}">como obter</a>')
            link.setOpenExternalLinks(True)
            gl.addWidget(link, r, max(4, 2 + len(flds)))
            gl.addWidget(st, r + 1, 1, 1, 4)
            r += 2
        av = QLabel("<b>Avnet</b>: os preços da Avnet chegam pela Octopart. A conexão direta exige liberação da conta "
                    "no portal apiportal.avnet.com; com a documentação liberada, ela é adicionada aqui.")
        av.setWordWrap(True)
        av.setStyleSheet("color:#555;")
        gl.addWidget(av, r, 0, 1, 5)
        bsave = QPushButton("Salvar logins")
        bsave.clicked.connect(self.save_logins)
        gl.addWidget(bsave, r + 1, 3, 1, 2)
        note = QLabel("Os logins ficam só neste computador (pasta do usuário, ~/.vri_gerberquote).")
        note.setStyleSheet("color:#888; font-size:10px;")
        gl.addWidget(note, r + 1, 0, 1, 3)
        top.addWidget(g, 1)
        lay.addLayout(mid)
        self._g6_holder = QVBoxLayout()
        lay.addLayout(self._g6_holder)

        # --- custo posto no Brasil
        g2 = QGroupBox("Compra e importação (EUA → Brasil)")
        f2 = QFormLayout(g2)
        self.sp = {}

        def add(form, key, label, w, tip=""):
            self.sp[key] = w
            if tip:
                w.setToolTip(tip)
            form.addRow(label, w)
            if isinstance(w, QDoubleSpinBox):
                w.valueChanged.connect(lambda *_: self._debounce.start())
            elif isinstance(w, QCheckBox):
                w.toggled.connect(lambda *_: self._debounce.start())
            elif isinstance(w, QComboBox):
                w.currentIndexChanged.connect(lambda *_: self._debounce.start())
            elif isinstance(w, QLineEdit):
                w.editingFinished.connect(self._debounce.start)

        dep = QComboBox()
        dep.setMaximumWidth(260)
        for t in ("a definir com o agente", "Orlando (MCO)", "Miami (MIA)", "Marítimo - Port Everglades/Miami"):
            dep.addItem(t, t)
        add(f2, "us_departure", "Saída dos EUA:", dep,
            "Miami (MIA) é o principal aeroporto de carga dos EUA para a América Latina, com voos de carga\n"
            "diretos para Guarulhos e Viracopos; de Orlando (MCO) há voos diretos para Viracopos (Azul),\n"
            "com carga no porão. Confirme com o agente de carga qual sai mais barato/rápido para o kit.")
        arr = QComboBox()
        arr.setMaximumWidth(260)
        for t in ("Viracopos (VCP)", "Guarulhos (GRU)", "Galeão (GIG)", "Santos (marítimo)"):
            arr.addItem(t, t)
        add(f2, "br_arrival", "Chegada no Brasil:", arr)
        add(f2, "usd_brl", "Câmbio (R$ por US$):", _dspin(0.01, 100, 4, step=0.05))
        add(f2, "freight_usd_lot", "Frete do kit (US$ / lote):", _dspin(0, 1e7, 2, step=10))
        add(f2, "insurance_pct", "Seguro (% de mercadoria + frete):", _dspin(0, 100, 2, " %", 0.1))
        add(f2, "import_taxes_pct", "Impostos (% único, se não detalhar):", _dspin(0, 500, 2, " % s/ CIF", 1),
            "Usado só com 'Detalhar tributos da importação' desmarcado.")
        add(f2, "fixed_brl_lot", "Despachante / armazenagem (R$ / lote):", _dspin(0, 1e7, 2, step=50))
        add(f2, "dom_freight_brl_lot", "Frete aeroporto → fábrica (R$ / lote):", _dspin(0, 1e7, 2, step=50),
            "Do aeroporto de chegada até a VRI em Campo Mourão/PR.")
        add(f2, "attrition_smd_pct", "Perda SMD:", _dspin(0, 100, 1, " %", 0.5))
        add(f2, "attrition_pth_pct", "Perda PTH:", _dspin(0, 100, 1, " %", 0.5))
        add(f2, "europe_last", "", QCheckBox("Distribuidores da Europa só em último caso"))
        add(f2, "authorized_only", "", QCheckBox("Só distribuidores autorizados (Octopart)"))
        add(f2, "eur_usd", "Euro → US$ (ofertas da Europa):", _dspin(0.1, 5, 4, step=0.01))
        col_imp = QVBoxLayout()
        col_imp.addWidget(g2)
        mid.addLayout(col_imp, 1)

        # --- China
        g4 = QGroupBox("Importação da China (LCSC)")
        f4 = QFormLayout(g4)
        add(f4, "use_china", "", QCheckBox("Considerar ofertas da China"))
        add(f4, "cn_via_miami", "", QCheckBox("Enviar para a Flórida e seguir no kit dos EUA"),
            "Desmarcado: remessa China → Brasil (DHL/FedEx) com impostos e despesas próprios.\n"
            "Marcado: China → Flórida; a mercadoria entra no kit dos EUA e segue a rota/impostos dos EUA.")
        add(f4, "cn_freight_usd_lot", "Frete da remessa (US$ / lote):", _dspin(0, 1e7, 2, step=10))
        add(f4, "cn_insurance_pct", "Seguro:", _dspin(0, 100, 2, " %", 0.1))
        add(f4, "cn_import_taxes_pct", "Impostos (% único, se não detalhar):", _dspin(0, 500, 2, " % s/ CIF", 1),
            "Carga sobre o CIF da remessa da China (II, IPI, PIS/COFINS, ICMS...). Pode ser diferente da dos EUA "
            "conforme NCM, regime e acordos.")
        add(f4, "cn_fixed_brl_lot", "Despachante / liberação (R$ / lote):", _dspin(0, 1e7, 2, step=50))
        nt = QLabel("O item vai para a China só se o custo POSTO for menor; e a remessa só é aberta se a "
                    "economia total pagar o frete e as despesas dela.")
        nt.setWordWrap(True)
        nt.setStyleSheet("color:#555; font-size:10px;")
        f4.addRow(nt)
        col_imp.addWidget(g4)

        # --- tributos da importação (detalhados)
        g7 = QGroupBox("Tributos da importação — VRI Campo Mourão/PR")
        f7 = QFormLayout(g7)
        add(f7, "import_tax_detail", "", QCheckBox("Detalhar tributos da importação (custo líquido de créditos)"))
        add(f7, "imp_ii_pct", "II médio da BOM:", _dspin(0, 100, 2, " %", 0.5),
            "Imposto de Importação pela NCM de cada item (TEC). Use a média ponderada da BOM; confirme com o despachante.")
        add(f7, "imp_ipi_pct", "IPI na importação:", _dspin(0, 100, 2, " %", 0.5))
        add(f7, "imp_pis_pct", "PIS-Importação:", _dspin(0, 100, 2, " %", 0.05))
        add(f7, "imp_cofins_pct", "COFINS-Importação:", _dspin(0, 100, 2, " %", 0.05))
        add(f7, "imp_icms_pct", "ICMS-importação (PR):", _dspin(0, 100, 2, " %", 0.5), "Calculado 'por dentro'.")
        add(f7, "credit_ipi", "", QCheckBox("IPI da importação vira crédito (estabelecimento industrial)"))
        add(f7, "credit_pis_cofins", "", QCheckBox("PIS/COFINS-Imp. viram crédito (Lucro Real)"))
        add(f7, "credit_icms", "", QCheckBox("ICMS da importação vira crédito"))
        self.lbl_imp = QLabel()
        self.lbl_imp.setWordWrap(True)
        self.lbl_imp.setStyleSheet("color:#1B3A7A; font-size:11px;")
        f7.addRow(self.lbl_imp)
        col_imp.addWidget(g7)

        # --- PCB e montagem
        g3 = QGroupBox("PCB nua e stencil — cotados com fornecedor, repassados SEM margem")
        f3 = QFormLayout(g3)
        add(f3, "pcb_unit_price", "PCB nua — preço por placa:", _dspin(0, 1e6, 4, step=0.5),
            "Placa de circuito impresso sem componentes, cotada com fornecedor nacional ou estrangeiro.")
        cur = QComboBox()
        cur.setMaximumWidth(260)
        cur.addItem("R$ (cotada no Brasil)", "BRL")
        cur.addItem("US$ (exterior, entra no kit/importação)", "USD")
        add(f3, "pcb_currency", "Moeda da PCB:", cur)
        add(f3, "pcb_nre", "Setup do fabricante da PCB (se cobrar):", _dspin(0, 1e7, 2, step=10))
        sup = QLineEdit()
        sup.setMaximumWidth(260)
        add(f3, "pcb_supplier", "Fornecedor da PCB:", sup)
        rt = QComboBox()
        rt.setMaximumWidth(300)
        rt.addItem("Remessa própria do fabricante (courier)", "direto")
        rt.addItem("Segue no kit dos EUA", "kit")
        add(f3, "pcb_route", "PCB importada — rota:", rt,
            "Remessa própria: frete, seguro, II/IPI pela NCM da PCB (8534) e despesas próprios.\n"
            "Kit: a PCB entra no kit da Flórida e rateia frete e tributos do kit.")
        add(f3, "pcb_freight_usd_lot", "Frete da PCB (US$ / lote):", _dspin(0, 1e6, 2, step=10),
            "Preenchido pela cotação do fabricante (frete expresso).")
        add(f3, "pcb_insurance_pct", "Seguro da PCB:", _dspin(0, 100, 2, " %", 0.1))
        add(f3, "pcb_fixed_brl_lot", "Despesas da remessa da PCB (R$):", _dspin(0, 1e7, 2, step=50),
            "Desembaraço do courier, armazenagem, taxa de serviço.")
        ncmp = QLineEdit()
        ncmp.setMaximumWidth(120)
        ncmp.setPlaceholderText("auto (layers)")
        add(f3, "pcb_ncm", "NCM da PCB:", ncmp, "Vazio = 8534.00.13 (1 layer), 8534.00.33 (2) ou 8534.00.51 (4+).")
        add(f3, "pcb_ii_pct", "II da PCB:", _dspin(0, 100, 2, " %", 0.1), "TEC aplicada: 9,6 % (8534, LEBIT/BK).")
        add(f3, "pcb_ipi_pct", "IPI da PCB (importação):", _dspin(0, 100, 2, " %", 0.5), "TIPI: 6,5 %.")
        hb = QHBoxLayout()
        self.cb_finish = QComboBox()
        from core.pcb_quote import COLORS, FINISHES
        for t in FINISHES:
            self.cb_finish.addItem(t, t)
        self.cb_mask = QComboBox()
        for t in COLORS:
            self.cb_mask.addItem(t, t)
        self.sp_thick = _dspin(0.4, 3.2, 1, " mm", 0.2)
        self.sp_thick.setValue(1.6)
        for w in (self.cb_finish, self.cb_mask, self.sp_thick):
            hb.addWidget(w)
        f3.addRow("Acabamento / máscara / espessura:", hb)
        self.btn_pcb = QPushButton("Cotar PCB nos fabricantes (JLCPCB / PCBWay)")
        self.btn_pcb.setStyleSheet("background:#000099; color:white; padding:4px;")
        self.btn_pcb.clicked.connect(self.quote_pcb_online)
        f3.addRow(self.btn_pcb)
        self.lbl_pcb = QLabel()
        self.lbl_pcb.setWordWrap(True)
        self.lbl_pcb.setTextFormat(Qt.RichText)
        self.lbl_pcb.setStyleSheet("color:#1B3A7A; font-size:11px;")
        f3.addRow(self.lbl_pcb)
        add(f3, "stencil_charge", "", QCheckBox("Cobrar stencil neste pedido (1º pedido)"),
            "O stencil é ferramenta: cobrado uma vez. Nos pedidos seguintes ele já existe — desmarque.")
        add(f3, "stencil_price_brl", "Stencil — preço de cada (R$):", _dspin(0, 1e6, 2, step=50))
        add(f3, "stencil_qty", "Quantidade de stencils:", _dspin(0, 10, 0, step=1),
            "0 = automático: 1 por lado com SMD.")
        mid.addWidget(g3, 1)

        g8 = QGroupBox("Montagem e formação do preço de venda (MCL)")
        f3 = QFormLayout(g8)
        add(f3, "rate_smd_brl_h", "Custo-hora SMD (R$/h):", _dspin(0, 1e5, 2, step=10),
            "Use 0 para orçar só materiais. Os tempos vêm da aba 6 (máquina selecionada).")
        add(f3, "rate_pth_brl_h", "Custo-hora PTH (R$/h):", _dspin(0, 1e5, 2, step=10))
        add(f3, "other_brl_board", "Outros por placa (R$):", _dspin(0, 1e6, 2, step=1),
            "Embalagem, gravação de firmware... (teste, coating, burn-in e run-in têm campos próprios)")
        reg = QComboBox()
        for t in ("Lucro Real", "Lucro Presumido"):
            reg.addItem(t, t)
        add(f3, "regime", "Regime tributário da VRI:", reg)
        yr = QComboBox()
        yr.addItem("2026 — PIS/COFINS + IPI + ICMS", "2026")
        yr.addItem("2027 — CBS + IBS + ICMS (IPI zero)", "2027")
        add(f3, "sale_year", "Faturamento em:", yr,
            "Reforma tributária: em 2027 PIS/COFINS acabam e entra a CBS; o IPI vai a zero (fora da ZFM).")
        dest = QComboBox()
        dest.setMaximumWidth(300)
        for k in ICMS_DEST:
            dest.addItem(k, k)
        add(f3, "sale_dest", "Destino (ICMS na saída do PR):", dest)
        dest.currentIndexChanged.connect(self._dest_changed)
        add(f3, "sale_icms_pct", "ICMS na venda:", _dspin(0, 100, 2, " %", 0.5))
        add(f3, "sale_pis_pct", "PIS (Lucro Real):", _dspin(0, 100, 2, " %", 0.05))
        add(f3, "sale_cofins_pct", "COFINS (Lucro Real):", _dspin(0, 100, 2, " %", 0.05))
        ncm = QLineEdit()
        ncm.setMaximumWidth(120)
        ncm.setPlaceholderText("ex.: 8538.90.90")
        add(f3, "product_ncm", "NCM do produto (placa montada):", ncm,
            "Classificação fiscal do produto vendido. Define o IPI da nota pela TIPI (tabela de referência;\n"
            "confirme com a contabilidade). NCMs próprios: ~/.vri_gerberquote/ncm.json.")
        ncm.editingFinished.connect(self._ncm_changed)
        self.lbl_ncm = QLabel()
        self.lbl_ncm.setWordWrap(True)
        self.lbl_ncm.setStyleSheet("color:#1B3A7A; font-size:11px;")
        f3.addRow(self.lbl_ncm)
        add(f3, "sale_ipi_pct", "IPI na venda (NCM do produto):", _dspin(0, 100, 2, " %", 0.5), "Por fora (soma na nota).")
        add(f3, "sale_cbs_pct", "CBS (2027):", _dspin(0, 100, 2, " %", 0.1),
            "Referência do TCU 11,3 % − 0,1 p.p.; o Senado fixa a alíquota até 15/12/2026. Por fora.")
        add(f3, "sale_ibs_pct", "IBS (2027):", _dspin(0, 100, 2, " %", 0.05))
        add(f3, "presumido_irpj_csll_pct", "IRPJ+CSLL (só Lucro Presumido):", _dspin(0, 100, 2, " %", 0.1))
        add(f3, "commission_pct", "Comissão de venda:", _dspin(0, 100, 2, " %", 0.5))
        add(f3, "fixed_exp_pct", "Despesas fixas / administrativas:", _dspin(0, 100, 2, " %", 0.5))
        add(f3, "financial_pct", "Despesas financeiras (prazo):", _dspin(0, 100, 2, " %", 0.5))
        add(f3, "mcl_pct", "MCL — margem de contribuição líquida:", _dspin(0, 90, 2, " %", 0.5))
        add(f3, "sale_freight_brl_lot", "Frete de entrega ao cliente (R$ / lote):", _dspin(0, 1e7, 2, step=50))
        add(f3, "sale_freight_cif", "", QCheckBox("Frete por conta da VRI (CIF) — entra no preço"))
        mid.addWidget(g8, 1)

        # --- processos adicionais: conformal coating, teste, burn-in, run-in (tempos manuais)
        g6 = QGroupBox("Processos adicionais — conformal coating, teste, burn-in e run-in (tempos informados)")
        g6l = QHBoxLayout(g6)
        gc = QGroupBox("Conformal coating (verniz)")
        fc = QFormLayout(gc)
        chk = QCheckBox("Aplicar conformal coating")
        add(fc, "coat_enabled", "", chk)
        info = QLabel("Verniz Dowsil 1-2577 Low VOC (15 kg) · pistola 3M 16587<br>"
                      "<span style='color:#666'>fórmula da planilha de custo de coating da VRI</span>")
        info.setTextFormat(Qt.RichText)
        fc.addRow(info)
        add(fc, "coat_solids", "Sólidos do verniz (datasheet):", _dspin(0.01, 1, 3, step=0.01),
            "Fração de sólidos do datasheet (0,30 = 30 %). Planilha: célula B9.")
        add(fc, "coat_price_l_usd", "Verniz (US$/litro):", _dspin(0, 1e5, 2, step=1), "Planilha: B10.")
        add(fc, "coat_solvent_l_usd", "Solvente/thinner (US$/litro):", _dspin(0, 1e5, 2, step=0.5), "Planilha: B11.")
        add(fc, "coat_ratio", "Razão verniz : solvente:", _dspin(0, 100, 2, step=0.5),
            "2 partes de verniz para 1 de thinner = 2; 1,5 para 1 = 1,5. Planilha: B12.")
        add(fc, "coat_mils", "Espessura (mils):", _dspin(0, 100, 1, step=3),
            "3 mils por mão de verniz (1 mil = 0,0254 mm); já contempla os dois lados. Planilha: B23.")
        add(fc, "coat_solids_applied", "Sólidos aplicados:", _dspin(0.01, 1, 3, step=0.01),
            "Porcentagem de sólidos aplicados do revestimento (forma decimal). Planilha: B24.")
        add(fc, "coat_min_board", "Tempo por placa:", _dspin(0, 1e4, 2, " min", 0.5),
            "Mascaramento, aplicação com a pistola, retirada da máscara e inspeção UV.")
        add(fc, "coat_setup_min", "Setup por lote:", _dspin(0, 1e5, 1, " min", 5),
            "Mistura, preparo e limpeza da pistola.")
        add(fc, "coat_rate_brl_h", "Custo-hora (R$/h):", _dspin(0, 1e5, 2, step=10))
        self.lbl_coat = QLabel()
        self.lbl_coat.setTextFormat(Qt.RichText)
        self.lbl_coat.setWordWrap(True)
        self.lbl_coat.setStyleSheet("color:#1B3A7A; font-size:11px;")
        fc.addRow(self.lbl_coat)
        g6l.addWidget(gc, 2)
        gt = QGroupBox("Teste")
        ft = QFormLayout(gt)
        add(ft, "test_enabled", "", QCheckBox("Fazer teste"))
        add(ft, "test_min_board", "Tempo por placa:", _dspin(0, 1e5, 2, " min", 0.5))
        add(ft, "test_setup_min", "Setup por lote:", _dspin(0, 1e5, 1, " min", 5),
            "Montagem da jiga, programa, primeira peça.")
        add(ft, "test_rate_brl_h", "Custo-hora (R$/h):", _dspin(0, 1e5, 2, step=10))
        g6l.addWidget(gt, 1)
        for key, title, where in (("burnin", "Burn-in", "câmara"), ("runin", "Run-in", "rack/bancada")):
            gb = QGroupBox(title)
            fb = QFormLayout(gb)
            add(fb, f"{key}_enabled", "", QCheckBox(f"Fazer {title.lower()}"))
            add(fb, f"{key}_h_cycle", "Horas por ciclo:", _dspin(0, 1e4, 2, " h", 1))
            add(fb, f"{key}_boards_cycle", "Placas por ciclo:", _dspin(1, 1e5, 0, step=1),
                f"Quantas placas entram juntas na {where}.")
            add(fb, f"{key}_rate_brl_h", "Custo-hora (R$/h):", _dspin(0, 1e5, 2, step=10),
                f"Custo da hora de {where} (energia, ocupação, operador).")
            g6l.addWidget(gb, 1)

        self._g6_holder.addWidget(g6)

        # --- estoque VRI (TOTVS Protheus)
        g5 = QGroupBox("Estoque VRI — TOTVS Protheus (abate do que precisa comprar)")
        g5l = QGridLayout(g5)
        g5l.setColumnStretch(6, 1)
        b_sheet = QPushButton("Importar planilha (estoque ou cadastro)…")
        b_sheet.setToolTip("Qualquer planilha (xlsx, xls ou csv, qualquer nome) com o código VRI (Produto, B1_COD,\n"
                           "Código) e os part numbers (Texto Engenharia, Referência 1/2/3, Part Number) ou a\n"
                           "descrição. Com saldo (B2_QATU, Saldo Atual...) abate do que comprar; sem saldo serve\n"
                           "de cadastro e só mostra os códigos equivalentes.")
        b_sheet.clicked.connect(self.import_stock_sheet)
        b_db = QPushButton("Ler direto do banco (ODBC)")
        b_db.clicked.connect(self.load_stock_from_db)
        b_clr = QPushButton("Limpar")
        b_clr.clicked.connect(self.clear_stock)
        g5l.addWidget(b_sheet, 0, 0, 1, 2)
        g5l.addWidget(b_db, 0, 2, 1, 2)
        g5l.addWidget(b_clr, 0, 4)
        self.lbl_stock = QLabel("Sem estoque carregado.")
        self.lbl_stock.setWordWrap(True)
        g5l.addWidget(self.lbl_stock, 0, 5, 1, 2)
        self.erp_ed = {}

        def erp_field(row, col, key, label, ph, width=200, secret=False, src="cfg"):
            g5l.addWidget(QLabel(label), row, col)
            e = QLineEdit(str(getattr(self.erp_cfg if src == "cfg" else self.creds, key)))
            e.setPlaceholderText(ph)
            e.setMaximumWidth(width)
            if secret:
                e.setEchoMode(QLineEdit.Password)
            e.editingFinished.connect(self._erp_cfg_changed)
            self.erp_ed[key] = (e, src)
            g5l.addWidget(e, row, col + 1)

        erp_field(1, 0, "erp_conn", "Conexão ODBC:", "DRIVER={ODBC Driver 17 for SQL Server};SERVER=srv;DATABASE=P12",
                  420, src="cred")
        erp_field(1, 2, "erp_user", "Usuário:", "somente leitura", 140, src="cred")
        erp_field(1, 4, "erp_password", "Senha:", "", 140, secret=True, src="cred")
        erp_field(2, 0, "company", "Empresa (sufixo):", "010", 70)
        erp_field(2, 2, "branch", "Filial (B2_FILIAL):", "vazio = todas", 140)
        erp_field(2, 4, "warehouses", "Armazéns:", "01,02 (vazio = todos)", 140)
        erp_field(3, 0, "pn_field", "Campo do part number no SB1:", "ex.: B1_XPARTNU (vazio = descrição + SA5)", 300)
        self.chk_sim = QCheckBox("Aceitar similar compatível (passivos: mesmo encapsulamento e valor)")
        self.chk_sim.setChecked(self.erp_cfg.allow_similar)
        self.chk_sim.toggled.connect(self._erp_cfg_changed)
        self.chk_ded = QCheckBox("Abater similar do que comprar (marcado 'confirmar com a engenharia')")
        self.chk_ded.setChecked(self.erp_cfg.deduct_similar)
        self.chk_ded.toggled.connect(self._erp_cfg_changed)
        g5l.addWidget(self.chk_sim, 3, 2, 1, 3)
        g5l.addWidget(self.chk_ded, 4, 2, 1, 3)
        rule = QLabel("Ordem: 1) mesmo part number; 2) mesmo PN com outra embalagem (rolo, tubo, corte, sem chumbo); "
                      "3) similar — só passivos, mecanicamente compatível (mesmo encapsulamento/passo), mesmo valor "
                      "(Ω, F, H), tensão/potência/corrente igual ou maior, tolerância e dielétrico iguais ou melhores. "
                      "CIs e semicondutores só pelo part number.")
        rule.setWordWrap(True)
        rule.setStyleSheet("color:#555; font-size:10px;")
        g5l.addWidget(rule, 5, 0, 1, 7)
        lay.addWidget(g5)

        # --- ações
        act = QHBoxLayout()
        self.btn_fetch = QPushButton("🔎  Buscar preços nos distribuidores")
        self.btn_fetch.setObjectName("primary")
        self.btn_fetch.clicked.connect(lambda: self.fetch(False))
        self.btn_refresh = QPushButton("↻ Atualizar (ignorar cache de 24 h)")
        self.btn_refresh.clicked.connect(lambda: self.fetch(True))
        self.btn_xlsx = QPushButton("Exportar orçamento")
        self.btn_xlsx.clicked.connect(self.export)
        self.lbl_prog = QLabel()
        self.lbl_prog.setStyleSheet("color:#555;")
        act.addWidget(self.btn_fetch)
        act.addWidget(self.btn_refresh)
        act.addWidget(self.btn_xlsx)
        act.addWidget(self.lbl_prog, 1)
        lay.addLayout(act)

        # --- tabela
        self.tbl = QTableWidget(0, len(self.COLS))
        self.tbl.setHorizontalHeaderLabels(self.COLS)
        self.tbl.verticalHeader().hide()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl.setMinimumHeight(380)
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        for c, w in enumerate((120, 58, 48, 130, 200, 70, 90, 150, 66, 70, 62, 110, 90, 80, 66, 86, 70, 150, 100)):
            self.tbl.setColumnWidth(c, w)
        hh.setStretchLastSection(True)
        self.tbl.itemChanged.connect(self._manual_edited)
        lay.addWidget(self.tbl, 1)

        # --- totais
        bottom = QHBoxLayout()
        self.lbl_tot = QLabel()
        self.lbl_tot.setTextFormat(Qt.RichText)
        self.lbl_tot.setStyleSheet("background:#EEF0FA; padding:8px; border-radius:6px;")
        self.lbl_warn = QLabel()
        self.lbl_warn.setWordWrap(True)
        self.lbl_warn.setStyleSheet("color:#8A5A00;")
        bottom.addWidget(self.lbl_tot, 3)
        bottom.addWidget(self.lbl_warn, 2)
        lay.addLayout(bottom)

    def _load_params_into_ui(self):
        p = self.params
        for k, w in self.sp.items():
            w.blockSignals(True)
            v = getattr(p, k)
            if isinstance(w, QDoubleSpinBox):
                w.setValue(float(v))
            elif isinstance(w, QCheckBox):
                w.setChecked(bool(v))
            elif isinstance(w, QComboBox):
                w.setCurrentIndex(max(0, w.findData(v)))
            elif isinstance(w, QLineEdit):
                w.setText(str(v))
            w.blockSignals(False)

    def _params_changed(self):
        for k, w in self.sp.items():
            if isinstance(w, QDoubleSpinBox):
                setattr(self.params, k, float(w.value()))
            elif isinstance(w, QCheckBox):
                setattr(self.params, k, bool(w.isChecked()))
            elif isinstance(w, QComboBox):
                setattr(self.params, k, w.currentData())
            elif isinstance(w, QLineEdit):
                setattr(self.params, k, w.text().strip())
        try:
            save_quote_params(self.params)
        except OSError:
            pass
        self.recompute()
        self.params_changed.emit()

    # ------------------------------------------------------------ contexto --
    def set_context(self, bom, result, lot: int, project: str):
        changed_bom = bom is not self.bom
        self.bom, self.times, self.lot, self.project = bom, (result.times if result else None), lot, project
        self.board_mm = (result.board_x, result.board_y) if result and result.board_x > 0 else None
        self.layers = int(getattr(result, "layers", 0) or 2) if result else 2
        self.smd_sides = sum(1 for sd in ("TOP", "BOT") if result and result.components
                             and result.components.count("SMD", sd) > 0) if result else 1
        if changed_bom:
            self.offers, self.manual, self.fetch_warns = {}, {}, []
            if self._pending_manual is not None and bom is not None:
                self.manual, self._pending_manual = dict(self._pending_manual), None
        self.recompute()

    def restore_state(self, params: dict, manual: dict, defer: bool = False) -> None:
        """Volta os parâmetros da aba 7 e os preços manuais de um orçamento salvo no projeto. Os preços
        manuais valem para a BOM que for carregada em seguida (mesma ordem de linhas)."""
        from dataclasses import fields
        for f in fields(type(self.params)):
            if f.name in params:
                try:
                    setattr(self.params, f.name, type(getattr(self.params, f.name))(params[f.name]))
                except (TypeError, ValueError):
                    pass
        self._load_params_into_ui()
        if self.bom is not None and manual and not defer:
            self.manual = dict(manual)
        else:
            self._pending_manual = dict(manual) if manual else None
        try:
            save_quote_params(self.params)
        except OSError:
            pass
        self.recompute()

    def summary(self) -> dict:
        """Resumo do orçamento atual para o histórico do projeto."""
        q = self.quote
        if q is None:
            return {}
        s = q.sale
        return {"lote": q.lot, "preco_lote": round(getattr(s, "price", 0.0) or 0.0, 2),
                "total_nf": round(getattr(s, "invoice", 0.0) or 0.0, 2),
                "custo_lote": round(q.cost_margin_brl_lot + q.pass_through_brl_lot, 2),
                "componentes_usd": round(q.material_usd_lot, 2), "itens": len(q.lines),
                "ncm": self.params.product_ncm, "regime": self.params.regime}

    # ------------------------------------------------------------- estoque --
    def _erp_cfg_changed(self, *_):
        for key, (e, src) in self.erp_ed.items():
            if src == "cfg":
                setattr(self.erp_cfg, key, e.text().strip())
        self.erp_cfg.allow_similar = self.chk_sim.isChecked()
        self.erp_cfg.deduct_similar = self.chk_ded.isChecked()
        self.chk_ded.setEnabled(self.chk_sim.isChecked())
        try:
            save_erp_config(self.erp_cfg)
        except OSError:
            pass
        self.recompute()

    def _stock_loaded(self, payload):
        items, warns, src = payload
        self.stock_index = StockIndex(items) if items else None
        self.stock_warns, self.stock_src = warns, src
        n_av = sum(1 for it in items if it.available > 0)
        kind = (f"{n_av:,} com saldo" if any(it.has_qty for it in items)
                else "cadastro sem saldo: mostra os códigos, não abate")
        self.lbl_stock.setText(f"<b>{len(items):,}</b> itens ({kind}) · {src}".replace(",", "."))
        self.lbl_stock.setStyleSheet("color:#1B7F3B;")
        self.recompute()
        self.stock_changed.emit()

    def _stock_failed(self, err):
        self.lbl_stock.setText(f"✗ {err.split(': ', 1)[-1]}")
        self.lbl_stock.setStyleSheet("color:#B00020;")

    def import_stock_sheet(self):
        start = self.erp_cfg.last_sheet or ""
        path, _ = QFileDialog.getOpenFileName(self, "Planilha de estoque ou cadastro de produtos", start,
                                              "Planilhas (*.xlsx *.xlsm *.xls *.csv *.txt)")
        if not path:
            return
        self.erp_cfg.last_sheet = path
        self._erp_cfg_changed()
        self._load_sheet(path)

    def _load_sheet(self, path: str):
        wh = self.erp_cfg.warehouses
        self.lbl_stock.setText("lendo planilha…")
        job = _Job(lambda _p: (*load_stock_sheet(path, wh), f"planilha {Path(path).name}"))
        job.sig.done.connect(self._stock_loaded)
        job.sig.failed.connect(self._stock_failed)
        self._pool.start(job)

    def load_stock_from_db(self):
        conn = self.erp_ed["erp_conn"][0].text().strip()
        if not conn:
            self._stock_failed("Informe a conexão ODBC (driver, servidor e banco do Protheus) ou importe uma planilha.")
            return
        self.creds = self._creds_from_ui()
        try:
            save_credentials(self.creds)
        except OSError:
            pass
        cfg, user, pwd = self.erp_cfg, self.creds.erp_user, self.creds.erp_password
        self.lbl_stock.setText("consultando o Protheus…")
        job = _Job(lambda _p: (*load_stock_db(cfg, conn, user, pwd), f"Protheus SB1/SB2{cfg.company}"))
        job.sig.done.connect(self._stock_loaded)
        job.sig.failed.connect(self._stock_failed)
        self._pool.start(job)

    def clear_stock(self):
        self.stock_index, self.stock_src, self.stock_warns, self.alloc = None, "", [], {}
        self.lbl_stock.setText("Sem estoque carregado.")
        self.lbl_stock.setStyleSheet("")
        self.erp_cfg.last_sheet = ""
        self._erp_cfg_changed()
        self.stock_changed.emit()

    def stock_items(self) -> list:
        return list(self.stock_index.items) if self.stock_index is not None else []

    # --------------------------------------------------------------- logins --
    def _creds_from_ui(self) -> Credentials:
        c = Credentials()
        for k, e in self.ed.items():
            setattr(c, k, e.text().strip())
        for k, (e, src) in getattr(self, "erp_ed", {}).items():
            if src == "cred":
                setattr(c, k, e.text().strip() if k != "erp_password" else e.text())
        return c

    def save_logins(self):
        self.creds = self._creds_from_ui()
        try:
            save_credentials(self.creds)
        except OSError as e:
            QMessageBox.warning(self, "VRI360", f"Não foi possível salvar os logins: {e}")
        self._refresh_login_status()

    def _refresh_login_status(self):
        c = self._creds_from_ui()
        on = c.enabled() + c.pcb_enabled()
        for prov, lb in self.lbl_status.items():
            if prov in on:
                lb.setText("● login preenchido")
                lb.setStyleSheet("color:#1B7F3B;")
            else:
                lb.setText("○ sem login")
                lb.setStyleSheet("color:#888;")

    def test_login(self, prov: str):
        creds = self._creds_from_ui()
        if prov in ("PCBWay", "JLCPCB"):
            if prov not in creds.pcb_enabled():
                self.lbl_status[prov].setText("Preencha a chave antes de testar.")
                self.lbl_status[prov].setStyleSheet("color:#B00020;")
                return
            self.lbl_status[prov].setText("testando (cotação de 10 placas 100 × 80 mm, 2 layers)…")

            def work_pcb(_progress):
                from core.pcb_quote import JLCPCBClient, PCBWayClient, PcbSpec, quote_pcb
                cl = (PCBWayClient(creds.pcbway_api_key) if prov == "PCBWay" else
                      JLCPCBClient(creds.jlcpcb_app_id, creds.jlcpcb_access_key, creds.jlcpcb_secret_key))
                r = quote_pcb(PcbSpec(2, 100, 80, 10), creds, clients=[cl])
                if r.errors:
                    raise RuntimeError(r.errors[0])
                return f"cotação OK: US$ {r.best.price_usd:.2f} + frete US$ {r.best.ship_usd:.2f}"

            job = _Job(work_pcb)
            job.sig.done.connect(lambda msg, p=prov: self._test_done(p, f"✓ {msg}", True))
            job.sig.failed.connect(lambda err, p=prov: self._test_done(p, f"✗ {err.split(': ', 1)[-1]}", False))
            self._pool.start(job)
            return
        if prov not in creds.enabled():
            self.lbl_status[prov].setText("Preencha o login antes de testar.")
            self.lbl_status[prov].setStyleSheet("color:#B00020;")
            return
        self.lbl_status[prov].setText("testando…")
        self.lbl_status[prov].setStyleSheet("color:#555;")

        def work(_progress):
            return PROVIDERS[prov](creds).test()

        job = _Job(work)
        job.sig.done.connect(lambda msg, p=prov: self._test_done(p, f"✓ {msg}", True))
        job.sig.failed.connect(lambda err, p=prov: self._test_done(p, f"✗ {err.split(': ', 1)[-1]}", False))
        self._pool.start(job)

    def _test_done(self, prov, msg, ok):
        self.lbl_status[prov].setText(msg)
        self.lbl_status[prov].setStyleSheet("color:%s;" % ("#1B7F3B" if ok else "#B00020"))

    # --------------------------------------------------------------- busca --
    def fetch(self, force: bool):
        if self._busy:
            return
        if self.bom is None:
            QMessageBox.information(self, "VRI360", "Carregue a BOM (importação ou seção 4 do painel) "
                                    "para buscar os preços.")
            return
        self.creds = self._creds_from_ui()
        if not self.creds.enabled():
            QMessageBox.information(self, "VRI360", "Preencha pelo menos um login de distribuidor "
                                    "(Mouser, DigiKey, Octopart ou LCSC) e clique em Salvar logins.")
            return
        skip: set = set()            # cota TUDO, inclusive o que tem em estoque (é cobrado na venda)
        prim, _alts = bom_part_numbers(self.bom, skip)
        if not prim:
            self.lbl_prog.setText("Todos os itens estão atendidos pelo estoque VRI: nada a cotar.")
            return
        creds, params, bom = self.creds, self.params, self.bom
        self._busy = True
        for b in (self.btn_fetch, self.btn_refresh):
            b.setEnabled(False)

        def work(progress):
            return fetch_for_bom(bom, creds, params, skip_idx=skip, cache=PriceCache(), use_cache=not force,
                                 progress=progress)

        job = _Job(work)
        job.sig.progress.connect(self.lbl_prog.setText)
        job.sig.done.connect(self._fetched)
        job.sig.failed.connect(self._fetch_failed)
        self.lbl_prog.setText(f"Buscando {len(prim)} part numbers em: {', '.join(self.creds.enabled())}…")
        self._pool.start(job)

    def _fetched(self, payload):
        self.offers, self.fetch_warns = payload
        try:
            from core.heights import remember
            from core.pricing import heights_from_offers
            hs = heights_from_offers(self.offers)
            for pn, (h, src) in hs.items():
                remember([pn], h, f"{src} (altura informada pelo distribuidor)", overwrite=False)
            if hs:
                self.heights_updated.emit()
        except OSError:
            pass
        self._busy = False
        for b in (self.btn_fetch, self.btn_refresh):
            b.setEnabled(True)
        prim, _ = bom_part_numbers(self.bom) if self.bom else ([], {})
        n = sum(1 for pn in prim if self.offers.get(pn))
        nq = sum(1 for pn in prim if pn not in self.offers)
        self.lbl_prog.setText(f"Preços obtidos para {n} de {len(prim)} part numbers"
                              + (f" · {nq} não consultado(s) — clique em Buscar de novo para continuar" if nq else "")
                              + ".")
        self.recompute()

    def _fetch_failed(self, err):
        self._busy = False
        for b in (self.btn_fetch, self.btn_refresh):
            b.setEnabled(True)
        self.lbl_prog.setText(f"Falha na busca: {err}")

    # ------------------------------------------------------------- cálculo --
    def _covered(self, i: int) -> bool:
        a = self.alloc.get(i)
        ln = self.bom.lines[i] if self.bom and i < len(self.bom.lines) else None
        return bool(a and ln is not None and a.used >= need_qty(ln.qty, self.lot, ln.tech, self.params))

    def recompute(self):
        self.alloc = {}
        if self.bom is not None and self.stock_index is not None:
            need = {i: need_qty(ln.qty, self.lot, ln.tech, self.params) for i, ln in enumerate(self.bom.lines)}
            self.alloc = allocate_stock(self.bom, self.stock_index, need, allow_similar=self.erp_cfg.allow_similar,
                                        deduct_similar=self.erp_cfg.deduct_similar)
        self.quote = build_quote(self.bom, self.lot, self.params, self.offers, self.manual, self.times, self.alloc,
                                 board_mm=self.board_mm, smd_sides=self.smd_sides)
        self._fill()

    def _fill(self):
        q = self.quote
        bom_name = self.bom.name if self.bom else "—"
        mach = getattr(self.times, "machine", "") if self.times else ""
        self.lbl_ctx.setText(f"Projeto: <b>{self.project or '—'}</b> · BOM: <b>{bom_name}</b> · lote: <b>{self.lot}</b> "
                             f"placas (painel lateral, seção 5)" + (f" · tempos: {mach}" if mach else ""))
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(len(q.lines))
        idx_of = {id(ln): i for i, ln in enumerate(self.bom.lines)} if self.bom else {}
        for r, l in enumerate(q.lines):
            o = l.offer
            unit = l.unit_usd
            buying = True               # sempre cotado; "Comprar" mostra só o que falta
            org = l.origin
            fmt = lambda v: f"{v:,.0f}".replace(",", ".")  # noqa: E731
            vals = [l.designators, str(l.qty_board), l.tech if l.tech != "MEC" else "Mecân.",
                    ", ".join(l.part_numbers[:1]) + (f" (+{len(l.part_numbers) - 1})" if len(l.part_numbers) > 1 else ""),
                    l.bom_line.description or l.bom_line.value, fmt(l.need),
                    l.erp_codes or "—", l.erp_match or ("—" if self.stock_index is not None else ""),
                    (fmt(l.erp_available) if l.erp_has_qty else "s/ saldo") if l.erp_codes else "—",
                    fmt(l.stock_used) if l.stock_used else "—",
                    fmt(l.buy_need),
                    ORIGIN_LABEL.get(org, org) or "—",
                    (o.seller if o and buying else "—"), (fmt(o.stock) if o and buying else "—"),
                    (f"{unit:.4f}" if unit is not None and buying else "—"), f"{l.effective_total_usd:,.2f}",
                    (o.lead if o and buying else ""), l.status,
                    (LC_LABEL[l.lifecycle] if o is not None else "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if c in (1, 5, 8, 9, 10, 13, 14, 15):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                tip = v
                if c in (6, 7) and l.erp_codes:
                    tip = (f"{l.erp_desc}\n{l.erp_match}" + (f" — {l.erp_note}" if l.erp_note else "")
                           + (f"\nMesmo PN: {l.erp_codes_pn}" if l.erp_codes_pn else "")
                           + (f"\nSimilar: {l.erp_codes_similar}" if l.erp_codes_similar else ""))
                if c == 11 and o is not None and buying:
                    tip = f"Custo posto calculado com os impostos da rota {ORIGIN_LABEL.get(o.origin, o.origin)}"
                if c == 12 and o is not None:
                    tip = f"{o.source}: {o.seller} · {o.sku} · lote mín. {o.moq} · múltiplo {o.mult}\n{o.url}"
                if c == 18 and l.lifecycle_detail:
                    tip = "Informado pelos distribuidores:\n" + l.lifecycle_detail.replace("; ", "\n")
                if c == 3 and len(l.part_numbers) > 1:
                    tip = "Alternativos: " + ", ".join(l.part_numbers[1:])
                it.setToolTip(tip)
                self.tbl.setItem(r, c, it)
            man = QTableWidgetItem("" if l.manual_unit_usd is None else f"{l.manual_unit_usd:.4f}")
            man.setData(Qt.UserRole, idx_of.get(id(l.bom_line)))
            man.setToolTip("Preço unitário manual em US$ (substitui o do distribuidor). Apague para voltar.")
            man.setBackground(QColor("#FFFBE6"))
            self.tbl.setItem(r, self.C_MAN, man)
            color = None
            if l.status in ("sem preço", "sem part number", "não consultado", "não encontrado no distribuidor"):
                color = QColor("#FDECEA") if self.offers else None
            elif l.status.startswith("sem estoque") or l.status.startswith("Europa"):
                color = QColor("#FFF3CD")
            elif l.status == "estoque VRI":
                color = QColor("#E6F4EA")
            if color is not None:
                for c in range(self.C_MAN):
                    self.tbl.item(r, c).setBackground(color)
            if l.erp_match.startswith("Similar"):
                self.tbl.item(r, 7).setForeground(QColor("#B45309"))
            if l.lifecycle in LC_COLOR and o is not None:
                self.tbl.item(r, 18).setBackground(QColor("#" + LC_COLOR[l.lifecycle]))
            if org == ORIGIN_CN:
                self.tbl.item(r, 11).setBackground(QColor("#FBE3D6"))
            elif org == "EUA":
                self.tbl.item(r, 11).setBackground(QColor("#DCE6F8"))
        self.tbl.blockSignals(False)
        lot = max(q.lot, 1)
        rows = [("Componentes a comprar (US$)", usd(q.material_usd_lot), usd(q.material_usd_lot / lot))]
        for org, v in q.by_origin.items():
            if v.get("via_miami"):
                rows.append((f"&nbsp;&nbsp;{ORIGIN_LABEL[org]} (no kit dos EUA)", usd(v["goods_usd"] + v["freight_usd"]),
                             usd((v["goods_usd"] + v["freight_usd"]) / lot)))
            else:
                rows.append((f"&nbsp;&nbsp;Custo posto — {ORIGIN_LABEL[org]}", brl(v["landed_brl"]),
                             brl(v["landed_brl"] / lot)))
        P = self.params
        pcb_lbl = "PCB nua" + (f" — {P.pcb_supplier}" if P.pcb_supplier else "") + \
            ((" (importada, remessa própria, com tributos)" if P.pcb_route == "direto" else " (importada, no kit)")
             if P.pcb_currency == "USD" else "")
        pcb_v = q.pass_through_brl_lot - q.stencil_brl_lot
        rows += [
                ("Custo posto no Brasil — importados" + (" (com frete até a fábrica)" if q.dom_freight_brl_lot else ""),
                 brl(q.landed_brl_lot), brl(q.landed_brl_lot / lot)),
                ("Montagem (tempos da aba 6 × custo-hora)", brl(q.assembly_brl_lot), brl(q.assembly_brl_lot / lot))]
        pr = q.process
        if pr is not None and pr.coating is not None:
            rows.append(("Conformal coating — material (verniz + solvente)", brl(pr.coat_material_brl_lot),
                         brl(pr.coat_material_brl_lot / lot)))
        for r_ in (pr.rows if pr is not None else []):
            rows.append((f"{r_.name} — {r_.hours_lot:.1f} h".replace(".", ","), brl(r_.brl_lot), brl(r_.brl_lot / lot)))
        if q.other_brl_lot:
            rows.append(("Outros", brl(q.other_brl_lot), brl(q.other_brl_lot / lot)))
        rows.append(("<i>Custo com MCL</i>", f"<i>{brl(q.cost_margin_brl_lot)}</i>", f"<i>{brl(q.cost_margin_brl_lot / lot)}</i>"))
        rows.append((pcb_lbl + " — repasse sem margem", brl(pcb_v), brl(pcb_v / lot)))
        if q.stencil_brl_lot:
            rows.append(("Stencil (ferramenta, só no 1º pedido) — sem margem", brl(q.stencil_brl_lot), "—"))
        if q.sale_freight_brl_lot:
            rows.append(("Frete de entrega ao cliente (CIF)", brl(q.sale_freight_brl_lot), brl(q.sale_freight_brl_lot / lot)))
        rows.append(("<b>Custo total do lote</b>", f"<b>{brl(q.cost_brl_lot)}</b>", f"<b>{brl(q.cost_brl_lot / lot)}</b>"))
        sl = q.sale
        if sl is not None:
            for n, pct, v in sl.lines:
                rows.append((f"&nbsp;&nbsp;{n} ({pct:g} % do preço)".replace(".", ","), brl(v), brl(v / lot)))
            rows.append((f"&nbsp;&nbsp;MCL ({sl.mcl_pct:g} %)".replace(".", ","), brl(sl.mcl_brl), brl(sl.mcl_brl / lot)))
            rows.append((f"<b>Preço de venda ({P.sale_dest.split(' —')[0]}, {P.regime}, {P.sale_year})</b>",
                         f"<b>{brl(sl.price)}</b>", f"<b>{brl(sl.price / lot)}</b>"))
            for n, pct, v in sl.outside:
                rows.append((f"&nbsp;&nbsp;+ {n} por fora ({pct:g} %)".replace(".", ","), brl(v), brl(v / lot)))
            if sl.outside:
                rows.append(("<b>Total da nota fiscal</b>", f"<b>{brl(sl.invoice)}</b>", f"<b>{brl(sl.invoice / lot)}</b>"))
        self._fill_coat(q)
        self._fill_imp()
        html = (f"<table cellspacing=4><tr><th align=left style='color:{BRAND}'>Resumo</th>"
                f"<th align=right style='color:{BRAND}'>Lote ({q.lot})</th>"
                f"<th align=right style='color:{BRAND}'>Por placa</th></tr>")
        for a, b, c in rows:
            html += f"<tr><td>{a}</td><td align=right>{b}</td><td align=right>{c}</td></tr>"
        html += "</table>"
        detail = (f"<br><span style='color:#555;font-size:11px'>Importação: frete {usd(q.freight_usd)} · seguro "
                  f"{usd(q.insurance_usd)} · tributos (custo, já sem créditos) {brl(q.taxes_brl)} · despesas {brl(q.fixed_brl)} · "
                  f"câmbio R$ {self.params.usd_brl:.4f}</span>")
        self.lbl_tot.setText(html + detail)
        if self.stock_index is not None:
            used = sum(1 for l in q.lines if l.stock_used > 0)
            full = sum(1 for l in q.lines if l.stock_used > 0 and l.buy_need == 0)
            found = sum(1 for l in q.lines if l.erp_codes)
            html += (f"<br><span style='color:#1B7F3B;font-size:11px'>Códigos VRI encontrados: {found} de "
                     f"{len(q.lines)} itens · com saldo usado: {used} ({full} totalmente atendidos) · "
                     f"{self.stock_src}</span>")
            self.lbl_tot.setText(html + detail)
        warns = list(self.fetch_warns) + list(self.stock_warns) + list(q.warnings)
        if self.bom is None:
            warns.insert(0, "Sem BOM: carregue a lista de materiais (importação ou seção 4) para orçar os componentes. "
                            "PCB e montagem já são calculados.")
        elif not self.offers:
            warns.insert(0, "Preços ainda não buscados: preencha os logins e clique em 'Buscar preços'.")
        self.lbl_warn.setText("<br>".join("• " + w for w in warns))
        self.btn_xlsx.setEnabled(bool(q.lines) or q.cost_brl_lot > 0)

    def _ncm_changed(self, *_):
        from core.ncm import lookup, norm_ncm
        w = self.sp["product_ncm"]
        code = norm_ncm(w.text())
        w.blockSignals(True)
        w.setText(code)
        w.blockSignals(False)
        info = lookup(code) if code else None
        if info is None:
            self.lbl_ncm.setText("NCM fora da tabela de referência: informe o IPI pela TIPI." if code else "")
            self._params_changed()
            return
        self.sp["sale_ipi_pct"].setValue(info.ipi)
        ipi = f"{info.ipi:g}".replace(".", ",")
        self.lbl_ncm.setText(f"{info.desc} — IPI {ipi} % (TIPI)" + (f" · <b>{info.note}</b>" if info.note else ""))
        self._params_changed()

    def quote_pcb_online(self):
        from core.pcb_quote import PcbSpec, pcb_ncm, quote_pcb
        creds = self._creds_from_ui()
        if not creds.pcb_enabled():
            QMessageBox.information(self, "VRI360", "Cadastre a chave da PCBWay e/ou da JLCPCB em Logins "
                                    "(as APIs são liberadas pelo fabricante sob pedido).")
            return
        if not self.board_mm:
            QMessageBox.information(self, "VRI360", "Processe o Gerber antes: a cotação usa X × Y e layers.")
            return
        L, W = max(self.board_mm), min(self.board_mm)
        spec = PcbSpec(layers=max(1, self.layers), length_mm=L, width_mm=W, qty=max(1, self.lot),
                       thickness_mm=self.sp_thick.value(), finish=self.cb_finish.currentData(),
                       mask=self.cb_mask.currentData())
        self.btn_pcb.setEnabled(False)
        self.lbl_pcb.setText(f"Cotando {spec.qty} placas {L:.1f} × {W:.1f} mm, {spec.layers} layers "
                             f"(NCM {pcb_ncm(spec.layers)})…")
        job = _Job(lambda _p: quote_pcb(spec, creds))
        job.sig.done.connect(self._pcb_quoted)
        job.sig.failed.connect(lambda err: (self.btn_pcb.setEnabled(True), self.lbl_pcb.setText(f"✗ {err}")))
        self._pool.start(job)

    def _pcb_quoted(self, res):
        self.btn_pcb.setEnabled(True)
        lines = [f"✗ {e}" for e in res.errors]
        best = res.best
        for o in sorted(res.offers, key=lambda o: o.total_usd):
            lines.append(f"{'★ ' if o is best else ''}{o.supplier}: {o.qty} pcs {usd(o.price_usd)} + frete "
                         f"{usd(o.ship_usd)} · {o.build_days} dias de produção {o.note}".strip())
        if best is not None:
            lot = max(1, self.lot)
            P = self.params
            P.pcb_currency, P.pcb_unit_price, P.pcb_nre = "USD", best.price_usd / lot, 0.0
            P.pcb_freight_usd_lot, P.pcb_supplier, P.pcb_route = best.ship_usd, best.supplier, "direto"
            self._load_params_into_ui()
            self._params_changed()
            q = self.quote
            if q is not None and q.pcb_direct:
                d = q.pcb_direct
                lines.append(f"<b>Posta na VRI (CIF + tributos sem crédito + despesas): {brl(d['landed_brl'])} "
                             f"no lote · {brl(d['landed_brl'] / lot)} por placa</b> — repassada sem MCL, com os "
                             f"tributos da venda no preço.")
            if best.qty > lot:
                lines.append(f"A tabela do fabricante cota {best.qty} placas; o preço do lote é o dessas {best.qty}.")
        self.lbl_pcb.setText("<br>".join(lines))

    def _dest_changed(self, *_):
        k = self.sp["sale_dest"].currentData()
        if k in ICMS_DEST:
            self.sp["sale_icms_pct"].setValue(ICMS_DEST[k])

    def _fill_imp(self):
        P = self.params
        t = import_taxes(100.0, P)
        if not P.import_tax_detail:
            self.lbl_imp.setText(f"Desligado: usando {P.import_taxes_pct:g} % (EUA) e {P.cn_import_taxes_pct:g} % (China) sobre o CIF.")
            return
        self.lbl_imp.setText(
            f"Sobre 100 de CIF: II {t.ii:.2f} · IPI {t.ipi:.2f} · PIS {t.pis:.2f} · COFINS {t.cofins:.2f} · "
            f"ICMS {t.icms:.2f}<br>Pago no desembaraço <b>{t.paid:.1f} %</b> · créditos {t.credit:.1f} % · "
            f"<b>custo {t.cost:.1f} %</b> do CIF".replace(".", ","))

    def _fill_coat(self, q):
        pr = q.process
        c = pr.coating if pr is not None else None
        if not self.params.coat_enabled:
            self.lbl_coat.setText("Desligado.")
            return
        if c is None or not self.board_mm:
            self.lbl_coat.setText("Processe o Gerber para ter as medidas da placa.")
            return
        L, W = max(self.board_mm), min(self.board_mm)
        brl_board = c.cost_usd_board * self.params.usd_brl
        self.lbl_coat.setText(
            f"Placa {L:.1f} × {W:.1f} mm · sólidos após mistura <b>{c.solids_mix * 100:.1f} %</b> · "
            f"custo da mistura <b>US$ {c.cost_l_usd:.2f}/L</b><br>"
            f"Consumo <b>{c.liters_board * 1000:.1f} mL/placa</b> · custo <b>US$ {c.cost_usd_board:.4f}/placa</b> "
            f"(R$ {brl_board:.2f} no câmbio {self.params.usd_brl:.4f})".replace(".", ",", 0))

    def _manual_edited(self, item: QTableWidgetItem):
        if item.column() != self.C_MAN:
            return
        idx = item.data(Qt.UserRole)
        if idx is None:
            return
        txt = item.text().strip().replace(",", ".")
        if not txt:
            self.manual.pop(idx, None)
        else:
            try:
                self.manual[idx] = max(0.0, float(txt))
            except ValueError:
                return
        QTimer.singleShot(0, self.recompute)

    def export(self):
        if self.quote is None:
            return
        default = f"Orcamento_{self.project or 'projeto'}_lote{self.lot}.xlsx"
        path, _ = QFileDialog.getSaveFileName(self, "Exportar orçamento", default, "Excel (*.xlsx)")
        if not path:
            return
        try:
            export_xlsx(path, self.quote, self.params, self.project)
        except Exception as e:     # arquivo aberto no Excel, sem permissão etc.
            QMessageBox.warning(self, "VRI360", f"Não foi possível salvar: {e}")
            return
        self.lbl_prog.setText(f"Planilha salva: {Path(path).name}")
