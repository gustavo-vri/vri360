"""Usuários do VRI360: cadastro, confirmação do e-mail por código, liberação pelo TI e login.

Fluxo:
1. Cadastro (nome, e-mail, login, senha) → um código de 6 dígitos vai para o e-mail informado.
2. O usuário digita o código → status "aguardando liberação".
3. O TI libera o usuário e define o perfil (Comprador, Orçamentos, Vendas, Engenharia ou TI).
4. Login com usuário e senha.
O primeiro usuário cadastrado no banco é o TI: depois de confirmar o e-mail ele já entra liberado.

Segurança: a senha é guardada só como hash PBKDF2-SHA256 (salt próprio, 240 mil iterações); o código
de confirmação também (expira em 15 min, 5 tentativas). Depois de 5 senhas erradas seguidas, o login
fica travado por 5 minutos."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass

from core import datastore
from core.mailer import SmtpConfig, load_smtp, send_mail

ROLES = ["Comprador", "Orçamentos", "Vendas", "Engenharia", "TI"]
ADMIN = "TI"

ST_EMAIL = "pendente_email"          # cadastro feito, falta o código do e-mail
ST_APPROVAL = "aguardando_liberacao"  # e-mail confirmado, falta o TI liberar
ST_ACTIVE = "ativo"
ST_BLOCKED = "bloqueado"
STATUS_LABEL = {ST_EMAIL: "Aguardando código do e-mail", ST_APPROVAL: "Aguardando liberação do TI",
                ST_ACTIVE: "Ativo", ST_BLOCKED: "Bloqueado"}

CODE_TTL = 15 * 60
MAX_TRIES = 5
LOCK_S = 5 * 60
_ITER = 240_000


class AuthError(Exception):
    pass


@dataclass
class User:
    id: int
    login: str
    nome: str
    email: str
    perfil: str
    status: str

    @property
    def is_admin(self) -> bool:
        return self.perfil == ADMIN

    def can(self, area: str) -> bool:
        """Permissão por área. Por enquanto: TI acessa tudo; os demais perfis acessam o programa
        inteiro até as permissões de cada perfil serem definidas (próxima etapa)."""
        return self.is_admin or area != "admin"


def hash_secret(secret: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), salt, _ITER)
    return f"pbkdf2_sha256${_ITER}${salt.hex()}${dk.hex()}"


def check_secret(secret: str, stored: str) -> bool:
    try:
        _alg, it, salt, dk = stored.split("$")
        calc = hashlib.pbkdf2_hmac("sha256", secret.encode("utf-8"), bytes.fromhex(salt), int(it))
        return hmac.compare_digest(calc.hex(), dk)
    except (ValueError, AttributeError):
        return False


def password_problem(pw: str) -> str:
    if len(pw) < 8:
        return "A senha precisa ter pelo menos 8 caracteres."
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        return "A senha precisa ter letras e números."
    return ""


_RE_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_LOGIN = re.compile(r"^[A-Za-z0-9._-]{3,30}$")


class UserStore:
    def __init__(self, con=None, smtp: SmtpConfig | None = None, mail=send_mail, now=time.time):
        self.con = con or datastore.connect()
        self._smtp = smtp
        self._mail = mail
        self._now = now

    @property
    def smtp(self) -> SmtpConfig:
        return self._smtp or load_smtp()

    # ------------------------------------------------------------ consultas --
    def count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]

    def first_run(self) -> bool:
        """Nenhum usuário ativo ainda: o próximo cadastro confirmado vira o TI."""
        return self.con.execute("SELECT COUNT(*) FROM usuarios WHERE status=? AND perfil=?",
                                (ST_ACTIVE, ADMIN)).fetchone()[0] == 0

    def _row(self, login: str):
        return self.con.execute("SELECT * FROM usuarios WHERE login=? OR email=?", (login.strip(), login.strip())
                                ).fetchone()

    @staticmethod
    def _user(r) -> User:
        return User(r["id"], r["login"], r["nome"], r["email"], r["perfil"], r["status"])

    def get(self, login: str) -> User | None:
        r = self._row(login)
        return self._user(r) if r else None

    def list(self) -> list[User]:
        return [self._user(r) for r in self.con.execute("SELECT * FROM usuarios ORDER BY status, nome")]

    # ------------------------------------------------------------- cadastro --
    def _send_code(self, r, kind: str) -> None:
        code = f"{secrets.randbelow(1_000_000):06d}"
        self.con.execute("UPDATE usuarios SET codigo_hash=?, codigo_expira=?, codigo_tipo=?, tentativas=0 WHERE id=?",
                         (hash_secret(code), self._now() + CODE_TTL, kind, r["id"]))
        self.con.commit()
        what = "confirmar o seu cadastro" if kind == "cadastro" else "trocar a sua senha"
        body = (f"Olá, {r['nome']}.\n\nO seu código para {what} no VRI360 é:\n\n    {code}\n\n"
                f"Ele vale por 15 minutos. Se não foi você quem pediu, ignore este e-mail.\n\n"
                f"VRI Indústria Eletrônica S.A.")
        self._mail(self.smtp, r["email"], f"VRI360 — código {code}", body)

    def register(self, nome: str, email: str, login: str, senha: str) -> User:
        nome, email, login = nome.strip(), email.strip().lower(), login.strip()
        if not nome:
            raise AuthError("Informe o nome.")
        if not _RE_EMAIL.match(email):
            raise AuthError("E-mail inválido.")
        if not _RE_LOGIN.match(login):
            raise AuthError("Usuário: 3 a 30 caracteres (letras, números, ponto, hífen ou sublinhado).")
        prob = password_problem(senha)
        if prob:
            raise AuthError(prob)
        old = self.con.execute("SELECT * FROM usuarios WHERE login=? OR email=?", (login, email)).fetchone()
        if old is not None:
            if old["status"] == ST_EMAIL and old["email"].lower() == email and old["login"].lower() == login.lower():
                # cadastro refeito antes de confirmar: atualiza e manda novo código
                self.con.execute("UPDATE usuarios SET nome=?, senha_hash=? WHERE id=?",
                                 (nome, hash_secret(senha), old["id"]))
                self.con.commit()
                self._send_code(self._row(login), "cadastro")
                return self.get(login)
            raise AuthError("Já existe um cadastro com este usuário ou e-mail.")
        self.con.execute("INSERT INTO usuarios (login, nome, email, senha_hash) VALUES (?,?,?,?)",
                         (login, nome, email, hash_secret(senha)))
        self.con.commit()
        r = self._row(login)
        try:
            self._send_code(r, "cadastro")
        except Exception:
            self.con.execute("DELETE FROM usuarios WHERE id=?", (r["id"],))   # sem e-mail, sem cadastro
            self.con.commit()
            raise
        return self.get(login)

    def resend_code(self, login: str) -> None:
        r = self._row(login)
        if r is None or r["status"] != ST_EMAIL:
            raise AuthError("Não há cadastro aguardando código para este usuário.")
        self._send_code(r, "cadastro")

    def _check_code(self, r, code: str, kind: str) -> None:
        if r["codigo_tipo"] != kind or not r["codigo_hash"]:
            raise AuthError("Nenhum código pendente. Peça um novo código.")
        if self._now() > r["codigo_expira"]:
            raise AuthError("O código expirou. Peça um novo código.")
        if r["tentativas"] >= MAX_TRIES:
            raise AuthError("Muitas tentativas. Peça um novo código.")
        if not check_secret(code.strip(), r["codigo_hash"]):
            self.con.execute("UPDATE usuarios SET tentativas=tentativas+1 WHERE id=?", (r["id"],))
            self.con.commit()
            raise AuthError("Código incorreto.")

    def confirm_email(self, login: str, code: str) -> User:
        r = self._row(login)
        if r is None or r["status"] != ST_EMAIL:
            raise AuthError("Não há cadastro aguardando código para este usuário.")
        self._check_code(r, code, "cadastro")
        if self.first_run():
            # primeiro usuário do banco: é o TI e já entra liberado
            self.con.execute("UPDATE usuarios SET status=?, perfil=?, codigo_hash='', codigo_tipo='', "
                             "liberado_por='primeiro acesso' WHERE id=?", (ST_ACTIVE, ADMIN, r["id"]))
        else:
            self.con.execute("UPDATE usuarios SET status=?, codigo_hash='', codigo_tipo='' WHERE id=?",
                             (ST_APPROVAL, r["id"]))
        self.con.commit()
        return self.get(login)

    # ---------------------------------------------------------------- login --
    def authenticate(self, login: str, senha: str) -> User:
        r = self._row(login)
        if r is None:
            raise AuthError("Usuário ou senha incorretos.")
        if self._now() < r["bloqueado_ate"]:
            mins = int((r["bloqueado_ate"] - self._now()) // 60) + 1
            raise AuthError(f"Muitas tentativas erradas. Tente de novo em {mins} min.")
        if not check_secret(senha, r["senha_hash"]):
            n = r["tentativas"] + 1
            lock = self._now() + LOCK_S if n >= MAX_TRIES else 0
            self.con.execute("UPDATE usuarios SET tentativas=?, bloqueado_ate=? WHERE id=?",
                             (0 if lock else n, lock, r["id"]))
            self.con.commit()
            raise AuthError("Usuário ou senha incorretos.")
        if r["status"] == ST_EMAIL:
            raise AuthError("Cadastro ainda não confirmado: digite o código enviado ao seu e-mail.")
        if r["status"] == ST_APPROVAL:
            raise AuthError("Cadastro confirmado. Aguarde o TI liberar o seu acesso.")
        if r["status"] == ST_BLOCKED:
            raise AuthError("Usuário bloqueado. Fale com o TI.")
        self.con.execute("UPDATE usuarios SET tentativas=0, bloqueado_ate=0, ultimo_acesso=datetime('now','localtime') "
                         "WHERE id=?", (r["id"],))
        self.con.commit()
        return self._user(r)

    # --------------------------------------------------------- troca de senha --
    def request_reset(self, login_or_email: str) -> None:
        r = self._row(login_or_email)
        if r is None or r["status"] not in (ST_ACTIVE, ST_APPROVAL):
            return                     # não revela se o usuário existe
        self._send_code(r, "senha")

    def reset_password(self, login_or_email: str, code: str, nova: str) -> None:
        r = self._row(login_or_email)
        if r is None:
            raise AuthError("Código incorreto.")
        self._check_code(r, code, "senha")
        prob = password_problem(nova)
        if prob:
            raise AuthError(prob)
        self.con.execute("UPDATE usuarios SET senha_hash=?, codigo_hash='', codigo_tipo='', tentativas=0, "
                         "bloqueado_ate=0 WHERE id=?", (hash_secret(nova), r["id"]))
        self.con.commit()

    # ------------------------------------------------------------- TI (admin) --
    def _require_admin(self, admin: User) -> None:
        if admin is None or not admin.is_admin:
            raise AuthError("Somente o TI pode alterar usuários.")

    def approve(self, admin: User, login: str, perfil: str) -> None:
        self._require_admin(admin)
        if perfil not in ROLES:
            raise AuthError("Perfil inválido.")
        r = self._row(login)
        if r is None:
            raise AuthError("Usuário não encontrado.")
        if r["status"] == ST_EMAIL:
            raise AuthError("O usuário ainda não confirmou o e-mail.")
        self.con.execute("UPDATE usuarios SET status=?, perfil=?, liberado_por=? WHERE id=?",
                         (ST_ACTIVE, perfil, admin.login, r["id"]))
        self.con.commit()

    def set_role(self, admin: User, login: str, perfil: str) -> None:
        self._require_admin(admin)
        if perfil not in ROLES:
            raise AuthError("Perfil inválido.")
        r = self._row(login)
        if r is None:
            raise AuthError("Usuário não encontrado.")
        if r["id"] == admin.id and perfil != ADMIN and self._admins() <= 1:
            raise AuthError("Você é o único TI: defina outro TI antes de mudar o seu perfil.")
        self.con.execute("UPDATE usuarios SET perfil=? WHERE id=?", (perfil, r["id"]))
        self.con.commit()

    def _admins(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM usuarios WHERE perfil=? AND status=?",
                                (ADMIN, ST_ACTIVE)).fetchone()[0]

    def set_blocked(self, admin: User, login: str, blocked: bool) -> None:
        self._require_admin(admin)
        r = self._row(login)
        if r is None:
            raise AuthError("Usuário não encontrado.")
        if r["id"] == admin.id and blocked:
            raise AuthError("Você não pode bloquear o seu próprio usuário.")
        new = ST_BLOCKED if blocked else (ST_ACTIVE if r["perfil"] else ST_APPROVAL)
        self.con.execute("UPDATE usuarios SET status=?, tentativas=0, bloqueado_ate=0 WHERE id=?", (new, r["id"]))
        self.con.commit()

    def delete_pending(self, admin: User, login: str) -> None:
        """Apaga cadastro que nunca foi liberado (ex.: feito por engano)."""
        self._require_admin(admin)
        r = self._row(login)
        if r is None or r["status"] not in (ST_EMAIL, ST_APPROVAL):
            raise AuthError("Só cadastros ainda não liberados podem ser apagados (use Bloquear).")
        self.con.execute("DELETE FROM usuarios WHERE id=?", (r["id"],))
        self.con.commit()
