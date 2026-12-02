"""Administração de usuários (só TI): liberar cadastros, definir perfil, bloquear, e-mail de envio e
pasta de dados."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from core import datastore
from core.users import ROLES, ST_ACTIVE, ST_APPROVAL, ST_BLOCKED, STATUS_LABEL, AuthError, User, UserStore
from ui.login_dialog import _CSS, SmtpDialog


class AdminDialog(QDialog):
    def __init__(self, admin: User, store: UserStore | None = None, parent=None):
        super().__init__(parent)
        self.admin, self.store = admin, store or UserStore()
        self.setWindowTitle("Usuários do VRI360 (TI)")
        self.setStyleSheet(_CSS)
        self.resize(900, 460)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Libere os cadastros confirmados e defina o perfil de cada usuário. "
                             "As permissões de cada perfil serão definidas numa próxima etapa; "
                             "por enquanto o TI acessa tudo, inclusive esta tela."))
        self.tbl = QTableWidget(0, 6)
        self.tbl.setHorizontalHeaderLabels(["Nome", "Usuário", "E-mail", "Situação", "Perfil", "Último acesso"])
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.NoEditTriggers)
        lay.addWidget(self.tbl)
        hb = QHBoxLayout()
        for text, slot in (("Liberar / salvar perfil", self._approve), ("Bloquear", lambda: self._block(True)),
                           ("Desbloquear", lambda: self._block(False)), ("Apagar cadastro não liberado", self._delete)):
            b = QPushButton(text, objectName="primary" if text.startswith("Liberar") else "")
            b.clicked.connect(slot)
            hb.addWidget(b)
        hb.addStretch()
        b = QPushButton("E-mail de envio…")
        b.clicked.connect(lambda: SmtpDialog(self).exec())
        hb.addWidget(b)
        b = QPushButton("Pasta de dados…")
        b.clicked.connect(self._folder)
        hb.addWidget(b)
        lay.addLayout(hb)
        self.lbl_dir = QLabel()
        self.lbl_dir.setStyleSheet("color:#555;")
        lay.addWidget(self.lbl_dir)
        self.refresh()

    def refresh(self):
        users = self.store.list()
        self.tbl.setRowCount(len(users))
        colors = {ST_APPROVAL: "#FFF3CD", ST_BLOCKED: "#FDECEA", ST_ACTIVE: None}
        for r, u in enumerate(users):
            row = self.store._row(u.login)
            vals = [u.nome, u.login, u.email, STATUS_LABEL.get(u.status, u.status), None, row["ultimo_acesso"]]
            for c, v in enumerate(vals):
                if c == 4:
                    cb = QComboBox()
                    cb.addItem("— definir —", "")
                    for role in ROLES:
                        cb.addItem(role, role)
                    cb.setCurrentIndex(max(0, cb.findData(u.perfil)))
                    self.tbl.setCellWidget(r, 4, cb)
                    continue
                it = QTableWidgetItem(v or "")
                it.setData(Qt.UserRole, u.login)
                col = colors.get(u.status, "#EEEEEE")
                if col:
                    it.setBackground(QColor(col))
                self.tbl.setItem(r, c, it)
        self.lbl_dir.setText(f"Dados (usuários, clientes, projetos e orçamentos): {datastore.data_dir()}")

    def _sel(self):
        r = self.tbl.currentRow()
        if r < 0:
            QMessageBox.information(self, "VRI360", "Selecione um usuário na lista.")
            return None, None
        return self.tbl.item(r, 0).data(Qt.UserRole), self.tbl.cellWidget(r, 4).currentData()

    def _run(self, fn):
        try:
            fn()
        except AuthError as e:
            QMessageBox.warning(self, "VRI360", str(e))
        self.refresh()

    def _approve(self):
        login, role = self._sel()
        if not login:
            return
        if not role:
            QMessageBox.information(self, "VRI360", "Escolha o perfil na coluna Perfil.")
            return
        u = self.store.get(login)
        if u.status == ST_ACTIVE:
            self._run(lambda: self.store.set_role(self.admin, login, role))
        else:
            self._run(lambda: self.store.approve(self.admin, login, role))

    def _block(self, on: bool):
        login, _ = self._sel()
        if login:
            self._run(lambda: self.store.set_blocked(self.admin, login, on))

    def _delete(self):
        login, _ = self._sel()
        if login and QMessageBox.question(self, "VRI360", f"Apagar o cadastro de {login}?") == \
                QMessageBox.Yes:
            self._run(lambda: self.store.delete_pending(self.admin, login))

    def _folder(self):
        d = QFileDialog.getExistingDirectory(self, "Pasta de dados (pode ser uma pasta da rede)",
                                             str(datastore.data_dir()))
        if not d:
            return
        from pathlib import Path
        import shutil
        new, cur = Path(d), datastore.data_dir()
        copy = not (new / "vri.db").exists()
        txt = (f"Usar {d} como pasta de dados?\n\n"
               + ("Os dados atuais (usuários, clientes, projetos e orçamentos) serão COPIADOS para lá."
                  if copy else "Essa pasta já tem um banco do VRI360: ele passa a ser usado.")
               + "\n\nVale a partir da próxima vez que o programa abrir.")
        if QMessageBox.question(self, "VRI360", txt) != QMessageBox.Yes:
            return
        try:
            if copy and new.resolve() != cur.resolve():
                new.mkdir(parents=True, exist_ok=True)
                self.store.con.commit()
                if (cur / "vri.db").exists():
                    shutil.copy2(cur / "vri.db", new / "vri.db")
                if (cur / "projetos").exists():
                    shutil.copytree(cur / "projetos", new / "projetos", dirs_exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, "VRI360", f"Não foi possível copiar os dados: {e}")
            return
        datastore.set_data_dir(d)
        self.refresh()
