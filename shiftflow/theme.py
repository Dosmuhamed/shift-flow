"""The ShiftFlow look: system-native controls and window chrome, adaptive light/dark colours,
and a few small custom widgets that Qt has no native equivalent for (segmented control, colour
swatch, grouped card).

On macOS nothing here fights the system: windows have the real title bar, sliders, buttons,
checkboxes, pop-ups and text fields are drawn by the native style, and every colour comes from
the live palette, so Light/Dark mode and the accent colour just work. Fusion is used elsewhere."""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QLabel, QPushButton, QWidget)

IS_MAC = sys.platform == "darwin"


# ---------------------------------------------------------------- colours (follow the system)
def is_dark() -> bool:
    try:
        return QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark
    except Exception:
        c = QApplication.palette().color(QPalette.Window)
        return c.lightness() < 128


def fg(alpha: int = 255) -> QColor:
    """The label colour (white in Dark Mode, black in Light) at some opacity."""
    c = QColor(QApplication.palette().color(QPalette.WindowText))
    c.setAlpha(alpha)
    return c


def secondary() -> QColor:
    return fg(150)


def tertiary() -> QColor:
    return fg(90)


def hairline() -> QColor:
    return fg(34)


def accent() -> QColor:
    # the system accent (Highlight is the paler text-selection colour)
    return QColor(QApplication.palette().color(QPalette.ColorGroup.Active, QPalette.Accent))


def green() -> QColor:
    return QColor("#30d158") if is_dark() else QColor("#248a3d")


def orange() -> QColor:
    return QColor("#ff9f0a") if is_dark() else QColor("#b25000")


def red() -> QColor:
    return QColor("#ff453a") if is_dark() else QColor("#d70015")


# ---------------------------------------------------------------- application setup
def install(app: QApplication) -> None:
    """Call once, right after creating the QApplication."""
    if not IS_MAC:
        app.setStyle("Fusion")        # same widgets everywhere else, but with the system palette


# Only fonts and spacing live in the stylesheet (colours come from the palette in polish()),
# and only for our own object names, so every native control is left alone.
QSS = """
QLabel#title   { font-size: 15px; font-weight: 600; }
QLabel#section { font-size: 12px; font-weight: 600; }
QLabel#dim     { font-size: 12px; }
QLabel#big     { font-size: 20px; font-weight: 600; }
QLabel#good    { font-weight: 600; }
QLabel#warn    { font-weight: 600; }
"""

_TONES = {"dim": secondary, "section": secondary, "good": green, "warn": orange}


def tone(label: QLabel, name: str) -> None:
    """Colour a label as 'dim', 'good', 'warn' or plain text, following the current palette."""
    col = _TONES.get(name)
    pal = label.palette()
    pal.setColor(QPalette.WindowText, col() if col else QApplication.palette().color(QPalette.WindowText))
    label.setPalette(pal)
    label.setObjectName(name if name in ("dim", "section", "good", "warn", "big", "title") else "")


def polish(root: QWidget) -> None:
    """Apply palette colours to every label that has one of our object names."""
    for lab in root.findChildren(QLabel):
        col = _TONES.get(lab.objectName())
        if col:
            pal = lab.palette()
            pal.setColor(QPalette.WindowText, col())
            lab.setPalette(pal)


class Repolisher(QObject):
    """Re-applies colours when the system switches between Light and Dark."""

    def __init__(self, win: QWidget):
        super().__init__(win)
        self.win = win
        win.installEventFilter(self)

    def eventFilter(self, obj, e):
        if obj is self.win and e.type() in (QEvent.PaletteChange, QEvent.ThemeChange, QEvent.ApplicationPaletteChange):
            polish(self.win)
        return False


