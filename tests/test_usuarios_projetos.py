"""Usuários (cadastro, código por e-mail, liberação pelo TI, login) e clientes/projetos/orçamentos salvos."""
import re

import pytest

from core import datastore
from core.mailer import SmtpConfig, send_mail
from core.projects import ProjectStore
from core.users import (ST_ACTIVE, ST_APPROVAL, ST_BLOCKED, AuthError, UserStore)


class Box:
    def __init__(self):
        self.sent = []

    def __call__(self, cfg, to, subject, body):
        self.sent.append((to, subject, body))

    def code(self):
        return re.search(r"\b(\d{6})\b", self.sent[-1][2]).group(1)


@pytest.fixture
def env(tmp_path):
    con = datastore.connect(tmp_path)
    box = Box()
    clock = [1000.0]
    us = UserStore(con, smtp=SmtpConfig(host="x", sender="a@b.c"), mail=box, now=lambda: clock[0])
    return us, box, clock, tmp_path


def test_primeiro_usuario_vira_ti_e_os_outros_esperam_liberacao(env):
    us, box, clock, _ = env
    assert us.first_run()
    us.register("Gustavo", "gustavo@vri.com.br", "gustavo", "senha1234")
    assert box.sent[-1][0] == "gustavo@vri.com.br"
    with pytest.raises(AuthError, match="não confirmado"):
        us.authenticate("gustavo", "senha1234")
    ti = us.confirm_email("gustavo", box.code())
    assert ti.status == ST_ACTIVE and ti.perfil == "TI" and ti.is_admin
    assert us.authenticate("gustavo", "senha1234").is_admin
    assert us.authenticate("gustavo@vri.com.br", "senha1234").login == "gustavo"     # entra pelo e-mail também

    us.register("Ana", "ana@vri.com.br", "ana", "compras2026")
    u = us.confirm_email("ana", box.code())
    assert u.status == ST_APPROVAL and u.perfil == ""
    with pytest.raises(AuthError, match="Aguarde o TI"):
        us.authenticate("ana", "compras2026")
    with pytest.raises(AuthError, match="Somente o TI"):
        us.approve(u, "ana", "Comprador")
    us.approve(ti, "ana", "Comprador")
    a = us.authenticate("ana", "compras2026")
    assert a.perfil == "Comprador" and not a.is_admin and a.can("orcamento") and not a.can("admin")
    us.set_blocked(ti, "ana", True)
    assert us.get("ana").status == ST_BLOCKED
    with pytest.raises(AuthError, match="bloqueado"):
        us.authenticate("ana", "compras2026")
    with pytest.raises(AuthError, match="único TI"):
        us.set_role(ti, "gustavo", "Vendas")


def test_codigo_errado_expirado_e_senha_fraca(env):
    us, box, clock, _ = env
    with pytest.raises(AuthError, match="8 caracteres"):
        us.register("X", "x@vri.com.br", "xx1", "abc12")
    with pytest.raises(AuthError, match="letras e números"):
        us.register("X", "x@vri.com.br", "xx1", "abcdefghij")
    us.register("X", "x@vri.com.br", "xx1", "abcdefg12")
    with pytest.raises(AuthError, match="incorreto"):
        us.confirm_email("xx1", "000000" if box.code() != "000000" else "111111")
    clock[0] += 16 * 60
    with pytest.raises(AuthError, match="expirou"):
        us.confirm_email("xx1", box.code())
    us.resend_code("xx1")
    assert us.confirm_email("xx1", box.code()).status == ST_ACTIVE
    with pytest.raises(AuthError, match="Já existe"):
        us.register("Y", "x@vri.com.br", "outro", "abcdefg12")


