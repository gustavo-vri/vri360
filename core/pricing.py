"""Orçamento de materiais pela BOM: preços dos distribuidores, escolha da melhor oferta e custo
posto no Brasil (compra pela empresa da VRI na Flórida (Orlando), kit por produto enviado ao Brasil).

Provedores (cada login a mais = mais ofertas e mais precisão):

* **Mouser** - Search API (chave da conta My Mouser).
  ``POST https://api.mouser.com/api/v1.0/search/partnumber?apiKey=...``
* **DigiKey** - Product Information v4 (client ID/secret do portal de desenvolvedores, OAuth2
  client_credentials). Preço em US$ com entrega nos EUA (cabeçalhos de locale) e, quando a conta
  tiver contrato, o "MyPricing".
* **Octopart / Nexar** - agrega vários distribuidores (Avnet, Arrow, Newark, TTI, Future...)
  numa consulta GraphQL (``supMultiMatch``).
* **LCSC** (China) - API de parceiros (key + secret solicitados em lcsc.com/agent), assinatura
  sha1(key, nonce, secret, timestamp). ``GET https://ips.lcsc.com/rest/wmsc2agent/search/product``.

Origem de cada oferta: **EUA** (compra pela empresa na Flórida), **China** (LCSC ou vendedor com país
CN/HK) ou **Europa** (último caso). Cada origem tem frete, seguro, impostos e despesas próprios; a
escolha é pelo CUSTO POSTO no Brasil, não pelo preço de tabela, e a origem China só é aberta se a
economia pagar o frete e as despesas fixas dela.

Regras de escolha (por item): quantidade de compra = qtd/placa x lote + perda, respeitando lote
mínimo e múltiplo; preço da faixa correspondente; vence a oferta de menor custo total COM estoque;
distribuidores da Europa só entram se nenhum dos EUA/Ásia tiver estoque (importação pelos EUA).

Nada aqui depende da interface: a aba "Preços" e os testes usam as mesmas funções.
"""
from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Callable

from core.bom import TECH_MEC, TECH_NAO, TECH_PTH, TECH_SMD, Bom, BomLine, compress_designators
from core.heights import height_from_attrs

CONFIG_DIR = Path.home() / ".vri_gerberquote"
CRED_FILE = CONFIG_DIR / "credenciais.json"
PARAMS_FILE = CONFIG_DIR / "orcamento.json"
CACHE_FILE = CONFIG_DIR / "cache_precos.json"
CACHE_TTL_H = 24.0

# País do vendedor (ISO-2) considerado Europa: só em último caso (importação pelos EUA)
EU_COUNTRIES = {
    "AT", "BE", "BG", "CH", "CY", "CZ", "DE", "DK", "EE", "ES", "FI", "FR", "GB", "UK", "GR", "HR", "HU",
    "IE", "IS", "IT", "LI", "LT", "LU", "LV", "MT", "NL", "NO", "PL", "PT", "RO", "SE", "SI", "SK",
}
EU_SELLERS = re.compile(r"farnell|element14|rs\s*(components|online)|\btme\b|transfer\s*multisort|conrad|"
                        r"distrelec|reichelt|schukat|rutronik|b[uü]rklin|rs\s*pro|eckstein|segor", re.I)

IGUAL_LV, EMB_LV, SIM_LV = "igual", "embalagem", "similar"     # níveis de core.similar
CN_COUNTRIES = {"CN", "HK"}
CN_SELLERS = re.compile(r"\blcsc\b|szlcsc|jlcpcb|\bwinsource\b|utsource", re.I)
ORIGIN_US, ORIGIN_CN, ORIGIN_EU = "EUA", "China", "Europa"
ORIGIN_LABEL = {ORIGIN_US: "Importado EUA", ORIGIN_CN: "Importado China", ORIGIN_EU: "Importado Europa"}

Transport = Callable[..., dict]       # (method, url, headers, data=None, json_body=None) -> dict


# --------------------------------------------------------------------------- #
# Credenciais e parâmetros (ficam no computador do usuário)
# --------------------------------------------------------------------------- #
@dataclass
class Credentials:
    mouser_api_key: str = ""
    digikey_client_id: str = ""
    digikey_client_secret: str = ""
    nexar_client_id: str = ""
    nexar_client_secret: str = ""
    lcsc_api_key: str = ""
    lcsc_api_secret: str = ""
    # fabricantes de PCB (cotação da placa nua; APIs de parceiro, liberadas pelo fabricante)
    pcbway_api_key: str = ""
    jlcpcb_app_id: str = ""
    jlcpcb_access_key: str = ""
    jlcpcb_secret_key: str = ""
    # TOTVS Protheus (conexão ODBC com o banco; opcional - também dá para importar uma planilha)
    erp_conn: str = ""                # ex.: DRIVER={ODBC Driver 17 for SQL Server};SERVER=srv;DATABASE=P12
    erp_user: str = ""
    erp_password: str = ""

    def enabled(self) -> list[str]:
        out = []
        if self.mouser_api_key.strip():
            out.append("Mouser")
        if self.digikey_client_id.strip() and self.digikey_client_secret.strip():
            out.append("DigiKey")
        if self.nexar_client_id.strip() and self.nexar_client_secret.strip():
            out.append("Octopart")
        if self.lcsc_api_key.strip() and self.lcsc_api_secret.strip():
            out.append("LCSC")
        return out

    def pcb_enabled(self) -> list[str]:
        out = []
        if self.pcbway_api_key.strip():
            out.append("PCBWay")
        if self.jlcpcb_app_id.strip() and self.jlcpcb_access_key.strip() and self.jlcpcb_secret_key.strip():
            out.append("JLCPCB")
        return out


def load_credentials(path: Path = CRED_FILE) -> Credentials:
    c = Credentials()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for f in fields(Credentials):
            if isinstance(data.get(f.name), str):
                setattr(c, f.name, data[f.name])
    except (OSError, ValueError):
        pass
    return c


def save_credentials(c: Credentials, path: Path = CRED_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(c), indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)        # só o usuário lê (Linux/macOS; no Windows fica no perfil do usuário)
    except OSError:
        pass


@dataclass
class QuoteParams:
    # compra
    attrition_smd_pct: float = 5.0      # perda de SMD em fita (alimentador, início/fim de fita)
    attrition_pth_pct: float = 2.0
    min_attrition_units: int = 5        # SMD: no mínimo N peças extras por item
    europe_last: bool = True            # Europa só se nenhum outro tiver estoque
    use_china: bool = True              # considerar ofertas da China (LCSC etc.)
    authorized_only: bool = True        # Octopart: só distribuidores autorizados
    # custo posto no Brasil (kit consolidado na Flórida - Orlando - e enviado ao Brasil)
    us_departure: str = "a definir com o agente"  # aeroporto de saída: Miami (MIA) ou Orlando (MCO)
    br_arrival: str = "Viracopos (VCP)"           # aeroporto de chegada no Brasil
    usd_brl: float = 5.40               # câmbio R$ por US$ (atualize no dia do orçamento)
    eur_usd: float = 1.08               # para ofertas em euro (Europa)
    gbp_usd: float = 1.27
    freight_usd_lot: float = 150.0      # frete aéreo do kit EUA -> Brasil, por lote
    insurance_pct: float = 1.0          # seguro sobre (mercadoria + frete)
    import_taxes_pct: float = 60.0      # impostos e despesas de importação, % sobre CIF (II, IPI, PIS/COFINS, ICMS...)
    fixed_brl_lot: float = 800.0        # despachante, armazenagem, liberação - por lote
    # importação da China (LCSC: envio DHL/FedEx direto ao Brasil, ou consolidado na Flórida)
    cn_via_miami: bool = False          # True: China -> EUA (Flórida) e segue no kit (impostos/despesas dos EUA)
    cn_freight_usd_lot: float = 60.0    # frete China -> Brasil (ou China -> Flórida), por lote
    cn_insurance_pct: float = 1.0
    cn_import_taxes_pct: float = 70.0   # % sobre CIF; ajuste conforme NCM / regime
    cn_fixed_brl_lot: float = 500.0     # despachante / liberação da remessa China
    # tributos da importação detalhados (core.taxes); False = usa o % único acima
    import_tax_detail: bool = True
    imp_ii_pct: float = 10.0            # Imposto de Importação médio da BOM (TEC por NCM; CI 8542 costuma ser 0 %)
    imp_ipi_pct: float = 5.0            # IPI na importação (médio)
    imp_pis_pct: float = 2.10           # PIS-Importação (Lei 10.865/2004)
    imp_cofins_pct: float = 9.65        # COFINS-Importação
    imp_icms_pct: float = 19.5          # ICMS-importação do Paraná ("por dentro")
    credit_ipi: bool = True             # estabelecimento industrial: IPI da importação vira crédito
    credit_pis_cofins: bool = True      # Lucro Real (não cumulativo): PIS/COFINS-Imp. viram crédito
    credit_icms: bool = True            # ICMS da importação vira crédito
    dom_freight_brl_lot: float = 0.0    # frete do aeroporto/porto até a fábrica (Campo Mourão/PR), por lote
    # PCB nua (cotada com fornecedor nacional ou estrangeiro) e stencil: repassados SEM margem
    pcb_unit_price: float = 0.0
    pcb_currency: str = "BRL"           # "BRL" (cotada no Brasil) ou "USD" (exterior, entra no custo posto)
    pcb_nre: float = 0.0                # setup/ferramental do fabricante da PCB (se cobrar), mesma moeda
    pcb_supplier: str = ""
    # PCB importada: "kit" = segue no kit dos EUA (rateio do frete/tributos do kit);
    # "direto" = remessa própria do fabricante (JLCPCB/PCBWay por courier), com frete, seguro,
    # tributos pela NCM da PCB (8534) e despesas próprios
    pcb_route: str = "direto"
    pcb_freight_usd_lot: float = 0.0     # frete expresso da PCB (a API do fabricante informa)
    pcb_insurance_pct: float = 0.0
    pcb_fixed_brl_lot: float = 0.0       # despesas da remessa (courier, desembaraço)
    pcb_ncm: str = ""                    # vazio = pela quantidade de layers (8534.00.13/33/51)
    pcb_ii_pct: float = 9.6              # II da PCB nua (TEC aplicada, 8534)
    pcb_ipi_pct: float = 6.5             # IPI da PCB nua (TIPI)
    # produto vendido (placa montada): NCM define o IPI da nota (sale_ipi_pct)
    product_ncm: str = ""
    stencil_charge: bool = True         # cobrar o stencil neste pedido (só no 1º pedido; depois ele já existe)
    stencil_price_brl: float = 0.0      # preço de um stencil (R$)
    stencil_qty: float = 0.0            # quantidade de stencils; 0 = automático (1 por lado com SMD)
    # montagem e preço
    rate_smd_brl_h: float = 0.0         # custo-hora da linha SMD (R$/h); 0 = não somar montagem
    rate_pth_brl_h: float = 0.0         # custo-hora da montagem PTH (R$/h)
    other_brl_board: float = 0.0        # embalagem, gravação de firmware etc. por placa (R$)
    margin_pct: float = 0.0             # (até v1.9.8) margem simples; substituída pela MCL
    # formação do preço de venda (core.taxes): VRI em Campo Mourão/PR
    regime: str = "Lucro Real"          # "Lucro Real" ou "Lucro Presumido"
    sale_year: str = "2026"             # "2026": PIS/COFINS + IPI · "2027": CBS + IBS, IPI zero
    sale_dest: str = "PR (operação interna) — 19,5 %"
    sale_icms_pct: float = 19.5
    sale_pis_pct: float = 1.65          # Lucro Real, não cumulativo
    sale_cofins_pct: float = 7.6
    sale_ipi_pct: float = 0.0           # conforme a NCM do produto (por fora)
    sale_cbs_pct: float = 11.2          # 2027: referência do TCU 11,3 % − 0,1 p.p. (Senado fixa até 15/12/2026)
    sale_ibs_pct: float = 0.1           # 2027 e 2028
    presumido_irpj_csll_pct: float = 2.28   # Lucro Presumido: 8 % × 15 % + 12 % × 9 %
    commission_pct: float = 0.0
    fixed_exp_pct: float = 0.0          # rateio de despesas fixas/administrativas sobre o preço
    financial_pct: float = 0.0          # despesas financeiras (prazo de pagamento)
    mcl_pct: float = 15.0               # MCL - margem de contribuição líquida
    sale_freight_brl_lot: float = 0.0   # frete de entrega ao cliente (por lote)
    sale_freight_cif: bool = True       # True: frete por conta da VRI (CIF, entra no preço); False: FOB
    # processos adicionais (core.processes): conformal coating, teste, burn-in, run-in
    coat_enabled: bool = False          # aplicar conformal coating (verniz)
    test_enabled: bool = False
    burnin_enabled: bool = False
    runin_enabled: bool = False
    coat_solids: float = 0.30           # % de sólidos do verniz (datasheet) - fração
    coat_price_l_usd: float = 111.0     # US$/litro do verniz (Dowsil 1-2577 Low VOC)
    coat_solvent_l_usd: float = 8.7     # US$/litro do solvente/thinner
    coat_ratio: float = 5.0             # partes de verniz para 1 de solvente
    coat_mils: float = 6.0              # espessura total, 3 mils por mão (já contempla os dois lados)
    coat_solids_applied: float = 0.30   # % de sólidos aplicados (fórmula da planilha, célula B24)
    coat_min_board: float = 0.0         # tempo de aplicação por placa (mascaramento, pistola, inspeção) - min
    coat_setup_min: float = 0.0         # preparo por lote (mistura, limpeza da pistola) - min
    coat_rate_brl_h: float = 0.0        # custo-hora do coating (R$/h)
    test_min_board: float = 0.0         # teste - min por placa
    test_setup_min: float = 0.0         # teste - setup por lote (min)
    test_rate_brl_h: float = 0.0
    burnin_h_cycle: float = 0.0         # burn-in - horas por ciclo
    burnin_boards_cycle: float = 1.0    # placas por ciclo (câmara)
    burnin_rate_brl_h: float = 0.0
    runin_h_cycle: float = 0.0          # run-in - horas por ciclo
    runin_boards_cycle: float = 1.0     # placas por ciclo (rack)
    runin_rate_brl_h: float = 0.0


