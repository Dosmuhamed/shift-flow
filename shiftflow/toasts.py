"""Native-style notifications (system blur material on macOS), bottom-right, stacked.

A card appears immediately while work runs (spinner), then turns into the result:
thumbnail, what changed (e.g. "2.4 MB → 610 KB · 75% smaller") and actions:
Open · Show in folder · Undo (moves the new files to the Recycle Bin)."""
from __future__ import annotations

import math
import os
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QFile, QPointF, QRect, QRectF, Qt, QTimer, QUrl,
                            QVariantAnimation, Signal)
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetrics,
                           QGuiApplication, QPainter, QPainterPath, QPalette, QPen, QPixmap)
from PySide6.QtWidgets import QWidget

from . import theme
from .util import ui_family
from .report import Result

W, H = 380, 104
RADIUS = 18
GAP = 10
MARGIN = 18


def reveal(path: str | Path):
    path = str(path)
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", path])
    else:
        from . import platform_linux
        if not platform_linux.reveal(path):
            subprocess.Popen(["xdg-open", str(Path(path).parent)])


def open_file(path: str | Path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def trash(paths: list[Path]) -> int:
    n = 0
    for p in paths:
        p = Path(p)
        if p.is_file():
            if QFile.moveToTrash(str(p)):
                n += 1
            else:
                try:
                    p.unlink()
                    n += 1
                except OSError:
                    pass
    # remove now-empty output folders we created (e.g. "x images/")
    for d in {Path(p).parent for p in paths}:
        try:
            if d.is_dir() and not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return n


class ToastCard(QWidget):
    closed = Signal(object)

    def __init__(self, stack: "ToastStack"):
        super().__init__(None)
        self.stack = stack
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Tool | Qt.WindowStaysOnTopHint |
                            Qt.WindowDoesNotAcceptFocus | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setMouseTracking(True)
        self.resize(W, H)
        self.state = "working"     # working | done | error | info
        self.title = ""
        self.detail = ""
        self.good = ""
        self.result: Result | None = None
        self.thumb: QPixmap | None = None
        self.spin = 0.0
        self.hover_btn = -1
        self.buttons: list[tuple[str, QRectF]] = []
        self._fade = 0.0
        self.vibrant = False       # True once the system blur material sits under this window
        self.fade = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=200,
                                      easingCurve=QEasingCurve.OutCubic)
        self.fade.valueChanged.connect(self._set_fade)
        self.spinner = QTimer(self, interval=16, timeout=self._spin)
        self.life = QTimer(self, singleShot=True, timeout=self.dismiss)

    # ------------------------------------------------------------ state
    def working(self, title: str, detail: str = ""):
        self.state, self.title, self.detail = "working", title, detail
        self.spinner.start()
        self.update()

    def done(self, r: Result):
        self.spinner.stop()
        self.state, self.result = "done", r
        self.title, self.detail, self.good = r.title, r.detail, r.good
        self.thumb = None
        if r.thumb is not None:
            pm = QPixmap(str(r.thumb))
            if not pm.isNull():
                self.thumb = pm.scaled(64, 64, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        self.life.start(6500)
        self.update()

    def error(self, title: str, detail: str):
        self.spinner.stop()
        self.state, self.title, self.detail = "error", title, detail
        self.life.start(9000)
        self.update()

    def info(self, title: str, detail: str, ms: int = 4500):
        self.spinner.stop()
        self.state, self.title, self.detail = "info", title, detail
        self.life.start(ms)
        self.update()

    def _spin(self):
        self.spin = (self.spin + 7) % 360
        self.update()

    def _set_fade(self, v):
        self._fade = float(v)
        self.setWindowOpacity(self._fade)
        self.update()

    def appear(self, rect: QRect):
        self.setGeometry(rect)
        self.setWindowOpacity(0.0)
        self.show()
        if sys.platform == "darwin" and not self.vibrant:
            from . import platform_mac
            # the real macOS material (live blur of what is behind, adapts to Light/Dark)
            self.vibrant = platform_mac.add_vibrancy(self, RADIUS)
        self.fade.start()

    def relocate(self, rect: QRect):
        if rect != self.geometry():
            self.setGeometry(rect)

    def dismiss(self):
        self.spinner.stop()
        self.life.stop()
        self.hide()
        self.closed.emit(self)
        self.deleteLater()

    # ------------------------------------------------------------ input
    def enterEvent(self, e):
        self.life.stop()

    def leaveEvent(self, e):
        self.hover_btn = -1
        if self.state in ("done", "info"):
            self.life.start(2500)
        elif self.state == "error":
            self.life.start(4000)
        self.update()

    def mouseMoveEvent(self, e):
        hb = -1
        for i, (_, r) in enumerate(self.buttons):
            if r.contains(e.position()):
                hb = i
        if hb != self.hover_btn:
            self.hover_btn = hb
            self.setCursor(Qt.PointingHandCursor if hb >= 0 else Qt.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, e):
        if QRectF(W - 30, 6, 24, 24).contains(e.position()):
            self.dismiss()
            return
        for name, r in self.buttons:
            if r.contains(e.position()):
                self._act(name)
                return
        if self.state == "done" and self.result and self.result.outs:
            reveal(self.result.outs[0])
            self.dismiss()

    def _act(self, name: str):
        r = self.result
        if not r:
            return
        if name == "Open":
            open_file(r.outs[0])
            self.dismiss()
        elif name == "Show":
            reveal(r.outs[0])
            self.dismiss()
        elif name == "Undo":
            n = trash(r.outs)
            self.result = None
            self.thumb = None
            self.good = ""
            bin_name = "Recycle Bin" if sys.platform == "win32" else "Trash"
            self.info("Undone", f"Moved {n} file{'s' if n != 1 else ''} to the {bin_name}", 2500)

    # ------------------------------------------------------------ paint
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        err = self.state == "error"
        dark = theme.is_dark()
        if not self.vibrant:      # no system material available: a calm opaque-ish card instead
            pal = QGuiApplication.palette()
            base = QColor(pal.color(QPalette.Window))
            base.setAlpha(238)
            p.setPen(Qt.NoPen)
            p.setBrush(base)
            p.drawRoundedRect(r, RADIUS, RADIUS)
        p.setPen(QPen(theme.fg(34 if dark else 28), 1))      # hairline edge, like system notifications
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, RADIUS, RADIUS)
        text = theme.fg(255)
        sub = theme.fg(150)

        x = 16
        lead = QRectF(16, (H - 52) / 2 - 6, 52, 52)
        if self.state == "working":
            c = lead.center()
            ring = QRectF(c.x() - 14, c.y() - 14, 28, 28)
            p.setPen(QPen(theme.fg(36), 3))
            p.drawEllipse(ring)
            p.setPen(QPen(theme.accent(), 3, Qt.SolidLine, Qt.RoundCap))
            p.drawArc(ring, int(-self.spin * 16), 100 * 16)
            x = 80
        elif self.thumb is not None:
            clip = QPainterPath()
            clip.addRoundedRect(lead, 11, 11)
            p.save()
            p.setClipPath(clip)
            p.drawPixmap(lead.toRect(), self.thumb,
                         QRect((self.thumb.width() - 64) // 2, (self.thumb.height() - 64) // 2, 64, 64))
            p.restore()
            p.setPen(QPen(theme.fg(40), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(lead.adjusted(0.5, 0.5, -0.5, -0.5), 11, 11)
            x = 80
        else:
            col = theme.green() if self.state == "done" else theme.orange() if err else theme.accent()
            c = lead.center()
            p.setPen(Qt.NoPen)
            fill = QColor(col)
            fill.setAlpha(46)
            p.setBrush(fill)
            p.drawEllipse(c, 21, 21)
            p.setPen(QPen(col, 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            if self.state == "done":                     # check mark
                p.drawPolyline([QPointF(c.x() - 8, c.y() + 0.5), QPointF(c.x() - 2.5, c.y() + 6),
                                QPointF(c.x() + 8.5, c.y() - 6)])
            elif err:                                   # exclamation
                p.drawLine(QPointF(c.x(), c.y() - 9), QPointF(c.x(), c.y() + 1.5))
                p.drawPoint(QPointF(c.x(), c.y() + 8))
            else:                                       # undo arrow
                p.drawArc(QRectF(c.x() - 8, c.y() - 8, 16, 16), 40 * 16, 270 * 16)
                p.drawPolyline([QPointF(c.x() + 3, c.y() - 11), QPointF(c.x() + 8, c.y() - 7), QPointF(c.x() + 2, c.y() - 3)])
            x = 80

        tw = W - x - 34
        f = QFont(ui_family(True))
        f.setPixelSize(14)
        f.setWeight(QFont.Weight.DemiBold)
        p.setFont(f)
        fm = QFontMetrics(f)
        title = fm.elidedText(self.title, Qt.ElideRight, int(tw))
        p.setPen(text)
        p.drawText(QRectF(x, 14, tw, 20), Qt.AlignLeft | Qt.AlignVCenter, title)
        # figure chip (e.g. "75% smaller")
        if self.good:
            gx = x + fm.horizontalAdvance(title) + 8
            f2 = QFont(ui_family(False))
            f2.setPixelSize(11)
            f2.setWeight(QFont.Weight.DemiBold)
            fm2 = QFontMetrics(f2)
            gw = fm2.horizontalAdvance(self.good) + 14
            if gx + gw < W - 34:
                chip = QRectF(gx, 16, gw, 17)
                g = theme.green()
                bg = QColor(g)
                bg.setAlpha(40)
                p.setPen(Qt.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(chip, 8.5, 8.5)
                p.setFont(f2)
                p.setPen(g)
                p.drawText(chip, Qt.AlignCenter, self.good)
        f3 = QFont(ui_family(False))
        f3.setPixelSize(12)
        p.setFont(f3)
        p.setPen(sub)
        p.drawText(QRectF(x, 36, tw + 18, 32), Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                   QFontMetrics(f3).elidedText(self.detail, Qt.ElideMiddle, int(tw * 1.9)))

        # close (x): two thin strokes
        cx, cy = W - 20, 19
        p.setPen(QPen(theme.fg(120), 1.5, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx - 4, cy - 4), QPointF(cx + 4, cy + 4))
        p.drawLine(QPointF(cx - 4, cy + 4), QPointF(cx + 4, cy - 4))

        # action buttons: quiet capsules
        self.buttons = []
        if self.state == "done" and self.result and self.result.outs:
            names = ["Open", "Show", "Undo"]
            labels = {"Open": "Open", "Show": "Show in Finder" if sys.platform == "darwin" else "Show in folder",
                      "Undo": "Undo"}
            f4 = QFont(ui_family(False))
            f4.setPixelSize(12)
            f4.setWeight(QFont.Weight.Medium)
            p.setFont(f4)
            fm4 = QFontMetrics(f4)
            bx = x
            for i, nme in enumerate(names):
                bw = fm4.horizontalAdvance(labels[nme]) + 22
                br = QRectF(bx, H - 34, bw, 22)
                self.buttons.append((nme, br))
                p.setPen(Qt.NoPen)
                p.setBrush(theme.fg(46 if self.hover_btn == i else 24))
                p.drawRoundedRect(br, 11, 11)
                p.setPen(text)
                p.drawText(br, Qt.AlignCenter, labels[nme])
                bx += bw + 6


class ToastStack:
    """Owns the cards and keeps them stacked bottom-right of the active screen."""

    def __init__(self):
        self.cards: list[ToastCard] = []

    def _screen_rect(self) -> QRect:
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        return scr.availableGeometry()

    def _slot(self, i: int) -> QRect:
        g = self._screen_rect()
        x = g.right() - W - MARGIN
        y = g.bottom() - MARGIN - H - i * (H + GAP)
        return QRect(x, y, W, H)

    def new(self) -> ToastCard:
        c = ToastCard(self)
        c.closed.connect(self._closed)
        while len(self.cards) >= 4:
            self.cards[0].dismiss()
        self.cards.append(c)
        c.appear(self._slot(len(self.cards) - 1))
        return c

    def _closed(self, card):
        if card in self.cards:
            self.cards.remove(card)
        for i, c in enumerate(self.cards):
            c.relocate(self._slot(i))

    # conveniences
    def info(self, title: str, detail: str, ms: int = 4500) -> ToastCard:
        c = self.new()
        c.info(title, detail, ms)
        return c

    def error(self, title: str, detail: str) -> ToastCard:
        c = self.new()
        c.error(title, detail)
        return c
