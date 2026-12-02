"""Telas de acesso: entrar, criar cadastro, confirmar o código do e-mail, esqueci a senha e
configuração do e-mail de envio (SMTP)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox,
                               QStackedWidget, QVBoxLayout, QWidget)

from core.mailer import SECURITY, MailError, SmtpConfig, load_smtp, save_smtp, send_mail
from core.paths import resource_path
from core.users import AuthError, UserStore
from core.version import __version__

BLUE = "#000099"
LOGO = resource_path("assets/logo_vri.png")
_CSS = f"""
QDialog {{ background: white; }}
QPushButton#primary {{ background:{BLUE}; color:white; font-weight:bold; padding:7px 18px; border-radius:4px; }}
QPushButton#primary:disabled {{ background:#8A8AC8; }}
QPushButton#link {{ border:none; color:{BLUE}; text-decoration: underline; background: transparent; }}
QLineEdit, QSpinBox, QComboBox {{ padding:4px; }}
"""


def _busy(fn):
    """Executa ``fn`` com cursor de espera (envio de e-mail leva alguns segundos)."""
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        return fn()
    finally:
        QApplication.restoreOverrideCursor()


class SmtpDialog(QDialog):
    """Configuração do e-mail que envia os códigos (feita pelo TI)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("E-mail de envio dos códigos (SMTP)")
        self.setStyleSheet(_CSS)
        c = load_smtp()
        lay = QVBoxLayout(self)
        info = QLabel("Conta de e-mail da VRI usada para enviar os códigos de confirmação.<br>"
                      "Microsoft 365: <b>smtp.office365.com</b>, porta 587, STARTTLS · "
                      "Gmail: <b>smtp.gmail.com</b>, 587, STARTTLS (senha de app).")
        info.setWordWrap(True)
        lay.addWidget(info)
        f = QFormLayout()
        self.host = QLineEdit(c.host)
        self.port = QSpinBox(minimum=1, maximum=65535)
        self.port.setValue(c.port)
        self.sec = QComboBox()
        self.sec.addItems(SECURITY)
        self.sec.setCurrentText(c.security)
        self.user = QLineEdit(c.user)
        self.pw = QLineEdit(c.password)
        self.pw.setEchoMode(QLineEdit.Password)
        self.sender = QLineEdit(c.sender)
        self.sender.setPlaceholderText("vazio = o próprio usuário")
        for lab, w in (("Servidor SMTP:", self.host), ("Porta:", self.port), ("Segurança:", self.sec),
                       ("Usuário:", self.user), ("Senha:", self.pw), ("Remetente:", self.sender)):
            f.addRow(lab, w)
        lay.addLayout(f)
        hb = QHBoxLayout()
        bt = QPushButton("Enviar e-mail de teste…")
        bt.clicked.connect(self._test)
        hb.addWidget(bt)
        hb.addStretch()
        lay.addLayout(hb)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def config(self) -> SmtpConfig:
        return SmtpConfig(self.host.text().strip(), self.port.value(), self.sec.currentText(),
                          self.user.text().strip(), self.pw.text(), self.sender.text().strip())

    def _test(self):
        to, ok = QInputDialog.getText(self, "E-mail de teste", "Enviar para:", text=self.user.text().strip())
        if not ok or not to.strip():
            return
        try:
            _busy(lambda: send_mail(self.config(), to.strip(), "VRI360 — teste de e-mail",
                                    "Se você recebeu esta mensagem, o envio de códigos está funcionando."))
            QMessageBox.information(self, "VRI360", f"E-mail de teste enviado para {to.strip()}.")
        except MailError as e:
            QMessageBox.warning(self, "VRI360", str(e))

    def _save(self):
        save_smtp(self.config())
        self.accept()


