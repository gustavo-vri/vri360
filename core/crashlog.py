"""Registro de erros: em vez de o programa fechar sem aviso, o erro vai para
``~/.vri_gerberquote/erros.log`` (e para uma mensagem na tela, quando houver interface).

* ``faulthandler`` grava falhas graves do Python/Qt (ex.: acesso inválido de memória) no mesmo arquivo;
* ``sys.excepthook`` e ``threading.excepthook`` gravam exceções não tratadas da tela e das tarefas em
  segundo plano.
O arquivo nunca contém chaves de API: só o tipo do erro, a mensagem e o rastreio do código."""
from __future__ import annotations

import datetime
import faulthandler
import re
import sys
import threading
import traceback
from pathlib import Path

LOG = Path.home() / ".vri_gerberquote" / "erros.log"
_fh = None
_SECRET = re.compile(r"(?i)(api[_-]?key|apikey|secret|token|password|senha|accesskey|signature)([\"'=: ]+)[^\s\"'&,}]+")


def _scrub(text: str) -> str:
    """Tira chaves e tokens que possam aparecer em URLs ou mensagens."""
    text = _SECRET.sub(r"\1\2***", text)
    return re.sub(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "***", text)


def _write(text: str) -> None:
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} =====\n{_scrub(text)}\n")
    except OSError:
        pass


def log_exception(e: BaseException) -> None:
    from core.version import __version__
    _write(f"VRI360 {__version__}\n" + "".join(traceback.format_exception(type(e), e, e.__traceback__)))


def install(show_dialog=None) -> None:
    """Liga o registro. ``show_dialog(msg)`` mostra a mensagem na tela (interface)."""
    global _fh
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        _fh = LOG.open("a", encoding="utf-8")
        faulthandler.enable(_fh, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        pass

    def hook(tp, val, tb):
        log_exception(val if val is not None else tp())
        if show_dialog is not None:
            try:
                show_dialog(f"Ocorreu um erro inesperado ({tp.__name__}: {_scrub(str(val))}).\n\n"
                            f"O programa continua aberto. Detalhes gravados em:\n{LOG}")
            except Exception:  # noqa: BLE001
                pass

    sys.excepthook = hook
    threading.excepthook = lambda a: log_exception(a.exc_value if a.exc_value is not None else a.exc_type())