def load_quote_params(path: Path = PARAMS_FILE) -> QuoteParams:
    p = QuoteParams()
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for f in fields(QuoteParams):
            if f.name in data:
                setattr(p, f.name, type(getattr(p, f.name))(data[f.name]))
    except (OSError, ValueError, TypeError):
        pass
    return p


def save_quote_params(p: QuoteParams, path: Path = PARAMS_FILE) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(p), indent=2, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------- #
# Ofertas
# --------------------------------------------------------------------------- #
@dataclass
class Offer:
    source: str                     # "Mouser", "DigiKey", "Octopart"
    seller: str                     # distribuidor que vende (no Octopart: Avnet, Arrow...)
    mpn: str
    manufacturer: str = ""
    sku: str = ""
    stock: int = 0
    moq: int = 1
    mult: int = 1
    breaks: list = field(default_factory=list)    # [(quantidade, preço unitário), ...]
    currency: str = "USD"
    country: str = "US"
    lead: str = ""
    url: str = ""
    packaging: str = ""
    authorized: bool = True
    lifecycle: str = ""
    height: float | None = None     # altura do componente informada pelo distribuidor (mm)

    @property
    def europe(self) -> bool:
        return self.country.upper() in EU_COUNTRIES or bool(EU_SELLERS.search(self.seller))

    @property
    def origin(self) -> str:
        """'EUA', 'China' ou 'Europa' (rota de importação)."""
        if self.source == "LCSC" or self.country.upper() in CN_COUNTRIES or CN_SELLERS.search(self.seller):
            return ORIGIN_CN
        if self.europe:
            return ORIGIN_EU
        return ORIGIN_US

    def order_qty(self, need: int) -> int:
        q = max(need, self.moq or 1)
        m = max(self.mult or 1, 1)
        return int(math.ceil(q / m) * m)

    def unit_price(self, qty: int) -> float | None:
        best = None
        for bq, pr in sorted(self.breaks):
            if bq <= qty:
                best = pr
        if best is None and self.breaks:
            return None
        return best


def _to_usd(value: float, currency: str, p: QuoteParams) -> float:
    c = (currency or "USD").upper()
    if c == "USD":
        return value
    if c == "EUR":
        return value * p.eur_usd
    if c == "GBP":
        return value * p.gbp_usd
    if c == "BRL":
        return value / max(p.usd_brl, 1e-6)
    return value


def _num(text) -> float | None:
    """'$1.234,56' / '1,234.56' / 'R$ 0,12' / 0.12 -> float."""
    if isinstance(text, (int, float)):
        return float(text)
    s = re.sub(r"[^\d,.\-]", "", str(text or ""))
    if not s:
        return None
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if len(s.split(",")[-1]) != 3 else s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _int(text) -> int:
    v = _num(text)
    return int(v) if v is not None else 0


# --------------------------------------------------------------------------- #
# Transporte HTTP (substituível nos testes)
# --------------------------------------------------------------------------- #
class ApiError(Exception):
    def __init__(self, msg: str, code: int = 0):
        super().__init__(msg)
        self.code = code


def _ssl_context():
    """Certificados do pacote certifi quando disponível (o app instalado no Mac não usa os do sistema)."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def http_json(method: str, url: str, headers: dict | None = None, data: dict | None = None,
              json_body=None, timeout: float = 25.0) -> dict:
    hdrs = {"Accept": "application/json", "User-Agent": "VRI360"}
    hdrs.update(headers or {})
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", errors="replace")[:300]
        if e.code in (401, 403):
            raise ApiError(f"acesso negado ({e.code}): confira o login/chave", e.code) from e
        if e.code == 429:
            raise ApiError("limite de consultas do distribuidor atingido", 429) from e
        raise ApiError(f"erro HTTP {e.code}: {msg}", e.code) from e
    except urllib.error.URLError as e:
        raise ApiError(f"sem conexão com {urllib.parse.urlparse(url).netloc}: {e.reason}") from e
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise ApiError("resposta inválida do distribuidor") from e


# --------------------------------------------------------------------------- #
# Provedores
# --------------------------------------------------------------------------- #
class Provider:
    name = ""
    min_interval_s = 0.0          # pausa mínima entre chamadas (limite por minuto do distribuidor)

    def __init__(self, creds: Credentials, transport: Transport = http_json, sleep: Callable[[float], None] = time.sleep):
        self.creds = creds
        self._transport = transport
        self._sleep = sleep
        self._last = 0.0

    def http(self, *args, **kw):
        wait = self.min_interval_s - (time.monotonic() - self._last)
        if wait > 0:
            self._sleep(wait)
        try:
            return self._transport(*args, **kw)
        finally:
            self._last = time.monotonic()

    def search(self, mpns: list[str], params: QuoteParams) -> dict[str, list[Offer]]:
        raise NotImplementedError

    def test(self) -> str:
        """Consulta de teste; devolve uma frase de status ou levanta ApiError."""
        res = self.search(["LM358DR"], QuoteParams())
        n = sum(len(v) for v in res.values())
        return f"conectado ({n} oferta(s) para LM358DR)"


class MouserProvider(Provider):
    name = "Mouser"
    URL = "https://api.mouser.com/api/v1.0/search/partnumber"
    min_interval_s = 2.1          # Search API: até 30 consultas por minuto

    def search(self, mpns, params):
        out: dict[str, list[Offer]] = {}
        # chave da Mouser = identificador no formato 8-4-4-4-12; tira espaços, aspas e caracteres
        # invisíveis que vêm junto ao copiar do e-mail ou do site
        key = re.sub(r"[^0-9A-Za-z-]", "", self.creds.mouser_api_key)
        for mpn in mpns:
            wild = mpn.strip().endswith("*")
            offers = self._query(key, mpn, "None" if wild else "Exact")
            if not offers and not wild:
                # grafia diferente na Mouser (ex.: "-2-5" x "-2.5"): busca "começa com" e compara normalizado
                offers = self._query(key, mpn, "None")
            out[mpn] = offers
        return out

    def _query(self, key: str, mpn: str, option: str) -> list[Offer]:
        res = self.http("POST", f"{self.URL}?apiKey={urllib.parse.quote(key)}", {},
                        json_body={"SearchByPartRequest": {"mouserPartNumber": _query_term(mpn),
                                                           "partSearchOptions": option}})
        errs = res.get("Errors") or []
        if errs:
            msg = "; ".join(str(e.get("Message", e)) for e in errs if isinstance(e, dict)) or str(errs)
            if re.search(r"invalid unique identifier", msg, re.I):
                raise ApiError("Mouser: chave não reconhecida pela Search API (\"Invalid unique identifier\"). "
                               "Confira se é a chave da SEARCH API — a Mouser dá chaves separadas para Search, "
                               "Cart e Order — e se foi copiada inteira do e-mail de liberação ou de My Mouser > "
                               "APIs.", 403)
            if re.search(r"invalid|unauthor|key", msg, re.I):
                raise ApiError(f"Mouser: {msg}", 403)
            if re.search(r"too many|limit|exceed", msg, re.I):
                raise ApiError(f"Mouser: {msg}", 429)
        parts = ((res.get("SearchResults") or {}).get("Parts")) or []
        offers = []
        for p in parts:
            if not _mpn_matches(p.get("ManufacturerPartNumber", ""), mpn):
                continue
            breaks = []
            cur = "USD"
            for b in p.get("PriceBreaks") or []:
                pr = _num(b.get("Price"))
                if pr is not None:
                    breaks.append((_int(b.get("Quantity")) or 1, pr))
                    cur = b.get("Currency") or cur
            stock = _int(p.get("AvailabilityInStock")) or _int(str(p.get("Availability", "")).split(" ")[0])
            o = Offer("Mouser", "Mouser", p.get("ManufacturerPartNumber", mpn),
                      p.get("Manufacturer", ""), p.get("MouserPartNumber", ""), stock,
                      _int(p.get("Min")) or 1, _int(p.get("Mult")) or 1, breaks, cur, "US",
                      str(p.get("LeadTime", "") or ""), p.get("ProductDetailUrl", ""), "",
                      True, str(p.get("LifecycleStatus", "") or ""))
            o.height = height_from_attrs((a.get("AttributeName"), a.get("AttributeValue"))
                                         for a in (p.get("ProductAttributes") or []) if isinstance(a, dict))
            offers.append(o)
        return offers


class DigiKeyProvider(Provider):
    name = "DigiKey"
    min_interval_s = 0.55         # Product Information: até 120 consultas por minuto
    TOKEN_URL = "https://api.digikey.com/v1/oauth2/token"
    BASE = "https://api.digikey.com/products/v4/search"

    def __init__(self, creds, transport=http_json, sleep=time.sleep):
        super().__init__(creds, transport, sleep)
        self._token = ""
        self._exp = 0.0

    def _auth(self) -> dict:
        if not self._token or time.time() > self._exp - 60:
            res = self.http("POST", self.TOKEN_URL, {}, data={
                "client_id": self.creds.digikey_client_id.strip(),
                "client_secret": self.creds.digikey_client_secret.strip(),
                "grant_type": "client_credentials"})
            self._token = res.get("access_token", "")
            if not self._token:
                raise ApiError("DigiKey: login recusado (confira Client ID e Client Secret)")
            self._exp = time.time() + float(res.get("expires_in", 600) or 600)
        return {"Authorization": f"Bearer {self._token}",
                "X-DIGIKEY-Client-Id": self.creds.digikey_client_id.strip(),
                "X-DIGIKEY-Locale-Site": "US", "X-DIGIKEY-Locale-Language": "en",
                "X-DIGIKEY-Locale-Currency": "USD", "X-DIGIKEY-Locale-ShipToCountry": "us"}

    def _offers(self, prod: dict, mpn: str) -> list[Offer]:
        out = []
        manu = (prod.get("Manufacturer") or {}).get("Name", "")
        status = (prod.get("ProductStatus") or {}).get("Status", "")
        lead = prod.get("ManufacturerLeadWeeks", "")
        h = height_from_attrs((a.get("ParameterText"), a.get("ValueText"))
                              for a in (prod.get("Parameters") or []) if isinstance(a, dict))
        for v in prod.get("ProductVariations") or []:
            pricing = v.get("MyPricing") or v.get("StandardPricing") or []
            breaks = [(_int(b.get("BreakQuantity")) or 1, float(b.get("UnitPrice") or 0)) for b in pricing
                      if b.get("UnitPrice") is not None]
            if not breaks:
                continue
            out.append(Offer("DigiKey", "DigiKey", prod.get("ManufacturerProductNumber", mpn), manu,
                             v.get("DigiKeyProductNumber", ""),
                             _int(v.get("QuantityAvailableforPackageType", prod.get("QuantityAvailable", 0))),
                             _int(v.get("MinimumOrderQuantity")) or 1, 1, breaks, "USD", "US", f"{lead} semanas" if lead else "", prod.get("ProductUrl", ""),
                             str((v.get("PackageType") or {}).get("Name", "")), True, status, h))
        return out

    def search(self, mpns, params):
        out: dict[str, list[Offer]] = {}
        for mpn in mpns:
            hdr = self._auth()
            res = self.http("POST", f"{self.BASE}/keyword", hdr, json_body={"Keywords": _query_term(mpn), "Limit": 10})
            cands = (res.get("ExactMatches") or []) + (res.get("Products") or [])
            offers: list[Offer] = []
            seen = set()
            for prod in cands:
                pm = prod.get("ManufacturerProductNumber", "")
                if not _mpn_matches(pm, mpn) or pm in seen:
                    continue
                seen.add(pm)
                if not prod.get("ProductVariations"):
                    q = urllib.parse.quote(pm, safe="")
                    det = self.http("GET", f"{self.BASE}/{q}/productdetails", hdr)
                    prod = det.get("Product") or prod
                offers += self._offers(prod, mpn)
            out[mpn] = offers
        return out


class NexarProvider(Provider):
    name = "Octopart"
    TOKEN_URL = "https://identity.nexar.com/connect/token"
    URL = "https://api.nexar.com/graphql"
    QUERY = """
