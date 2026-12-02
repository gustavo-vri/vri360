"""VRI360 — VRI Indústria Eletrônica S.A.

Uso:
    python main.py                          # abre a interface
    python main.py projeto.zip              # abre a interface já carregando o projeto
    python main.py projeto.zip --pdf saida.pdf [--bom lista.xlsx] [--pnp centroide.txt] [--pth-bot] [--no-pth-top]
                                            # modo linha de comando (sem interface)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# No executável de janela (Windows/macOS) não existe console: evita erro ao usar print().
if sys.stdout is None or sys.stderr is None:
    import os

    _null = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stdout or _null
    sys.stderr = sys.stderr or _null


def run_cli(args) -> int:
    from core.analyzer import AnalysisOptions, analyze_project
    from core.timing import MACHINES, load_params
    from export.pdf_generator import generate_pdf, summary_rows

    tparams = load_params()
    if args.maquina:
        match = [m for m in MACHINES if args.maquina.lower().replace(" ", "") in m.lower().replace(" ", "")]
        if not match:
            print(f"Máquina desconhecida: {args.maquina}. Opções: {', '.join(MACHINES)}")
            return 2
        tparams = tparams.with_machine(match[0])
    from core.timing import OVENS, PRINTERS, PTH_PROCESSES

    def _pick(val, names, what):
        m = [n for n in names if val.lower().replace(" ", "") in n.lower().replace(" ", "")]
        if not m:
            raise SystemExit(f"{what} desconhecido(a): {val}. Opções: {', '.join(names)}")
        return m[0]
    if args.impressora:
        tparams = tparams.with_printer(_pick(args.impressora, PRINTERS, "Impressora"))
    if args.forno:
        tparams = tparams.with_oven(_pick(args.forno, OVENS, "Forno"))
    if args.solda:
        tparams.pth_process = _pick(args.solda, PTH_PROCESSES, "Processo de solda")
    manual = args.pth_bot or args.no_pth_top or args.pth_top
    opts = AnalysisOptions(pth_top=(not args.no_pth_top) if manual else None,
                           pth_bot=bool(args.pth_bot) if manual else None,
                           layers_override=args.layers, height_override=args.height,
                           time_params=tparams, lot_qty=args.lote)
    session = analyze_project(args.source, opts, bom=args.bom, pnp=args.pnp)
    try:
        name = session.project.project_name
        print(f"\n=== VRI360 — {name} ===")
        for cf in session.classified:
            print(f"  {cf.source.relpath:<45} {cf.layer_type.value:<28} ({cf.reason})")
        print()
        for k, v in summary_rows(session.result, name):
            print(f"  {k:<32} {v}")
        for w in session.result.warnings:
            print(f"  ! {w}")
        from core.shipping import ShippingParams, plan_for_result
        ship = plan_for_result(session.result, opts.lot_qty,
                               ShippingParams.load())
        report = generate_pdf(args.pdf, session.board, session.result, session.classified, name,
                              pth_sides=session.result.pth_sides_detected if not manual
                              else (opts.pth_top, opts.pth_bot), time_params=tparams, shipping=ship)
        print(f"\nPDF gerado: {report.path} ({report.pages} páginas; desenhos: {', '.join(report.sections)})")
    finally:
        session.project.cleanup()
    return 0


def run_gui(source: str | None) -> int:
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    app = QApplication(sys.argv)
    app.setApplicationName("VRI360")
    app.setOrganizationName("VRI Indústria Eletrônica S.A.")
    app.setStyle("Fusion")
    if sys.platform == "win32":
        app.setFont(QFont("Segoe UI", 9))
    from core.paths import resource_path
    from PySide6.QtGui import QIcon
    icon = resource_path("assets/icon.png")
    if icon.exists():
        app.setWindowIcon(QIcon(str(icon)))
    from core import crashlog
    from PySide6.QtWidgets import QMessageBox
    crashlog.install(lambda msg: QMessageBox.warning(None, "VRI360", msg))
    # Login por usuário/senha (ui/login_dialog.py, core/users.py) fica pronto no código, mas DESLIGADO
    # por enquanto: o programa abre direto na tela de clientes e projetos.
    win = MainWindow()
    app._vri_main = win
    win.showMaximized()
    if source:
        win.load_source(source)
    # sem tela de entrada: o programa abre direto na janela principal; clientes e projetos ficam em
    # Arquivo › Abrir projeto salvo (Ctrl+O) e são pedidos ao salvar o orçamento (Ctrl+S)
    return app.exec()


def main() -> int:
    from core.version import __version__

    # macOS passa "-psn_..." ao abrir pelo Finder em versões antigas: ignorar
    sys.argv = [a for a in sys.argv if not a.startswith("-psn_")]
    p = argparse.ArgumentParser(description="VRI360 — análise de Gerber/Drill para orçamento")
    p.add_argument("--version", action="version", version=f"VRI360 {__version__}")
    p.add_argument("source", nargs="?", help="Arquivo .zip ou pasta do projeto")
    p.add_argument("--pdf", help="Gera o PDF técnico sem abrir a interface")
    p.add_argument("--pth-top", action="store_true", help="Confirma PTH inserido pelo lado TOP")
    p.add_argument("--pth-bot", action="store_true", help="Confirma PTH inserido pelo lado BOT")
    p.add_argument("--no-pth-top", action="store_true", help="PTH NÃO inserido pelo lado TOP")
    p.add_argument("--layers", type=int, help="Sobrescreve o número de layers")
    p.add_argument("--height", type=float, help="Sobrescreve a altura estimada de montagem (mm)")
    p.add_argument("--bom", help="Lista de materiais opcional (.xlsx, .xls, .csv, .txt)")
    p.add_argument("--maquina", help="Pick & place: 'CP743ME', 'Fuji AIM', 'Mydata MY100' ou 'MannCorp' "
                   "(padrão: a última usada)")
    p.add_argument("--impressora", help="Impressora de pasta: 'EKRA E1', 'EKRA X3' ou 'Larese'")
    p.add_argument("--forno", help="Forno de refusão: 'Heller' ou 'MR1243'")
    p.add_argument("--solda", help="Solda PTH: 'Delta 5', 'Nousstar', 'Seletiva', 'Refusão' ou 'Manual'")
    p.add_argument("--pnp", help="Pick & Place / centroide opcional (.txt, .csv, .pos, .xlsx)")
    p.add_argument("--lote", type=int, default=100, help="Tamanho do lote para o tempo total (padrão 100)")
    args = p.parse_args()
    if args.pdf:
        if not args.source:
            p.error("--pdf exige o arquivo .zip ou a pasta do projeto")
        return run_cli(args)
    return run_gui(args.source)


if __name__ == "__main__":
    sys.exit(main())