class LoginDialog(QDialog):
    """Entrar / cadastro / código / esqueci a senha. ``self.user`` fica com o usuário que entrou."""

    def __init__(self, store: UserStore | None = None, parent=None):
        super().__init__(parent)
        self.store = store or UserStore()
        self.user = None
        self.setWindowTitle(f"VRI360 {__version__} — acesso")
        self.setStyleSheet(_CSS)
        self.setMinimumWidth(440)
        lay = QVBoxLayout(self)
        logo = QLabel()
        logo.setAlignment(Qt.AlignCenter)
        logo.setStyleSheet("background:#020094; padding:10px;")
        pm = QPixmap(str(LOGO)) if LOGO.exists() else QPixmap()
        if not pm.isNull():
            logo.setPixmap(pm.scaled(320, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            logo.setText("<span style='color:white; font-size:18pt'><b>VRI</b></span>")
        lay.addWidget(logo)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("background:#FFF7D6; border:1px solid #E6C200; padding:6px;")
        lay.addWidget(self.banner)
        self.pages = QStackedWidget()
        lay.addWidget(self.pages)
        self.pages.addWidget(self._page_login())
        self.pages.addWidget(self._page_register())
        self.pages.addWidget(self._page_code())
        self.pages.addWidget(self._page_reset())
        self._refresh_banner()

    # ----------------------------------------------------------------- páginas --
    def _link(self, text, page):
        b = QPushButton(text, objectName="link")
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda: self.pages.setCurrentIndex(page))
        return b

    def _page_login(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        f = QFormLayout()
        self.l_user = QLineEdit()
        self.l_user.setPlaceholderText("usuário ou e-mail")
        self.l_pw = QLineEdit()
        self.l_pw.setEchoMode(QLineEdit.Password)
        self.l_pw.returnPressed.connect(self._login)
        f.addRow("Usuário:", self.l_user)
        f.addRow("Senha:", self.l_pw)
        v.addLayout(f)
        b = QPushButton("Entrar", objectName="primary")
        b.clicked.connect(self._login)
        b.setDefault(True)
        v.addWidget(b)
        hb = QHBoxLayout()
        for t, pg in (("Criar cadastro", 1), ("Tenho um código", 2), ("Esqueci a senha", 3)):
            hb.addWidget(self._link(t, pg))
        v.addLayout(hb)
        self.btn_smtp = QPushButton("Configurar e-mail de envio (TI)…")
        self.btn_smtp.clicked.connect(self._smtp)
        v.addWidget(self.btn_smtp)
        return w

    def _page_register(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("<b>Novo cadastro</b> — um código será enviado ao e-mail informado."))
        f = QFormLayout()
        self.r_nome, self.r_email, self.r_login = QLineEdit(), QLineEdit(), QLineEdit()
        self.r_pw, self.r_pw2 = QLineEdit(), QLineEdit()
        for e in (self.r_pw, self.r_pw2):
            e.setEchoMode(QLineEdit.Password)
        self.r_pw.setPlaceholderText("mínimo 8 caracteres, letras e números")
        for lab, e in (("Nome:", self.r_nome), ("E-mail:", self.r_email), ("Usuário:", self.r_login),
                       ("Senha:", self.r_pw), ("Repita a senha:", self.r_pw2)):
            f.addRow(lab, e)
        v.addLayout(f)
        b = QPushButton("Cadastrar e enviar código", objectName="primary")
        b.clicked.connect(self._register)
        v.addWidget(b)
        v.addWidget(self._link("Voltar", 0))
        return w

    def _page_code(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("<b>Confirmar e-mail</b> — digite o código de 6 dígitos recebido."))
        f = QFormLayout()
        self.c_user, self.c_code = QLineEdit(), QLineEdit()
        self.c_code.setMaxLength(6)
        self.c_code.setPlaceholderText("000000")
        f.addRow("Usuário:", self.c_user)
        f.addRow("Código:", self.c_code)
        v.addLayout(f)
        b = QPushButton("Confirmar", objectName="primary")
        b.clicked.connect(self._confirm)
        v.addWidget(b)
        hb = QHBoxLayout()
        r = QPushButton("Reenviar código", objectName="link")
        r.clicked.connect(self._resend)
        hb.addWidget(r)
        hb.addWidget(self._link("Voltar", 0))
        v.addLayout(hb)
        return w

    def _page_reset(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(QLabel("<b>Trocar a senha</b> — o código vai para o e-mail do cadastro."))
        f = QFormLayout()
        self.p_user, self.p_code, self.p_pw, self.p_pw2 = QLineEdit(), QLineEdit(), QLineEdit(), QLineEdit()
        for e in (self.p_pw, self.p_pw2):
            e.setEchoMode(QLineEdit.Password)
        f.addRow("Usuário ou e-mail:", self.p_user)
        bs = QPushButton("Enviar código")
        bs.clicked.connect(self._send_reset)
        f.addRow("", bs)
        f.addRow("Código:", self.p_code)
        f.addRow("Nova senha:", self.p_pw)
        f.addRow("Repita a senha:", self.p_pw2)
        v.addLayout(f)
        b = QPushButton("Trocar senha", objectName="primary")
        b.clicked.connect(self._reset)
        v.addWidget(b)
        v.addWidget(self._link("Voltar", 0))
        return w

    # ------------------------------------------------------------------ ações --
    def _refresh_banner(self):
        first = self.store.first_run()
        smtp_ok = load_smtp().ready()
        msgs = []
        if first:
            msgs.append("<b>Primeiro acesso.</b> O primeiro usuário cadastrado será o <b>TI</b> (acesso total) "
                        "e libera os demais.")
        if not smtp_ok:
            msgs.append("Configure antes o <b>e-mail de envio</b> dos códigos (botão abaixo).")
        self.banner.setText("<br>".join(msgs))
        self.banner.setVisible(bool(msgs))
        self.btn_smtp.setVisible(first or not smtp_ok)
        if first and not self.store.count():
            self.pages.setCurrentIndex(1 if smtp_ok else 0)

    def _msg(self, text, warn=False):
        (QMessageBox.warning if warn else QMessageBox.information)(self, "VRI360", text)

    def _smtp(self):
        if SmtpDialog(self).exec():
            self._refresh_banner()

    def _login(self):
        try:
            self.user = self.store.authenticate(self.l_user.text(), self.l_pw.text())
        except AuthError as e:
            self.l_pw.clear()
            self._msg(str(e), True)
            return
        self.accept()

    def _register(self):
        if self.r_pw.text() != self.r_pw2.text():
            self._msg("As senhas não conferem.", True)
            return
        try:
            u = _busy(lambda: self.store.register(self.r_nome.text(), self.r_email.text(), self.r_login.text(),
                                                  self.r_pw.text()))
        except (AuthError, MailError) as e:
            self._msg(str(e), True)
            return
        self.c_user.setText(u.login)
        self.pages.setCurrentIndex(2)
        self._msg(f"Código enviado para {u.email}. Ele vale por 15 minutos.")

    def _confirm(self):
        try:
            u = self.store.confirm_email(self.c_user.text(), self.c_code.text())
        except AuthError as e:
            self._msg(str(e), True)
            return
        self.l_user.setText(u.login)
        self.pages.setCurrentIndex(0)
        if u.is_admin:
            self._msg("E-mail confirmado. Você é o TI do VRI360: já pode entrar.")
        else:
            self._msg("E-mail confirmado. Aguarde o TI liberar o seu acesso e definir o seu perfil.")
        self._refresh_banner()

    def _resend(self):
        try:
            _busy(lambda: self.store.resend_code(self.c_user.text()))
            self._msg("Novo código enviado.")
        except (AuthError, MailError) as e:
            self._msg(str(e), True)

    def _send_reset(self):
        try:
            _busy(lambda: self.store.request_reset(self.p_user.text()))
        except MailError as e:
            self._msg(str(e), True)
            return
        self._msg("Se o usuário existir, o código foi enviado ao e-mail do cadastro.")

    def _reset(self):
        if self.p_pw.text() != self.p_pw2.text():
            self._msg("As senhas não conferem.", True)
            return
        try:
            self.store.reset_password(self.p_user.text(), self.p_code.text(), self.p_pw.text())
        except AuthError as e:
            self._msg(str(e), True)
            return
        self.l_user.setText(self.p_user.text())
        self.pages.setCurrentIndex(0)
        self._msg("Senha trocada. Entre com a nova senha.")