query ($queries: [SupPartMatchQuery!]!) {
  supMultiMatch(queries: $queries) {
    reference
    parts {
      mpn
      manufacturer { name }
      specs { attribute { name shortname } displayValue }
      sellers {
        country
        isAuthorized
        company { name homepageUrl }
        offers {
          sku inventoryLevel moq orderMultiple packaging clickUrl factoryLeadDays
          prices { currency price quantity }
        }
      }
    }
  }
}"""

    def __init__(self, creds, transport=http_json, sleep=time.sleep):
        super().__init__(creds, transport, sleep)
        self._token = ""
        self._exp = 0.0

    def _auth(self) -> dict:
        if not self._token or time.time() > self._exp - 60:
            res = self.http("POST", self.TOKEN_URL, {}, data={
                "grant_type": "client_credentials", "client_id": self.creds.nexar_client_id.strip(),
                "client_secret": self.creds.nexar_client_secret.strip()})
            self._token = res.get("access_token", "")
            if not self._token:
                raise ApiError("Octopart/Nexar: login recusado (confira Client ID e Client Secret)")
            self._exp = time.time() + float(res.get("expires_in", 3600) or 3600)
        return {"token": self._token, "Authorization": f"Bearer {self._token}"}

    def search(self, mpns, params):
        out: dict[str, list[Offer]] = {m: [] for m in mpns}
        for k in range(0, len(mpns), 20):                      # até 20 part numbers por consulta
            chunk = mpns[k:k + 20]
            res = self.http("POST", self.URL, self._auth(), json_body={
                "query": self.QUERY,
                "variables": {"queries": [{"mpn": _query_term(m), "reference": m,
                                           "limit": 5 if m.strip().endswith("*") else 2} for m in chunk]}})
            if res.get("errors"):
                raise ApiError("Octopart/Nexar: " + "; ".join(str(e.get("message", e)) for e in res["errors"])[:300])
            for match in ((res.get("data") or {}).get("supMultiMatch")) or []:
                ref = match.get("reference") or ""
                for part in match.get("parts") or []:
                    if not _mpn_matches(part.get("mpn", ""), ref):
                        continue
                    manu = (part.get("manufacturer") or {}).get("name", "")
                    ph = height_from_attrs(((sp.get("attribute") or {}).get("name"), sp.get("displayValue"))
                                           for sp in (part.get("specs") or []) if isinstance(sp, dict))
                    plc = next((str(sp.get("displayValue") or "") for sp in (part.get("specs") or [])
                                if isinstance(sp, dict) and ((sp.get("attribute") or {}).get("shortname") or "")
                                .lower().replace("_", "") in ("lifecyclestatus", "lifecycle")), "")
                    for sl in part.get("sellers") or []:
                        auth = bool(sl.get("isAuthorized", True))
                        if params.authorized_only and not auth:
                            continue
                        sname = (sl.get("company") or {}).get("name", "")
                        for of in sl.get("offers") or []:
                            prices = of.get("prices") or []
                            if not prices:
                                continue
                            cur = prices[0].get("currency") or "USD"
                            breaks = [(_int(p.get("quantity")) or 1, float(p.get("price") or 0))
                                      for p in prices if (p.get("currency") or cur) == cur]
                            lead = of.get("factoryLeadDays")
                            out.setdefault(ref, []).append(Offer(
                                "Octopart", sname, part.get("mpn", ref), manu, of.get("sku", "") or "",
                                _int(of.get("inventoryLevel")), _int(of.get("moq")) or 1,
                                _int(of.get("orderMultiple")) or 1, breaks, cur, (sl.get("country") or "").upper(),
                                f"{int(lead) // 7} semanas" if lead else "", of.get("clickUrl", "") or "",
                                of.get("packaging", "") or "", auth, plc, ph))
        return out


class LcscProvider(Provider):
    """LCSC (Shenzhen). API para parceiros: key + secret pedidos em https://www.lcsc.com/agent.
    O formato da resposta não é público; a leitura procura os campos usuais do catálogo LCSC
    (productCode, productModel, brandNameEn, stockNumber, productPriceList...)."""
    name = "LCSC"
    URL = "https://ips.lcsc.com/rest/wmsc2agent/search/product"
    min_interval_s = 0.6

    def _signed(self) -> dict:
        import hashlib
        import secrets
        import string
        key = self.creds.lcsc_api_key.strip()
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(16))
        ts = str(int(time.time()))
        sig = hashlib.sha1(f"key={key}&nonce={nonce}&secret={self.creds.lcsc_api_secret.strip()}"
                           f"&timestamp={ts}".encode()).hexdigest()
        return {"key": key, "nonce": nonce, "timestamp": ts, "signature": sig}

    def _query(self, mpn: str, match: str) -> dict:
        q = self._signed()
        q.update({"keyword": _query_term(mpn), "match_type": match, "currency": "USD",
                  "current_page": "1", "page_size": "30"})
        res = self.http("GET", f"{self.URL}?{urllib.parse.urlencode(q)}", {})
        code = res.get("code", 200)
        if str(code) not in ("200", "0") and res.get("success") is not True:
            msg = str(res.get("msg") or res.get("message") or code)
            if str(code) in ("4001", "4002", "401", "403"):
                raise ApiError(f"LCSC: chave/assinatura recusada ({msg})", 403)
            if str(code) in ("4003",):
                raise ApiError(f"LCSC: horário do computador fora do padrão ({msg}); acerte o relógio", 403)
            if str(code) in ("429", "4029") or re.search(r"limit|frequen", msg, re.I):
                raise ApiError(f"LCSC: {msg}", 429)
            raise ApiError(f"LCSC: {msg}", _int(code))
        return res

    def search(self, mpns, params):
        out: dict[str, list[Offer]] = {}
        for mpn in mpns:
            wild = mpn.strip().endswith("*")
            offers = self._parse(self._query(mpn, "fuzzy" if wild else "exact"), mpn)
            if not offers and not wild:
                offers = self._parse(self._query(mpn, "fuzzy"), mpn)
            out[mpn] = offers
        return out

    @staticmethod
    def _products(obj) -> list[dict]:
        """Acha a lista de produtos em qualquer nível da resposta."""
        keys = ("productModel", "product_model", "mpn", "productCode", "product_code")
        if isinstance(obj, list):
            if obj and all(isinstance(x, dict) for x in obj) and any(k in obj[0] for k in keys):
                return obj
            for x in obj:
                r = LcscProvider._products(x)
                if r:
                    return r
        elif isinstance(obj, dict):
            if any(k in obj for k in keys) and ("stockNumber" in obj or "productPriceList" in obj or
                                                "prices" in obj or "stock" in obj):
                return [obj]
            for v in obj.values():
                r = LcscProvider._products(v)
                if r:
                    return r
        return []

    @staticmethod
    def _g(d: dict, *names, default=None):
        for n in names:
            if n in d and d[n] not in (None, ""):
                return d[n]
        return default

    def _parse(self, res: dict, mpn: str) -> list[Offer]:
        g = self._g
        offers = []
        for p in self._products(res):
            model = str(g(p, "productModel", "product_model", "mpn", "model", default=""))
            if not _mpn_matches(model, mpn):
                continue
            breaks = []
            for b in g(p, "productPriceList", "prices", "priceList", "price_list", default=[]) or []:
                if not isinstance(b, dict):
                    continue
                qty = _int(g(b, "ladder", "startNumber", "quantity", "qty", "min_qty", default=1)) or 1
                pr = _num(g(b, "usdPrice", "productPrice", "price", "currencyPrice", "unitPrice", default=None))
                if pr is not None and pr > 0:
                    breaks.append((qty, pr))
            code = str(g(p, "productCode", "product_code", "lcscPart", default=""))
            moq = _int(g(p, "minBuyNumber", "minPacketNumber", "min_buy_number", "moq", default=1)) or 1
            mult = _int(g(p, "productArrange_multiple", "multiple", "orderMultiple", "minPacketNumber",
                          default=1)) or 1
            offers.append(Offer(
                "LCSC", "LCSC", model, str(g(p, "brandNameEn", "brand_name_en", "brandName", "manufacturer",
                                             default="")),
                code, _int(g(p, "stockNumber", "stock_number", "stock", "inventory", default=0)), moq,
                mult if mult <= moq or moq == 1 else 1, breaks, str(g(p, "currency", default="USD")).upper(), "CN",
                "", f"https://www.lcsc.com/product-detail/{code}.html" if code else "",
                str(g(p, "productArrange", "packaging", default="")), True, ""))
        return offers


PROVIDERS = {"Mouser": MouserProvider, "DigiKey": DigiKeyProvider, "Octopart": NexarProvider,
             "LCSC": LcscProvider}


def _norm_mpn(s: str) -> str:
    return re.sub(r"[\s\-_/.]", "", str(s or "")).upper().rstrip("#*")


def _query_term(pn: str) -> str:
    """Termo de busca: sem o "*" de sufixo livre (ex.: LM358* -> LM358)."""
    return str(pn or "").strip().rstrip("*").strip()


def _mpn_matches(candidate: str, wanted: str) -> bool:
    """Igual ao part number da BOM; com "*" no fim, aceita qualquer sufixo (LM358* = LM358DR...)."""
    w = str(wanted or "").strip()
    if w.endswith("*"):
        return _norm_mpn(candidate).startswith(_norm_mpn(w))
    return _norm_mpn(candidate) == _norm_mpn(w)


# --------------------------------------------------------------------------- #
# Cache (economiza a cota diária: Mouser = 1.000 consultas/dia)
# --------------------------------------------------------------------------- #
class PriceCache:
    def __init__(self, path: Path = CACHE_FILE, ttl_h: float = CACHE_TTL_H):
        self.path = Path(path)
        self.ttl = ttl_h * 3600
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def get(self, provider: str, mpn: str) -> list[Offer] | None:
        e = self.data.get(f"{provider}|{_norm_mpn(mpn)}")
        if not e or time.time() - e.get("t", 0) > self.ttl:
            return None
        return [Offer(**{**o, "breaks": [tuple(b) for b in o.get("breaks", [])]}) for o in e.get("offers", [])]

    def put(self, provider: str, mpn: str, offers: list[Offer]) -> None:
        self.data[f"{provider}|{_norm_mpn(mpn)}"] = {"t": time.time(), "offers": [asdict(o) for o in offers]}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data), encoding="utf-8")
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Orçamento
# --------------------------------------------------------------------------- #
@dataclass
class QuoteLine:
    bom_line: BomLine
    designators: str
    qty_board: int
    part_numbers: list[str]
    tech: str
    need: int = 0                     # quantidade necessária no lote (com perda)
    order_qty: int = 0                # quantidade de compra (lote mínimo / múltiplo)
    offer: Offer | None = None
    unit_usd: float | None = None
    total_usd: float = 0.0
    manual_unit_usd: float | None = None
    status: str = ""                  # "ok", "sem estoque", "Europa", "sem preço", "manual", "sem part number"
    lifecycle: str = ""               # código do ciclo de vida (core.lifecycle): OBS, EOL, NRND, ATIVO...
    lifecycle_detail: str = ""        # o que cada distribuidor informou
    alternatives: list[Offer] = field(default_factory=list)
    # estoque VRI (TOTVS Protheus)
    erp_codes: str = ""               # código(s) VRI encontrados
    erp_desc: str = ""
    erp_match: str = ""               # igual / embalagem / similar
    erp_note: str = ""
    erp_available: float = 0.0        # saldo disponível dos itens encontrados
    erp_has_qty: bool = True          # False: planilha só de cadastro (sem saldo)
    erp_codes_pn: str = ""            # todos os códigos VRI com o mesmo PN (igual / outra embalagem)
    erp_codes_similar: str = ""       # todos os códigos VRI similares compatíveis
    stock_used: int = 0               # quanto sai do estoque para este lote
    buy_need: int = 0                 # need - stock_used (o que precisa comprar)

    buy_order_qty: int = 0            # quantidade de compra do que falta (lote mínimo / múltiplo)

    @property
    def origin(self) -> str:
        if self.manual_unit_usd is not None:
            return "manual"
        return self.offer.origin if self.offer else ""

    @property
    def effective_total_usd(self) -> float:
        """Custo do item no orçamento: SEMPRE a quantidade toda do lote (o material em estoque também
        é cobrado na venda)."""
        if self.manual_unit_usd is not None:
            return self.manual_unit_usd * max(self.need, 0)
        return self.total_usd

    @property
    def buy_total_usd(self) -> float:
        """Valor da compra do que falta (lista de compras)."""
        if self.buy_need <= 0:
            return 0.0
        if self.manual_unit_usd is not None:
            return self.manual_unit_usd * self.buy_need
        return (self.unit_usd or 0.0) * self.buy_order_qty


@dataclass
class QuoteResult:
    lines: list[QuoteLine]
    lot: int
    material_usd_lot: float
    pcb_brl_lot: float
    pcb_usd_lot: float
    freight_usd: float
    insurance_usd: float
    taxes_brl: float
    fixed_brl: float
    landed_brl_lot: float              # material + PCB importada + frete + seguro + impostos + despesas
    assembly_brl_lot: float
    other_brl_lot: float
    cost_brl_lot: float
    price_brl_lot: float
    warnings: list[str] = field(default_factory=list)
    sources_used: list[str] = field(default_factory=list)
    by_origin: dict = field(default_factory=dict)      # {"EUA": {...}, "China": {...}}
    stock_lines: int = 0                               # itens atendidos (total ou parcial) pelo estoque VRI
    process: object = None                             # core.processes.ProcessResult (coating, teste, burn-in, run-in)
    process_brl_lot: float = 0.0
    sale: object = None                                # core.taxes.SaleCalc (preço pela MCL)
    stencil_brl_lot: float = 0.0
    pass_through_brl_lot: float = 0.0                  # PCB + stencil (repasse sem margem)
    sale_freight_brl_lot: float = 0.0
    dom_freight_brl_lot: float = 0.0
    cost_margin_brl_lot: float = 0.0
    smd_hours_lot: float = 0.0                         # horas SMD do lote (tempos da aba 6, com setup)
    pth_hours_lot: float = 0.0
    smd_unit_s: float = 0.0                            # tempos da aba 6 (s/placa e setup em min)
    smd_setup_min: float = 0.0
    pth_unit_s: float = 0.0
    pth_setup_min: float = 0.0
    cn_direct: bool = False                            # China vai direto ao Brasil (remessa própria)
    pcb_direct: dict | None = None                     # PCB em remessa própria do fabricante

    def per_board(self, v: float) -> float:
        return v / max(self.lot, 1)


def need_qty(qty_board: int, lot: int, tech: str, p: QuoteParams) -> int:
    base = int(math.ceil(qty_board * lot - 1e-9))     # quantidade fracionária (barra de pinos 0,1/placa)
    if base <= 0:
        return 0
    pct = p.attrition_smd_pct if tech == TECH_SMD else p.attrition_pth_pct if tech == TECH_PTH else 0.0
    extra = math.ceil(base * pct / 100.0)
    if tech == TECH_SMD:
        extra = max(extra, p.min_attrition_units)
    return base + extra


def tax_pct(origin: str, p: QuoteParams) -> float:
    """% sobre o CIF que vira custo: detalhado (II + tributos sem crédito) ou o % único da rota."""
    if p.import_tax_detail:
        from core.taxes import import_cost_pct
        return import_cost_pct(p)
    return p.cn_import_taxes_pct if (origin == ORIGIN_CN and not p.cn_via_miami) else p.import_taxes_pct


def landed_factor(origin: str, p: QuoteParams) -> float:
    """R$ posto no Brasil por US$ de mercadoria (parte variável: seguro + impostos + câmbio)."""
    if origin == ORIGIN_CN and not p.cn_via_miami:
        return p.usd_brl * (1 + p.cn_insurance_pct / 100.0) * (1 + tax_pct(ORIGIN_CN, p) / 100.0)
    return p.usd_brl * (1 + p.insurance_pct / 100.0) * (1 + tax_pct(ORIGIN_US, p) / 100.0)


def origin_fixed_brl(origin: str, p: QuoteParams) -> float:
    """Custo fixo de abrir a rota (frete do lote posto + despesas)."""
    if origin == ORIGIN_CN:
        f = p.cn_freight_usd_lot * landed_factor(ORIGIN_CN, p)
        return f if p.cn_via_miami else f + p.cn_fixed_brl_lot
    return p.freight_usd_lot * landed_factor(ORIGIN_US, p) + p.fixed_brl_lot


def _score(offers: list[Offer], need: int, p: QuoteParams, exclude_cn: bool = False):
    scored = []
    for o in offers:
        if o.origin == ORIGIN_CN and (exclude_cn or not p.use_china):
            continue
        q = o.order_qty(need)
        up = o.unit_price(q)
        if up is None or up <= 0:
            continue
        up_usd = _to_usd(up, o.currency, p)
        scored.append((o, q, up_usd, q * up_usd * landed_factor(o.origin, p)))
    return scored


def choose_offer(offers: list[Offer], need: int, p: QuoteParams,
                 exclude_cn: bool = False) -> tuple[Offer | None, int, float | None, str]:
    """(oferta, qtd de compra, preço unitário US$, status). Menor CUSTO POSTO (preço x impostos da
    origem) com estoque; Europa só em último caso; sem estoque em lugar nenhum -> quem tem mais."""
    if need <= 0:
        return None, 0, None, "estoque VRI"
    scored = _score(offers, need, p, exclude_cn)
    if not scored:
        return None, need, None, "sem preço"
    in_stock = [s for s in scored if s[0].stock >= s[1]]
    if p.europe_last:
        pref = [s for s in in_stock if not s[0].europe]
        if pref:
            o, q, up, _t = min(pref, key=lambda s: (s[3], 0 if s[0].source != "Octopart" else 1))
            return o, q, up, "ok"
        if in_stock:
            o, q, up, _t = min(in_stock, key=lambda s: s[3])
            return o, q, up, "Europa (sem estoque nos EUA/China)"
    elif in_stock:
        o, q, up, _t = min(in_stock, key=lambda s: s[3])
        return o, q, up, "ok"
    pool = [s for s in scored if not (p.europe_last and s[0].europe)] or scored
    o, q, up, _t = min(pool, key=lambda s: (-min(s[0].stock, s[1]), s[3]))
    return o, q, up, f"sem estoque suficiente (disponível {o.stock:,} de {q:,})".replace(",", ".")


RATE_WAIT_S = 65.0      # espera quando o distribuidor avisa que o limite por minuto foi atingido


def fetch_offers(mpns: list[str], creds: Credentials, params: QuoteParams, *, transport: Transport = http_json,
                 cache: PriceCache | None = None, use_cache: bool = True,
                 progress: Callable[[str], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> tuple[dict[str, list[Offer]], list[str]]:
    """Consulta os provedores com login. Devolve ({mpn: ofertas}, avisos).

    Part numbers consultados (ou no cache) aparecem no dicionário, mesmo sem oferta; os que não
    puderam ser consultados (login recusado, limite diário) ficam de fora -> "não consultado".
    Se o distribuidor recusar no meio da busca (limite por minuto), espera e continua.
    """
    allo: dict[str, list[Offer]] = {}
    warns: list[str] = []
    for name in creds.enabled():
        prov = PROVIDERS[name](creds, transport, sleep)
        todo = []
        for m in mpns:
            hit = cache.get(name, m) if (cache and use_cache) else None
            if hit is not None:
                allo.setdefault(m, []).extend(hit)
            else:
                todo.append(m)
        if not todo:
            continue
        step = 20 if name == "Octopart" else 1
        ok_calls = 0
        k = 0
        retries = 0
        while k < len(todo):
            chunk = todo[k:k + step]
            if progress:
                eta = ""
                if prov.min_interval_s:
                    left = (len(todo) - k) * prov.min_interval_s
                    eta = f" (~{int(left // 60)} min {int(left % 60):02d} s)"
                progress(f"Consultando {name}: {k + 1}/{len(todo)}{eta}…")
            try:
                res = prov.search(chunk, params)
            except ApiError as e:
                limited = e.code == 429 or (e.code == 403 and ok_calls > 0)
                if limited and retries < 2:
                    retries += 1
                    if progress:
                        progress(f"{name}: limite de consultas por minuto atingido; aguardando "
                                 f"{int(RATE_WAIT_S)} s para continuar ({k}/{len(todo)} feitos)…")
                    sleep(RATE_WAIT_S)
                    continue
                left = len(todo) - k
                if ok_calls == 0 and not limited:
                    warns.append(f"{name}: {e}")
                else:
                    warns.append(f"{name}: limite de consultas atingido (a Mouser permite 30 por minuto e 1.000 "
                                 f"por dia); {left} part number(s) não consultado(s). Clique em 'Buscar preços' "
                                 "mais tarde: os já obtidos ficam no cache.")
                break
            except Exception as e:            # erro inesperado de um provedor não derruba os outros
                warns.append(f"{name}: erro inesperado ({type(e).__name__}: {e})")
                break
            ok_calls += 1
            retries = 0
            for m in chunk:
                offs = res.get(m, [])
                allo.setdefault(m, []).extend(offs)
                if cache is not None:
                    cache.put(name, m, offs)
            k += step
        if cache is not None:
            cache.save()
    return allo, warns


def heights_from_offers(offers: dict[str, list[Offer]]) -> dict[str, tuple[float, str]]:
    """{part number: (maior altura informada, distribuidor)} para a base de alturas."""
    out: dict[str, tuple[float, str]] = {}
    for pn, offs in (offers or {}).items():
        for o in offs:
            if o.height and (pn not in out or o.height > out[pn][0]):
                out[pn] = (o.height, o.source)
    return out


def bom_part_numbers(bom: Bom, skip_idx: set | None = None) -> tuple[list[str], dict[str, list[str]]]:
    """(part numbers principais, {principal: alternativos}) dos itens a comprar. ``skip_idx``: linhas
    que não precisam de compra (atendidas pelo estoque VRI)."""
    prim: list[str] = []
    alts: dict[str, list[str]] = {}
    for i, ln in enumerate(bom.lines):
        if ln.tech == TECH_NAO or (skip_idx and i in skip_idx):
            continue
        pns = [x for x in [ln.part_number, *ln.alt_part_numbers] if x and x not in ("-", "—")]
        if not pns:
            continue
        if pns[0] not in prim:
            prim.append(pns[0])
        alts.setdefault(pns[0], [])
        for a in pns[1:]:
            if a not in alts[pns[0]]:
                alts[pns[0]].append(a)
    return prim, alts


def fetch_for_bom(bom: Bom, creds: Credentials, params: QuoteParams, skip_idx: set | None = None,
                  **kw) -> tuple[dict[str, list[Offer]], list[str]]:
    """Busca em duas etapas para economizar a cota: primeiro o part number principal de cada item;
    os alternativos ("Código Fab. [2]/[3]") só quando o principal não tem oferta com estoque.
    Itens totalmente atendidos pelo estoque VRI (``skip_idx``) não são consultados."""
    progress = kw.get("progress")
    prim, alts = bom_part_numbers(bom, skip_idx)
    offers, warns = fetch_offers(prim, creds, params, **kw)
    need_alt = []
    for pn in prim:
        if pn in offers and not any(o.stock > 0 for o in offers[pn]):
            need_alt += [a for a in alts.get(pn, []) if a not in need_alt and a not in offers]
    if need_alt and not any("limite" in w for w in warns):
        if progress:
            progress(f"Buscando {len(need_alt)} part number(s) alternativo(s) (principal sem estoque)…")
        more, w2 = fetch_offers(need_alt, creds, params, **kw)
        offers.update(more)
        warns += w2
    return offers, warns


def build_quote(bom: Bom | None, lot: int, params: QuoteParams, offers: dict[str, list[Offer]] | None = None,
                manual: dict[int, float] | None = None, times=None, stock: dict | None = None,
                board_mm: tuple[float, float] | None = None, smd_sides: int = 1) -> QuoteResult:
    """Monta o orçamento. ``manual``: preço unitário manual (US$) por índice de linha da BOM.
    ``stock``: {índice da linha: StockAlloc} do estoque VRI (core.erp.allocate_stock); só se compra
    a diferença (necessário - estoque usado)."""
    p = params
    manual = manual or {}
    offers = offers or {}
    stock = stock or {}
    lines: list[QuoteLine] = []
    warns: list[str] = []
    for idx, ln in enumerate(bom.lines if bom else []):
        if ln.tech == TECH_NAO:
            continue
        pns = [x for x in [ln.part_number, *ln.alt_part_numbers] if x and x not in ("-", "—")]
        ql = QuoteLine(ln, compress_designators(ln.designators) if ln.designators else "-", ln.qty, pns, ln.tech)
        ql.need = need_qty(ln.qty, lot, ln.tech, p)
        st = stock.get(idx)
        if getattr(ln, "vri_code", ""):           # BOM do Protheus: o código VRI já vem na estrutura
            ql.erp_codes = ql.erp_codes_pn = ln.vri_code
            ql.erp_match = "Código da estrutura (Protheus)"
            ql.erp_has_qty = False
            ql.erp_desc = ln.description
        if st is not None and st.matches:
            ql.erp_codes = st.codes
            ql.erp_desc = st.desc
            ql.erp_match = st.level_label
            ql.erp_note = st.note
            ql.erp_available = st.available
            ql.erp_has_qty = st.has_qty
            ql.erp_codes_pn = st.codes_of(IGUAL_LV, EMB_LV)
            ql.erp_codes_similar = st.codes_of(SIM_LV)
            ql.stock_used = min(int(st.used), ql.need)
            if not getattr(ln, "vri_code", "") and getattr(ln, "eng_text", "") and st.level != SIM_LV:
                # estrutura sem o código VRI: entra o cadastro mais parecido com a linha (mesmo PN e o
                # texto da estrutura); os demais ficam na observação
                best = st.matches[0].item.code
                others = [m.item.code for m in st.matches[1:] if m.level != SIM_LV]
                ql.erp_codes = ql.erp_codes_pn = best
                how = "Mesma descrição" if st.matches[0].reason.startswith("mesma descrição") else st.level_label
                ql.erp_match = f"{how} — código sugerido do cadastro"
                if others:
                    ql.erp_note = (ql.erp_note + "; " if ql.erp_note else "") + "outros: " + ", ".join(others[:6])
                ln.vri_code_suggested = best
        ql.buy_need = max(ql.need - ql.stock_used, 0)
        cands: list[Offer] = []
        consulted = False
        for pn in pns:
            if pn in offers:
                consulted = True
                cands += offers[pn]
        ql.alternatives = cands
        if idx in manual:
            ql.manual_unit_usd = manual[idx]
            ql.status = "manual"
        # cotação SEMPRE da quantidade toda (mesmo com estoque: o material é cobrado na venda)
        if cands:
            o, q, up, stt = choose_offer(cands, ql.need, p)
            ql.offer, ql.order_qty, ql.unit_usd = o, q, up
            from core.lifecycle import summarize
            ql.lifecycle, ql.lifecycle_detail = summarize(cands, o.mpn if o is not None else pns[0])
            ql.total_usd = (up or 0.0) * q
            if o is not None and ql.buy_need > 0:
                ql.buy_order_qty = o.order_qty(ql.buy_need)
            if ql.status != "manual":
                ql.status = stt
        elif ql.status != "manual":
            ql.status = "sem part number" if not pns else ("não encontrado no distribuidor" if consulted
                                                           else "não consultado")
            ql.order_qty = ql.need
            ql.buy_order_qty = ql.buy_need
        lines.append(ql)

    # Rota China só compensa se a economia pagar o frete e as despesas fixas dela
    cn_lines = [l for l in lines if l.manual_unit_usd is None and l.offer and l.offer.origin == ORIGIN_CN]
    if cn_lines and p.use_china:
        saving = 0.0
        swaps = []
        for l in cn_lines:
            o2, q2, up2, st2 = choose_offer(l.alternatives, l.need, p, exclude_cn=True)
            if o2 is None or not st2.startswith(("ok", "Europa")) or l.status != "ok":
                saving = math.inf          # só a China tem (com estoque): a rota é necessária
                break
            cost_cn = l.total_usd * landed_factor(ORIGIN_CN, p)
            cost_alt = (up2 or 0.0) * q2 * landed_factor(o2.origin, p)
            saving += cost_alt - cost_cn
            swaps.append((l, o2, q2, up2, st2))
        extra = origin_fixed_brl(ORIGIN_CN, p)
        if saving < extra:
            for l, o2, q2, up2, st2 in swaps:
                l.offer, l.order_qty, l.unit_usd, l.total_usd, l.status = o2, q2, up2, (up2 or 0.0) * q2, st2
                l.buy_order_qty = o2.order_qty(l.buy_need) if l.buy_need > 0 else 0
            warns.append(f"China: economia de R$ {saving:,.2f} não paga o frete/despesas da remessa "
                         f"(R$ {extra:,.2f}); itens comprados nos EUA.".replace(",", "X").replace(".", ",")
                         .replace("X", "."))

    # custo posto por origem
    pcb_total = p.pcb_unit_price * lot + p.pcb_nre
    pcb_usd = pcb_total if p.pcb_currency == "USD" else 0.0
    pcb_brl = pcb_total if p.pcb_currency != "USD" else 0.0
    pcb_direct = None
    if pcb_usd > 0 and p.pcb_route == "direto":
        # remessa própria do fabricante da PCB: CIF + tributos pela NCM 8534 (com os mesmos créditos)
        import dataclasses
        from core.taxes import import_taxes
        fr = p.pcb_freight_usd_lot
        ins = (pcb_usd + fr) * p.pcb_insurance_pct / 100.0
        cif = (pcb_usd + fr + ins) * p.usd_brl
        t = import_taxes(cif, dataclasses.replace(p, imp_ii_pct=p.pcb_ii_pct, imp_ipi_pct=p.pcb_ipi_pct))
        pcb_direct = dict(goods_usd=pcb_usd, freight_usd=fr, insurance_usd=ins, cif_brl=cif, taxes_brl=t.cost,
                          paid_brl=t.paid, fixed_brl=p.pcb_fixed_brl_lot,
                          landed_brl=cif + t.cost + p.pcb_fixed_brl_lot)
    goods = {ORIGIN_US: pcb_usd if pcb_direct is None else 0.0, ORIGIN_CN: 0.0}
    for l in lines:
        if l.manual_unit_usd is not None or not l.offer:
            goods[ORIGIN_US] += l.effective_total_usd          # manual / sem oferta: rota padrão (kit EUA)
        elif l.offer.origin == ORIGIN_CN:
            goods[ORIGIN_CN] += l.effective_total_usd
        else:
            goods[ORIGIN_US] += l.effective_total_usd          # EUA e Europa seguem pelo kit da Flórida
    by: dict[str, dict] = {}
    cn_direct = goods[ORIGIN_CN] > 0 and not p.cn_via_miami
    cn_freight = p.cn_freight_usd_lot if goods[ORIGIN_CN] > 0 else 0.0
    us_goods = goods[ORIGIN_US] + (goods[ORIGIN_CN] + cn_freight if not cn_direct else 0.0)
    if us_goods > 0:
        fr = p.freight_usd_lot
        ins = (us_goods + fr) * p.insurance_pct / 100.0
        cif = (us_goods + fr + ins) * p.usd_brl
        tx = cif * tax_pct(ORIGIN_US, p) / 100.0
        by[ORIGIN_US] = dict(goods_usd=goods[ORIGIN_US], freight_usd=fr, insurance_usd=ins, taxes_brl=tx, cif_brl=cif,
                             fixed_brl=p.fixed_brl_lot, landed_brl=cif + tx + p.fixed_brl_lot,
                             cn_inside_usd=(goods[ORIGIN_CN] + cn_freight) if not cn_direct else 0.0)
    if cn_direct:
        g = goods[ORIGIN_CN]
        ins = (g + cn_freight) * p.cn_insurance_pct / 100.0
        cif = (g + cn_freight + ins) * p.usd_brl
        tx = cif * tax_pct(ORIGIN_CN, p) / 100.0
        by[ORIGIN_CN] = dict(goods_usd=g, freight_usd=cn_freight, insurance_usd=ins, taxes_brl=tx, cif_brl=cif,
                             fixed_brl=p.cn_fixed_brl_lot, landed_brl=cif + tx + p.cn_fixed_brl_lot)
    elif goods[ORIGIN_CN] > 0:
        by[ORIGIN_CN] = dict(goods_usd=goods[ORIGIN_CN], freight_usd=cn_freight, insurance_usd=0.0,
                             taxes_brl=0.0, fixed_brl=0.0, landed_brl=0.0, via_miami=True)
    material = sum(l.effective_total_usd for l in lines)
    freight = sum(v["freight_usd"] for v in by.values())
    insurance = sum(v["insurance_usd"] for v in by.values())
    taxes = sum(v["taxes_brl"] for v in by.values())
    fixed = sum(v["fixed_brl"] for v in by.values())
    landed = sum(v["landed_brl"] for v in by.values())
    if pcb_direct is not None:
        freight += pcb_direct["freight_usd"]
        insurance += pcb_direct["insurance_usd"]
        taxes += pcb_direct["taxes_brl"]
        fixed += pcb_direct["fixed_brl"]
        landed += pcb_direct["landed_brl"]
    dom_freight = p.dom_freight_brl_lot if (by or pcb_direct) else 0.0
    landed += dom_freight
    assembly = 0.0
    smd_h = pth_h = 0.0
    if times is not None:
        smd_h = times.smd_unit_s * lot / 3600.0 + times.smd_setup_min / 60.0
        pth_h = times.pth_unit_s * lot / 3600.0 + times.pth_setup_min / 60.0
        assembly = smd_h * p.rate_smd_brl_h + pth_h * p.rate_pth_brl_h
    other = p.other_brl_board * lot
    from core.processes import compute_processes
    proc = compute_processes(p, lot, board_mm)
    if p.coat_enabled and not board_mm:
        warns.append("Conformal coating: medidas da placa desconhecidas (processe o Gerber).")
    # stencil: ferramenta cobrada só no 1º pedido (repasse, sem margem)
    stencils = 0.0
    if p.stencil_charge and p.stencil_price_brl > 0:
        n = p.stencil_qty if p.stencil_qty > 0 else max(1, smd_sides)
        stencils = n * p.stencil_price_brl
    # PCB importada entra no custo posto do kit; repasse sem margem = PCB (com a parte dela no custo posto)
    pcb_landed = 0.0
    if pcb_direct is not None:
        pcb_landed = pcb_direct["landed_brl"]
    elif pcb_usd > 0 and ORIGIN_US in by and by[ORIGIN_US]["goods_usd"] > 0:
        us = by[ORIGIN_US]
        pcb_landed = us["landed_brl"] * pcb_usd / max(us["goods_usd"] + us.get("cn_inside_usd", 0.0), 1e-9)
    pass_through = pcb_brl + pcb_landed + stencils
    freight_sale = p.sale_freight_brl_lot if p.sale_freight_cif else 0.0
    cost_margin = landed - pcb_landed + assembly + other + proc.brl_lot
    cost = cost_margin + pass_through + freight_sale
    from core.taxes import sale_price
    try:
        sale = sale_price(cost_margin, pass_through + freight_sale, p)
        price = sale.price
    except ValueError as e:
        sale, price = None, cost
        warns.append(str(e))
    no_price = [l for l in lines if l.status in ("sem preço", "sem part number", "não consultado",
                                                 "não encontrado no distribuidor")]
    if no_price:
        warns.append(f"{len(no_price)} item(ns) sem preço ({', '.join(l.designators for l in no_price[:6])}"
                     f"{'...' if len(no_price) > 6 else ''}): informe o preço manual.")
    no_stock = [l for l in lines if l.status.startswith("sem estoque")]
    if no_stock:
        warns.append(f"{len(no_stock)} item(ns) sem estoque suficiente: confira o prazo "
                     f"({', '.join(l.designators for l in no_stock[:6])}).")
    eu = [l for l in lines if l.status.startswith("Europa")]
    if eu:
        warns.append(f"{len(eu)} item(ns) só com estoque na Europa ({', '.join(l.designators for l in eu[:6])}).")
    sim = [l for l in lines if l.stock_used > 0 and l.erp_match.startswith("Similar")]
    if sim:
        warns.append(f"{len(sim)} item(ns) atendido(s) por SIMILAR do estoque VRI: confirmar com a engenharia "
                     f"({', '.join(l.designators for l in sim[:6])}).")
    if p.pcb_unit_price <= 0:
        warns.append("Preço da PCB não informado.")
    from core.lifecycle import FIM, LABEL, NRND, OBSOLETO
    for code in (OBSOLETO, FIM, NRND):
        bad = [l for l in lines if l.lifecycle == code]
        if bad:
            names = ", ".join(f"{l.part_numbers[0] if l.part_numbers else l.designators}" for l in bad[:6])
            warns.append(f"Ciclo de vida — {LABEL[code].lower()}: {len(bad)} item(ns) ({names}"
                         + (" ..." if len(bad) > 6 else "") + "). Avaliar substituto antes de fechar o pedido.")
    used = sorted({l.offer.seller for l in lines if l.offer})
    res = QuoteResult(lines, lot, material, pcb_brl, pcb_usd, freight, insurance, taxes, fixed, landed,
                      assembly, other, cost, price, warns, used)
    res.by_origin = by
    res.stock_lines = sum(1 for l in lines if l.stock_used > 0)
    res.process, res.process_brl_lot = proc, proc.brl_lot
    res.sale, res.stencil_brl_lot, res.pass_through_brl_lot = sale, stencils, pass_through
    res.sale_freight_brl_lot, res.dom_freight_brl_lot, res.cost_margin_brl_lot = freight_sale, dom_freight, cost_margin
    res.smd_hours_lot, res.pth_hours_lot, res.cn_direct = smd_h, pth_h, cn_direct
    res.pcb_direct = pcb_direct
    if times is not None:
        res.smd_unit_s, res.smd_setup_min = times.smd_unit_s, times.smd_setup_min
        res.pth_unit_s, res.pth_setup_min = times.pth_unit_s, times.pth_setup_min
    return res


_INP = "FFF2CC"     # células editáveis
_CALC = "DDEBF7"    # fórmulas
_MONEY = '#,##0.00'


def export_xlsx(path: str | Path, q: QuoteResult, p: QuoteParams, project: str = "") -> None:
    """Planilha do orçamento com FÓRMULAS vivas: quantidade × preço unitário, totais, custo posto por
    rota, tributos da importação, custos do lote, impostos da venda e MCL. Células amarelas são
    editáveis (preços manuais, quantidades, alíquotas); as azuis recalculam sozinhas no Excel."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter as L
    from core.lifecycle import COLOR as LC_COLOR, LABEL as LC_LABEL

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Materiais"
    blue = PatternFill("solid", fgColor="000099")
    inp, calc = PatternFill("solid", fgColor=_INP), PatternFill("solid", fgColor=_CALC)
    fills = {ORIGIN_US: PatternFill("solid", fgColor="DCE6F8"), ORIGIN_CN: PatternFill("solid", fgColor="FBE3D6"),
             ORIGIN_EU: PatternFill("solid", fgColor="EDE7F6"), "Estoque VRI": PatternFill("solid", fgColor="DFF0D8")}

    def header(sheet, row_idx: int):
        for c in sheet[row_idx]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = blue
            c.alignment = Alignment(wrap_text=True, vertical="center")

    ws.append([f"VRI Indústria Eletrônica S.A. - Orçamento de materiais {project}".strip()])
    ws["A1"].font = Font(bold=True, size=13, color="000099")
    ws.append([f"Lote: {q.lot} placas  |  rota EUA: {p.us_departure} → {p.br_arrival}  |  perda SMD "
               f"{p.attrition_smd_pct}% PTH {p.attrition_pth_pct}%  |  amarelo = editável (Qtd cotada, Preço unit., "
               "Usar do estoque, Rota); azul = fórmula"])
    ws.append([])
    hdr = ["Designadores", "Qtd/placa", "Tecnologia", "Part number", "Fabricante", "Descrição", "Qtd necessária",
           "Código VRI (mesmo PN)", "Código VRI (similar)", "Descrição VRI", "Correspondência", "Saldo VRI",
           "Usar do estoque", "Comprar",
           "Origem", "Distribuidor", "Código distribuidor", "Estoque distrib.", "Qtd cotada", "Preço unit. US$",
           "Total US$", "Custo posto R$", "Prazo", "Situação", "Ciclo de vida (fabricante)", "Link",
           "Rota (EUA / China)"]
    ws.append(hdr)
    header(ws, 4)
    first = 5
    for l in q.lines:
        o = l.offer
        unit = l.manual_unit_usd if l.manual_unit_usd is not None else l.unit_usd
        org = l.origin
        route = "China" if (q.cn_direct and o is not None and l.manual_unit_usd is None and o.origin == ORIGIN_CN) else "EUA"
        r = ws.max_row + 1
        ws.append([l.designators, l.qty_board, l.tech, l.part_numbers[0] if l.part_numbers else "",
                   (o.manufacturer if o else l.bom_line.manufacturer), l.bom_line.description, l.need,
                   l.erp_codes_pn, l.erp_codes_similar, l.erp_desc,
                   l.erp_match + (f" ({l.erp_note})" if l.erp_note else ""),
                   (l.erp_available if l.erp_has_qty else "sem saldo (cadastro)") if l.erp_codes else "",
                   l.stock_used, f"=MAX(0,G{r}-M{r})",
                   ORIGIN_LABEL.get(org, org), ("manual" if l.manual_unit_usd is not None else (o.seller if o else "")),
                   o.sku if o else "", o.stock if o else "",
                   l.order_qty if (l.manual_unit_usd is None and o is not None) else l.need,
                   round(unit, 5) if unit is not None else None,
                   f"=S{r}*T{r}", f"=U{r}*IF(AA{r}=\"China\",Importação!$Q$22,Importação!$Q$21)",
                   o.lead if o else "", l.status, LC_LABEL[l.lifecycle] if l.offer is not None else "",
                   o.url if o else "", route])
        for col in (13, 19, 20, 27):
            ws.cell(r, col).fill = inp
        if l.lifecycle in LC_COLOR:
            ws.cell(r, 25).fill = PatternFill("solid", fgColor=LC_COLOR[l.lifecycle])
        if l.lifecycle_detail:
            from openpyxl.comments import Comment
            ws.cell(r, 25).comment = Comment(l.lifecycle_detail.replace("; ", "\n"), "VRI360")
        for col in (14, 21, 22):
            ws.cell(r, col).fill = calc
        ws.cell(r, 20).number_format = '0.00000'
        ws.cell(r, 21).number_format = _MONEY
        ws.cell(r, 22).number_format = _MONEY
        if org in fills:
            ws.cell(r, 15).fill = fills[org]
        if l.erp_codes_pn:
            ws.cell(r, 8).fill = fills["Estoque VRI"]
        if l.erp_codes_similar:
            ws.cell(r, 9).font = Font(bold=True, color="B45309")
    last = max(ws.max_row, first)
    tot = last + 1
    ws.cell(tot, 20, "TOTAL").font = Font(bold=True)
    for col in (21, 22):
        c = ws.cell(tot, col, f"=SUM({L(col)}{first}:{L(col)}{last})")
        c.font, c.fill, c.number_format = Font(bold=True), calc, _MONEY
    MAT = dict(first=first, last=last)
    widths = [22, 9, 10, 22, 18, 40, 11, 22, 22, 34, 26, 12, 10, 10, 20, 16, 22, 11, 10, 12, 12, 14, 12, 26, 24, 30, 12]
    for i, w in enumerate(widths):
        ws.column_dimensions[L(i + 1)].width = w
    ws.freeze_panes = "A5"

    # listas de compra por origem: Qtd compra × preço unitário
    for org, title in ((ORIGIN_US, "Compra EUA"), (ORIGIN_CN, "Compra China"), (ORIGIN_EU, "Compra Europa")):
        sel = [l for l in q.lines if l.offer and l.buy_need > 0 and l.manual_unit_usd is None and l.offer.origin == org]
        if org == ORIGIN_US:
            sel += [l for l in q.lines if l.buy_need > 0 and (l.manual_unit_usd is not None or not l.offer)]
        if not sel:
            continue
        sh = wb.create_sheet(title)
        sh.append(["Distribuidor", "Código distribuidor", "Part number", "Fabricante", "Qtd compra",
                   "Preço unit. US$", "Total US$", "Designadores", "Situação", "Ciclo de vida (fabricante)"])
        header(sh, 1)
        for l in sorted(sel, key=lambda x: (x.offer.seller if x.offer else "~", x.designators)):
            o = l.offer
            man = l.manual_unit_usd is not None
            r = sh.max_row + 1
            unit = l.manual_unit_usd if man else l.unit_usd
            sh.append([("manual" if man else o.seller) if (man or o) else "a definir", (o.sku if o and not man else ""),
                       l.part_numbers[0] if l.part_numbers else "", o.manufacturer if o else l.bom_line.manufacturer,
                       l.buy_need if man or not o else l.buy_order_qty,
                       round(unit, 5) if unit is not None else None,
                       f"=E{r}*F{r}", l.designators, l.status, LC_LABEL[l.lifecycle] if o is not None else ""])
            if l.lifecycle in LC_COLOR:
                sh.cell(r, 10).fill = PatternFill("solid", fgColor=LC_COLOR[l.lifecycle])
            sh.cell(r, 5).fill = sh.cell(r, 6).fill = inp
            sh.cell(r, 7).fill = calc
            sh.cell(r, 7).number_format = _MONEY
            sh.cell(r, 6).number_format = '0.00000'
        r = sh.max_row + 1
        sh.cell(r, 6, "TOTAL").font = Font(bold=True)
        c = sh.cell(r, 7, f"=SUM(G2:G{r - 1})")
        c.font, c.fill, c.number_format = Font(bold=True), calc, _MONEY
        for i, w in enumerate([16, 22, 22, 18, 11, 13, 12, 26, 26, 24]):
            sh.column_dimensions[L(i + 1)].width = w

    st = [l for l in q.lines if l.erp_codes]
    if st:
        sh = wb.create_sheet("Códigos VRI" if not any(l.erp_has_qty for l in st) else "Estoque VRI")
        sh.append(["Código VRI (mesmo PN)", "Código VRI (similar)", "Descrição VRI", "Correspondência",
                   "Part number BOM", "Descrição BOM", "Designadores", "Necessário", "Saldo disponível",
                   "Usar do estoque", "Comprar", "Observação"])
        header(sh, 1)
        for l in st:
            r = sh.max_row + 1
            sh.append([l.erp_codes_pn, l.erp_codes_similar, l.erp_desc, l.erp_match,
                       l.part_numbers[0] if l.part_numbers else "", l.bom_line.description, l.designators, l.need,
                       l.erp_available if l.erp_has_qty else "sem saldo (cadastro)", l.stock_used,
                       f"=MAX(0,H{r}-J{r})", l.erp_note])
            sh.cell(r, 10).fill = inp
            sh.cell(r, 11).fill = calc
        for i, w in enumerate([24, 24, 40, 30, 22, 36, 24, 11, 14, 12, 10, 34]):
            sh.column_dimensions[L(i + 1)].width = w

    if q.process is not None and q.process.coating is not None:
        _coating_sheet(wb, q, p, blue)
    _import_sheet(wb, q, p, MAT)
    ws_price, refs = _price_sheet(wb, q, p, project)
    _summary_sheet(wb, q, p, refs, header)
    for w in q.warnings:
        wb["Resumo"].append([w])
    wb.move_sheet(ws_price, offset=-wb.sheetnames.index(ws_price.title))     # primeira aba
    wb.active = 0
    wb.save(path)


