"""Telas de acesso e de projetos (offscreen): primeiro acesso vira TI, novo usuário espera liberação,
projeto novo, salvar orçamento e reabrir com o último orçamento."""
import os
import re

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def _wait(cond, n=100):
    from PySide6.QtCore import QEventLoop, QTimer
    for _ in range(n):
        if cond():
            return True
        loop = QEventLoop()
        QTimer.singleShot(100, loop.quit)
        loop.exec()
    return cond()


@pytest.fixture
def ui(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from core import datastore, mailer
    monkeypatch.setattr(datastore, "data_dir", lambda: tmp_path / "dados")
    monkeypatch.setattr(mailer, "EMAIL_FILE", tmp_path / "email.json")
    mailer.save_smtp(mailer.SmtpConfig(host="smtp.teste", sender="orcamentos@vri.com.br"), tmp_path / "email.json")
    msgs = []
    for name in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, name, staticmethod(lambda *a, **k: msgs.append(a[2] if len(a) > 2 else "")))
    app = QApplication.instance() or QApplication([])
    return app, msgs, tmp_path


def test_fluxo_de_acesso(ui, monkeypatch):
    app, msgs, tmp = ui
    import ui.login_dialog as L
    from core.users import UserStore
    from core.mailer import load_smtp
    sent = []
    store = UserStore(smtp=load_smtp(tmp / "email.json"), mail=lambda c, to, s, b: sent.append((to, b)))
    code = lambda: re.search(r"\b(\d{6})\b", sent[-1][1]).group(1)       # noqa: E731
    monkeypatch.setattr(L, "load_smtp", lambda: load_smtp(tmp / "email.json"))

    d = L.LoginDialog(store)
    assert d.pages.currentIndex() == 1 and "Primeiro acesso" in d.banner.text()
    d.r_nome.setText("Gustavo Ventura"); d.r_email.setText("gustavo@vri.com.br"); d.r_login.setText("gustavo")
    d.r_pw.setText("Vri2026ok"); d.r_pw2.setText("Vri2026ok")
    d._register()
    assert sent[-1][0] == "gustavo@vri.com.br" and d.pages.currentIndex() == 2
    d.c_code.setText(code()); d._confirm()
    assert "Você é o TI" in msgs[-1]
    d.l_user.setText("gustavo"); d.l_pw.setText("Vri2026ok"); d._login()
    assert d.user is not None and d.user.is_admin

    d2 = L.LoginDialog(store)
    assert d2.pages.currentIndex() == 0 and not d2.banner.isVisible()
    d2.pages.setCurrentIndex(1)
    d2.r_nome.setText("Ana"); d2.r_email.setText("ana@vri.com.br"); d2.r_login.setText("ana")
    d2.r_pw.setText("Compras01"); d2.r_pw2.setText("Compras01")
    d2._register(); d2.c_code.setText(code()); d2._confirm()
    assert "Aguarde o TI" in msgs[-1]
    d2.l_user.setText("ana"); d2.l_pw.setText("Compras01"); d2._login()
    assert d2.user is None and "Aguarde o TI" in msgs[-1]

    from ui.admin_dialog import AdminDialog
    adm = AdminDialog(d.user, store)
    row = next(r for r in range(adm.tbl.rowCount()) if adm.tbl.item(r, 1).text() == "ana")
    adm.tbl.selectRow(row)
    cb = adm.tbl.cellWidget(row, 4)
    cb.setCurrentIndex(cb.findData("Orçamentos"))
    adm._approve()
    d2.l_pw.setText("Compras01")                     # a senha é apagada depois de uma tentativa recusada
    d2._login()
    assert d2.user is not None and d2.user.perfil == "Orçamentos"


def test_projeto_salvar_e_reabrir(ui):
    app, msgs, tmp = ui
    from core.projects import ProjectStore
    from core.users import User
    from tests.synthetic import scenario_4l_smdtop_pth
    from ui.main_window import MainWindow
    from ui.start_dialog import StartDialog

    user = User(1, "gustavo", "Gustavo", "g@vri.com.br", "TI", "ativo")
    s = StartDialog(user, ProjectStore())
    s.n_emp.setEditText("Eassa"); s.n_cont.setText("João"); s.n_proj.setText("JV0151"); s.n_lot.setValue(250)
    s._add()
    proj = s.project
    assert proj is not None and proj.lote == 250

    w = MainWindow(user=user)
    w.open_import_dialog = lambda *a: None          # sem diálogo no teste
    w.open_project(proj)
    assert w.spin_lot.value() == 250 and "JV0151" in w.windowTitle()
    z = scenario_4l_smdtop_pth(tmp / "placa.zip")
    w.load_source(str(z))
    assert _wait(lambda: w.result is not None)
    w.pricing_tab.sp["mcl_pct"].setValue(22.0)
    w.pricing_tab._params_changed()
    w.save_quote()
    ps = ProjectStore()
    q = ps.last_quote(proj.id)
    assert q is not None and q.usuario == "gustavo" and q.lote == 250
    assert ps.quote_state(q)[0]["mcl_pct"] == 22.0
    assert ps.inputs(proj.id)["gerber"].endswith("placa.zip")
    z.unlink()                                       # o arquivo original some: o projeto tem a cópia
    w.close()

    w2 = MainWindow(user=user)
    w2.pricing_tab.sp["mcl_pct"].setValue(10.0)
    w2.pricing_tab._params_changed()
    w2.open_project(ps.project(proj.id))
    assert w2.pricing_tab.params.mcl_pct == 22.0
    assert _wait(lambda: w2.result is not None)
    assert w2.spin_layers.value() == 4
    s2 = StartDialog(user, ps)
    assert s2.tbl.rowCount() == 1 and s2.tbl.item(0, 0).text() == "JV0151" and s2.tbl.item(0, 6).text() == "gustavo"
    w2.close()
    app.processEvents()
