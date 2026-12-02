"""Janela "Sobre": créditos do desenvolvedor e animação do herói (aberta ao clicar no logo da VRI).

Animação desenhada em código (QPainter), sem arquivo de vídeo, em estilo cinematográfico:
1. câmera acompanhando o herói (original: uniforme azul VRI, capa dourada, emblema "V") voando entre
   os prédios, visto de lado - paralaxe, nuvens, rastro e cabelo/capa ao vento;
2. corte com clarão; ele desce de frente, de braços cruzados e cabeça baixa, e pousa (tremor, poeira);
3. a câmera se aproxima enquanto ele ERGUE A CABEÇA AOS POUCOS, com o cabelo da foto ondulando ao vento;
4. créditos. Barras de cinema e granulação de filme por cima.
O rosto vem de ``assets/dev_face.png`` (recorte da foto do desenvolvedor, com fundo transparente).
"""
from __future__ import annotations

import math
import random

from PySide6.QtCore import QElapsedTimer, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (QColor, QFont, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QRadialGradient)
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from core.paths import resource_path
from core.version import __version__

DEVELOPER = "Eng. Gustavo Ventura de Oliveira"

SUIT = QColor("#1E3FC8")
SUIT_DARK = QColor("#0C1E78")
SUIT_LIGHT = QColor("#5577F0")
CAPE = QColor("#E8A21C")
CAPE_DARK = QColor("#9A6408")
CAPE_IN = QColor("#B8790E")
GOLD = QColor("#F4C24A")
GOLD_DARK = QColor("#B9861C")
SKIN = QColor("#D8A07E")
HAIR = QColor("#1B1719")

# linha do tempo (s)
T_FLY = 3.8        # voo entre os prédios, câmera acompanhando (vista lateral)
T_SWOOP = 4.3      # sobe e sai de cena (corte com clarão)
T_LAND = 5.1       # desce de frente e toca o chão
T_RAISE0 = 5.7     # começa a erguer a cabeça
T_RAISE1 = 9.0     # cabeça erguida
T_CRED = 8.7       # créditos entram
T_END = 11.5

WORLD_W, WORLD_H = 960.0, 540.0
GROUND = 470.0
CX = 560.0