def _import_sheet(wb, q: QuoteResult, p: QuoteParams, MAT: dict) -> None:
    """Aba "Importação": mercadoria por rota (soma da aba Materiais), frete, seguro, CIF, tributos do
    desembaraço, créditos e custo posto — tudo em fórmulas. P21/P22 = fator R$ posto por US$ de cada rota."""
    from openpyxl.styles import Font, PatternFill
    ws = wb.create_sheet("Importação")
    inp, calc = PatternFill("solid", fgColor=_INP), PatternFill("solid", fgColor=_CALC)
    bold = Font(bold=True)
    ws["A1"] = "Importação dos componentes — kit consolidado em Orlando/FL → Brasil → VRI Campo Mourão/PR"
    ws["A1"].font = Font(bold=True, color="000099", size=12)
    ws["A2"] = "Amarelo = editável · azul = fórmula. A mercadoria vem da soma da coluna Total US$ da aba Materiais (pela coluna Rota)."
    direct = q.pcb_direct is not None
    from core.pcb_quote import pcb_ncm
    ncm_pcb = p.pcb_ncm or (pcb_ncm(getattr(q, "layers", 2) or 2))
    labels = [("A4", "Câmbio (R$ por US$)", p.usd_brl, '0.0000'),
              ("A5", "PCB nua importada no kit EUA (US$ no lote)", round(q.pcb_usd_lot, 2) if not direct else 0.0, _MONEY),
              ("A6", "Frete China → Flórida, quando segue no kit EUA (US$)",
               (p.cn_freight_usd_lot if (not q.cn_direct and q.by_origin.get(ORIGIN_CN)) else 0.0), _MONEY),
              ("A7", "Frete aeroporto/porto → fábrica Campo Mourão (R$)", p.dom_freight_brl_lot, _MONEY),
              ("A8", f"PCB nua em remessa direta do fabricante ({p.pcb_supplier or 'JLCPCB/PCBWay'}) — US$ no lote",
               round(q.pcb_usd_lot, 2) if direct else 0.0, _MONEY)]
    for addr, lab, val, fmt in labels:
        r = int(addr[1:])
        ws.cell(r, 1, lab)
        c = ws.cell(r, 2, val)
        c.fill, c.number_format = inp, fmt
    ws["A9"] = "Tributos da importação" + ("" if p.import_tax_detail else " (% único sobre o CIF, detalhamento desligado)")
    ws["A9"].font = bold
    rates = [("II (médio da BOM)", p.imp_ii_pct), ("IPI", p.imp_ipi_pct), ("PIS-Importação", p.imp_pis_pct),
             ("COFINS-Importação", p.imp_cofins_pct), ("ICMS-importação PR (por dentro)", p.imp_icms_pct)]
    for i, (n, v) in enumerate(rates):          # B10..B14
        ws.cell(10 + i, 1, n)
        c = ws.cell(10 + i, 2, v / 100.0)
        c.fill, c.number_format = inp, '0.00%'
    ws["D9"] = "Crédito (1 = recupera, 0 = custo)"
    ws["D9"].font = bold
    for i, (n, v) in enumerate((("IPI", p.credit_ipi), ("PIS/COFINS", p.credit_pis_cofins), ("ICMS", p.credit_icms))):
        ws.cell(10 + i, 4, n)                   # E10..E12
        ws.cell(10 + i, 5, 1 if v else 0).fill = inp
    ws["D14"] = "Detalhar tributos (1 = sim, 0 = % único)"
    ws["E14"] = 1 if p.import_tax_detail else 0
    ws["E14"].fill = inp
    ws["D15"] = "% único EUA / China sobre o CIF"
    ws["E15"], ws["F15"] = p.import_taxes_pct / 100.0, p.cn_import_taxes_pct / 100.0
    for c in (ws["E15"], ws["F15"]):
        c.fill, c.number_format = inp, '0.00%'
    ws["G9"] = f"PCB nua — NCM {ncm_pcb}"
    ws["G9"].font = bold
    for i, (n, v) in enumerate((("II PCB", p.pcb_ii_pct), ("IPI PCB", p.pcb_ipi_pct))):   # H10, H11
        ws.cell(10 + i, 7, n)
        c = ws.cell(10 + i, 8, v / 100.0)
        c.fill, c.number_format = inp, '0.00%'
    hdr = ["Rota", "Mercadoria US$", "Frete US$", "Seguro %", "Seguro US$", "CIF R$", "II", "IPI", "PIS", "COFINS",
           "ICMS", "Pago no desembaraço", "Créditos", "Tributos no custo", "Despesas R$", "Custo posto R$",
           "R$ posto por US$"]
    for j, h in enumerate(hdr):
        ws.cell(20, 1 + j, h).font = bold
    m0, m1 = MAT["first"], MAT["last"]
    routes = ((21, "EUA (kit Orlando)", f'=SUMIF(Materiais!$AA${m0}:$AA${m1},"EUA",Materiais!$U${m0}:$U${m1})+$B$5+$B$6',
               p.freight_usd_lot, p.insurance_pct, p.fixed_brl_lot, "$E$15", "$B$10", "$B$11"),
              (22, "China (remessa direta)", f'=SUMIF(Materiais!$AA${m0}:$AA${m1},"China",Materiais!$U${m0}:$U${m1})',
               p.cn_freight_usd_lot if q.cn_direct else 0, p.cn_insurance_pct, p.cn_fixed_brl_lot, "$F$15",
               "$B$10", "$B$11"),
              (23, f"PCB nua (remessa do fabricante, NCM {ncm_pcb})", "=$B$8", p.pcb_freight_usd_lot,
               p.pcb_insurance_pct, p.pcb_fixed_brl_lot, None, "$H$10", "$H$11"))
    for r, name, goods_f, fr, ins, fx, single, ii, ipi in routes:
        ws.cell(r, 1, name)
        ws.cell(r, 2, goods_f)
        ws.cell(r, 3, f"=IF(B{r}>0,{fr},0)").fill = inp
        ws.cell(r, 4, ins / 100.0).fill = inp
        ws.cell(r, 4).number_format = '0.00%'
        f = {5: f"=(B{r}+C{r})*D{r}", 6: f"=(B{r}+C{r}+E{r})*$B$4", 7: f"=F{r}*{ii}", 8: f"=(F{r}+G{r})*{ipi}",
             9: f"=F{r}*$B$12", 10: f"=F{r}*$B$13", 11: f"=(F{r}+G{r}+H{r}+I{r}+J{r})*$B$14/(1-$B$14)",
             12: f"=SUM(G{r}:K{r})", 13: f"=H{r}*$E$10+(I{r}+J{r})*$E$11+K{r}*$E$12",
             14: (f"=IF($E$14=1,L{r}-M{r},F{r}*{single})" if single else f"=L{r}-M{r}"),
             16: f"=IF(B{r}>0,F{r}+N{r}+O{r},0)", 17: f"=IF(B{r}>0,P{r}/B{r},0)"}
        for col, fx_ in f.items():
            ws.cell(r, col, fx_).fill = calc
        ws.cell(r, 15, f"=IF(B{r}>0,{fx},0)").fill = inp
        for col in range(2, 17):
            if col != 4:
                ws.cell(r, col).number_format = _MONEY
        ws.cell(r, 17).number_format = '0.0000'
    ws["A24"] = "Frete aeroporto → fábrica"
    ws["P24"] = "=IF(B21+B22+B23>0,$B$7,0)"
    ws["A25"] = "CUSTO POSTO TOTAL DOS IMPORTADOS (R$)"
    ws["A25"].font = bold
    ws["P25"] = "=SUM(P21:P24)"
    ws["A26"] = "Parte da PCB importada no custo posto (repassada sem margem)"
    ws["P26"] = "=IF(B21>0,$B$5/B21*P21,0)+P23"
    for a in ("P24", "P25", "P26"):
        ws[a].fill, ws[a].number_format = calc, _MONEY
    ws["P25"].font = bold
    ws["A28"] = ("O que é pago no desembaraço sai do caixa; os créditos (IPI, PIS/COFINS e ICMS) são recuperados na "
                 "apuração e não entram no custo. Ao mudar preços/quantidades na aba Materiais, tudo aqui recalcula.")
    ws["A29"] = ("PCB nua em remessa própria: II e IPI pela NCM da PCB (H10/H11); PIS/COFINS-Importação, ICMS e "
                 "créditos iguais aos dos componentes.")
    ws.column_dimensions["A"].width = 48
    for col in "BCDEFGHIJKLMNOPQ":
        ws.column_dimensions[col].width = 14


