"""Diálogo de parâmetros de tempo, com as máquinas da VRI (IPC-1720A), salvo em ~/.vri_gerberquote.

Cada pick & place, impressora de pasta e forno tem os seus próprios tempos (perfis); ao trocar a
máquina no topo da janela, o grupo correspondente mostra os valores dela. Inspeção, montagem PTH e
solda PTH (onda, seletiva, refusão pin-in-paste ou manual) são da linha/bancada."""
from __future__ import annotations

import copy

from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QPushButton, QVBoxLayout)

from core.timing import (CONFIG_FILE, INSPECTIONS, LABELS, MACHINE_DEFAULTS, MACHINE_FIELDS, MACHINE_INFO, MACHINES,
                         OVEN_DEFAULTS, OVEN_FIELDS, OVENS, PREP_MODES, PRINTER_DEFAULTS, PRINTER_FIELDS, PRINTER_INFO,
                         PRINTERS, PTH_PROCESSES, TimeParams, save_params)

INSPECT_FIELDS = ["t_inspect_smd_s", "t_aoi_side_s", "t_aoi_comp_s"]
PTH_FIELDS = ["t_pth_prep_s", "t_pth_prep_machine_s", "t_pth_insert_s", "t_pth_inspect_s", "t_pth_cut_joint_s",
              "t_pth_handling_s", "setup_pth_min"]
SOLDER_FIELDS = ["t_pth_solder_joint_s", "wave_conveyor_m_min", "wave_gap_mm", "t_wave_load_s", "wave_touchup_pct",
                 "setup_wave_min", "t_selective_joint_s", "t_selective_load_s", "setup_selective_min"]
LINE_FIELDS = INSPECT_FIELDS + PTH_FIELDS + SOLDER_FIELDS

# (atributo ativo, campos, atributo dos perfis, padrões, nomes)
GROUPS = {
    "machine": ("machine", MACHINE_FIELDS, "profiles", MACHINE_DEFAULTS, MACHINES),
    "printer": ("printer", PRINTER_FIELDS, "printer_profiles", PRINTER_DEFAULTS, PRINTERS),
    "oven": ("oven", OVEN_FIELDS, "oven_profiles", OVEN_DEFAULTS, OVENS),
}


def _spin(val: float) -> QDoubleSpinBox:
    w = QDoubleSpinBox(minimum=0.0, maximum=100000.0, decimals=2, singleStep=0.1)
    w.setValue(float(val))
    return w


