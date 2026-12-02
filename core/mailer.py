"""Envio de e-mail (SMTP) para os códigos de confirmação de cadastro e de troca de senha.

A configuração (servidor, porta, segurança, usuário, senha e remetente) é feita pelo TI e fica só no
computador, em ``~/.vri_gerberquote/email.json`` (permissão 600 no Linux/macOS).
Exemplos: Microsoft 365 → smtp.office365.com, 587, STARTTLS; Gmail → smtp.gmail.com, 587, STARTTLS
(com "senha de app"); servidor próprio da VRI → conforme o provedor."""
from __future__ import annotations

import json
import os
import smtplib
import ssl
from dataclasses import asdict, dataclass, fields
from email.message import EmailMessage
from pathlib import Path

EMAIL_FILE = Path.home() / ".vri_gerberquote" / "email.json"
SECURITY = ["STARTTLS", "SSL/TLS", "Nenhuma"]


@dataclass
class SmtpConfig:
    host: str = ""
    port: int = 587
    security: str = "STARTTLS"
    user: str = ""
    password: str = ""
    sender: str = ""              # remetente (vazio = usuário)
    sender_name: str = "VRI360"

    def ready(self) -> bool:
        return bool(self.host.strip() and (self.sender.strip() or self.user.strip()))


class MailError(Exception):
    pass


def load_smtp(path: Path = EMAIL_FILE) -> SmtpConfig:
    c = SmtpConfig()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for f in fields(SmtpConfig):
            if f.name in data:
                setattr(c, f.name, type(getattr(c, f.name))(data[f.name]))
    except (OSError, ValueError, TypeError):
        pass
    return c


def save_smtp(c: SmtpConfig, path: Path = EMAIL_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(c), indent=1, ensure_ascii=False), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def send_mail(c: SmtpConfig, to: str, subject: str, body: str, smtp_factory=None) -> None:
    if not c.ready():
        raise MailError("E-mail de envio não configurado (peça ao TI para configurar o SMTP).")
    msg = EmailMessage()
    sender = c.sender.strip() or c.user.strip()
    msg["From"] = f"{c.sender_name} <{sender}>" if c.sender_name else sender
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        if smtp_factory is not None:
            s = smtp_factory(c)
        elif c.security == "SSL/TLS":
            s = smtplib.SMTP_SSL(c.host, c.port, timeout=20, context=ssl.create_default_context())
        else:
            s = smtplib.SMTP(c.host, c.port, timeout=20)
        with s:
            if smtp_factory is None and c.security == "STARTTLS":
                s.starttls(context=ssl.create_default_context())
            if c.user:
                s.login(c.user, c.password)
            s.send_message(msg)
    except smtplib.SMTPAuthenticationError as e:
        raise MailError("O servidor de e-mail recusou o usuário/senha do SMTP "
                        "(Microsoft 365/Gmail podem exigir senha de app).") from e
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"Não foi possível enviar o e-mail: {e}") from e