def _price_sheet(wb, q: QuoteResult, p: QuoteParams, project: str):
    """Aba "Formação de preço": custos do lote (ligados às outras abas), impostos da venda e MCL."""
    from openpyxl.styles import Font, PatternFill
    from core.taxes import inside_rates, outside_rates
    ws = wb.create_sheet("Formação de preço")
    inp, calc = PatternFill("solid", fgColor=_INP), PatternFill("solid", fgColor=_CALC)
    bold = Font(bold=True)
    lot = max(q.lot, 1)
    ws["A1"] = f"VRI Indústria Eletrônica S.A. — Campo Mourão/PR · Orçamento {project} · lote de {lot} placas"
    ws["A1"].font = Font(bold=True, color="000099", size=13)
    ws["A2"] = (f"Regime: {p.regime} · faturamento {p.sale_year} · destino {p.sale_dest}"
                + (f" · NCM do produto {p.product_ncm}" if p.product_ncm else " · NCM do produto não informado")
                + ". "
                "Amarelo = editável · azul = fórmula. Colunas D–F são as entradas de cada linha (ver coluna G). "
                "Mudar o lote em B5 recalcula montagem, PCB e outros; componentes e processos seguem as quantidades "
                "das abas Materiais/Importação e as horas da coluna D.")
    ws["A2"].font = Font(italic=True, color="555555")
    r = 4
    for j, h in enumerate(["1. CUSTOS DO LOTE (R$)", "Lote", "Por placa", "Entrada D", "Entrada E", "Entrada F",
                           "Como calcula"]):
        ws.cell(r, 1 + j, h).font = bold
    r += 1
    ws.cell(r, 1, "Lote (placas)")
    c = ws.cell(r, 2, lot)
    c.fill = inp
    LOT = f"$B${r}"
    r += 1

    def line(label, formula, ins=(), how="", fmt=_MONEY):
        nonlocal r
        ws.cell(r, 1, label)
        for k, v in enumerate(ins):
            cc = ws.cell(r, 4 + k, v)
            cc.fill = inp
            cc.number_format = '0.00' if isinstance(v, (int, float)) else cc.number_format
        b = ws.cell(r, 2, formula.format(r=r))
        b.fill, b.number_format = calc, fmt
        d = ws.cell(r, 3, f"=B{r}/{LOT}")
        d.fill, d.number_format = calc, _MONEY
        ws.cell(r, 7, how).font = Font(color="666666", italic=True)
        r += 1
        return r - 1

    first = r
    line("Componentes — custo posto no Brasil (aba Importação, sem a PCB)", "=Importação!P25-Importação!P26",
         how="custo posto total dos importados − parte da PCB")
    for name, unit_s, setup, rate in (("Montagem SMD", q.smd_unit_s, q.smd_setup_min, p.rate_smd_brl_h),
                                      ("Montagem PTH", q.pth_unit_s, q.pth_setup_min, p.rate_pth_brl_h)):
        line(name, "=(D{r}*" + LOT + "/3600+E{r}/60)*F{r}", (round(unit_s, 2), round(setup, 1), rate),
             "D = s por placa · E = setup (min) · F = R$/h")
    pr = q.process
    if pr is not None and pr.coating is not None:
        line("Conformal coating — verniz + solvente", "='Conformal coating'!B26*" + LOT + "*Importação!$B$4",
             how="US$/placa da aba Conformal coating × lote × câmbio")
    if pr is not None:
        for x in pr.rows:
            rate = (x.brl_lot / x.hours_lot) if x.hours_lot else 0.0
            line(x.name, "=D{r}*E{r}", (round(x.hours_lot, 3), round(rate, 2)), f"D = horas no lote ({x.basis}) · E = R$/h")
    line("Outros (embalagem, gravação...)", "=D{r}*" + LOT, (p.other_brl_board,), "D = R$ por placa")
    last = r - 1
    ws.cell(r, 1, "Custo sobre o qual incide a MCL").font = bold
    c = ws.cell(r, 2, f"=SUM(B{first}:B{last})")
    c.fill, c.number_format, c.font = calc, _MONEY, bold
    ws.cell(r, 3, f"=B{r}/{LOT}").number_format = _MONEY
    CM = f"$B${r}"
    r += 2
    f2 = r
    pcb_brl_board = p.pcb_unit_price if p.pcb_currency != "USD" else 0.0
    pcb_brl_setup = p.pcb_nre if p.pcb_currency != "USD" else 0.0
    line("PCB nua — repasse SEM margem", "=D{r}*" + LOT + "+E{r}+Importação!P26", (pcb_brl_board, pcb_brl_setup),
         "D = R$/placa (nacional) · E = setup R$ · + PCB importada (aba Importação)")
    n_st = p.stencil_qty if p.stencil_qty > 0 else (q.stencil_brl_lot / p.stencil_price_brl if p.stencil_price_brl else 1)
    line("Stencil (ferramenta, só no 1º pedido) — SEM margem", "=D{r}*E{r}*F{r}",
         (n_st, p.stencil_price_brl, 1 if p.stencil_charge else 0), "D = qtd · E = R$ cada · F = cobrar (1) / não (0)")
    line("Frete de entrega ao cliente — SEM margem", "=D{r}*E{r}",
         (p.sale_freight_brl_lot, 1 if p.sale_freight_cif else 0), "D = R$ no lote · E = CIF (1) / FOB (0)")
    l2 = r - 1
    ws.cell(r, 1, "Repasse sem margem").font = bold
    c = ws.cell(r, 2, f"=SUM(B{f2}:B{l2})")
    c.fill, c.number_format, c.font = calc, _MONEY, bold
    RP = f"$B${r}"
    r += 1
    ws.cell(r, 1, "CUSTO TOTAL DO LOTE").font = bold
    c = ws.cell(r, 2, f"={CM}+{RP}")
    c.fill, c.number_format, c.font = calc, _MONEY, bold
    d = ws.cell(r, 3, f"=B{r}/{LOT}")
    d.fill, d.number_format = calc, _MONEY
    CT = f"$B${r}"
    r += 2
    ws.cell(r, 1, '2. TRIBUTOS E DESPESAS SOBRE A VENDA (% do preço, "por dentro")').font = bold
    r += 1
    rf = r
    rate_rows = []
    for n, v in inside_rates(p) or [("ICMS", 0.0)]:
        ws.cell(r, 1, n)
        c = ws.cell(r, 2, v / 100.0)
        c.fill, c.number_format = inp, '0.00%'
        rate_rows.append((n, r))
        r += 1
    ws.cell(r, 1, "Soma dos % por dentro")
    c = ws.cell(r, 2, f"=SUM(B{rf}:B{r - 1})")
    c.fill, c.number_format = calc, '0.00%'
    SUM_T = f"$B${r}"
    r += 1
    ws.cell(r, 1, "MCL — margem de contribuição líquida").font = bold
    c = ws.cell(r, 2, p.mcl_pct / 100.0)
    c.fill, c.number_format = inp, '0.00%'
    MCL = f"$B${r}"
    r += 1
    ws.cell(r, 1, "Markup divisor (com MCL) = 1 − (Σ + MCL)")
    c = ws.cell(r, 2, f"=1-({SUM_T}+{MCL})")
    c.fill, c.number_format = calc, '0.0000'
    DIV = f"$B${r}"
    r += 1
    ws.cell(r, 1, "Divisor do repasse (sem MCL) = 1 − Σ")
    c = ws.cell(r, 2, f"=1-{SUM_T}")
    c.fill, c.number_format = calc, '0.0000'
    DIVR = f"$B${r}"
    r += 2
    ws.cell(r, 1, "3. PREÇO DE VENDA").font = bold
    ws.cell(r, 2, "Lote").font = bold
    ws.cell(r, 3, "Por placa").font = bold
    r += 1
    ws.cell(r, 1, "Preço de venda (sem IPI/CBS/IBS) = Custo MCL ÷ divisor + Repasse ÷ divisor do repasse").font = bold
    c = ws.cell(r, 2, f"={CM}/{DIV}+{RP}/{DIVR}")
    c.fill, c.number_format, c.font = calc, _MONEY, bold
    d = ws.cell(r, 3, f"=B{r}/{LOT}")
    d.fill, d.number_format, d.font = calc, _MONEY, bold
    PV = f"$B${r}"
    r += 1
    for n, rr in rate_rows:
        ws.cell(r, 1, f"   {n}")
        c = ws.cell(r, 2, f"={PV}*B{rr}")
        c.fill, c.number_format = calc, _MONEY
        ws.cell(r, 3, f"=B{r}/{LOT}").number_format = _MONEY
        r += 1
    ws.cell(r, 1, "   MCL (R$)")
    c = ws.cell(r, 2, f"={CM}/{DIV}*{MCL}")
    c.fill, c.number_format = calc, _MONEY
    ws.cell(r, 3, f"=B{r}/{LOT}").number_format = _MONEY
    MCLR = f"$B${r}"
    r += 1
    ws.cell(r, 1, "   Conferência: preço − tributos/despesas − custo total − MCL (deve dar 0)")
    c = ws.cell(r, 2, f"={PV}-{PV}*{SUM_T}-{CT}-{MCLR}")
    c.fill, c.number_format = calc, _MONEY
    r += 1
    of = r
    for n, v in outside_rates(p):
        tag = f" — NCM {p.product_ncm}" if (n.startswith("IPI") and p.product_ncm) else ""
        ws.cell(r, 1, f"   + {n}{tag} (por fora, soma na nota) — alíquota na coluna D")
        rate = ws.cell(r, 4, v / 100.0)
        rate.fill, rate.number_format = inp, '0.00%'
        c = ws.cell(r, 2, f"={PV}*D{r}")
        c.fill, c.number_format = calc, _MONEY
        ws.cell(r, 3, f"=B{r}/{LOT}").number_format = _MONEY
        r += 1
    ws.cell(r, 1, "TOTAL DA NOTA FISCAL").font = bold
    c = ws.cell(r, 2, f"={PV}+SUM(B{of}:B{r - 1})" if r > of else f"={PV}")
    c.fill, c.number_format, c.font = calc, _MONEY, bold
    d = ws.cell(r, 3, f"=B{r}/{LOT}")
    d.fill, d.number_format, d.font = calc, _MONEY, bold
    NF = f"$B${r}"
    r += 2
    for t in ["Premissas (confirmar com a contabilidade da VRI):",
              "• ICMS-PR interno 19,5 %; para outros estados 12 % (S/SE) ou 7 % (N/NE/CO e ES); 4 % se o conteúdo "
              "importado passar de 40 % (Res. Senado 13/2012, FCI).",
              "• Lucro Real: PIS 1,65 % e COFINS 7,6 % (não cumulativos) na venda; créditos dos tributos pagos na "
              "importação abatidos do custo dos componentes (aba Importação).",
              "• 2027 (reforma tributária): PIS/COFINS dão lugar à CBS e o IPI vai a zero (fora da ZFM); IBS de 0,1 %.",
              "• PCB nua, stencil e frete de entrega são repassados sem MCL, mas pagam os tributos da venda."]:
        ws.cell(r, 1, t)
        r += 1
    for col, w in zip("ABCDEFG", (70, 16, 14, 12, 12, 10, 52)):
        ws.column_dimensions[col].width = w
    return ws, dict(LOT=LOT, CM=CM, RP=RP, CT=CT, PV=PV, MCLR=MCLR, NF=NF, first=first, last=last)