class TimeParamsDialog(QDialog):
    def __init__(self, params: TimeParams, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Parâmetros de tempo de montagem — máquinas da VRI (IPC-1720A)")
        self.work = copy.deepcopy(params)
        self.work.store_active()
        self.params = params
        self.widgets: dict[str, QDoubleSpinBox] = {}
        self.cmbs: dict[str, QComboBox] = {}
        self.boxes: dict[str, QGroupBox] = {}
        self.shown: dict[str, str] = {}
        lay = QVBoxLayout(self)
        info = QLabel("Valores de referência iniciais: calibre com os tempos reais medidos na VRI. Tempos SMD são "
                      "EFETIVOS por componente (já com trocas de bico, visão e eficiência), não a velocidade "
                      "nominal de catálogo. Cada máquina guarda os seus valores.")
        info.setWordWrap(True)
        info.setStyleSheet("color:#555;")
        lay.addWidget(info)

        top = QGridLayout()
        for col, (key, label) in enumerate((("printer", "Impressora de pasta"), ("machine", "Pick & place"),
                                            ("oven", "Forno de refusão"))):
            attr, _f, _pa, _d, names = GROUPS[key]
            cb = QComboBox()
            cb.addItems(names)
            cur = getattr(self.work, attr)
            cb.setCurrentText(cur if cur in names else names[0])
            self.shown[key] = cb.currentText()
            cb.currentTextChanged.connect(lambda name, k=key: self._group_changed(k, name))
            self.cmbs[key] = cb
            top.addWidget(QLabel(f"<b>{label}:</b>"), 0, col)
            top.addWidget(cb, 1, col)
        self.cmb_proc = QComboBox()
        self.cmb_proc.addItems(PTH_PROCESSES)
        self.cmb_proc.setCurrentText(self.work.pth_process)
        top.addWidget(QLabel("<b>Solda PTH:</b>"), 0, 3)
        top.addWidget(self.cmb_proc, 1, 3)
        lay.addLayout(top)

        row = QHBoxLayout()
        for key in ("printer", "machine", "oven"):
            attr, names_f, pattr, defaults, _n = GROUPS[key]
            box = QGroupBox()
            form = QFormLayout(box)
            prof = getattr(self.work, pattr).get(self.shown[key], defaults[self.shown[key]])
            for n in names_f:
                w = _spin(prof.get(n, getattr(self.work, n)))
                self.widgets[n] = w
                form.addRow(LABELS.get(n, n) + ":", w)
            if key == "oven":
                self.cmb_insp = QComboBox()
                self.cmb_insp.addItems(INSPECTIONS)
                self.cmb_insp.setCurrentText(self.work.smd_inspection)
                form.addRow(LABELS["smd_inspection"] + ":", self.cmb_insp)
                for n in INSPECT_FIELDS:
                    w = _spin(getattr(self.work, n))
                    self.widgets[n] = w
                    form.addRow(LABELS.get(n, n) + ":", w)
            self.boxes[key] = box
            row.addWidget(box)
        lay.addLayout(row)

        row2 = QHBoxLayout()
        box = QGroupBox("PTH — preparo, inserção e inspeção (IPC-A-610 / J-STD-001)")
        form = QFormLayout(box)
        self.cmb_prep = QComboBox()
        self.cmb_prep.addItems(PREP_MODES)
        self.cmb_prep.setCurrentText(self.work.pth_prep_mode)
        form.addRow(LABELS["pth_prep_mode"] + ":", self.cmb_prep)
        for n in PTH_FIELDS:
            w = _spin(getattr(self.work, n))
            self.widgets[n] = w
            form.addRow(LABELS.get(n, n) + ":", w)
        row2.addWidget(box)
        box = QGroupBox("PTH — solda (onda Delta 5 / Nousstar, seletiva KISS101, manual)")
        form = QFormLayout(box)
        for n in SOLDER_FIELDS:
            w = _spin(getattr(self.work, n))
            self.widgets[n] = w
            form.addRow(LABELS.get(n, n) + ":", w)
        row2.addWidget(box)
        lay.addLayout(row2)
        self._titles()

        foot = QLabel(f"Salvo em: {CONFIG_FILE}")
        foot.setStyleSheet("color:#888; font-size:10px;")
        lay.addWidget(foot)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Save).setText("Salvar")
        bb.button(QDialogButtonBox.Cancel).setText("Cancelar")
        reset = QPushButton("Restaurar padrões")
        reset.clicked.connect(self._reset)
        bb.addButton(reset, QDialogButtonBox.ResetRole)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # compatibilidade com quem lia ``dlg.cmb`` (máquina SMD)
    @property
    def cmb(self) -> QComboBox:
        return self.cmbs["machine"]

    def _titles(self):
        m = self.shown["machine"]
        area, cph = MACHINE_INFO.get(m, ((0, 0), ""))
        self.boxes["machine"].setTitle(f"Pick && Place — {m} ({area[0]} x {area[1]} mm; {cph})")
        pa = PRINTER_INFO.get(self.shown["printer"], (0, 0))
        self.boxes["printer"].setTitle(f"Impressora — {self.shown['printer']} ({pa[0]} x {pa[1]} mm)")
        self.boxes["oven"].setTitle(f"Forno — {self.shown['oven']} + inspeção SMD")

    def _keep(self, key: str):
        _a, names_f, pattr, _d, _n = GROUPS[key]
        getattr(self.work, pattr)[self.shown[key]] = {n: float(self.widgets[n].value()) for n in names_f}

    def _group_changed(self, key: str, name: str):
        self._keep(key)
        self.shown[key] = name
        _a, names_f, pattr, defaults, _n = GROUPS[key]
        prof = getattr(self.work, pattr).get(name, defaults[name])
        for n in names_f:
            self.widgets[n].setValue(float(prof.get(n, defaults[name][n])))
        self._titles()

    def _reset(self):
        for key in GROUPS:
            _a, names_f, _p, defaults, _n = GROUPS[key]
            for n in names_f:
                self.widgets[n].setValue(defaults[self.shown[key]][n])
        d = TimeParams()
        for n in LINE_FIELDS:
            self.widgets[n].setValue(getattr(d, n))

    def _save(self):
        for key in GROUPS:
            self._keep(key)
        for n in LINE_FIELDS:
            setattr(self.work, n, float(self.widgets[n].value()))
        self.work.pth_process = self.cmb_proc.currentText()
        self.work.pth_prep_mode = self.cmb_prep.currentText()
        self.work.smd_inspection = self.cmb_insp.currentText()
        p = copy.deepcopy(self.work)
        for key in GROUPS:
            attr, names_f, pattr, _d, _n = GROUPS[key]
            setattr(p, attr, self.shown[key])
            for n in names_f:
                setattr(p, n, float(getattr(p, pattr)[self.shown[key]][n]))
        self.params = p
        try:
            save_params(p)
        except OSError:
            pass
        self.accept()