# ---------------------------------------------------------------- small custom widgets
class Card(QFrame):
    """A quiet grouped surface: faint fill, hairline border, rounded corners."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(hairline(), 1))
        p.setBrush(fg(14 if is_dark() else 9))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 10, 10)


class SegButton(QPushButton):
    """One cell of a segmented control (like NSSegmentedControl): the selected cell is filled
    with the accent colour. Put several in a QButtonGroup and call `link()`."""

    RADIUS = 7.0

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.NoFocus)
        self.kind = "only"
        self.prev: "SegButton | None" = None

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(self.font())
        return QSize(fm.horizontalAdvance(self.text()) + 26, 24)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    @staticmethod
    def link(buttons: list["SegButton"]) -> None:
        for i, b in enumerate(buttons):
            b.kind = "only" if len(buttons) == 1 else "first" if i == 0 else "last" if i == len(buttons) - 1 else "mid"
            b.prev = buttons[i - 1] if i else None
            b.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        rad = self.RADIUS
        p.setClipRect(r)
        # the track: a rounded rect stretched past the cell edges that touch a neighbour
        track = QRectF(r)
        if self.kind in ("mid", "last"):
            track.adjust(-rad, 0, 0, 0)
        if self.kind in ("mid", "first"):
            track.adjust(0, 0, rad, 0)
        track.adjust(0.5, 0.5, -0.5, -0.5)
        p.setPen(QPen(hairline(), 1))
        p.setBrush(fg(26 if is_dark() else 14))
        p.drawRoundedRect(track, rad, rad)
        checked = self.isChecked()
        if checked:
            pill = r.adjusted(2, 2, -2, -2)
            p.setPen(Qt.NoPen)
            col = accent()
            if not self.isEnabled():
                col.setAlpha(110)
            p.setBrush(col)
            p.drawRoundedRect(pill, rad - 2, rad - 2)
        elif self.prev is not None and not self.prev.isChecked() and self.kind in ("mid", "last"):
            p.setPen(QPen(fg(40), 1))
            p.drawLine(QPointF(r.left() + 0.5, r.top() + 5), QPointF(r.left() + 0.5, r.bottom() - 5))
        if checked:
            txt = QColor(255, 255, 255)
        else:
            txt = fg(255 if self.isEnabled() else 90)
        if self.isDown() and not checked:
            p.fillRect(r, fg(18))
        p.setPen(txt)
        f = self.font()
        f.setPixelSize(12)
        f.setWeight(f.Weight.Medium)
        p.setFont(f)
        p.drawText(r, Qt.AlignCenter, self.text())


class Swatch(QAbstractButton):
    """A round colour chip with a selection ring. Pass one colour for a solid chip, several for a
    gradient. With plus=True it is a plain "+" button (custom colour)."""

    SIZE = 24

    def __init__(self, colors: list[str] | None = None, plus: bool = False, parent=None):
        super().__init__(parent)
        self.colors = [QColor(c) for c in (colors or [])]
        self.plus = plus
        self.setCheckable(not plus)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setFocusPolicy(Qt.NoFocus)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        c = r.center()
        inner = r.adjusted(3.5, 3.5, -3.5, -3.5)
        if self.plus:
            p.setPen(QPen(hairline(), 1))
            p.setBrush(fg(14))
            p.drawEllipse(inner)
            p.setPen(QPen(secondary(), 1.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(c.x() - 4, c.y()), QPointF(c.x() + 4, c.y()))
            p.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() + 4))
            return
        from PySide6.QtGui import QBrush, QLinearGradient
        if len(self.colors) == 1:
            brush = QBrush(self.colors[0])
        else:
            g = QLinearGradient(inner.topLeft(), inner.bottomRight())
            n = max(1, len(self.colors) - 1)
            for i, col in enumerate(self.colors):
                g.setColorAt(i / n, col)
            brush = QBrush(g)
        p.setPen(QPen(QColor(0, 0, 0, 55) if not is_dark() else QColor(255, 255, 255, 60), 1))
        p.setBrush(brush)
        p.drawEllipse(inner)
        if self.isChecked():
            p.setPen(QPen(accent(), 2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(r.adjusted(1, 1, -1, -1))


def rounded_clip(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path
