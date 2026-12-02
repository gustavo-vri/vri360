"""Cotação da PCB nua direto nos fabricantes (JLCPCB e PCBWay), pelas APIs de parceiro.

As duas APIs exigem aprovação do fabricante; as chaves são digitadas na aba 7 e ficam só no
computador (``~/.vri_gerberquote/credenciais.json``). Os parâmetros saem do Gerber (layers, X × Y) e
do lote; o resto (espessura, acabamento, cores, cobre) vem da tela.

* PCBWay — ``POST https://api-partner.pcbway.com/api/Pcb/PcbQuotation``, cabeçalho ``api-key``.
  Resposta: ``priceList`` (BuildDays, Price...), ``Shipping`` (ShipCost, ShipDays), ``Status``.
* JLCPCB — Pricing API, ``POST /pcb/calculate`` (sem Gerber), assinatura ``JOP-HMAC-SHA256``
  (método, URI, timestamp, nonce e corpo JSON compacto). O formato da resposta não é público: o preço
  é procurado nos campos usuais (``totalPrice``, ``pcbPrice``, ``price``...). Conferir com a
  documentação do portal api.jlcpcb.com quando a chave for liberada.

O preço que volta é o do fabricante (US$, FOB China) mais o frete expresso; frete, seguro, tributos
da importação (NCM 8534) e despesas entram depois, no custo posto da PCB (core.pricing)."""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

# quantidades aceitas pela PCBWay (a cotação usa a primeira ≥ lote)
PCBWAY_QTYS = [5, 10, 15, 20, 25, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300, 350, 400, 450, 500, 600, 700,
               800, 900, 1000, 1500, 2000, 2500, 3000, 3500, 4000, 4500, 5000, 5500, 6000, 6500, 7000, 7500,
               8000, 9000, 10000]

FINISHES = ["HASL lead free", "HASL with lead", "Immersion gold", "OSP"]
COLORS = ["Green", "Red", "Yellow", "Blue", "White", "Black"]


def pcb_ncm(layers: int) -> str:
    """NCM da PCB nua rígida em FR-4 (resina epóxi + fibra de vidro)."""
    if layers <= 1:
        return "8534.00.13"
    if layers == 2:
        return "8534.00.33"
    return "8534.00.51"


@dataclass
class PcbSpec:
    layers: int
    length_mm: float
    width_mm: float
    qty: int
    thickness_mm: float = 1.6
    finish: str = "HASL lead free"
    mask: str = "Green"
    silk: str = "White"
    copper_oz: float = 1.0
    min_track: str = "6/6mil"
    min_hole_mm: float = 0.3
    country: str = "Brazil"
    country_code: str = "BR"
    city: str = "Campo Mourao"
    postcode: str = "87300000"


@dataclass
class PcbOffer:
    supplier: str
    qty: int                         # quantidade cotada (pode ser maior que o lote: tabela do fabricante)
    price_usd: float                 # PCBs do lote, FOB
    ship_usd: float = 0.0            # frete expresso até o Brasil (0 = não informado)
    build_days: int = 0
    ship_days: str = ""
    note: str = ""

    @property
    def total_usd(self) -> float:
        return self.price_usd + self.ship_usd


@dataclass
class PcbQuoteResult:
    offers: list[PcbOffer] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def best(self) -> PcbOffer | None:
        return min(self.offers, key=lambda o: o.total_usd) if self.offers else None


class PcbApiError(Exception):
    pass