def _summary_sheet(wb, q: QuoteResult, p: QuoteParams, refs: dict, header) -> None:
    """Aba "Resumo": números principais ligados às outras abas (fórmulas)."""
    from openpyxl.styles import Font, PatternFill
    calc = PatternFill("solid", fgColor=_CALC)
    s = wb.create_sheet("Resumo")
    s.append(["Item", f"Lote de {q.lot} placas", "Por placa"])
    header(s, 1)
    F = "'Formação de preço'!"
    rows = [("Rota EUA → Brasil", f"{p.us_departure} → {p.br_arrival}", None),
            ("NCM do produto (IPI da nota)", p.product_ncm or "não informado", None),
            ("Componentes — total US$ (aba Materiais)", f"=Materiais!U{refs.get('mat_tot', 0) or ''}", None),
            ("Custo posto dos importados — R$", "=Importação!P25", True),
            ("Custo com MCL — R$", f"={F}{refs['CM']}", True),
            ("Repasse sem margem (PCB, stencil, frete) — R$", f"={F}{refs['RP']}", True),
            ("CUSTO TOTAL DO LOTE — R$", f"={F}{refs['CT']}", True),
            ("MCL — R$", f"={F}{refs['MCLR']}", True),
            ("PREÇO DE VENDA (sem IPI/CBS/IBS) — R$", f"={F}{refs['PV']}", True),
            ("TOTAL DA NOTA FISCAL — R$", f"={F}{refs['NF']}", True),
            ("Itens atendidos pelo estoque VRI (total ou parcial)", q.stock_lines, None),
            ("Ciclo de vida: obsoletos / fim de vida / não recomendados (NRND)",
             " / ".join(str(sum(1 for l in q.lines if l.lifecycle == c)) for c in ("OBS", "EOL", "NRND")), None)]
    mat = wb["Materiais"]
    tot_row = next((c.row for c in mat["T"] if c.value == "TOTAL"), None)
    rows[2] = ("Componentes — total US$ (aba Materiais)", f"=Materiais!U{tot_row}" if tot_row else 0, None)
    for lab, val, per in rows:
        r = s.max_row + 1
        s.append([lab, val, f"=B{r}/{q.lot}" if per else None])
        if isinstance(val, str) and val.startswith("="):
            s.cell(r, 2).fill = calc
            s.cell(r, 2).number_format = _MONEY
        if per:
            s.cell(r, 3).number_format = _MONEY
        if lab.startswith(("CUSTO TOTAL", "PREÇO", "TOTAL DA NOTA")):
            s.cell(r, 1).font = s.cell(r, 2).font = Font(bold=True)
    s.column_dimensions["A"].width = 58
    s.column_dimensions["B"].width = 20
    s.column_dimensions["C"].width = 16