def _ease(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return x * x * (3 - 2 * x)


def _ease_out(x: float) -> float:
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def _seg(t: float, a: float, b: float) -> float:
    return _ease((t - a) / (b - a)) if b > a else 1.0


def _lerp(a: float, b: float, k: float) -> float:
    return a + (b - a) * k


class HeroScene(QWidget):
    W, H = 800, 450

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.W, self.H)
        self.face = QImage(str(resource_path("assets/dev_face.png")))
        self.logo = QPixmap(str(resource_path("assets/logo_vri.png")))
        self.t = 0.0
        self._clock = QElapsedTimer()
        self._timer = QTimer(self, interval=16)
        self._timer.timeout.connect(self._tick)
        rnd = random.Random(7)
        self._dust = [(rnd.uniform(-1, 1), rnd.uniform(0.4, 1.0), rnd.uniform(8, 20)) for _ in range(26)]
        self._stars = [(rnd.uniform(0, WORLD_W), rnd.uniform(0, 200), rnd.uniform(0.6, 1.6)) for _ in range(40)]
        self._wisps = [(rnd.uniform(0, 1), rnd.uniform(-40, WORLD_H + 40), rnd.uniform(0.6, 1.6)) for _ in range(18)]
        self._grain = QImage(256, 256, QImage.Format_ARGB32)
        for y in range(256):
            for x in range(256):
                v = rnd.randint(0, 255)
                self._grain.setPixelColor(x, y, QColor(v, v, v, rnd.randint(0, 22)))

    # ------------------------------------------------------------------ tempo --
    def play(self):
        self._clock.start()
        self.t = 0.0
        self._timer.start()

    def _tick(self):
        self.t = self._clock.elapsed() / 1000.0
        if self.t >= T_END:
            self.t = T_END
            self._timer.stop()
        self.update()

    def render_frame(self, t: float, w: int | None = None, h: int | None = None) -> QImage:
        """Quadro do instante ``t`` (s) - usado nos testes e para gerar a prévia em vídeo."""
        img = QImage(w or self.W, h or self.H, QImage.Format_ARGB32)
        p = QPainter(img)
        self._paint(p, t, img.width(), img.height())
        p.end()
        return img

    def paintEvent(self, _e):
        p = QPainter(self)
        self._paint(p, self.t, self.width(), self.height())
        p.end()

    # ----------------------------------------------------------------- câmera --
    def _camera(self, t: float) -> tuple[float, float, float, float, float]:
        """(zoom, foco x, foco y, tremor x, tremor y)."""
        k = _seg(t, T_RAISE0 + 0.1, T_RAISE1 + 0.2)
        zoom = _lerp(1.0, 1.85, k)
        fx = _lerp(WORLD_W / 2, CX - 40, k)
        fy = _lerp(WORLD_H / 2, 222, k)
        sx = sy = 0.0
        if T_LAND <= t < T_LAND + 0.4:
            a = 9 * (1 - (t - T_LAND) / 0.4)
            sx, sy = a * math.sin(t * 90), a * math.cos(t * 70)
        return zoom, fx, fy, sx, sy

    # ----------------------------------------------------------------- quadro --
    def _paint(self, p: QPainter, t: float, w: int, h: int):
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        s = w / WORLD_W
        p.save()
        p.scale(s, h / WORLD_H)
        if t < T_SWOOP:
            self._chase(p, t)
        else:
            zoom, fx, fy, sx, sy = self._camera(t)
            p.save()
            p.translate(WORLD_W / 2 + sx, WORLD_H / 2 + sy)
            p.scale(zoom, zoom)
            p.translate(-fx, -fy)
            self._world(p, t, zoom)
            p.restore()
        # corte com clarão entre as cenas
        fl = max(0.0, 1 - abs(t - T_SWOOP) / 0.18)
        if fl > 0:
            p.fillRect(QRectF(0, 0, WORLD_W, WORLD_H), QColor(255, 246, 225, int(255 * fl)))
        # vinheta
        vg = QRadialGradient(QPointF(WORLD_W / 2, WORLD_H / 2), WORLD_W * 0.62)
        vg.setColorAt(0.65, QColor(0, 0, 0, 0))
        vg.setColorAt(1, QColor(0, 0, 20, 150))
        p.fillRect(QRectF(0, 0, WORLD_W, WORLD_H), vg)
        # granulação de filme
        ox, oy = int(t * 997) % 256, int(t * 613) % 256
        p.save()
        p.setOpacity(0.55)
        p.drawTiledPixmap(QRectF(0, 0, WORLD_W, WORLD_H), QPixmap.fromImage(self._grain), QPointF(ox, oy))
        p.restore()
        # barras de cinema
        bar = (WORLD_H - WORLD_W / 2.1) / 2
        p.fillRect(QRectF(0, 0, WORLD_W, bar), QColor(0, 0, 0))
        p.fillRect(QRectF(0, WORLD_H - bar, WORLD_W, bar), QColor(0, 0, 0))
        if t >= T_CRED:
            self._credits(p, t)
        p.restore()

    def _world(self, p: QPainter, t: float, zoom: float):
        self._sky(p, t)
        self._city(p, t)
        self._ground(p, t)
        # descida de frente (ease-out: desacelera antes de tocar o chão)
        kd = _ease_out((t - T_SWOOP) / (T_LAND - T_SWOOP))
        dy = _lerp(-420, 0, kd) if t < T_LAND else 0.0
        lift = (1 - kd) if t < T_LAND else 0.0
        bend = 0.0
        if t >= T_LAND:
            k = (t - T_LAND) / 0.55
            bend = math.sin(min(1.0, k) * math.pi) * (1 - min(1.0, k) * 0.3) if k < 1 else 0.0
            self._impact(p, t - T_LAND)
        pitch = 58.0 * (1 - _seg(t, T_RAISE0, T_RAISE1))
        self._shadow(p, dy)
        self._standing(p, CX, GROUND + dy, t, pitch, lift, bend)

    # ------------------------------------------------------- voo (câmera junto) --
    def _chase(self, p: QPainter, t: float):
        """Câmera acompanhando o herói entre os prédios: paralaxe em 3 planos, nuvens passando,
        linhas de velocidade e um leve balanço de câmera."""
        cam_y = 30 * math.sin(t * 0.9) + _lerp(40, -60, _seg(t, 0, T_FLY))
        roll = 2.0 * math.sin(t * 1.3)
        p.save()
        p.translate(WORLD_W / 2, WORLD_H / 2)
        p.rotate(roll)
        p.scale(1.08, 1.08)
        p.translate(-WORLD_W / 2, -WORLD_H / 2 - cam_y)
        # céu
        g = QLinearGradient(0, -200, 0, WORLD_H + 200)
        g.setColorAt(0.0, QColor("#0A1446"))
        g.setColorAt(0.40, QColor("#2D4FB0"))
        g.setColorAt(0.70, QColor("#D27A6C"))
        g.setColorAt(1.0, QColor("#F8BC6E"))
        p.fillRect(QRectF(-300, -300, WORLD_W + 600, WORLD_H + 600), g)
        sun = QRadialGradient(QPointF(780, 430), 260)
        sun.setColorAt(0, QColor(255, 240, 190, 255))
        sun.setColorAt(0.15, QColor(255, 205, 130, 200))
        sun.setColorAt(1, QColor(255, 170, 90, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(sun)
        p.drawEllipse(QPointF(780, 430), 260, 260)
        # planos de prédios (quanto mais perto, mais rápido e mais escuro)
        for seed, speed, base, hmin, hmax, col, win in ((5, 90, 560, 120, 260, QColor("#3A3570"), 70),
                                                        (9, 330, 600, 200, 380, QColor("#1A1E4C"), 150),
                                                        (13, 1100, 680, 300, 520, QColor("#070A1E"), 0)):
            rnd = random.Random(seed)
            blocks = []
            x = 0.0
            while x < 2600:
                w = rnd.uniform(70, 160)
                blocks.append((x, w, rnd.uniform(hmin, hmax)))
                x += w + rnd.uniform(10, 60)
            off = (t * speed) % x
            for bx, bw, bh in blocks:
                for rep in (0, x):
                    xx = bx + rep - off - 300
                    if xx > WORLD_W + 300 or xx + bw < -300:
                        continue
                    p.setBrush(col)
                    p.drawRect(QRectF(xx, base - bh, bw, bh + 300))
                    if win:
                        p.setBrush(QColor(255, 214, 150, win))
                        for yy in range(int(base - bh + 14), int(base), 18):
                            for wx in range(int(xx + 8), int(xx + bw - 10), 15):
                                if (wx * 7 + yy * 13 + int(bx)) % 11 < 5:
                                    p.drawRect(QRectF(wx, yy, 6, 9))
                    else:                                       # plano mais próximo: borrado, só silhueta
                        p.setBrush(QColor(255, 190, 120, 40))
                        p.drawRect(QRectF(xx + bw - 4, base - bh, 4, bh + 300))
        # nuvens/fiapos passando rápido
        for u, y, sc in self._wisps:
            x = (u * (WORLD_W + 900) - t * 900 * sc) % (WORLD_W + 900) - 450
            wg = QLinearGradient(x, 0, x + 380 * sc, 0)
            wg.setColorAt(0, QColor(255, 235, 230, 0))
            wg.setColorAt(0.5, QColor(255, 235, 230, int(55 * sc)))
            wg.setColorAt(1, QColor(255, 235, 230, 0))
            p.setBrush(wg)
            p.drawEllipse(QRectF(x, y - 10 * sc, 380 * sc, 20 * sc))
        p.restore()
        # herói: centro da tela, levemente oscilando; no fim sobe e sai por cima
        hx = 420 + 40 * math.sin(t * 0.7) + 10 * math.sin(t * 2.3)
        hy = 250 + 14 * math.sin(t * 1.7)
        rot = -6 + 3 * math.sin(t * 1.1)
        sc = 1.35
        if t < 0.8:                                      # entra pela esquerda
            hx = _lerp(-300, hx, _ease_out(t / 0.8))
        if t > T_FLY:                                    # sobe e sai
            k = _seg(t, T_FLY, T_SWOOP)
            hx, hy = _lerp(hx, 900, k), _lerp(hy, -250, k)
            rot = _lerp(rot, -40, k)
        # rastro de movimento (cópias esmaecidas)
        fimg = self._flyer_image(t, rot, sc)
        p.save()
        for i, a in ((3, 0.08), (2, 0.13), (1, 0.22)):
            p.setOpacity(a)
            p.drawImage(QPointF(hx - 430 - 22 * i, hy - 200 + 2 * i), fimg)
        p.setOpacity(1.0)
        p.drawImage(QPointF(hx - 430, hy - 200), fimg)
        p.restore()
        # linhas de velocidade
        p.setPen(QPen(QColor(255, 255, 255, 70), 1.6, Qt.SolidLine, Qt.RoundCap))
        rnd = random.Random(int(t * 30))
        for _ in range(14):
            y = rnd.uniform(40, WORLD_H - 40)
            x = rnd.uniform(-100, WORLD_W)
            p.drawLine(QPointF(x, y), QPointF(x - rnd.uniform(80, 260), y))
        p.setPen(Qt.NoPen)

    # --------------------------------------------------------------- cenário --
    def _sky(self, p: QPainter, t: float):
        g = QLinearGradient(0, -200, 0, GROUND)
        g.setColorAt(0.0, QColor("#071036"))
        g.setColorAt(0.45, QColor("#1D3C9A"))
        g.setColorAt(0.78, QColor("#C46B6B"))
        g.setColorAt(1.0, QColor("#F5B064"))
        p.fillRect(QRectF(-400, -400, WORLD_W + 800, GROUND + 400), g)
        p.setPen(Qt.NoPen)
        for x, y, r in self._stars:
            p.setBrush(QColor(255, 255, 255, int(120 + 80 * math.sin(t * 3 + x))))
            p.drawEllipse(QPointF(x, y - 60), r, r)
        sun = QRadialGradient(QPointF(790, 400), 210)
        sun.setColorAt(0, QColor(255, 236, 170, 255))
        sun.setColorAt(0.18, QColor(255, 200, 120, 220))
        sun.setColorAt(1, QColor(255, 170, 90, 0))
        p.setBrush(sun)
        p.drawEllipse(QPointF(790, 400), 210, 210)
        for i, (y, sc, sp) in enumerate(((120, 1.2, 10), (230, 0.9, 16), (300, 1.5, 7), (70, 0.8, 13))):
            x = (i * 330 + t * sp) % (WORLD_W + 400) - 200
            c = QColor(255, 220, 230, 70) if y > 200 else QColor(200, 210, 255, 50)
            p.setBrush(c)
            for dx, dy, r in ((0, 0, 40), (44, -14, 46), (96, 0, 38), (48, 10, 44), (-36, 6, 30)):
                p.drawEllipse(QPointF(x + dx * sc, y + dy * sc), r * sc, r * 0.5 * sc)

    def _city(self, p: QPainter, t: float):
        p.setPen(Qt.NoPen)
        rnd = random.Random(3)
        # fundo distante
        p.setBrush(QColor("#2A2558"))
        x = -300
        while x < WORLD_W + 300:
            w = rnd.uniform(40, 90)
            hgt = rnd.uniform(60, 160)
            p.drawRect(QRectF(x, GROUND - hgt - 30, w, hgt + 30))
            x += w + rnd.uniform(4, 20)
        # meio, com janelas
        rnd = random.Random(11)
        x = -300
        while x < WORLD_W + 300:
            w = rnd.uniform(60, 110)
            hgt = rnd.uniform(70, 190)
            if 360 < x < 700:            # espaço para o prédio da VRI
                x = 720
                continue
            p.setBrush(QColor("#141A44"))
            p.drawRect(QRectF(x, GROUND - hgt, w, hgt))
            p.setBrush(QColor(255, 214, 140, 150))
            for yy in range(int(GROUND - hgt + 12), int(GROUND - 14), 16):
                for xx in range(int(x + 8), int(x + w - 8), 14):
                    if (xx * 13 + yy * 7) % 9 < 5:
                        p.drawRect(QRectF(xx, yy, 6, 8))
            x += w + rnd.uniform(6, 18)
        # prédio da VRI
        p.setBrush(QColor("#10226E"))
        p.drawRect(QRectF(380, GROUND - 150, 320, 150))
        p.setBrush(QColor("#000099"))
        p.drawRect(QRectF(380, GROUND - 150, 320, 40))
        p.setBrush(QColor(120, 170, 255, 90))
        for xx in range(392, 690, 34):
            p.drawRect(QRectF(xx, GROUND - 95, 24, 60))
        if not self.logo.isNull():
            lg = self.logo.scaledToHeight(30, Qt.SmoothTransformation)
            p.drawPixmap(int(540 - lg.width() / 2), int(GROUND - 145), lg)

    def _ground(self, p: QPainter, t: float):
        g = QLinearGradient(0, GROUND, 0, WORLD_H + 200)
        g.setColorAt(0, QColor("#585E7A"))
        g.setColorAt(1, QColor("#1C2034"))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawRect(QRectF(-400, GROUND, WORLD_W + 800, 400))
        p.setPen(QPen(QColor(255, 255, 255, 25), 1))
        for k in range(-12, 13):
            p.drawLine(QPointF(CX + k * 30, GROUND), QPointF(CX + k * 140, WORLD_H + 200))
        for y in (GROUND + 14, GROUND + 36, GROUND + 66, GROUND + 110):
            p.drawLine(QPointF(-400, y), QPointF(WORLD_W + 400, y))

    def _shadow(self, p: QPainter, dy: float):
        k = max(0.0, 1 + dy / 420)                   # cresce à medida que ele se aproxima do chão
        g = QRadialGradient(QPointF(CX, GROUND + 4), 90)
        g.setColorAt(0, QColor(0, 0, 0, int(120 * k)))
        g.setColorAt(1, QColor(0, 0, 0, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(QPointF(CX, GROUND + 4), 90 * (0.4 + 0.6 * k), 16 * (0.4 + 0.6 * k))

    def _impact(self, p: QPainter, dt: float):
        p.setPen(Qt.NoPen)
        if dt < 0.7:                                 # onda de choque
            k = dt / 0.7
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(255, 255, 255, int(200 * (1 - k))), 4 * (1 - k) + 1))
            p.drawEllipse(QPointF(CX, GROUND + 2), 40 + 330 * k, 8 + 50 * k)
            p.setPen(Qt.NoPen)
        if dt < 0.25:                                # clarão
            p.setBrush(QColor(255, 240, 200, int(160 * (1 - dt / 0.25))))
            p.drawEllipse(QPointF(CX, GROUND), 120, 26)
        # rachaduras
        a = min(1.0, dt / 0.15) * max(0.0, 1 - max(0.0, dt - 2.5) / 1.5)
        if a > 0:
            p.setPen(QPen(QColor(20, 20, 30, int(160 * a)), 1.6))
            for ang, ln in ((-170, 70), (-150, 50), (-20, 60), (-5, 80), (160, 40), (20, 45)):
                r = math.radians(ang)
                p.drawLine(QPointF(CX + 14 * math.cos(r), GROUND + 3 + 3 * math.sin(r)),
                           QPointF(CX + ln * math.cos(r), GROUND + 3 + ln * 0.18 * math.sin(r)))
            p.setPen(Qt.NoPen)
        # poeira
        if dt < 1.6:
            k = dt / 1.6
            for dx, sp, r in self._dust:
                x = CX + dx * (60 + 260 * _ease_out(k) * sp)
                y = GROUND - 4 - 30 * math.sin(min(1.0, k * 1.8) * math.pi / 2) * sp
                p.setBrush(QColor(225, 215, 205, int(140 * (1 - k))))
                p.drawEllipse(QPointF(x, y), r * (1 + 2 * k), r * 0.6 * (1 + 2 * k))

    def _trail(self, p: QPainter, t: float, pos):
        p.setPen(Qt.NoPen)
        for i in range(1, 7):
            tt = t - i * 0.05
            if tt < 0:
                break
            x, y = pos(tt)
            p.setBrush(QColor(255, 220, 140, int(40 - 5 * i)))
            p.drawRoundedRect(QRectF(x - 160, y - 16, 300, 30), 15, 15)
        x, y = pos(t)
        p.setPen(QPen(QColor(255, 255, 255, 90), 2, Qt.SolidLine, Qt.RoundCap))
        for dy, ln in ((-34, 120), (-12, 180), (14, 150), (36, 110)):
            p.drawLine(QPointF(x - 230, y + dy), QPointF(x - 230 - ln, y + dy))

    # ----------------------------------------------------------------- herói --
    @staticmethod
    def _capsule(p: QPainter, a: QPointF, b: QPointF, w0: float, w1: float, c0: QColor, c1: QColor):
        """Membro arredondado de ``a`` a ``b`` com largura variável e degradê transversal."""
        dx, dy = b.x() - a.x(), b.y() - a.y()
        ln = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / ln, dx / ln
        from PySide6.QtGui import QPolygonF
        quad = QPolygonF([QPointF(a.x() + nx * w0 / 2, a.y() + ny * w0 / 2),
                          QPointF(b.x() + nx * w1 / 2, b.y() + ny * w1 / 2),
                          QPointF(b.x() - nx * w1 / 2, b.y() - ny * w1 / 2),
                          QPointF(a.x() - nx * w0 / 2, a.y() - ny * w0 / 2)])
        g = QLinearGradient(QPointF(a.x() + nx * w0 / 2, a.y() + ny * w0 / 2),
                            QPointF(a.x() - nx * w0 / 2, a.y() - ny * w0 / 2))
        g.setColorAt(0, c0)
        g.setColorAt(1, c1)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawEllipse(a, w0 / 2, w0 / 2)
        p.drawEllipse(b, w1 / 2, w1 / 2)
        p.drawPolygon(quad)

    def _flyer_image(self, t: float, rot: float, scale: float) -> QImage:
        img = QImage(760, 400, QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        q = QPainter(img)
        q.setRenderHint(QPainter.Antialiasing)
        self._flyer(q, 430, 200, rot, scale, t)
        q.end()
        return img

    def _flyer(self, p: QPainter, x: float, y: float, rot: float, scale: float, t: float):
        """Voando para a direita, visto de lado: a cabeça aparece pelo cabelo ao vento (sem o rosto)."""
        p.save()
        p.translate(x, y)
        p.rotate(rot)
        p.scale(scale, scale)
        p.setPen(Qt.NoPen)
        # capa esvoaçando para trás (por cima das costas)
        cape = QPainterPath(QPointF(92, -22))
        n = 14
        for i in range(1, n + 1):
            f = i / n
            cape.lineTo(QPointF(92 - 320 * f, -22 - 14 * f + math.sin(t * 15 - f * 8) * 18 * f))
        for i in range(n, -1, -1):
            f = i / n
            cape.lineTo(QPointF(92 - 320 * f, -4 + 30 * f + math.sin(t * 15 - f * 8 + 1.2) * 20 * f))
        cape.closeSubpath()
        g = QLinearGradient(0, -40, 0, 30)
        g.setColorAt(0, CAPE.lighter(110))
        g.setColorAt(0.5, CAPE)
        g.setColorAt(1, CAPE_DARK)
        p.setBrush(g)
        p.drawPath(cape)
        # perna de trás, perna da frente, botas
        self._capsule(p, QPointF(10, 6), QPointF(-120, 14), 26, 18, SUIT_DARK, SUIT_DARK.darker(140))
        self._capsule(p, QPointF(-120, 14), QPointF(-156, 16), 18, 15, GOLD_DARK, GOLD_DARK.darker(130))
        self._capsule(p, QPointF(10, -4), QPointF(-122, 0), 29, 20, SUIT_LIGHT, SUIT_DARK)
        self._capsule(p, QPointF(-122, 0), QPointF(-160, 1), 20, 16, GOLD, GOLD_DARK)
        # tronco
        self._capsule(p, QPointF(12, -4), QPointF(92, -10), 40, 46, SUIT_LIGHT, SUIT_DARK)
        p.setBrush(GOLD)
        p.drawRoundedRect(QRectF(4, -24, 12, 40), 4, 4)                      # cinto
        # braço de trás (mais escuro), cabeça, braço da frente estendido
        self._capsule(p, QPointF(84, -14), QPointF(186, -40), 15, 12, SUIT_DARK, SUIT_DARK.darker(130))
        self._capsule(p, QPointF(98, -4), QPointF(112, -6), 15, 14, SKIN, SKIN.darker(130))   # pescoço
        hg = QRadialGradient(QPointF(124, -16), 26)
        hg.setColorAt(0, QColor("#4A3F46"))
        hg.setColorAt(1, HAIR)
        p.setBrush(hg)
        p.drawEllipse(QPointF(124, -8), 21, 19)
        for i in range(7):                                                   # mechas ao vento
            ph = t * 17 + i * 1.3
            yb = -24 + 4.5 * i
            lock = QPainterPath(QPointF(132, yb - 3))
            lock.quadTo(QPointF(112, yb - 4 + 3 * math.sin(ph + 1)), QPointF(92 - 4 * (i % 3), yb + 5 * math.sin(ph)))
            lock.quadTo(QPointF(112, yb + 3), QPointF(132, yb + 3))
            p.setBrush(HAIR if i % 2 else QColor("#352B31"))
            p.drawPath(lock)
        p.setBrush(SKIN.darker(115))
        p.drawEllipse(QPointF(130, 0), 4.5, 6)                               # orelha
        self._capsule(p, QPointF(92, -24), QPointF(196, -52), 17, 13, SUIT_LIGHT, SUIT)
        p.setBrush(GOLD)
        p.drawEllipse(QPointF(204, -54), 10, 9)                              # punho
        p.restore()

    def _standing(self, p: QPainter, cx: float, feet: float, t: float, pitch: float, lift: float, bend: float):
        """De frente, braços cruzados. ``lift`` = capa levantada pela descida; ``bend`` = joelhos no pouso."""
        p.save()
        p.translate(cx, feet)
        drop = 16 * bend                       # o corpo baixa ao flexionar os joelhos
        knee_out = 10 * bend
        # capa atrás do corpo
        wave = lambda f, ph: math.sin(t * 3.2 + f * 4 + ph) * (5 + 6 * lift) * f  # noqa: E731
        cape = QPainterPath(QPointF(-44, -256 + drop))
        n = 10
        for i in range(1, n + 1):
            f = i / n
            yy = _lerp(-256 + drop, _lerp(-14, -430, lift), f)
            cape.lineTo(QPointF(-44 - _lerp(46, 70, lift) * f + wave(f, 0), yy))
        for i in range(n, -1, -1):
            f = i / n
            yy = _lerp(-256 + drop, _lerp(-10, -440, lift), f)
            cape.lineTo(QPointF(44 + _lerp(46, 70, lift) * f + wave(f, 1.5), yy))
        cape.closeSubpath()
        g = QLinearGradient(-90, 0, 90, 0)
        g.setColorAt(0, CAPE_DARK)
        g.setColorAt(0.25, CAPE_IN)
        g.setColorAt(0.5, CAPE_DARK.darker(120))
        g.setColorAt(0.75, CAPE_IN)
        g.setColorAt(1, CAPE)
        p.setPen(QPen(CAPE_DARK, 1.2))
        p.setBrush(g)
        p.drawPath(cape)
        # pernas e botas
        for s in (-1, 1):
            hip = QPointF(s * 14, -142 + drop)
            knee = QPointF(s * (16 + knee_out), -78 + drop * 0.5)
            ankle = QPointF(s * 15, -26)
            c0, c1 = (SUIT_LIGHT, SUIT) if s < 0 else (SUIT, SUIT_DARK)
            self._capsule(p, hip, knee, 28, 22, c0, c1)
            self._capsule(p, knee, ankle, 22, 18, c0, c1)
            b0, b1 = (GOLD, GOLD_DARK) if s < 0 else (GOLD_DARK, GOLD_DARK.darker(120))
            self._capsule(p, QPointF(s * 15, -52), QPointF(s * 15, -10), 24, 22, b0, b1)
            p.setBrush(b1)
            p.drawRoundedRect(QRectF(s * 15 - 13 + s * 3, -14, 26, 14), 6, 6)
            p.setBrush(GOLD.lighter(110))
            p.drawRoundedRect(QRectF(s * 15 - 13, -54, 26, 7), 3, 3)     # punho da bota
        # tronco
        y0 = -256 + drop
        torso = QPainterPath(QPointF(-46, y0))
        torso.cubicTo(QPointF(-52, y0 + 40), QPointF(-40, y0 + 80), QPointF(-27, y0 + 110))
        torso.lineTo(QPointF(-26, y0 + 124))
        torso.lineTo(QPointF(26, y0 + 124))
        torso.lineTo(QPointF(27, y0 + 110))
        torso.cubicTo(QPointF(40, y0 + 80), QPointF(52, y0 + 40), QPointF(46, y0))
        torso.closeSubpath()
        g = QLinearGradient(-50, 0, 50, 0)
        g.setColorAt(0, SUIT_LIGHT)
        g.setColorAt(0.45, SUIT)
        g.setColorAt(1, SUIT_DARK)
        p.setPen(Qt.NoPen)
        p.setBrush(g)
        p.drawPath(torso)
        for s in (-1, 1):                                  # volume do peitoral
            pg = QRadialGradient(QPointF(s * 18 - 6, y0 + 30), 26)
            pg.setColorAt(0, QColor(255, 255, 255, 45))
            pg.setColorAt(1, QColor(255, 255, 255, 0))
            p.setBrush(pg)
            p.drawEllipse(QPointF(s * 18, y0 + 34), 24, 18)
        # cinto com fivela
        p.setBrush(GOLD)
        p.drawRoundedRect(QRectF(-28, y0 + 112, 56, 12), 4, 4)
        p.setBrush(GOLD_DARK)
        p.drawRoundedRect(QRectF(-9, y0 + 110, 18, 16), 3, 3)
        # emblema: chip com "V"
        ex, ey = 0, y0 + 30
        p.setBrush(GOLD)
        p.drawEllipse(QPointF(ex, ey), 17, 17)
        p.setBrush(QColor("#000099"))
        p.drawRoundedRect(QRectF(ex - 10, ey - 10, 20, 20), 3, 3)
        p.setPen(QPen(GOLD.darker(115), 1.6))
        for k in range(3):
            for s in (-1, 1):
                p.drawLine(QPointF(ex + s * 10, ey - 6 + k * 6), QPointF(ex + s * 14, ey - 6 + k * 6))
        p.setPen(QColor("white"))
        p.setFont(QFont("Arial", 10, QFont.Black))
        p.drawText(QRectF(ex - 10, ey - 10, 20, 20), Qt.AlignCenter, "V")
        # braços cruzados: antebraço de baixo, de cima, e os braços cobrindo as mãos
        sh = y0 + 10
        self._capsule(p, QPointF(-50, sh + 64), QPointF(30, sh + 56), 21, 19, SUIT_DARK, SUIT_DARK.darker(120))
        self._capsule(p, QPointF(50, sh + 66), QPointF(-32, sh + 60), 22, 20, SUIT_LIGHT, SUIT)
        p.setBrush(GOLD)
        p.drawEllipse(QPointF(-36, sh + 60), 10, 10)
        p.drawEllipse(QPointF(36, sh + 56), 10, 10)
        for s in (-1, 1):
            c0, c1 = (SUIT_LIGHT, SUIT) if s < 0 else (SUIT, SUIT_DARK)
            self._capsule(p, QPointF(s * 48, sh), QPointF(s * 52, sh + 62), 26, 23, c0, c1)
            dg = QRadialGradient(QPointF(s * 46, sh - 2), 18)          # ombro
            dg.setColorAt(0, c0.lighter(115))
            dg.setColorAt(1, c1)
            p.setBrush(dg)
            p.drawEllipse(QPointF(s * 46, sh + 2), 17, 15)
        # gola da capa
        p.setPen(Qt.NoPen)
        p.setBrush(CAPE_DARK)
        collar = QPainterPath(QPointF(-30, y0 - 4))
        collar.quadTo(QPointF(0, y0 + 10), QPointF(30, y0 - 4))
        collar.lineTo(QPointF(22, y0 + 4))
        collar.quadTo(QPointF(0, y0 + 14), QPointF(-22, y0 + 4))
        collar.closeSubpath()
        p.drawPath(collar)
        # pescoço (vai até atrás do queixo, a cabeça é desenhada por cima)
        ng = QLinearGradient(-12, 0, 12, 0)
        ng.setColorAt(0, SKIN.darker(108))
        ng.setColorAt(0.5, SKIN)
        ng.setColorAt(1, SKIN.darker(135))
        p.setPen(Qt.NoPen)
        p.setBrush(ng)
        p.drawRoundedRect(QRectF(-12, y0 - 34, 24, 40), 8, 8)
        sg = QLinearGradient(0, y0 - 34, 0, y0 - 16)
        sg.setColorAt(0, QColor(40, 20, 20, 120))
        sg.setColorAt(1, QColor(40, 20, 20, 0))
        p.setBrush(sg)
        p.drawRect(QRectF(-12, y0 - 34, 24, 18))
        p.setBrush(CAPE_DARK)
        p.drawPath(collar)
        p.restore()
        # cabeça: inclinada para a frente durante a descida, erguendo-se aos poucos
        hy = feet - 256 + drop - 8 - 38
        # vento: forte na descida/pouso, vira brisa contínua depois
        wind = 0.35 + 0.9 * max(0.0, 1 - max(0.0, t - T_LAND) / 1.6) if t >= T_SWOOP else 1.0
        self._head(p, cx, hy, 54.0, 76.0, pitch, t, wind)

    def _head(self, p: QPainter, cx: float, cy: float, w: float, h: float, pitch_deg: float,
              t: float = 0.0, wind: float = 0.0):
        """Cabeça inclinada para a frente e se erguendo. A foto é remapeada faixa a faixa: com a cabeça
        baixa o cabelo ocupa a maior parte (é o que fica de frente para a câmera), testa, olhos e queixo
        vão sendo comprimidos e ficam na sombra; ao erguer, o rosto volta às proporções normais.
        Tudo é feito numa imagem à parte, respeitando o recorte (sem bordas nem "capacete")."""
        img = self.face
        if img.isNull():
            p.setBrush(HAIR)
            p.drawEllipse(QPointF(cx, cy), w / 2, h / 2)
            return
        bow = max(0.0, min(1.0, pitch_deg / 58.0))
        iw, ih = img.width(), img.height()
        vh = 0.30                                   # fim do cabelo na foto (linha do cabelo)
        hair_share = vh + 0.30 * bow                # com a cabeça baixa o cabelo ocupa mais da altura
        h_eff = 1.0 - 0.20 * bow                   # cabeça inclinada parece mais curta

        def warp(v: float) -> float:
            if v <= vh:
                return hair_share * v / vh
            f = (v - vh) / (1 - vh)
            return hair_share + (1 - hair_share) * (f ** (1 + 0.6 * bow))
        layer = QImage(iw, ih, QImage.Format_ARGB32_Premultiplied)
        layer.fill(Qt.transparent)
        lp = QPainter(layer)
        lp.setRenderHint(QPainter.SmoothPixmapTransform)
        n = 110
        top = ih * (1 - h_eff)
        for i in range(n):
            v0, v1 = i / n, (i + 1) / n
            y0 = top + ih * h_eff * warp(v0)
            y1 = top + ih * h_eff * warp(v1)
            # vento no cabelo: as faixas do cabelo ondulam para os lados, mais nas pontas (topo)
            vm = (v0 + v1) / 2
            dx = 0.0
            if vm < vh * 1.05 and wind > 0:
                f = (1 - vm / (vh * 1.05)) ** 1.4
                dx = iw * 0.035 * wind * f * (math.sin(t * 7.5 + vm * 26) + 0.45 * math.sin(t * 13.1 + vm * 47))
            lp.drawImage(QRectF(dx, y0, iw, y1 - y0 + 0.8), img, QRectF(0, v0 * ih, iw, (v1 - v0) * ih + 0.5))
        if bow > 0.01:                             # sombra no rosto que está voltado para baixo
            lp.setCompositionMode(QPainter.CompositionMode_SourceAtop)
            g = QLinearGradient(0, top + ih * h_eff * hair_share * 0.85, 0, ih)
            g.setColorAt(0, QColor(10, 5, 25, 0))
            g.setColorAt(0.5, QColor(10, 5, 25, int(70 * bow)))
            g.setColorAt(1, QColor(10, 5, 25, int(120 * bow)))
            lp.fillRect(QRectF(0, 0, iw, ih), g)
        lp.end()
        # com a cabeça baixa ela também vem um pouco para a frente/baixo
        dy = 8 * bow
        p.drawImage(QRectF(cx - w / 2, cy - h / 2 + dy, w, h), layer)

    # --------------------------------------------------------------- créditos --
    def _credits(self, p: QPainter, t: float):
        k = _ease_out((t - T_CRED) / 0.9)
        x = _lerp(-420, 36, k)
        box = QRectF(x, 150, 390, 190)
        p.setOpacity(min(1.0, k * 1.3))
        p.setPen(Qt.NoPen)
        g = QLinearGradient(box.topLeft(), box.bottomRight())
        g.setColorAt(0, QColor(0, 0, 90, 215))
        g.setColorAt(1, QColor(8, 20, 70, 200))
        p.setBrush(g)
        p.drawRoundedRect(box, 14, 14)
        p.setBrush(GOLD)
        p.drawRect(QRectF(box.x() + 24, box.y() + 62, 120 * k, 3))
        p.setPen(QColor("white"))
        p.setFont(QFont("Arial", 22, QFont.Bold))
        p.drawText(QRectF(box.x() + 24, box.y() + 16, box.width() - 40, 40), Qt.AlignLeft | Qt.AlignVCenter,
                   "VRI360")
        p.setPen(QColor(200, 210, 255))
        p.setFont(QFont("Arial", 11))
        p.drawText(QRectF(box.x() + 250, box.y() + 22, 120, 30), Qt.AlignRight | Qt.AlignVCenter, f"v{__version__}")
        p.drawText(QRectF(box.x() + 24, box.y() + 78, 340, 22), Qt.AlignLeft, "Desenvolvido por")
        p.setPen(GOLD)
        p.setFont(QFont("Arial", 17, QFont.DemiBold))
        p.drawText(QRectF(box.x() + 24, box.y() + 100, 360, 30), Qt.AlignLeft, DEVELOPER)
        p.setPen(QColor(200, 210, 255))
        p.setFont(QFont("Arial", 11))
        p.drawText(QRectF(box.x() + 24, box.y() + 146, 360, 22), Qt.AlignLeft, "VRI Indústria Eletrônica S.A.")
        p.setOpacity(1.0)


class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sobre o VRI360")
        lay = QVBoxLayout(self)
        self.scene = HeroScene(self)
        lay.addWidget(self.scene, 0, Qt.AlignCenter)
        info = QLabel(f"<b>VRI360</b> v{__version__} — análise de Gerber/Drill, contagem de componentes, "
                      f"tempos, embalagem e orçamento de materiais.<br>Desenvolvido por <b>{DEVELOPER}</b> · "
                      "VRI Indústria Eletrônica S.A.")
        info.setWordWrap(True)
        info.setAlignment(Qt.AlignCenter)
        lay.addWidget(info)
        row = QHBoxLayout()
        again = QPushButton("▶  Ver de novo")
        again.clicked.connect(self.scene.play)
        close = QPushButton("Fechar")
        close.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(again)
        row.addWidget(close)
        lay.addLayout(row)
        QTimer.singleShot(150, self.scene.play)
