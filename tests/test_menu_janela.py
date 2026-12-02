"""Barra de menus padrão Windows, abertura sem tela de entrada e Arquivo › Novo orçamento."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from ui.main_window import MainWindow  # noqa: E402

_KEEP: list = []      # janelas vivas até o fim (destruir no meio dos testes derruba o Qt na saída)


def _app():
    return QApplication.instance() or QApplication([])


def test_menus_padrao_e_atalhos():
    _app()
    w = MainWindow()
    menus = [a.text().replace("&", "") for a in w.menuBar().actions()]
    assert menus == ["Arquivo", "Editar", "Exibir", "Ferramentas", "Ajuda"]
    a = w.actions_by_name
    assert a["novo"].shortcut().toString() == "Ctrl+N"
    assert a["abrir"].shortcut().toString() == "Ctrl+O"
    assert a["salvar"].shortcut().toString() == "Ctrl+S"
    assert not a["pdf"].isEnabled()          # sem projeto carregado
    seen = {}
    for act in w.findChildren(type(a["novo"])):
        sc = act.shortcut().toString()
        if sc:
            assert sc not in seen, f"atalho repetido: {sc}"
            seen[sc] = act.text()
    w._skip_close_question = True
    w.close()
    _KEEP.append(w)


def test_novo_orcamento_troca_por_janela_vazia(monkeypatch):
    app = _app()
    w = MainWindow()
    w.show()
    w.result = object()                      # finge um orçamento carregado e salvo
    w._dirty = False
    opened = []
    monkeypatch.setattr(MainWindow, "open_import_dialog", lambda self, paths=None: opened.append(self))
    w.new_quote()
    nova = app._vri_main
    assert nova is not w and nova.result is None and nova.current_project is None
    app.processEvents()
    nova._skip_close_question = True
    nova.close()
    app._vri_main = None
    _KEEP.extend([w, nova])
