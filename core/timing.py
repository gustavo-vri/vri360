"""Estimativa de tempos de montagem para cotação.

* **SMD** — linha da VRI: impressora de pasta **EKRA E1 (semiautomática)** + pick & place
  (**Fuji AIM** ou **Mydata MY100**, selecionável — cada máquina tem seus próprios tempos) + forno de
  refusão **Heller 1809EXL**. O tempo por placa e por lado é o *takt* da linha (a etapa mais lenta
  entre impressão, pick & place e passagem no forno) + inspeção. O setup por lote considera stencil
  (montagem e alinhamento na impressora), programação, um alimentador (feeder) por tipo de
  componente, a primeira peça e, se houver, a troca de perfil do forno.
* **Impressora semiautomática (EKRA E1)**: o operador coloca a placa nos pinos/encostos, a máquina
  imprime e separa, o operador retira; o stencil é limpo à mão a cada N placas. Ciclo = carga/descarga
  + curso do rodo (lado menor da placa + 40 mm ÷ velocidade) + separação + limpeza ÷ N.
* **Forno Heller 1809EXL**: 9 zonas de aquecimento, túnel aquecido de 2,54 m, esteira até 1,88 m/min,
  PCB até 558 mm de largura. Takt = (comprimento da placa + espaço entre placas) ÷ velocidade da
  esteira; a velocidade vem do perfil de refusão (padrão 0,70 m/min ≈ 3,6 min no túnel).
* **PTH** — preparo dos terminais (máquinas de corte/preforma Omtec/Olamef ou à mão), inserção manual,
  **solda pelo processo escolhido** e inspeção (IPC-A-610 / J-STD-001):
  - **onda** (Vitronics Soltec Delta 5, até 457 mm de largura; Nousstar NS-TW-400LF, até 350 mm):
    takt = (placa + espaço) ÷ esteira + fixação/pallet; retoque manual numa % das juntas; corte de
    terminais; setup de perfil/fluxo por lote;
  - **seletiva** (ACE KISS101, até 305 x 305 mm): tempo por junta + carga; programa por lote;
  - **refusão pin-in-paste**: o PTH com pasta no furo passa no forno (sem tempo de solda por junta;
    se o lado não tem SMD, conta uma passagem no forno);
  - **manual** (estações Hakko 936 / Weller WT1): tempo por junta.

Equipamentos conforme a IPC-1720A da VRI (seção 3.0, Master Equipment Listing): impressoras EKRA E1
(semiautomática), EKRA X3 (automática) e Larese; pick & place Samsung CP743ME, Fuji AIM, Mydata
MY100LXe-10 e MannCorp SMT Place 2000 (bancada); fornos Heller 1809EXL e Vitronics Soltec MR1243+;
AOI ALeader ALD-520 (off-line).

Todos os valores padrão são **referências iniciais** e devem ser calibrados com os tempos
reais da VRI (tela "Parâmetros de tempo"). Os parâmetros ficam salvos em
``~/.vri_gerberquote/tempos.json``.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from core.components import CAT_CHIP, CAT_IC, CAT_SMALL, ComponentCount

CONFIG_DIR = Path.home() / ".vri_gerberquote"
CONFIG_FILE = CONFIG_DIR / "tempos.json"


# Campos que dependem da máquina de pick & place (os demais - impressora, forno, inspeção e PTH -
# são da linha/bancada e valem para qualquer máquina).
MACHINE_FIELDS = ("t_chip_s", "t_small_s", "t_ic_s", "t_handling_side_s",
                  "setup_program_min", "setup_feeder_min", "first_article_min")

# Valores iniciais (EFETIVOS em produção de alto mix, não a velocidade nominal de catálogo):
# Fuji AIM: referência usada desde a v1.0. Mydata MY100: base MY100LX (nominal 15.000 cph,
# IPC 9850 13.500 cph); cabeça Hydra para chips, Midas para CIs (mais lenta que a AIM em CIs);
# troca de alimentadores rápida por magazines Agilis. Calibre com os tempos reais da VRI.
MACHINE_DEFAULTS: dict[str, dict[str, float]] = {
    "Fuji AIM": {"t_chip_s": 0.55, "t_small_s": 0.90, "t_ic_s": 3.00, "t_handling_side_s": 20.0,
                 "setup_program_min": 30.0, "setup_feeder_min": 3.0, "first_article_min": 15.0},
    "Mydata MY100": {"t_chip_s": 0.60, "t_small_s": 0.95, "t_ic_s": 3.50, "t_handling_side_s": 25.0,
                     "setup_program_min": 30.0, "setup_feeder_min": 2.0, "first_article_min": 15.0},
}
MACHINE_DEFAULTS["Samsung CP743ME"] = {"t_chip_s": 0.22, "t_small_s": 0.40, "t_ic_s": 2.50,
                                      "t_handling_side_s": 15.0, "setup_program_min": 30.0,
                                      "setup_feeder_min": 3.0, "first_article_min": 15.0}
MACHINE_DEFAULTS["MannCorp SMT Place 2000 (bancada)"] = {"t_chip_s": 4.50, "t_small_s": 5.00, "t_ic_s": 8.00,
                                                        "t_handling_side_s": 30.0, "setup_program_min": 20.0,
                                                        "setup_feeder_min": 2.0, "first_article_min": 10.0}
MACHINES = ["Samsung CP743ME", "Fuji AIM", "Mydata MY100", "MannCorp SMT Place 2000 (bancada)"]
MACHINE_INFO = {   # IPC-1720A, seção 3.0: área máx. de PCB e velocidade nominal de catálogo
    "Samsung CP743ME": ((457, 356), "52.000 cph nominais (chip shooter)"),
    "Fuji AIM": ((508, 356), "17.000 cph nominais"),
    "Mydata MY100": ((508, 443), "MY100LXe-10, 16.000 cph nominais"),
    "MannCorp SMT Place 2000 (bancada)": ((280, 220), "800 cph, protótipos/pequenos lotes"),
}

# Impressoras de pasta (IPC-1720A): campos de cada uma
PRINTER_FIELDS = ("t_print_load_s", "print_speed_mm_s", "t_print_sep_s", "stencil_clean_every",
                  "t_stencil_clean_s", "setup_stencil_min")
PRINTER_DEFAULTS: dict[str, dict[str, float]] = {
    "EKRA E1 semiautomática": {"t_print_load_s": 20.0, "print_speed_mm_s": 40.0, "t_print_sep_s": 6.0,
                               "stencil_clean_every": 10.0, "t_stencil_clean_s": 90.0, "setup_stencil_min": 25.0},
    "EKRA X3 automática": {"t_print_load_s": 10.0, "print_speed_mm_s": 50.0, "t_print_sep_s": 5.0,
                           "stencil_clean_every": 5.0, "t_stencil_clean_s": 25.0, "setup_stencil_min": 20.0},
    "Larese (manual)": {"t_print_load_s": 30.0, "print_speed_mm_s": 30.0, "t_print_sep_s": 8.0,
                        "stencil_clean_every": 5.0, "t_stencil_clean_s": 60.0, "setup_stencil_min": 35.0},
}
PRINTERS = list(PRINTER_DEFAULTS)
PRINTER_INFO = {"EKRA E1 semiautomática": (450, 340), "EKRA X3 automática": (460, 460),
                "Larese (manual)": (450, 340)}

# Fornos de refusão (IPC-1720A)
OVEN_FIELDS = ("conveyor_m_min", "board_gap_mm", "oven_length_m", "oven_max_width_mm", "oven_profile_min",
               "oven_max_speed_m_min")
OVEN_DEFAULTS: dict[str, dict[str, float]] = {
    "Heller 1809EXL": {"conveyor_m_min": 0.70, "board_gap_mm": 50.0, "oven_length_m": 2.54,
                       "oven_max_width_mm": 500.0, "oven_profile_min": 0.0, "oven_max_speed_m_min": 1.88},
    "Vitronics Soltec MR1243+": {"conveyor_m_min": 0.85, "board_gap_mm": 50.0, "oven_length_m": 3.60,
                                 "oven_max_width_mm": 457.0, "oven_profile_min": 0.0,
                                 "oven_max_speed_m_min": 1.60},
}
OVENS = list(OVEN_DEFAULTS)

# Solda dos PTH
PTH_ONDA_DELTA5 = "Onda — Vitronics Soltec Delta 5"
PTH_ONDA_NOUSSTAR = "Onda — Nousstar NS-TW-400LF"
PTH_SELETIVA = "Seletiva — ACE KISS101"
PTH_REFUSAO = "Refusão pin-in-paste (forno)"
PTH_MANUAL = "Manual (ferro de solda)"
PTH_PROCESSES = [PTH_ONDA_DELTA5, PTH_ONDA_NOUSSTAR, PTH_SELETIVA, PTH_REFUSAO, PTH_MANUAL]
WAVE_MAX_WIDTH = {PTH_ONDA_DELTA5: 457.0, PTH_ONDA_NOUSSTAR: 350.0}
SELECTIVE_MAX = (305.0, 305.0)
PREP_MODES = ["Máquina de corte/preforma (Omtec/Olamef)", "Manual"]
INSPECTIONS = ["Visual (lupa/microscópio)", "AOI ALeader ALD-520 (off-line)"]
AOI_MAX = (430.0, 330.0)


def _default_printer_profiles() -> dict[str, dict[str, float]]:
    return {k: dict(v) for k, v in PRINTER_DEFAULTS.items()}


def _default_oven_profiles() -> dict[str, dict[str, float]]:
    return {k: dict(v) for k, v in OVEN_DEFAULTS.items()}


def _default_profiles() -> dict[str, dict[str, float]]:
    return {k: dict(v) for k, v in MACHINE_DEFAULTS.items()}


@dataclass
class TimeParams:
    # --- SMD: máquina ativa (tempo EFETIVO por componente, já incluindo trocas de bico e visão) ---
    machine: str = "Fuji AIM"
    t_chip_s: float = 0.55          # chips 2 terminais (0402…1206, diodos, LEDs)
    t_small_s: float = 0.90         # SOT, SOD, pequenos 3–6 terminais
    t_ic_s: float = 3.00            # CIs multipinos, conectores SMD, BGA (bico lento/visão)
    t_handling_side_s: float = 20.0  # entrada, leitura de fiduciais e saída da placa
    t_print_side_s: float = 30.0     # (até v1.9.6) ciclo fixo da impressora; não é mais usado
    # --- impressora de pasta: EKRA E1 semiautomática ---
    printer: str = "EKRA E1 semiautomática"
    t_print_load_s: float = 20.0     # colocar a placa nos pinos/encostos, fechar e retirar (operador)
    print_speed_mm_s: float = 40.0   # velocidade do rodo
    t_print_sep_s: float = 6.0       # separação (snap-off) e retorno do rodo
    stencil_clean_every: float = 10.0  # limpeza manual do stencil a cada N placas
    t_stencil_clean_s: float = 90.0  # tempo de uma limpeza manual
    setup_stencil_min: float = 25.0  # montar stencil, alinhar (câmera MOPS), pasta, placa teste (por lado)
    # --- forno de refusão: Heller 1809EXL ---
    oven: str = "Heller 1809EXL"
    conveyor_m_min: float = 0.70     # velocidade da esteira no perfil usado (máx. 1,88 m/min)
    board_gap_mm: float = 50.0       # espaçamento entre placas no forno
    oven_length_m: float = 2.54      # túnel aquecido (9 zonas): tempo de passagem
    oven_max_width_mm: float = 500.0  # largura máxima de PCB (IPC-1720A: 600 x 500 mm)
    oven_profile_min: float = 0.0    # troca de perfil / estabilização do forno (por lote; 0 = perfil padrão)
    oven_max_speed_m_min: float = 1.88  # velocidade máxima da esteira do forno
    t_inspect_smd_s: float = 0.30    # inspeção visual por componente SMD
    smd_inspection: str = "Visual (lupa/microscópio)"
    t_aoi_side_s: float = 20.0       # AOI off-line: carga, fiduciais e varredura, por lado
    t_aoi_comp_s: float = 0.05       # AOI: análise/revisão de falhas por componente
    setup_program_min: float = 30.0  # programa, offsets e otimização (por lado montado)
    setup_feeder_min: float = 3.0    # por tipo de componente (alimentador)
    first_article_min: float = 15.0  # primeira peça / liberação (por lado montado)
    # --- PTH: montagem manual IPC-A-610 / J-STD-001 ---
    t_pth_prep_s: float = 4.0        # preparo e formação de terminais À MÃO, por componente
    pth_prep_mode: str = "Máquina de corte/preforma (Omtec/Olamef)"
    t_pth_prep_machine_s: float = 1.0  # preparo na máquina (Omtec MC-5E/MC-7KE, Olamef TP6/R...), por componente
    t_pth_insert_s: float = 6.0      # inserção, por componente
    t_pth_solder_joint_s: float = 4.0  # solda manual com ferro, por junta (também o retoque pós-onda)
    pth_process: str = PTH_ONDA_DELTA5
    wave_conveyor_m_min: float = 1.00  # esteira da onda
    wave_gap_mm: float = 100.0       # espaço entre placas/pallets na onda
    t_wave_load_s: float = 15.0      # fixar a placa no pallet/esteira e retirar
    wave_touchup_pct: float = 5.0    # % das juntas com retoque manual depois da onda
    setup_wave_min: float = 20.0     # perfil, fluxo, altura da onda, pallet (por lote)
    t_selective_joint_s: float = 3.0  # seletiva: deslocamento + fluxo + solda por junta
    t_selective_load_s: float = 20.0
    setup_selective_min: float = 30.0  # programa da seletiva (por lote)
    t_pth_cut_joint_s: float = 1.5   # corte de terminal e limpeza, por junta
    t_pth_inspect_s: float = 3.0     # inspeção IPC-A-610, por componente
    t_pth_handling_s: float = 30.0   # manuseio da placa na bancada
    setup_pth_min: float = 20.0      # separação de kit / preparação do posto, por lote
    # tempos de cada máquina (os campos acima de MACHINE_FIELDS são os da máquina ativa)
    profiles: dict = field(default_factory=_default_profiles)
    printer_profiles: dict = field(default_factory=_default_printer_profiles)
    oven_profiles: dict = field(default_factory=_default_oven_profiles)

    def store_active(self) -> None:
        """Guarda os tempos da máquina, da impressora e do forno ativos nos perfis deles."""
        self.profiles.setdefault(self.machine, {})
        for n in MACHINE_FIELDS:
            self.profiles[self.machine][n] = float(getattr(self, n))
        self.printer_profiles.setdefault(self.printer, {})
        for n in PRINTER_FIELDS:
            self.printer_profiles[self.printer][n] = float(getattr(self, n))
        self.oven_profiles.setdefault(self.oven, {})
        for n in OVEN_FIELDS:
            self.oven_profiles[self.oven][n] = float(getattr(self, n))

    def _switch(self, attr: str, name: str, profiles_attr: str, names, defaults) -> "TimeParams":
        import copy as _copy

        q = _copy.deepcopy(self)
        q.store_active()
        prof = getattr(q, profiles_attr).get(name) or defaults.get(name) or next(iter(defaults.values()))
        setattr(q, attr, name)
        base = defaults.get(name) or next(iter(defaults.values()))
        for n in names:
            setattr(q, n, float(prof.get(n, base.get(n, getattr(TimeParams(), n)))))
        q.store_active()
        return q

    def with_printer(self, name: str) -> "TimeParams":
        return self._switch("printer", name, "printer_profiles", PRINTER_FIELDS, PRINTER_DEFAULTS)

    def with_oven(self, name: str) -> "TimeParams":
        return self._switch("oven", name, "oven_profiles", OVEN_FIELDS, OVEN_DEFAULTS)

    def with_machine(self, name: str) -> "TimeParams":
        """Cópia com a máquina ``name`` ativa (tempos do perfil dela)."""
        import copy as _copy

        q = _copy.deepcopy(self)
        q.store_active()
        prof = q.profiles.get(name) or MACHINE_DEFAULTS.get(name) or MACHINE_DEFAULTS["Fuji AIM"]
        q.machine = name
        for n in MACHINE_FIELDS:
            setattr(q, n, float(prof.get(n, getattr(TimeParams(), n))))
        q.store_active()
        return q


LABELS = {
    "machine": "Máquina SMD",
    "t_chip_s": "Chip 2 terminais (s/comp.)",
    "t_small_s": "SOT/pequeno 3–6 terminais (s/comp.)",
    "t_ic_s": "CI multipinos/BGA (s/comp.)",
    "t_handling_side_s": "Manuseio + fiduciais (s/lado)",
    "t_print_side_s": "Impressão de pasta (s/lado)",
    "t_print_load_s": "Carga/descarga manual (s/placa)",
    "print_speed_mm_s": "Velocidade do rodo (mm/s)",
    "t_print_sep_s": "Separação + retorno (s)",
    "stencil_clean_every": "Limpeza do stencil a cada (placas)",
    "t_stencil_clean_s": "Limpeza manual do stencil (s)",
    "setup_stencil_min": "Setup stencil + alinhamento (min/lado)",
    "conveyor_m_min": "Esteira do forno (m/min)",
    "oven_max_speed_m_min": "Velocidade máx. da esteira (m/min)",
    "smd_inspection": "Inspeção SMD",
    "t_aoi_side_s": "AOI: carga + varredura (s/lado)",
    "t_aoi_comp_s": "AOI: revisão (s/comp.)",
    "pth_prep_mode": "Preparo dos terminais",
    "t_pth_prep_machine_s": "Preparo na máquina (s/comp.)",
    "pth_process": "Solda PTH",
    "wave_conveyor_m_min": "Onda: esteira (m/min)",
    "wave_gap_mm": "Onda: espaço entre placas (mm)",
    "t_wave_load_s": "Onda: fixar/retirar placa (s)",
    "wave_touchup_pct": "Onda: juntas com retoque (%)",
    "setup_wave_min": "Onda: setup perfil/fluxo (min/lote)",
    "t_selective_joint_s": "Seletiva: por junta (s)",
    "t_selective_load_s": "Seletiva: carga/descarga (s)",
    "setup_selective_min": "Seletiva: programa (min/lote)",
    "board_gap_mm": "Espaço entre placas no forno (mm)",
    "oven_length_m": "Túnel aquecido (m)",
    "oven_max_width_mm": "Largura máx. de PCB (mm)",
    "oven_profile_min": "Troca de perfil do forno (min/lote)",
    "t_inspect_smd_s": "Inspeção SMD (s/comp.)",
    "setup_program_min": "Setup: programa (min/lado)",
    "setup_feeder_min": "Setup: por tipo/feeder (min)",
    "first_article_min": "Primeira peça (min/lado)",
    "t_pth_prep_s": "Preparo à mão (s/comp.)",
    "t_pth_insert_s": "Inserção (s/comp.)",
    "t_pth_solder_joint_s": "Solda manual / retoque (s/junta)",
    "t_pth_cut_joint_s": "Corte + limpeza (s/junta)",
    "t_pth_inspect_s": "Inspeção IPC-A-610 (s/comp.)",
    "t_pth_handling_s": "Manuseio na bancada (s/placa)",
    "setup_pth_min": "Setup PTH (min/lote)",
}


def load_params(path: Path = CONFIG_FILE) -> TimeParams:
    p = TimeParams()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        old = "printer" not in data       # arquivo de antes da v1.9.7: valores genéricos de impressora/forno
        for f in fields(TimeParams):
            if f.name in ("profiles", "printer_profiles", "oven_profiles") or f.name not in data:
                continue
            if old and f.name in ("conveyor_m_min", "board_gap_mm", "oven_length_m"):
                continue                  # passa a usar os do Heller 1809EXL
            setattr(p, f.name, type(getattr(p, f.name))(data[f.name]))
        for name, prof in (data.get("profiles") or {}).items():
            if isinstance(prof, dict):
                base = dict(MACHINE_DEFAULTS.get(name, MACHINE_DEFAULTS["Fuji AIM"]))
                base.update({k: float(v) for k, v in prof.items() if k in MACHINE_FIELDS})
                p.profiles[name] = base
        for key, defaults, names in (("printer_profiles", PRINTER_DEFAULTS, PRINTER_FIELDS),
                                     ("oven_profiles", OVEN_DEFAULTS, OVEN_FIELDS)):
            for name, prof in (data.get(key) or {}).items():
                if isinstance(prof, dict):
                    base = dict(defaults.get(name, next(iter(defaults.values()))))
                    base.update({k: float(v) for k, v in prof.items() if k in names})
                    getattr(p, key)[name] = base
        if abs(p.oven_max_width_mm - 558.0) < 0.01 and p.oven == "Heller 1809EXL":
            p.oven_max_width_mm = 500.0   # valor de catálogo antigo -> o da IPC-1720A da VRI
        if p.printer not in PRINTER_DEFAULTS:
            p.printer = PRINTERS[0]
        if p.oven not in OVEN_DEFAULTS:
            p.oven = OVENS[0]
        if p.pth_process not in PTH_PROCESSES:
            p.pth_process = PTH_ONDA_DELTA5
        if "profiles" not in data or p.machine not in (data.get("profiles") or {}):
            p.store_active()      # arquivo antigo (v1.4 ou anterior): tempos salvos = máquina ativa
        elif "printer_profiles" not in data:
            p.store_active()      # arquivo anterior à v1.17: impressora/forno salvos = os ativos
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return p


def save_params(params: TimeParams, path: Path = CONFIG_FILE) -> None:
    params.store_active()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(params), indent=2, ensure_ascii=False), encoding="utf-8")


@dataclass
class SideTime:
    side: str
    components: int = 0
    by_category: dict[str, int] = field(default_factory=dict)
    types: int = 0
    placement_s: float = 0.0
    pnp_cycle_s: float = 0.0
    print_s: float = 0.0
    print_detail: str = ""
    reflow_takt_s: float = 0.0
    takt_s: float = 0.0
    bottleneck: str = ""
    inspect_s: float = 0.0
    unit_s: float = 0.0
    setup_min: float = 0.0


@dataclass
class PthSideTime:
    side: str
    components: int = 0
    joints: int = 0
    unit_s: float = 0.0
    prep_s: float = 0.0
    insert_s: float = 0.0       # inserção + inspeção
    solder_s: float = 0.0       # solda pelo processo (máquina) + retoque
    solder_detail: str = ""
    cut_s: float = 0.0
    handling_s: float = 0.0


@dataclass
class TimeEstimate:
    smd_sides: list[SideTime]
    pth_components: int
    pth_joints: int
    pth_unit_s: float
    pth_setup_min: float
    smd_unit_s: float
    smd_setup_min: float
    lot_qty: int
    oven_pass_min: float
    lines: list[tuple[str, str]] = field(default_factory=list)
    pth_sides: list[PthSideTime] = field(default_factory=list)
    machine: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def unit_total_s(self) -> float:
        return self.smd_unit_s + self.pth_unit_s

    @property
    def setup_total_min(self) -> float:
        return self.smd_setup_min + self.pth_setup_min

    @property
    def lot_smd_h(self) -> float:
        return (self.smd_setup_min * 60 + self.lot_qty * self.smd_unit_s) / 3600

    @property
    def lot_pth_h(self) -> float:
        return (self.pth_setup_min * 60 + self.lot_qty * self.pth_unit_s) / 3600

    @property
    def lot_total_h(self) -> float:
        return self.lot_smd_h + self.lot_pth_h


def fmt_time(seconds: float) -> str:
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min {s:02d} s"
    h, m = divmod(m, 60)
    return f"{h} h {m:02d} min"


def print_cycle_s(board_x: float, board_y: float, p: TimeParams) -> tuple[float, str]:
    """Ciclo da impressora semiautomática por placa: carga/descarga + curso do rodo (lado menor da
    placa, que fica paralelo ao rodo, + 40 mm de entrada/saída) + separação + limpeza manual rateada."""
    stroke = min(board_x, board_y) + 40.0
    t_stroke = stroke / max(p.print_speed_mm_s, 1.0)
    clean = p.t_stencil_clean_s / max(p.stencil_clean_every, 1.0)
    total = p.t_print_load_s + t_stroke + p.t_print_sep_s + clean
    det = (f"carga {p.t_print_load_s:g} + rodo {stroke:.0f} mm ÷ {p.print_speed_mm_s:g} mm/s "
           f"({t_stroke:.1f} s) + separação {p.t_print_sep_s:g} + limpeza {p.t_stencil_clean_s:g}÷"
           f"{p.stencil_clean_every:g} s")
    return total, det


def estimate_times(comps: ComponentCount, board_x: float, board_y: float, params: TimeParams,
                   lot_qty: int = 1, smd_override: dict[str, int] | None = None,
                   pth_override: int | dict | None = None) -> TimeEstimate:
    p = params
    speed_mm_s = max(p.conveyor_m_min, 0.01) * 1000 / 60
    sides: list[SideTime] = []
    for side in ("TOP", "BOT"):
        st = SideTime(side)
        cats = comps.by_category("SMD", side)
        auto_n = sum(cats.values())
        n = auto_n
        if smd_override and smd_override.get(side) is not None:
            n = smd_override[side]
            if auto_n:  # mantém a proporção entre categorias
                cats = {k: v * n / auto_n for k, v in cats.items()}
            else:
                cats = {CAT_CHIP: float(n)}
        st.components = n
        st.by_category = {k: int(round(v)) for k, v in cats.items()}
        if n > 0:
            st.types = max(1, comps.distinct_types("SMD", side)) if auto_n else max(1, n // 4)
            st.placement_s = (cats.get(CAT_CHIP, 0) * p.t_chip_s + cats.get(CAT_SMALL, 0) * p.t_small_s
                              + cats.get(CAT_IC, 0) * p.t_ic_s)
            st.pnp_cycle_s = st.placement_s + p.t_handling_side_s
            st.print_s, st.print_detail = print_cycle_s(board_x, board_y, p)
            st.reflow_takt_s = (max(board_x, board_y) + p.board_gap_mm) / speed_mm_s
            options = {f"Impressão de pasta ({p.printer})": st.print_s, f"Pick & place ({p.machine})": st.pnp_cycle_s,
                       f"Forno ({p.oven})": st.reflow_takt_s}
            st.bottleneck = max(options, key=options.get)
            st.takt_s = options[st.bottleneck]
            if p.smd_inspection.startswith("AOI"):
                st.inspect_s = p.t_aoi_side_s + n * p.t_aoi_comp_s
            else:
                st.inspect_s = n * p.t_inspect_smd_s
            st.unit_s = st.takt_s + st.inspect_s
            st.setup_min = (p.setup_stencil_min + p.setup_program_min + p.first_article_min
                            + st.types * p.setup_feeder_min)
        sides.append(st)

    # PTH por lado (inserção manual pelo lado de cada componente)
    if isinstance(pth_override, dict):
        ovr = pth_override
    elif pth_override is not None:   # total informado: distribui na proporção detectada
        tot = comps.pth
        ovr = {s_: (round(pth_override * comps.count("PTH", s_) / tot) if tot else
                    (pth_override if s_ == "TOP" else 0)) for s_ in ("TOP", "BOT")}
    else:
        ovr = {}
    pth_sides: list[PthSideTime] = []
    proc = p.pth_process if p.pth_process in PTH_PROCESSES else PTH_ONDA_DELTA5
    smd_side = {s_.side: s_.components for s_ in sides}
    pth_notes: list[str] = []
    prep_unit = p.t_pth_prep_machine_s if p.pth_prep_mode.startswith("Máquina") else p.t_pth_prep_s
    for side in ("TOP", "BOT"):
        auto_n = comps.count("PTH", side)
        auto_j = comps.terminals("PTH", side)
        n = auto_n if ovr.get(side) is None else int(ovr[side])
        j = auto_j if ovr.get(side) is None else (round(auto_j * n / auto_n) if auto_n else 2 * n)
        ps = PthSideTime(side, n, j)
        if n:
            solder_side = "BOT" if side == "TOP" else "TOP"
            ps.prep_s = n * prep_unit
            ps.insert_s = n * (p.t_pth_insert_s + p.t_pth_inspect_s)
            ps.handling_s = p.t_pth_handling_s
            ps.cut_s = j * p.t_pth_cut_joint_s
            length = max(board_x, board_y)
            if proc in WAVE_MAX_WIDTH:
                speed = max(p.wave_conveyor_m_min, 0.01) * 1000 / 60
                takt = (length + p.wave_gap_mm) / speed + p.t_wave_load_s
                touch = j * p.wave_touchup_pct / 100 * p.t_pth_solder_joint_s
                ps.solder_s = takt + touch
                ps.solder_detail = (f"onda: ({length:.0f} + {p.wave_gap_mm:g} mm) ÷ {p.wave_conveyor_m_min:g} m/min "
                                    f"+ fixação {p.t_wave_load_s:g} s + retoque {p.wave_touchup_pct:g}% × {j} juntas")
                if min(board_x, board_y) > WAVE_MAX_WIDTH[proc]:
                    pth_notes.append(f"Placa ({min(board_x, board_y):.0f} mm) mais larga que a {proc} "
                                     f"({WAVE_MAX_WIDTH[proc]:.0f} mm).")
                if smd_side.get(solder_side):
                    pth_notes.append(f"PTH {side}: o lado da solda ({solder_side}) tem {smd_side[solder_side]} SMD — "
                                     "na onda precisa de pallet seletivo (ou use a seletiva ACE KISS101).")
            elif proc == PTH_SELETIVA:
                ps.solder_s = j * p.t_selective_joint_s + p.t_selective_load_s
                ps.solder_detail = f"seletiva: {j} juntas × {p.t_selective_joint_s:g} s + carga {p.t_selective_load_s:g} s"
                if not (sorted((board_x, board_y)) <= [SELECTIVE_MAX[0], SELECTIVE_MAX[1]] or
                        max(board_x, board_y) <= SELECTIVE_MAX[0]):
                    pth_notes.append(f"Placa {board_x:.0f} x {board_y:.0f} mm maior que a área da ACE KISS101 "
                                     f"({SELECTIVE_MAX[0]:.0f} x {SELECTIVE_MAX[1]:.0f} mm).")
            elif proc == PTH_REFUSAO:
                ps.cut_s = 0.0                     # pin-in-paste: terminal já no comprimento certo
                if smd_side.get(side):
                    ps.solder_s = 0.0
                    ps.solder_detail = f"refusão junto com o SMD {side} (pasta no furo, sem tempo extra de solda)"
                else:
                    speed = max(p.conveyor_m_min, 0.01) * 1000 / 60
                    ps.solder_s = (length + p.board_gap_mm) / speed
                    ps.solder_detail = (f"passagem no forno {p.oven}: ({length:.0f} + {p.board_gap_mm:g} mm) ÷ "
                                        f"{p.conveyor_m_min:g} m/min")
                pth_notes.append("Refusão pin-in-paste: confirme que os PTH aguentam o perfil de refusão "
                                 "(eletrolíticos, relés e conectores plásticos comuns não aguentam).")
            else:
                ps.solder_s = j * p.t_pth_solder_joint_s
                ps.solder_detail = f"manual: {j} juntas × {p.t_pth_solder_joint_s:g} s"
            ps.unit_s = ps.prep_s + ps.insert_s + ps.solder_s + ps.cut_s + ps.handling_s
        pth_sides.append(ps)
    smd_any = any(s_.components for s_ in sides)
    notes = []
    if smd_any and min(board_x, board_y) > p.oven_max_width_mm:
        notes.append(f"Placa ({min(board_x, board_y):.0f} mm no lado menor) mais larga que a esteira do "
                     f"{p.oven} ({p.oven_max_width_mm:.0f} mm).")
    if smd_any and p.conveyor_m_min > p.oven_max_speed_m_min:
        notes.append(f"Velocidade da esteira {p.conveyor_m_min:g} m/min acima do máximo do {p.oven} "
                     f"({p.oven_max_speed_m_min:g} m/min).")
    big, small = max(board_x, board_y), min(board_x, board_y)
    for label, lim in ((f"pick & place {p.machine}", MACHINE_INFO.get(p.machine, ((9e9, 9e9), ""))[0]),
                       (f"impressora {p.printer}", PRINTER_INFO.get(p.printer, (9e9, 9e9))),
                       *(((f"AOI ALD-520", AOI_MAX),) if p.smd_inspection.startswith("AOI") else ())):
        if smd_any and (big > max(lim) or small > min(lim)):
            notes.append(f"Placa {big:.0f} x {small:.0f} mm maior que a área da {label} "
                         f"({max(lim):.0f} x {min(lim):.0f} mm).")
    notes += list(dict.fromkeys(pth_notes))
    pth_n = sum(x.components for x in pth_sides)
    joints = sum(x.joints for x in pth_sides)
    pth_unit = sum(x.unit_s for x in pth_sides)
    est = TimeEstimate(
        smd_sides=sides, pth_components=pth_n, pth_joints=joints, pth_unit_s=pth_unit,
        pth_setup_min=(p.setup_pth_min + (p.setup_wave_min if proc in WAVE_MAX_WIDTH else
                                          p.setup_selective_min if proc == PTH_SELETIVA else 0.0)) if pth_n else 0.0,
        smd_unit_s=sum(s.unit_s for s in sides),
        smd_setup_min=sum(s.setup_min for s in sides) + (p.oven_profile_min if smd_any else 0.0),
        lot_qty=max(1, int(lot_qty)), oven_pass_min=p.oven_length_m / max(p.conveyor_m_min, 0.01),
        pth_sides=pth_sides, machine=p.machine, notes=notes,
    )
    return est


def time_rows(est: TimeEstimate, params: TimeParams) -> list[tuple[str, str, str]]:
    """Linhas de detalhamento (etapa, base de cálculo, tempo) para tela e PDF."""
    rows: list[tuple[str, str, str]] = []
    for st in est.smd_sides:
        if not st.components:
            continue
        cats = ", ".join(f"{v} {k.split(' (')[0].lower()}" for k, v in st.by_category.items() if v)
        rows.append((f"SMD {st.side} — componentes", cats, f"{st.components} comp."))
        rows.append((f"SMD {st.side} — pick & place ({params.machine})",
                     f"colocação {fmt_time(st.placement_s)} + manuseio {fmt_time(params.t_handling_side_s)}",
                     fmt_time(st.pnp_cycle_s)))
        rows.append((f"SMD {st.side} — impressão de pasta ({params.printer})", st.print_detail,
                     fmt_time(st.print_s)))
        rows.append((f"SMD {st.side} — forno {params.oven} (takt)",
                     f"(placa + {params.board_gap_mm:.0f} mm) ÷ {params.conveyor_m_min:.2f} m/min",
                     fmt_time(st.reflow_takt_s)))
        rows.append((f"SMD {st.side} — takt da linha", f"gargalo: {st.bottleneck}", fmt_time(st.takt_s)))
        if params.smd_inspection.startswith("AOI"):
            rows.append((f"SMD {st.side} — inspeção AOI (ALeader ALD-520)",
                         f"{params.t_aoi_side_s:g} s + {st.components} × {params.t_aoi_comp_s:g} s",
                         fmt_time(st.inspect_s)))
        else:
            rows.append((f"SMD {st.side} — inspeção visual", f"{st.components} × {params.t_inspect_smd_s:g} s",
                         fmt_time(st.inspect_s)))
        rows.append((f"SMD {st.side} — tempo por placa", "takt + inspeção", fmt_time(st.unit_s)))
        rows.append((f"SMD {st.side} — setup do lote",
                     f"stencil {params.setup_stencil_min:g} + programa {params.setup_program_min:g} + "
                     f"{st.types} tipos × {params.setup_feeder_min:g} + 1ª peça {params.first_article_min:g} min",
                     f"{st.setup_min:.0f} min"))
    if params.oven_profile_min and any(s_.components for s_ in est.smd_sides):
        rows.append((f"Forno {params.oven} — troca de perfil", "por lote", f"{params.oven_profile_min:.0f} min"))
    for n in est.notes:
        rows.append(("⚠ Atenção", n, ""))
    p = params
    proc = p.pth_process
    prep_unit = p.t_pth_prep_machine_s if p.pth_prep_mode.startswith("Máquina") else p.t_pth_prep_s
    for ps in est.pth_sides:
        if not ps.components:
            continue
        lbl = f"PTH {ps.side}"
        rows.append((f"{lbl} — componentes (IPC-A-610 / J-STD-001)",
                     f"{ps.components} comp., {ps.joints} juntas de solda", f"{ps.components} comp."))
        rows.append((f"{lbl} — preparo dos terminais ({'máquina Omtec/Olamef' if p.pth_prep_mode.startswith('Máquina') else 'à mão'})",
                     f"{ps.components} × {prep_unit:g} s", fmt_time(ps.prep_s)))
        rows.append((f"{lbl} — inserção + inspeção",
                     f"{ps.components} × ({p.t_pth_insert_s:g} + {p.t_pth_inspect_s:g}) s", fmt_time(ps.insert_s)))
        rows.append((f"{lbl} — solda ({proc})", ps.solder_detail, fmt_time(ps.solder_s)))
        if ps.cut_s:
            rows.append((f"{lbl} — corte de terminais + limpeza", f"{ps.joints} juntas × {p.t_pth_cut_joint_s:g} s",
                         fmt_time(ps.cut_s)))
        rows.append((f"{lbl} — manuseio", "por placa", fmt_time(ps.handling_s)))
        rows.append((f"{lbl} — tempo por placa", "", fmt_time(ps.unit_s)))
    if est.pth_components:
        extra = (f" + onda {p.setup_wave_min:g}" if proc in WAVE_MAX_WIDTH else
                 f" + programa da seletiva {p.setup_selective_min:g}" if proc == PTH_SELETIVA else "")
        rows.append(("PTH — setup do lote", f"kit / posto {p.setup_pth_min:g}{extra} min",
                     f"{est.pth_setup_min:.0f} min"))
    rows.append(("TOTAL por placa (SMD + PTH)", "", fmt_time(est.unit_total_s)))
    rows.append((f"TOTAL do lote ({est.lot_qty} placas)",
                 f"setup {est.setup_total_min:.0f} min + {est.lot_qty} × {fmt_time(est.unit_total_s)}",
                 f"{est.lot_total_h:.2f} h".replace(".", ",")))
    if any(s.components for s in est.smd_sides):
        rows.append((f"Passagem no forno {params.oven} (lead time, informativo)",
                     f"{params.oven_length_m:g} m ÷ {params.conveyor_m_min:g} m/min", f"{est.oven_pass_min:.1f} min"))
    return rows
