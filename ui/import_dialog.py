"""Janela de importação: Gerber/Drill (obrigatório) + BOM e Pick & Place / centroide (opcionais).

O orçamentista escolhe os documentos que tiver e só então clica em **Processar**. Sem BOM nem
centroide a análise roda do mesmo jeito (contagem pela geometria + serigrafia)."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout)

from core.bom import BOM_EXTENSIONS, TECH_PTH, TECH_SMD, parse_bom

ARCHIVE_EXT = (".zip", ".rar", ".7z")
PNP_EXT = (".txt", ".csv", ".pos", ".mnt", ".mnb", ".xy", ".xlsx", ".xls", ".tsv")

_OK = "color:#1B7F3B;"
_ERR = "color:#B00020;"
_MUTED = "color:#666;"


class ImportDialog(QDialog):
    def __init__(self, parent=None, gerber: str = "", bom: str = "", pnp: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Importar projeto")
        self.setMinimumWidth(720)
        lay = QVBoxLayout(self)
        intro = QLabel("Informe os documentos do cliente. Só o <b>Gerber/Drill</b> é obrigatório; "
                       "com a <b>BOM</b> e o <b>Pick &amp; Place (centroide)</b> a contagem SMD/PTH, o lado "
                       "de montagem e a altura da caixa ficam mais precisos. BOM ou centroide que vierem "
                       "dentro do .zip são encontrados automaticamente.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        grid = QGridLayout()
        grid.setColumnStretch(1, 1)
        self.ed_gerber, self.st_gerber = QLineEdit(), QLabel()
        self.ed_bom, self.st_bom = QLineEdit(), QLabel()
        self.ed_pnp, self.st_pnp = QLineEdit(), QLabel()
        rows = (
            ("Gerber / Drill *", self.ed_gerber, self.st_gerber,
             [("Arquivo…", self._pick_archive), ("Pasta…", self._pick_folder)]),
            ("BOM (opcional)", self.ed_bom, self.st_bom, [("Arquivo…", self._pick_bom), ("✕", self._clear_bom)]),
            ("Pick & Place (opcional)", self.ed_pnp, self.st_pnp,
             [("Arquivo…", self._pick_pnp), ("✕", self._clear_pnp)]),
        )
        r = 0
        for label, ed, st, buttons in rows:
            lb = QLabel(f"<b>{label}</b>")
            ed.setPlaceholderText("arraste o arquivo aqui ou clique em Arquivo…")
            ed.setReadOnly(True)
            grid.addWidget(lb, r, 0)
            grid.addWidget(ed, r, 1)
            bl = QHBoxLayout()
            for text, slot in buttons:
                b = QPushButton(text)
                if text == "✕":
                    b.setFixedWidth(30)
                    b.setToolTip("Remover")
                b.clicked.connect(slot)
                bl.addWidget(b)
            grid.addLayout(bl, r, 2)
            st.setWordWrap(True)
            st.setStyleSheet(_MUTED)
            grid.addWidget(st, r + 1, 1, 1, 2)
            r += 2
        lay.addLayout(grid)
        bb = QHBoxLayout()
        bb.addStretch(1)
        cancel = QPushButton("Cancelar")
        cancel.clicked.connect(self.reject)
        self.btn_go = QPushButton("▶  Processar")
        self.btn_go.setObjectName("primary")
        self.btn_go.setDefault(True)
        self.btn_go.clicked.connect(self.accept)
        bb.addWidget(cancel)
        bb.addWidget(self.btn_go)
        lay.addLayout(bb)
        self.setAcceptDrops(True)
        self._bom_ok = self._pnp_ok = True
        self._set_gerber(gerber)
        self._set_bom(bom)
        self._set_pnp(pnp)

    # ---------------------------------------------------------------- valores --
    @property
    def gerber(self) -> str:
        return self.ed_gerber.text().strip()

    @property
    def bom(self) -> str | None:
        return self.ed_bom.text().strip() or None

    @property
    def pnp(self) -> str | None:
        return self.ed_pnp.text().strip() or None

    def _refresh(self):
        self.btn_go.setEnabled(bool(self.gerber) and self._bom_ok and self._pnp_ok)

    # --------------------------------------------------------------- escolha --
    def _pick_archive(self):
        p, _ = QFileDialog.getOpenFileName(self, "Gerber / Drill do cliente", self._dir(),
                                           "Arquivo compactado (*.zip *.rar *.7z);;Todos os arquivos (*)")
        if p:
            self._set_gerber(p)

    def _pick_folder(self):
        p = QFileDialog.getExistingDirectory(self, "Pasta com os Gerbers e o Drill", self._dir())
        if p:
            self._set_gerber(p)

    def _pick_bom(self):
        exts = " ".join(f"*{e}" for e in sorted(BOM_EXTENSIONS))
        p, _ = QFileDialog.getOpenFileName(self, "Lista de materiais (BOM)", self._dir(),
                                           f"BOM ({exts});;Todos os arquivos (*)")
        if p:
            self._set_bom(p)

    def _pick_pnp(self):
        exts = " ".join(f"*{e}" for e in PNP_EXT)
        p, _ = QFileDialog.getOpenFileName(self, "Pick & Place / centroide", self._dir(),
                                           f"Centroide ({exts});;Todos os arquivos (*)")
        if p:
            self._set_pnp(p)

    def _clear_bom(self):
        self._set_bom("")

    def _clear_pnp(self):
        self._set_pnp("")

    def _dir(self) -> str:
        for t in (self.gerber, self.bom, self.pnp):
            if t:
                p = Path(t)
                return str(p if p.is_dir() else p.parent)
        return ""

    # ------------------------------------------------------------- validação --
    def _set_gerber(self, path: str):
        self.ed_gerber.setText(path or "")
        if not path:
            self.st_gerber.setText("Arquivo .zip / .rar / .7z ou a pasta do projeto.")
            self.st_gerber.setStyleSheet(_MUTED)
        elif Path(path).is_dir() or Path(path).suffix.lower() in ARCHIVE_EXT:
            self.st_gerber.setText("✓ " + ("Pasta" if Path(path).is_dir() else "Arquivo") + " selecionado.")
            self.st_gerber.setStyleSheet(_OK)
        else:
            self.st_gerber.setText("Use um arquivo .zip, .rar, .7z ou uma pasta.")
            self.st_gerber.setStyleSheet(_ERR)
            self.ed_gerber.setText("")
        self._refresh()

    def _set_bom(self, path: str):
        self.ed_bom.setText(path or "")
        self._bom_ok = True
        if not path:
            self.st_bom.setText("Sem BOM: SMD/PTH pela geometria do Gerber + serigrafia.")
            self.st_bom.setStyleSheet(_MUTED)
        else:
            try:
                b = parse_bom(path)
                unsure = sum(1 for ln in b.lines if ln.uncertain and ln.tech in (TECH_SMD, TECH_PTH))
                self.st_bom.setText(f"✓ {len(b.lines)} linhas · SMD {b.count(TECH_SMD)} · PTH {b.count(TECH_PTH)}"
                                    + (f" · {unsure} item(ns) a revisar depois" if unsure else ""))
                self.st_bom.setStyleSheet(_OK)
            except Exception as exc:      # mostra o motivo; não deixa processar com BOM ilegível
                self.st_bom.setText(f"✗ Não foi possível ler: {exc}")
                self.st_bom.setStyleSheet(_ERR)
                self._bom_ok = False
        self._refresh()

    def _set_pnp(self, path: str):
        self.ed_pnp.setText(path or "")
        self._pnp_ok = True
        if not path:
            self.st_pnp.setText("Sem centroide: lado e posição pelo Gerber.")
            self.st_pnp.setStyleSheet(_MUTED)
        else:
            try:
                from core.analyzer import pnp_text_from_spreadsheet
                from core.pnp import parse_pnp
                p = Path(path)
                text = (pnp_text_from_spreadsheet(p) if p.suffix.lower() in (".xlsx", ".xlsm", ".xls")
                        else p.read_bytes().decode("utf-8", errors="replace"))
                f = parse_pnp(text, p.name)
                if not f.placements:
                    raise ValueError("nenhum componente com designador e posição X/Y")
                top = sum(1 for q in f.placements if q.side == "TOP")
                self.st_pnp.setText(f"✓ {len(f.placements)} componentes (TOP {top} · BOT {len(f.placements) - top})")
                self.st_pnp.setStyleSheet(_OK)
            except Exception as exc:
                self.st_pnp.setText(f"✗ Não foi possível ler: {exc}")
                self.st_pnp.setStyleSheet(_ERR)
                self._pnp_ok = False
        self._refresh()

    # ------------------------------------------------------------- arrastar --
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_paths([u.toLocalFile() for u in event.mimeData().urls()])

    def add_paths(self, paths: list[str]):
        """Distribui arquivos soltos: compactado/pasta -> Gerber; planilha/lista com nome de BOM -> BOM;
        demais textos que pareçam centroide -> Pick & Place."""
        from core.bom import _RE_BOM_NAME
        for p in paths:
            if not p:
                continue
            q = Path(p)
            ext = q.suffix.lower()
            if q.is_dir() or ext in ARCHIVE_EXT:
                self._set_gerber(p)
            elif _RE_BOM_NAME.search(q.stem) and ext in BOM_EXTENSIONS:
                self._set_bom(p)
            elif re_pnp_name(q.stem) and ext in PNP_EXT:
                self._set_pnp(p)
            elif ext in (".xlsx", ".xls", ".xlsm"):
                self._set_bom(p)
            elif ext in PNP_EXT:
                self._set_pnp(p)
                if not self._pnp_ok:          # não era centroide: tenta como BOM
                    self._set_pnp("")
                    self._set_bom(p)


def re_pnp_name(stem: str) -> bool:
    import re
    return bool(re.search(r"pick|place|centro|centr[oó]ide|\bpos\b|-pos|xy|insertion|posi[cç]", stem, re.I))