def test_senha_errada_trava_e_troca_de_senha(env):
    us, box, clock, _ = env
    us.register("G", "g@vri.com.br", "gus", "abcdefg12")
    us.confirm_email("gus", box.code())
    for _ in range(5):
        with pytest.raises(AuthError):
            us.authenticate("gus", "errada123")
    with pytest.raises(AuthError, match="Tente de novo"):
        us.authenticate("gus", "abcdefg12")
    clock[0] += 6 * 60
    assert us.authenticate("gus", "abcdefg12").login == "gus"
    us.request_reset("g@vri.com.br")
    us.reset_password("gus", box.code(), "novaSenha9")
    assert us.authenticate("gus", "novaSenha9")
    n = len(box.sent)
    us.request_reset("ninguem")                         # não revela se o usuário existe
    assert len(box.sent) == n


def test_senha_guardada_so_como_hash(env):
    us, box, *_ = env
    us.register("G", "g@vri.com.br", "gus", "abcdefg12")
    row = us.con.execute("SELECT senha_hash, codigo_hash FROM usuarios").fetchone()
    assert "abcdefg12" not in row[0] and row[0].startswith("pbkdf2_sha256$") and box.code() not in row[1]


def test_falha_no_email_nao_deixa_cadastro_pela_metade(tmp_path):
    def broken(*a):
        raise OSError("sem rede")
    us = UserStore(datastore.connect(tmp_path), smtp=SmtpConfig(host="x", sender="a@b.c"), mail=broken)
    with pytest.raises(OSError):
        us.register("G", "g@vri.com.br", "gus", "abcdefg12")
    assert us.count() == 0


def test_envio_smtp_monta_a_mensagem():
    sent = {}

    class FakeSMTP:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): sent["login"] = (u, p)
        def send_message(self, m): sent["msg"] = m
    cfg = SmtpConfig(host="smtp.office365.com", port=587, user="orcamentos@vri.com.br", password="s")
    send_mail(cfg, "x@vri.com.br", "VRI360 — código 123456", "corpo", smtp_factory=lambda c: FakeSMTP())
    assert sent["login"][0] == "orcamentos@vri.com.br" and sent["msg"]["To"] == "x@vri.com.br"
    assert "orcamentos@vri.com.br" in sent["msg"]["From"]


def test_clientes_projetos_e_ultimo_orcamento(tmp_path):
    ps = ProjectStore(folder=tmp_path)
    p1 = ps.add_project("Eassa", "João", "JV0151", 100, "gustavo")
    p2 = ps.add_project("EASSA", "", "V29-151R02", 250, "gustavo")      # mesma empresa (sem diferenciar maiúsculas)
    assert len(ps.clients()) == 1 and {p.nome for p in ps.projects(p1.cliente_id)} == {"JV0151", "V29-151R02"}
    assert p2.contato == "João"
    with pytest.raises(ValueError, match="já tem um projeto"):
        ps.add_project("Eassa", "", "jv0151", 10)
    # arquivos de entrada copiados para a pasta do projeto
    g = tmp_path / "in" / "placa.zip"
    g.parent.mkdir()
    g.write_bytes(b"PK")
    (tmp_path / "in" / "bom.xls").write_bytes(b"x")
    ps.store_inputs(p1.id, str(g), str(tmp_path / "in" / "bom.xls"))
    g.unlink()
    inp = ps.inputs(p1.id)
    assert inp["gerber"].endswith("placa.zip") and "arquivos" in inp["gerber"] and "pnp" not in inp
    # orçamento salvo e reaberto
    q = ps.save_quote(p1.id, "gustavo", 120, {"mcl_pct": 18.0}, {3: 4.5},
                      {"preco_lote": 12345.6, "total_nf": 13000.0},
                      write_xlsx=lambda path: path.write_bytes(b"xlsx"), xlsx_name="Orcamento.xlsx")
    assert ps.last_quote(p1.id).id == q.id and q.preco_lote == 12345.6 and q.xlsx.name == "Orcamento.xlsx"
    assert ps.project(p1.id).lote == 120
    params, manual = ps.quote_state(q)
    assert params["mcl_pct"] == 18.0 and manual == {3: 4.5}
    assert ps.last_quote(p2.id) is None