def _post(url: str, body: bytes, headers: dict, timeout: float = 30.0) -> dict:
    from core.pricing import _ssl_context
    hdrs = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": "VRI360"}
    hdrs.update(headers)
    req = urllib.request.Request(url, data=body, headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise PcbApiError(f"acesso negado ({e.code}): confira a chave da API") from e
        raise PcbApiError(f"erro HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}") from e
    except urllib.error.URLError as e:
        raise PcbApiError(f"sem conexão: {e.reason}") from e
    try:
        return json.loads(raw) if raw.strip() else {}
    except ValueError as e:
        raise PcbApiError("resposta inválida do fabricante") from e


class PCBWayClient:
    URL = "https://api-partner.pcbway.com/api/Pcb/PcbQuotation"

    def __init__(self, api_key: str, post=_post):
        self.api_key, self._post = api_key.strip(), post

    @staticmethod
    def qty_for(lot: int) -> int:
        for q in PCBWAY_QTYS:
            if q >= lot:
                return q
        raise PcbApiError(f"lote de {lot} placas acima da tabela da PCBWay (máx. 10.000): cotar direto")

    @staticmethod
    def payload(s: PcbSpec, qty: int) -> dict:
        layers = s.layers if s.layers in (1, 2, 4, 6, 8, 10, 12, 14) else max(1, s.layers + s.layers % 2)
        body = {"Country": s.country, "CountryCode": s.country_code, "City": s.city, "Postalcode": s.postcode,
                "BoardType": "Single PCB", "DesignInPanel": 1, "Length": round(s.length_mm, 2),
                "Width": round(s.width_mm, 2), "Qty": qty, "Layers": layers, "Material": "FR-4",
                "FR4Tg": "TG150" if layers < 4 else "S1000H TG150", "Thickness": s.thickness_mm,
                "MinTrackSpacing": s.min_track, "MinHoleSize": s.min_hole_mm, "SolderMask": s.mask,
                "Silkscreen": s.silk, "SilkSides": 0, "Goldfingers": "No", "SurfaceFinish": s.finish,
                "ViaProcess": "Tenting vias", "FinishedCopper": f"{s.copper_oz:g} oz Cu", "RemoveProductNo": "No"}
        if layers >= 4:
            body["InsideThickness"] = "1"
        if s.finish.startswith("HASL"):
            body["AcceptHASLUp"] = "Yes"
        if s.finish == "Immersion gold":
            body["GoldThickness"] = "1"
        return body

    def quote(self, s: PcbSpec) -> list[PcbOffer]:
        qty = self.qty_for(s.qty)
        r = self._post(self.URL, json.dumps(self.payload(s, qty)).encode("utf-8"), {"api-key": self.api_key})
        if str(r.get("Status", "")).lower() != "ok":
            raise PcbApiError(r.get("ErrorText") or f"PCBWay recusou a cotação (código {r.get('Code')})")
        ship = r.get("Shipping") or {}
        out = []
        for it in r.get("priceList") or []:
            try:
                price = float(it.get("Price") or 0)
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            kind = "expressa" if it.get("Express") else ("padrão" if it.get("Standard") else "")
            out.append(PcbOffer("PCBWay", qty, price, float(ship.get("ShipCost") or 0),
                                int(it.get("BuildDays") or 0), str(ship.get("ShipDays") or ""),
                                " ".join(x for x in (kind, it.get("BuildText") or "") if x)))
        if not out:
            raise PcbApiError("PCBWay não devolveu preço para estes parâmetros")
        return out


class JLCPCBClient:
    BASE = "https://jlcpcb.com/api/overseas/openapi"
    PATH = "/pcb/calculate"
    COLORS = {"Green": 1, "Red": 2, "Yellow": 3, "Blue": 4, "White": 5, "Black": 6}
    FINISH = {"HASL with lead": 1, "HASL lead free": 2, "Immersion gold": 3}

    def __init__(self, app_id: str, access_key: str, secret_key: str, post=_post, base: str = ""):
        self.app_id, self.access_key, self.secret_key = app_id.strip(), access_key.strip(), secret_key.strip()
        self._post, self.base = post, (base or self.BASE).rstrip("/")

    def sign(self, body: str, ts: str, nonce: str, method: str = "POST") -> str:
        msg = f"{method}\n{self.PATH}\n{ts}\n{nonce}\n{body}\n"
        return hmac.new(self.secret_key.encode(), msg.encode(), hashlib.sha256).hexdigest()

    def payload(self, s: PcbSpec) -> dict:
        return {"orderType": 1,
                "pcbParam": {"layer": s.layers, "width": round(s.width_mm, 2), "length": round(s.length_mm, 2),
                             "qty": s.qty, "thickness": s.thickness_mm, "pcbColor": self.COLORS.get(s.mask, 1),
                             "surfaceFinish": self.FINISH.get(s.finish, 2), "copperWeight": s.copper_oz,
                             "goldFinger": 0, "panelFlag": 0, "differentDesign": 1},
                "country": s.country_code, "postCode": s.postcode, "city": s.city}

    @staticmethod
    def _find(d, keys) -> float | None:
        """Procura o primeiro número > 0 com um dos nomes, em qualquer nível da resposta."""
        stack = [d]
        while stack:
            x = stack.pop(0)
            if isinstance(x, dict):
                for k in keys:
                    v = x.get(k)
                    try:
                        if v is not None and float(v) > 0:
                            return float(v)
                    except (TypeError, ValueError):
                        pass
                stack.extend(x.values())
            elif isinstance(x, list):
                stack.extend(x)
        return None

    def quote(self, s: PcbSpec) -> list[PcbOffer]:
        body = json.dumps(self.payload(s), separators=(",", ":"))
        ts, nonce = str(int(time.time())), secrets.token_hex(16)
        auth = (f'JOP-HMAC-SHA256 appid="{self.app_id}",accesskey="{self.access_key}",timestamp="{ts}",'
                f'nonce="{nonce}",signature="{self.sign(body, ts, nonce)}"')
        r = self._post(self.base + self.PATH, body.encode("utf-8"), {"Authorization": auth})
        code = r.get("code", r.get("Code", 200))
        if r.get("success") is False or (isinstance(code, int) and code not in (0, 200)):
            raise PcbApiError(str(r.get("message") or r.get("msg") or f"JLCPCB recusou a cotação (código {code})"))
        price = self._find(r, ("pcbPrice", "totalPrice", "orderAmount", "price", "amount"))
        if not price:
            raise PcbApiError("JLCPCB não devolveu preço (conferir o formato da resposta na documentação)")
        ship = self._find(r, ("shippingPrice", "shippingFee", "freight", "expressFee")) or 0.0
        days = self._find(r, ("buildDays", "buildTime", "deliveryDays")) or 0
        return [PcbOffer("JLCPCB", s.qty, price, ship, int(days))]


def quote_pcb(spec: PcbSpec, creds, clients: list | None = None) -> PcbQuoteResult:
    """Cota em todos os fabricantes com chave cadastrada. ``creds``: core.pricing.Credentials."""
    res = PcbQuoteResult()
    if clients is None:
        clients = []
        if getattr(creds, "pcbway_api_key", "").strip():
            clients.append(PCBWayClient(creds.pcbway_api_key))
        if all(getattr(creds, k, "").strip() for k in ("jlcpcb_app_id", "jlcpcb_access_key", "jlcpcb_secret_key")):
            clients.append(JLCPCBClient(creds.jlcpcb_app_id, creds.jlcpcb_access_key, creds.jlcpcb_secret_key))
    if not clients:
        res.errors.append("Nenhuma chave de fabricante de PCB cadastrada (JLCPCB ou PCBWay) em Logins.")
    for c in clients:
        name = "PCBWay" if isinstance(c, PCBWayClient) else "JLCPCB"
        try:
            res.offers += c.quote(spec)
        except PcbApiError as e:
            res.errors.append(f"{name}: {e}")
    return res
