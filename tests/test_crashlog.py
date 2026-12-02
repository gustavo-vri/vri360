"""Erros vão para o log (sem chaves de API) e as tarefas da aba 7 ficam vivas até responder."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_log_sem_chaves(tmp_path, monkeypatch):
    from core import crashlog
    monkeypatch.setattr(crashlog, "LOG", tmp_path / "erros.log")
    try:
        raise RuntimeError("falhou https://api.mouser.com/api/v1/search?apiKey=0f0f0f0f-aaaa-bbbb-cccc-0123456789ab")
    except RuntimeError as e:
        crashlog.log_exception(e)
    txt = (tmp_path / "erros.log").read_text(encoding="utf-8")
    assert "RuntimeError" in txt and "0f0f0f0f" not in txt and "apiKey=***" in txt


def test_tarefa_fica_viva_ate_entregar_o_resultado():
    from PySide6.QtCore import QThreadPool, QTimer
    from PySide6.QtWidgets import QApplication
    import time
    app = QApplication.instance() or QApplication([])
    from ui.pricing_tab import _Job
    got = []

    def start():
        j = _Job(lambda _p: (time.sleep(0.3), "ok")[1])
        j.sig.done.connect(got.append)
        QThreadPool.globalInstance().start(j)          # nenhuma referência local depois daqui
    start()
    import gc
    gc.collect()
    assert len(_Job._live) >= 1
    t0 = time.time()
    while not got and time.time() - t0 < 5:
        app.processEvents()
        time.sleep(0.02)
    assert got == ["ok"]


def test_mouser_chave_invalida_explica_e_limpa_a_chave():
    import pytest
    from core.pricing import ApiError, Credentials, MouserProvider
    seen = {}

    def transport(method, url, headers=None, data=None, json_body=None, **_):
        seen["url"] = url
        return {"Errors": [{"Id": 0, "Code": "Invalid", "Message": "Invalid unique identifier.",
                            "ResourceKey": "InvalidIdentifier"}], "SearchResults": None}
    c = Credentials(mouser_api_key=' "0000aaaa-1111-2222-3333-444455556666"​ ')
    with pytest.raises(ApiError) as ei:
        MouserProvider(c, transport=transport, sleep=lambda *_: None).test()
    assert "SEARCH API" in str(ei.value)
    assert seen["url"].endswith("apiKey=0000aaaa-1111-2222-3333-444455556666")