def _coating_sheet(wb, q: QuoteResult, p: QuoteParams, blue) -> None:
    """Aba "Conformal coating" com as mesmas células e fórmulas da planilha de custo de coating da VRI."""
    from openpyxl.styles import Font, PatternFill
    ws = wb.create_sheet("Conformal coating")
    inp = PatternFill("solid", fgColor="FFF2CC")
    calc = PatternFill("solid", fgColor="DDEBF7")
    pr = q.process
    bx = getattr(pr, "board_mm", None)
    ws["A1"] = "Conformal coating — Verniz Dowsil 1-2577 Low VOC (15 kg), pistola 3M 16587"
    ws["A1"].font = Font(bold=True, color="000099", size=12)
    ws["B7"] = "fórmula principal"
    cells = [
        ("A9", "entrar valores"), ("B9", p.coat_solids, inp, "porcentagem de sólidos - datasheet"),
        ("B10", p.coat_price_l_usd, inp, "preço por litro coating em US$"),
        ("B11", p.coat_solvent_l_usd, inp, "preço por litro solvente em US$"),
        ("B12", p.coat_ratio, inp, "razão coat vs thinner (2 partes de coat para 1 de thinner = 2)"),
        ("A14", "resultado"), ("B14", "=B12*B9/(1+B12)", calc, "% de sólidos após mistura"),
        ("B16", "=(B12*B10+B11)/(1+B12)", calc, "custo litro US$"),
        ("B18", "Conformal Coating - Custo por placa:"),
        ("A20", "entrar valores"), ("B20", "=B16", calc, "custo por litro em US$"),
        ("B21", round(bx[0], 2) if bx else 0, inp, "comprimento da placa em mm"),
        ("B22", round(bx[1], 2) if bx else 0, inp, "largura da placa em mm"),
        ("B23", p.coat_mils, inp, "espessura do revestimento em mils (3 por mão; já contempla os dois lados)"),
        ("B24", p.coat_solids_applied, inp, "porcentagem de sólidos aplicados do revestimento (decimal)"),
        ("A26", "Total"), ("B26", "=(B20*B21*B22*B23*0.0254)/(1000000*B24)", calc, "custo por placa em US$"),
        ("B27", f"=B26*{p.usd_brl}", calc, f"custo por placa em R$ (câmbio {p.usd_brl})"),
        ("B28", f"=B26*{q.lot}", calc, f"custo do lote em US$ ({q.lot} placas)"),
    ]
    for c in cells:
        ws[c[0]] = c[1]
        if len(c) > 2:
            ws[c[0]].fill = c[2]
            ws[c[0]].offset(0, 2).value = c[3]
    ws.column_dimensions["A"].width = 16
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["D"].width = 80
