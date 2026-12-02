"""NCM do produto (placa montada) e da PCB nua: alíquotas de IPI (TIPI) e II (TEC aplicada).

Tabela de referência embutida com os NCMs mais comuns para placas eletrônicas, conferida no Buscador
NCM (TIPI 2022 com ADE RFB nº 1/2026; II pela Res. Gecex 272/2021 e 391/2022) em 30/11/2026. A
classificação de cada produto é da contabilidade/engenharia da VRI, e as alíquotas mudam por
decreto: a tela sempre deixa editar o IPI. NCMs próprios podem ser cadastrados em
``~/.vri_gerberquote/ncm.json`` no formato {"8537.10.90": {"desc": "...", "ipi": 9.75, "ii": 18}}.

Reforma tributária: em 2027 o IPI vai a zero (exceto produtos com industrialização incentivada na
ZFM); CBS e IBS substituem PIS/COFINS e passam a valer por fora (core.taxes)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

NCM_FILE = Path.home() / ".vri_gerberquote" / "ncm.json"


@dataclass(frozen=True)
class NcmInfo:
    ncm: str
    desc: str
    ipi: float          # % IPI na saída (TIPI)
    ii: float           # % II na importação (TEC aplicada no Brasil)
    note: str = ""


_BUILTIN = [
    # placas montadas (produto da VRI)
    NcmInfo("8473.30.49", "Circuito impresso montado, parte de máquina da posição 84.71 (informática)", 15.0, 10.8),
    NcmInfo("8473.50.10", "Circuito impresso montado, parte comum a máquinas das posições 84.70 a 84.72", 15.0, 10.8),
    NcmInfo("8517.79.00", "Partes de aparelhos de telecomunicação (Ex 01: circuitos impressos montados)", 15.0, 10.8),
    NcmInfo("8538.90.90", "Partes de aparelhos das posições 85.35 a 85.37 (comando, proteção, quadros)", 9.75, 16.0),
    NcmInfo("8537.10.90", "Quadros, painéis e suportes de comando elétrico, até 1.000 V — outros", 9.75, 18.0),
    NcmInfo("8537.10.20", "Controladores programáveis (CLP)", 9.75, 12.6),
    NcmInfo("8504.40.90", "Conversores estáticos — outros (fontes, inversores)", 9.75, 14.0),
    NcmInfo("8504.40.30", "Conversores de corrente contínua", 15.0, 12.6),
    NcmInfo("8504.90.40", "Partes de conversores estáticos", 6.5, 14.0),
    NcmInfo("8543.70.99", "Máquinas e aparelhos elétricos com função própria — outros", 0.0, 10.8,
            "fontes divergem (0 % × 6,5 %): conferir na TIPI"),
    NcmInfo("8543.90.90", "Partes de máquinas e aparelhos da posição 85.43", 6.5, 14.0),
    # PCB nua (compra da VRI)
    NcmInfo("8534.00.13", "Circuito impresso simples face, rígido, epóxi + fibra de vidro (PCB nua)", 6.5, 9.6),
    NcmInfo("8534.00.33", "Circuito impresso dupla face, rígido, epóxi + fibra de vidro (PCB nua)", 6.5, 9.6),
    NcmInfo("8534.00.51", "Circuito impresso multicamadas, epóxi + fibra de vidro (PCB nua)", 6.5, 9.6),
]


def norm_ncm(code: str) -> str:
    d = re.sub(r"\D", "", code or "")
    return f"{d[:4]}.{d[4:6]}.{d[6:8]}" if len(d) == 8 else (code or "").strip()


def table(path: Path = NCM_FILE) -> dict[str, NcmInfo]:
    out = {n.ncm: n for n in _BUILTIN}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for k, v in data.items():
            k = norm_ncm(k)
            out[k] = NcmInfo(k, str(v.get("desc", "")), float(v.get("ipi", 0)), float(v.get("ii", 0)),
                             str(v.get("note", "cadastro próprio")))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return out


def lookup(code: str, path: Path = NCM_FILE) -> NcmInfo | None:
    return table(path).get(norm_ncm(code))


def save_custom(info: NcmInfo, path: Path = NCM_FILE) -> None:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[norm_ncm(info.ncm)] = {"desc": info.desc, "ipi": info.ipi, "ii": info.ii, "note": info.note}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
