import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _sem_pergunta_ao_fechar(monkeypatch):
    """A janela pergunta "Salvar o orçamento atual?" ao fechar; nos testes, responde "Não salvar"."""
    try:
        from PySide6.QtWidgets import QMessageBox
    except Exception:          # noqa: BLE001
        return
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Discard))


def pytest_unconfigure(config):
    """Encerra o processo logo após o relatório: na saída do interpretador o Qt (offscreen) às vezes
    destrói janelas de teste fora de ordem ("pure virtual method called"), o que não afeta o programa
    mas derrubaria o código de saída da suíte."""
    import os
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen" and "PySide6.QtWidgets" in sys.modules:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(getattr(config, "_vri_exitstatus", 0))


def pytest_sessionfinish(session, exitstatus):
    session.config._vri_exitstatus = int(exitstatus)
