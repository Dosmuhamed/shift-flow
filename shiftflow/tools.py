"""Tool windows: Compress, Resize, Crop, Edit, Annotate, Redact, Add BG, Metadata, Protect.

Every window opens on a fast, reduced-size preview. Saving runs on the full-resolution
image in the background (the window closes immediately; a notification reports the result)."""
from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Callable

from PIL import Image
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, QUrl
import dataclasses
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QFontMetricsF, QGuiApplication, QImage, QKeySequence,
                           QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QShortcut)
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QColorDialog, QComboBox, QFrame,
                               QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QPushButton, QSlider, QSpinBox, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from . import imaging, theme
from .util import ui_family
from .convert import image_size, open_image, open_preview
from .glass import pil_from_qimage, qimage_from_pil
from .jobs import LatestWorker
from .util import file_size, human_size, sibling
from .window import AppWindow, CompareView, ImageView, LivePreview, ResizeView, handle, pill

Notify = Callable[..., None]


# ---------------------------------------------------------------- small widgets
def section(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("section")
    return l


def slider(lo: int, hi: int, val: int) -> QSlider:
    s = ResetSlider(val)
    s.setRange(lo, hi)
    s.setValue(val)
    return s


class ResetSlider(QSlider):
    """Double-click puts it back to its starting value."""

    def __init__(self, default: int):
        super().__init__(Qt.Horizontal)
        self.default = default
        self.setToolTip("Double-click to reset")

    def mouseDoubleClickEvent(self, e):
        self.setValue(self.default)


def toggle_row(labels: list[str], checked: int = 0) -> tuple[QHBoxLayout, QButtonGroup]:
    """A segmented control (one cell selected at a time) in a layout, plus its button group."""
    row = QHBoxLayout()
    row.setSpacing(0)
    grp = QButtonGroup(row)
    grp.setExclusive(True)
    cells = []
    for i, t in enumerate(labels):
        b = theme.SegButton(t)
        b.setChecked(i == checked)
        grp.addButton(b, i)
        row.addWidget(b)
        cells.append(b)
    theme.SegButton.link(cells)
    row.addSpacing(10)
    row.addStretch(1)
    return row, grp


def slider_row(grid: QGridLayout, r: int, label: str, s: QSlider, fmt: Callable[[int], str]) -> QLabel:
    grid.addWidget(QLabel(label), r, 0)
    grid.addWidget(s, r, 1)
    val = QLabel(fmt(s.value()))
    val.setObjectName("dim")
    val.setMinimumWidth(56)
    val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
    s.valueChanged.connect(lambda v: val.setText(fmt(v)))
    grid.addWidget(val, r, 2)
    return val


def dims_text(w: int, h: int) -> str:
    return f"{w} × {h}"


PREVIEW = 2400      # longest side (px) of the copy that editors show; enough to zoom in on Retina


def tip(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("dim")
    return l


class _Subtitle:
    def __init__(self, win: AppWindow):
        self.win = win

    def setText(self, text: str) -> None:
        self.win.set_subtitle(text)


class ToolWindow(AppWindow):
    tool_name = ""

    def __init__(self, title: str, paths, notify: Notify, size=(820, 680)):
        super().__init__(title, size=size)
        self.paths = [Path(p) for p in (paths if isinstance(paths, (list, tuple)) else [paths])]
        self.path = self.paths[0]
        self.notify = notify
        self.submit = None   # set by the app: run work in the background with a spinner
        if len(self.paths) == 1:
            sub = f"{self.path.name}  ·  {human_size(file_size(self.path))}"
            self.setWindowFilePath(str(self.path))
        else:
            total = sum(file_size(p) for p in self.paths)
            sub = f"{len(self.paths)} files  ·  {human_size(total)}"
        self.subtitle = _Subtitle(self)       # title-bar subtitle; keeps the old `.setText()` API
        self.subtitle.setText(sub)
        QShortcut(QKeySequence(Qt.Key_Return), self, activated=self._enter)
        QShortcut(QKeySequence(Qt.Key_Enter), self, activated=self._enter)
        self.primary_btn: QPushButton | None = None

    def _enter(self):
        from PySide6.QtWidgets import QApplication
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit) and isinstance(fw.parent(), ImageView):
            fw.returnPressed.emit()   # Enter in an on-canvas text box finishes the text
            return
        if self.primary_btn is not None and self.primary_btn.isEnabled():
            self.primary_btn.click()

    def footer(self, primary_text: str, on_primary, on_reset=None, extra_buttons=()) -> QHBoxLayout:
        row = QHBoxLayout()
        if on_reset:
            reset = QPushButton("Reset")
            reset.clicked.connect(on_reset)
            row.addWidget(reset)
        for b in extra_buttons:
            row.addWidget(b)
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.close)
        row.addWidget(cancel)
        ok = QPushButton(primary_text)
        ok.setDefault(True)               # the accent-coloured default button
        ok.clicked.connect(on_primary)
        row.addWidget(ok)
        self.primary_btn = ok
        return row

    def run(self, fn: Callable[[], list], working: str, extra: str = ""):
        """Save in the background (window closes now) or, without the app, synchronously."""
        action = f"tool:{self.tool_name}"
        if self.submit is not None:
            self.submit(action, [str(p) for p in self.paths], fn, working, extra)
            self.close()
        else:
            outs = fn()
            self.notify(action, [str(p) for p in self.paths], outs, extra)
            self.close()


# ================================================================ CROP
class CropView(ImageView):
    """Selection in preview pixels; `kx, ky` turn them into pixels of the real file (each axis has
    its own factor, because a reduced preview is rounded to whole pixels)."""

    HANDLE = 9

    def __init__(self, image: QImage, full: tuple[int, int]):
        super().__init__(image)
        self.full = full
        self.ratio: float | None = None
        self.sel = QRectF(0, 0, image.width(), image.height())
        self._mode: str | None = None
        self._start = QPointF()
        self._orig = QRectF()
        self.setFocusPolicy(Qt.StrongFocus)

    @property
    def kx(self) -> float:
        return self.full[0] / self.image.width()

    @property
    def ky(self) -> float:
        return self.full[1] / self.image.height()

    def out_size(self) -> tuple[int, int]:
        return max(1, round(self.sel.width() * self.kx)), max(1, round(self.sel.height() * self.ky))

    def set_ratio(self, ratio: float | None):
        self.ratio = ratio
        if ratio:
            W, H = self.image.width(), self.image.height()
            w, h = W, W / ratio
            if h > H:
                h, w = H, H * ratio
            self.sel = QRectF((W - w) / 2, (H - h) / 2, w, h)
        self.update()
        self.changed.emit()

    def reset_sel(self):
        self.sel = QRectF(0, 0, self.image.width(), self.image.height())
        if self.ratio:
            self.set_ratio(self.ratio)
        self.update()
        self.changed.emit()

    def _hit(self, pos: QPointF) -> str | None:
        r = self.rect_to_widget(self.sel)
        h = self.HANDLE + 4
        near = lambda a, b: abs(a - b) <= h
        l, t, rt, b = near(pos.x(), r.left()), near(pos.y(), r.top()), near(pos.x(), r.right()), near(pos.y(), r.bottom())
        inside_x = r.left() - h <= pos.x() <= r.right() + h
        inside_y = r.top() - h <= pos.y() <= r.bottom() + h
        if t and l: return "tl"
        if b and rt: return "br"
        if t and rt: return "tr"
        if b and l: return "bl"
        if t and inside_x: return "t"
        if b and inside_x: return "b"
        if l and inside_y: return "l"
        if rt and inside_y: return "r"
        if r.contains(pos): return "move"
        return None

    CURSORS = {"tl": Qt.SizeFDiagCursor, "br": Qt.SizeFDiagCursor, "tr": Qt.SizeBDiagCursor,
               "bl": Qt.SizeBDiagCursor, "t": Qt.SizeVerCursor, "b": Qt.SizeVerCursor,
               "l": Qt.SizeHorCursor, "r": Qt.SizeHorCursor, "move": Qt.SizeAllCursor}

    def mousePressEvent(self, e):
        self._mode = self._hit(e.position())
        if self._mode is None and self.target_rect().contains(e.position()):
            self._mode = "new"
        self._start = self.clamp_image(self.to_image(e.position()))
        self._orig = QRectF(self.sel)

    def mouseDoubleClickEvent(self, e):
        self.reset_sel()

    def mouseMoveEvent(self, e):
        if not self._mode:
            m = self._hit(e.position())
            self.setCursor(self.CURSORS.get(m, Qt.CrossCursor))
            return
        p = self.clamp_image(self.to_image(e.position()))
        ratio = self.ratio
        if ratio is None and e.modifiers() & Qt.ShiftModifier and self._orig.height() > 0:
            ratio = 1.0 if self._mode == "new" else self._orig.width() / self._orig.height()
        if self._mode == "move":
            r = QRectF(self._orig)
            r.translate(p - self._start)
            r = self._inside(r)
        else:
            r = self._resized(p, ratio)
        if r.width() >= 4 and r.height() >= 4:
            self.sel = r
        self.update()
        self.changed.emit()

    def _inside(self, r: QRectF) -> QRectF:
        r.moveLeft(min(max(r.left(), 0), self.image.width() - r.width()))
        r.moveTop(min(max(r.top(), 0), self.image.height() - r.height()))
        return r

    def _resized(self, p: QPointF, ratio: float | None) -> QRectF:
        """The selection while a handle is dragged to `p`: the opposite side stays put, the
        proportions (if any) hold exactly, and nothing leaves the picture."""
        W, H, o, m = self.image.width(), self.image.height(), self._orig, self._mode
        if m == "new":
            anchor, corner = self._start, True
            left, up = p.x() < anchor.x(), p.y() < anchor.y()
        else:
            corner = len(m) == 2
            left, up = "l" in m, "t" in m
            anchor = QPointF(o.right() if left else o.left(), o.bottom() if up else o.top())
        dx, dy = p.x() - anchor.x(), p.y() - anchor.y()
        if not ratio:
            r = QRectF(o)
            if corner:
                return QRectF(anchor, p).normalized()
            if m in ("l", "r"):
                return QRectF(QPointF(anchor.x(), o.top()), QPointF(p.x(), o.bottom())).normalized()
            return QRectF(QPointF(o.left(), anchor.y()), QPointF(o.right(), p.y())).normalized()
        room_x = anchor.x() if left else W - anchor.x()
        room_y = anchor.y() if up else H - anchor.y()
        if corner:
            w = min(max(abs(dx), abs(dy) * ratio), room_x, room_y * ratio)
            h = w / ratio
            return QRectF(anchor.x() - w if left else anchor.x(), anchor.y() - h if up else anchor.y(), w, h)
        c = o.center()
        if m in ("l", "r"):
            w = min(max(0.0, -dx if left else dx), room_x, 2 * min(c.y(), H - c.y()) * ratio)
            h = w / ratio
            return QRectF(anchor.x() - w if left else anchor.x(), c.y() - h / 2, w, h)
        h = min(max(0.0, -dy if up else dy), room_y, 2 * min(c.x(), W - c.x()) / ratio)
        w = h * ratio
        return QRectF(c.x() - w / 2, anchor.y() - h if up else anchor.y(), w, h)

    def mouseReleaseEvent(self, e):
        self._mode = None

    def keyPressEvent(self, e):
        step = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, -1), Qt.Key_Down: (0, 1)}.get(e.key())
        if step is None:
            super().keyPressEvent(e)
            return
        n = 10 if e.modifiers() & Qt.ShiftModifier else 1      # real pixels
        self.sel = self._inside(self.sel.translated(step[0] * n / self.kx, step[1] * n / self.ky))
        self.update()
        self.changed.emit()

    def paint_overlay(self, p: QPainter, t: QRectF):
        r = self.rect_to_widget(self.sel)
        shade = QPainterPath()
        shade.addRect(t)
        hole = QPainterPath()
        hole.addRect(r)
        p.fillPath(shade.subtracted(hole), QColor(0, 0, 0, 150))
        if self._mode:            # rule of thirds only while adjusting: the picture stays clean
            p.setPen(QPen(QColor(255, 255, 255, 90), 1))
            for i in (1, 2):
                x = r.left() + r.width() * i / 3
                y = r.top() + r.height() * i / 3
                p.drawLine(QPointF(x, r.top()), QPointF(x, r.bottom()))
                p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(0, 0, 0, 90), 3))            # dark edge: visible on white pictures too
        p.drawRect(r)
        p.setPen(QPen(QColor(255, 255, 255, 240), 1.5))
        p.drawRect(r)
        c = r.center()
        for pt in (r.topLeft(), r.topRight(), r.bottomLeft(), r.bottomRight()):
            handle(p, pt)
        if min(r.width(), r.height()) > 60:
            for pt in (QPointF(c.x(), r.top()), QPointF(c.x(), r.bottom()), QPointF(r.left(), c.y()), QPointF(r.right(), c.y())):
                handle(p, pt, 4.5)
        if self._mode:            # the fields below show it otherwise
            pill(p, dims_text(*self.out_size()), QPointF(c.x(), r.bottom() - 24), QRectF(self.rect()))


class CropWindow(ToolWindow):
    tool_name = "Crop"
    RATIOS = [("Free", None), ("Original", "orig"), ("1:1", 1.0), ("4:3", 4 / 3), ("3:2", 1.5),
              ("16:9", 16 / 9), ("4:5", 0.8)]

    def __init__(self, path, notify):
        super().__init__("Crop Image", path, notify, size=(860, 740))
        self.base = open_preview(path, PREVIEW)
        self.full_size = image_size(path)
        self.rot = 0
        self.flipped = False
        self.view = CropView(qimage_from_pil(self.base), self.full_size)
        self.body.addWidget(self.view, 1)

        row, self.grp = toggle_row([n for n, _ in self.RATIOS])
        self.grp.idClicked.connect(self._ratio)
        self.swap = QPushButton("Portrait ⇄ Landscape")
        self.swap.setToolTip("Turn the chosen proportions on their side (4:3 → 3:4)")
        self.swap.clicked.connect(self._swap)
        self.swap.setEnabled(False)
        row.addWidget(self.swap)
        for txt, d in (("Rotate left", -90), ("Rotate right", 90)):
            b = QPushButton(txt)
            b.setToolTip("Rotate 90°")
            b.clicked.connect(lambda _=False, d=d: self._rotate(d))
            row.addSpacing(6)
            row.addWidget(b)
        self.body.addLayout(row)

        dims = QHBoxLayout()
        self.w = QSpinBox()
        self.h = QSpinBox()
        for s in (self.w, self.h):
            s.setRange(1, 100000)
            s.setFixedWidth(96)
        dims.addWidget(QLabel("W"))
        dims.addWidget(self.w)
        dims.addWidget(QLabel("H"))
        dims.addWidget(self.h)
        dims.addWidget(QLabel("px"))
        dims.addStretch(1)
        dims.addWidget(tip("Drag the handles · Shift keeps proportions · arrows nudge · pinch to zoom · double-click resets"))
        self.body.addLayout(dims)
        self.w.editingFinished.connect(lambda: self._from_spin("w"))
        self.h.editingFinished.connect(lambda: self._from_spin("h"))
        self.view.changed.connect(self._to_spin)
        self._to_spin()
        self.body.addLayout(self.footer("Crop", self.apply, self.reset))
        self.view.setFocus()

    def _current_ratio(self) -> float | None:
        r = self.RATIOS[self.grp.checkedId()][1]
        if r == "orig":
            r = self.view.full[0] / self.view.full[1]
        if r and self.flipped:
            r = 1 / r
        # proportions of the real file, expressed in preview pixels
        return r * self.view.ky / self.view.kx if r else None

    def _ratio(self, i):
        self.flipped = False
        self.swap.setEnabled(self.RATIOS[i][1] not in (None, 1.0))
        self.view.set_ratio(self._current_ratio())

    def _swap(self):
        self.flipped = not self.flipped
        self.view.set_ratio(self._current_ratio())

    def _show_rotated(self):
        img = self.base.rotate(-self.rot, expand=True) if self.rot else self.base
        self.view.full = self.full_size[::-1] if self.rot % 180 else self.full_size
        self.view.set_image(qimage_from_pil(img))
        self.view.ratio = self._current_ratio()
        self.view.reset_sel()

    def _rotate(self, d):
        self.rot = (self.rot + d) % 360
        self._show_rotated()

    def _to_spin(self):
        for box, v in zip((self.w, self.h), self.view.out_size()):
            box.blockSignals(True)
            box.setValue(v)
            box.blockSignals(False)

    def _from_spin(self, which):
        v = self.view
        W, H = v.image.width(), v.image.height()
        w, h = self.w.value() / v.kx, self.h.value() / v.ky
        if (self.w.value(), self.h.value()) == v.out_size():
            return
        if v.ratio:
            if which == "w":
                h = w / v.ratio
            else:
                w = h * v.ratio
            k = min(1.0, W / w, H / h)
            w, h = w * k, h * k
        w, h = min(w, W), min(h, H)
        c = v.sel.center()
        v.sel = v._inside(QRectF(c.x() - w / 2, c.y() - h / 2, w, h))
        v.update()
        self._to_spin()

    def reset(self):
        self.grp.button(0).setChecked(True)
        self.flipped = False
        self.swap.setEnabled(False)
        self.rot = 0
        self._show_rotated()

    def crop_box(self) -> tuple[int, int, int, int]:
        """The selection in pixels of the real (rotated) file."""
        v = self.view
        fw, fh = v.full
        w, h = v.out_size()
        w, h = min(w, fw), min(h, fh)
        r = self.RATIOS[self.grp.checkedId()][1]
        if r and r != "orig":           # exact proportions (no 1600×1599)
            r = 1 / r if self.flipped else r
            if round(w / r) <= fh:
                h = max(1, round(w / r))
            else:
                w = max(1, round(h * r))
        x0 = min(max(0, round(v.sel.left() * v.kx)), fw - w)
        y0 = min(max(0, round(v.sel.top() * v.ky)), fh - h)
        return x0, y0, x0 + w, y0 + h

    def apply(self):
        box, rot, path = self.crop_box(), self.rot, self.path

        def work():
            im = open_image(path)
            if rot:
                im = im.rotate(-rot, expand=True)
            return [imaging.save_like(im.crop(box), path, "Cropped")]
        extra = f"rotated {rot}°" if rot else ""
        self.run(work, "Cropping…", extra)


# ================================================================ ADD BG
PRESETS = [
    ("Sunset", ["#ffb36b", "#ff5f6d", "#a24bff"]),
    ("Prism", ["#ff6b9d", "#ffb36b", "#ffe66b", "#7dffb0", "#6bd5ff", "#8a7bff"]),
    ("Peach", ["#ffd6a5", "#ff9a8b"]),
    ("Aurora", ["#00d2ff", "#7a5cff", "#ff5fd2"]),
    ("Mint", ["#a8ffce", "#3ad6c6"]),
    ("Ocean", ["#43cbff", "#2058d6"]),
    ("Dusk", ["#2b1055", "#d53a9d"]),
    ("Lemon", ["#fff59d", "#ffb74d"]),
    ("Night", ["#0f2027", "#2c5364"]),
    ("Rose", ["#ffdde1", "#ee9ca7"]),
]
SOLIDS = ["#ffffff", "#f2f2f7", "#d1d1d6", "#8e8e93", "#1c1c1e", "#000000", "#ff3b30",
          "#ff9500", "#ffcc00", "#34c759", "#00c7be", "#007aff", "#5856d6", "#af52de"]


class AddBgWindow(ToolWindow):
    tool_name = "Add BG"
    ASPECTS = ["Auto", "1:1", "4:3", "16:9", "9:16", "4:5"]

    def __init__(self, path, notify):
        super().__init__("Add BG", path, notify, size=(900, 800))
        self.src = open_preview(path, 1600)
        self.full_size = image_size(path)
        self.colors = PRESETS[0][1]

        self.preview = LivePreview()
        self.body.addWidget(self.preview, 1)
        self.out_label = QLabel()
        self.out_label.setObjectName("dim")
        self.out_label.setAlignment(Qt.AlignCenter)
        self.body.addWidget(self.out_label)

        self.body.addWidget(section("Background"))
        sw = QGridLayout()
        sw.setSpacing(6)
        self.sw_grp = QButtonGroup(self)
        items = [("g", c) for _, c in PRESETS] + [("s", [c]) for c in SOLIDS]
        for i, (_, cols) in enumerate(items):
            b = theme.Swatch(cols)
            b.setChecked(i == 0)
            b.setToolTip(PRESETS[i][0] if i < len(PRESETS) else cols[0])
            b.clicked.connect(lambda _=False, c=cols: self._pick(c))
            self.sw_grp.addButton(b, i)
            sw.addWidget(b, i // 13, i % 13)
        custom = theme.Swatch(plus=True)
        custom.setToolTip("Custom colour")
        custom.clicked.connect(self._custom)
        sw.addWidget(custom, len(items) // 13, len(items) % 13)
        sw.setColumnStretch(13, 1)
        self.body.addLayout(sw)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.pad = slider(0, 40, 12)
        self.rad = slider(0, 120, 24)
        self.sha = slider(0, 100, 50)
        self.ang = slider(0, 360, 135)
        slider_row(grid, 0, "Padding", self.pad, lambda v: f"{v}%")
        slider_row(grid, 1, "Corners", self.rad, lambda v: f"{v} px")
        slider_row(grid, 2, "Shadow", self.sha, lambda v: f"{v}%")
        slider_row(grid, 3, "Angle", self.ang, lambda v: f"{v}°")
        self.body.addLayout(grid)

        self.body.addWidget(section("Size"))
        row, self.asp = toggle_row(self.ASPECTS)
        self.body.addLayout(row)

        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setToolTip("Copy the result to the clipboard")
        self.copy_btn.clicked.connect(self.copy)
        self.body.addLayout(self.footer("Save with Background", self.save, self.reset, [self.copy_btn]))

        self.worker = LatestWorker(self)
        self.worker.result.connect(self._show)
        self._settle = QTimer(self, singleShot=True, interval=140, timeout=lambda: self.render(False))
        for s_ in (self.pad, self.rad, self.sha, self.ang):
            s_.valueChanged.connect(self._moved)
        self.asp.idClicked.connect(lambda _: self.render(False))

    def _pick(self, cols):
        self.colors = cols
        self.ang.setEnabled(len(cols) > 1)        # one colour has no direction
        self.render(False)

    def _custom(self):
        c = QColorDialog.getColor(QColor(self.colors[0]), self, "Background colour")
        if c.isValid():
            b = self.sw_grp.checkedButton()
            if b:
                self.sw_grp.setExclusive(False)
                b.setChecked(False)
                self.sw_grp.setExclusive(True)
            self._pick([c.name()])

    def _params(self, scale: float) -> imaging.Background:
        return imaging.Background(colors=self.colors, angle=self.ang.value(),
                                  padding=self.pad.value() / 100,
                                  radius=int(self.rad.value() * scale),
                                  shadow=self.sha.value() / 100,
                                  aspect=self.ASPECTS[self.asp.checkedId()])

    def _full_scale(self) -> float:
        return max(1.0, max(self.full_size) / 1000)

    def _moved(self, _=None):
        self.render(True)          # quick low-res draft now ...
        self._settle.start()       # ... sharp one when the slider rests

    def render(self, draft: bool = False):
        tw, th = self.preview.target_px()
        src, full, fscale = self.src, self.full_size, self._full_scale()
        vals = dict(colors=list(self.colors), angle=self.ang.value(), padding=self.pad.value() / 100,
                    shadow=self.sha.value() / 100, aspect=self.ASPECTS[self.asp.checkedId()])
        rad = self.rad.value()

        def job():
            long_side = max(src.size)
            s = min(1.0, max(tw, th) / long_side)
            if draft:
                s = min(s, 640 / long_side)
            small = src if s >= 1 else src.resize((max(1, round(src.width * s)), max(1, round(src.height * s))),
                                                  Image.BILINEAR if draft else Image.LANCZOS)
            k = max(small.size) / max(full)
            out = imaging.add_background(small, imaging.Background(radius=int(rad * k * fscale), **vals))
            size = imaging.background_size(full, imaging.Background(**vals))
            return qimage_from_pil(out), f"Output  {dims_text(*size)} px  ·  PNG"
        self.worker.submit(job)

    def _show(self, _token, res):
        img, label = res
        self.preview.set_image(img)
        self.out_label.setText(label)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_settle"):
            self._settle.start()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, lambda: self.render(False))

    def closeEvent(self, e):
        self.worker.close()
        super().closeEvent(e)

    def reset(self):
        self.pad.setValue(12); self.rad.setValue(24); self.sha.setValue(50); self.ang.setValue(135)
        self.asp.button(0).setChecked(True)
        self.sw_grp.button(0).setChecked(True)
        self._pick(PRESETS[0][1])

    def _compose_full(self) -> Image.Image:
        return imaging.add_background(open_image(self.path), self._params(self._full_scale()))

    def copy(self):
        QGuiApplication.clipboard().setImage(qimage_from_pil(self._compose_full()))
        self.copy_btn.setText("Copied ✓")
        QTimer.singleShot(1400, lambda: self.copy_btn.setText("Copy"))

    def save(self):
        params, path = self._params(self._full_scale()), self.path

        def work():
            out_im = imaging.add_background(open_image(path), params)
            out = sibling(path, "With Background", ".png")
            from .convert import save_image
            save_image(out_im, out, "PNG")
            return [out]
        self.run(work, "Adding background…")


# ================================================================ ANNOTATE
class Shape:
    def __init__(self, kind, color, width, pts=None, text=""):
        self.kind, self.color, self.width = kind, QColor(color), width
        self.pts: list[QPointF] = pts or []
        self.text = text

    def copy(self) -> "Shape":
        return Shape(self.kind, self.color, self.width, [QPointF(q) for q in self.pts], self.text)


def text_font(s: Shape, scale: float) -> QFont:
    f = QFont(ui_family(False))
    f.setPixelSize(max(1, round(s.width * 5 * scale)))
    f.setBold(True)
    return f


def draw_shape(p: QPainter, s: Shape, map_pt, scale: float):
    pts = [map_pt(q) for q in s.pts]
    w = s.width * scale
    col = QColor(s.color)
    if s.kind == "Highlight":
        col.setAlpha(110)
        w *= 4
    pen = QPen(col, w, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.NoBrush)
    if s.kind in ("Pen", "Highlight") and len(pts) > 1:
        path = QPainterPath(pts[0])
        for q in pts[1:]:
            path.lineTo(q)
        p.drawPath(path)
    elif s.kind == "Arrow" and len(pts) == 2:
        a, b = pts
        ang = math.atan2(b.y() - a.y(), b.x() - a.x())
        head = w * 4.2
        base = QPointF(b.x() - head * 0.8 * math.cos(ang), b.y() - head * 0.8 * math.sin(ang))
        p.drawLine(a, base)
        left = QPointF(b.x() - head * math.cos(ang - 0.42), b.y() - head * math.sin(ang - 0.42))
        right = QPointF(b.x() - head * math.cos(ang + 0.42), b.y() - head * math.sin(ang + 0.42))
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawPolygon(QPolygonF([b, left, right]))
    elif s.kind == "Rect" and len(pts) == 2:
        p.drawRoundedRect(QRectF(pts[0], pts[1]).normalized(), w, w)
    elif s.kind == "Ellipse" and len(pts) == 2:
        p.drawEllipse(QRectF(pts[0], pts[1]).normalized())
    elif s.kind == "Text" and pts:
        f = text_font(s, scale)
        # outline for legibility on any background
        outline = QPainterPath()
        outline.addText(pts[0], f, s.text)
        lum = col.red() * 0.3 + col.green() * 0.59 + col.blue() * 0.11
        p.setPen(QPen(QColor(0, 0, 0, 160) if lum > 128 else QColor(255, 255, 255, 190), w * 0.6))
        p.drawPath(outline)
        p.fillPath(outline, col)
    elif s.kind == "Step" and pts:
        r = s.width * 3.2 * scale
        c = pts[0]
        p.setPen(QPen(QColor(255, 255, 255), r * 0.12))
        p.setBrush(col)
        p.drawEllipse(c, r, r)
        f = QFont(ui_family(False))
        f.setPixelSize(max(1, round(r * 1.15)))
        f.setBold(True)
        p.setFont(f)
        lum = col.red() * 0.3 + col.green() * 0.59 + col.blue() * 0.11
        p.setPen(QColor(20, 20, 20) if lum > 170 else QColor(255, 255, 255))
        p.drawText(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r), Qt.AlignCenter, s.text)


class AnnotateView(ImageView):
    """Draw with the chosen tool; with "Move", click something already drawn to drag it, pull its
    end points, recolour it, delete it, or double-click a text to change it."""

    def __init__(self, image: QImage, owner: "AnnotateWindow"):
        super().__init__(image)
        self.owner = owner
        self.shapes: list[Shape] = []
        self.sel: Shape | None = None
        self.cur: Shape | None = None
        self.editor: QLineEdit | None = None
        self._undo: list[list[Shape]] = []
        self._redo: list[list[Shape]] = []
        self._drag: tuple | None = None        # (what, index, start point, original points)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)

    # ---- history: whole states, so moves, deletions and recolouring undo too
    def checkpoint(self):
        self._undo.append([s.copy() for s in self.shapes])
        del self._undo[:-100]
        self._redo.clear()

    def _swap_state(self, src: list, dst: list):
        self._commit_text()
        if src:
            dst.append([s.copy() for s in self.shapes])
            self.shapes = src.pop()
            self.sel = None
            self.update()

    def undo(self):
        self._swap_state(self._undo, self._redo)

    def redo(self):
        self._swap_state(self._redo, self._undo)

    def next_step(self) -> int:
        return max((int(s.text) for s in self.shapes if s.kind == "Step"), default=0) + 1

    # ---- text
    def _open_editor(self, pt: QPointF, color, width: float, text: str = "", old: Shape | None = None):
        ed = QLineEdit(text, self)
        ed.setPlaceholderText("Type, then Enter")
        w = self.to_widget(pt)
        ed.resize(240, 28)
        ed.move(int(min(max(0, w.x() - 4), max(0, self.width() - 240))), int(min(max(0, w.y() - 21), self.height() - 28)))
        ed.show()
        ed.setFocus()
        ed.selectAll()
        ed.returnPressed.connect(self._commit_text)
        self.editor, self._pending = ed, (pt, color, width, old)

    def _commit_text(self):
        ed = self.editor
        if ed is None:
            return
        self.editor = None
        text, (pt, color, width, old) = ed.text().strip(), self._pending
        ed.deleteLater()
        if old is not None and old in self.shapes:
            if text != old.text:
                self.checkpoint()
                if text:
                    old.text = text
                else:
                    self.shapes.remove(old)
        elif text:
            self.add(Shape("Text", color, width, [pt], text))
        self.update()

    def add(self, s: Shape):
        self.checkpoint()
        self.shapes.append(s)
        self.update()

    def delete_selected(self):
        if self.sel in self.shapes:
            self.checkpoint()
            self.shapes.remove(self.sel)
            self.sel = None
            self.update()

    def restyle_selected(self, color=None, width: float | None = None, record=True):
        if self.sel is None:
            return
        if record:
            self.checkpoint()
        if color is not None:
            self.sel.color = QColor(color)
        if width is not None:
            self.sel.width = width
        self.update()

    # ---- picking
    def _bounds(self, s: Shape) -> QRectF:
        """What the shape covers on the widget."""
        k = self.scale()
        pts = [self.to_widget(q) for q in s.pts]
        if s.kind == "Text":
            f = text_font(s, k)
            fm = QFontMetricsF(f)
            return QRectF(pts[0].x(), pts[0].y() - fm.ascent(), fm.horizontalAdvance(s.text), fm.height())
        r = QPolygonF(pts).boundingRect()
        pad = s.width * 3.2 * k + 2 if s.kind == "Step" else s.width * k * (2 if s.kind == "Highlight" else .5) + 3
        return r.adjusted(-pad, -pad, pad, pad)

    def _pick(self, pos: QPointF) -> Shape | None:
        k = self.scale()
        for s in reversed(self.shapes):
            if not self._bounds(s).adjusted(-4, -4, 4, 4).contains(pos):
                continue
            if s.kind in ("Text", "Step", "Rect", "Ellipse"):
                return s
            pts = [self.to_widget(q) for q in s.pts]
            reach = max(8.0, s.width * k * (2 if s.kind == "Highlight" else .5) + 5)
            if any(_seg_dist(pos, a, b) <= reach for a, b in zip(pts, pts[1:])):
                return s
        return None

    def _grip(self, pos: QPointF) -> int | None:
        if self.sel is None or self.sel.kind not in ("Arrow", "Rect", "Ellipse"):
            return None
        for i, q in enumerate(self.sel.pts):
            d = self.to_widget(q) - pos
            if math.hypot(d.x(), d.y()) <= 11:
                return i
        return None

    # ---- mouse / keyboard
    @staticmethod
    def _constrain(kind: str, a: QPointF, p: QPointF) -> QPointF:
        """Shift: squares, circles, and lines in 45° steps."""
        dx, dy = p.x() - a.x(), p.y() - a.y()
        if kind == "Arrow":
            n, ang = math.hypot(dx, dy), round(math.atan2(dy, dx) / (math.pi / 4)) * math.pi / 4
            return QPointF(a.x() + n * math.cos(ang), a.y() + n * math.sin(ang))
        n = max(abs(dx), abs(dy))
        return QPointF(a.x() + math.copysign(n, dx), a.y() + math.copysign(n, dy))

    def mousePressEvent(self, e):
        self._commit_text()
        self.setFocus()
        if e.button() != Qt.LeftButton:
            return
        o, pos = self.owner, e.position()
        p = self.to_image(pos)
        if o.tool == "Move":
            g = self._grip(pos)
            if g is None:
                self.sel = self._pick(pos)
                if self.sel is not None:
                    o.show_style(self.sel)
            if self.sel is not None:
                self._drag = (g, p, [QPointF(q) for q in self.sel.pts], [s.copy() for s in self.shapes])
            self.update()
            return
        if not self.target_rect().contains(pos):
            return
        width = o.stroke.value() / self.base_scale()
        if o.tool == "Text":
            self._open_editor(p, o.color, width)
        elif o.tool == "Step":
            self.add(Shape("Step", o.color, width, [p], str(self.next_step())))
        else:
            self.cur = Shape(o.tool, o.color, width, [p, p] if o.tool not in ("Pen", "Highlight") else [p])

    def base_scale(self) -> float:
        """Points per picture pixel at "fit": stroke width must not depend on the zoom."""
        return (self.scale() or 1) / self.zoom

    def mouseMoveEvent(self, e):
        pos, shift = e.position(), bool(e.modifiers() & Qt.ShiftModifier)
        p = self.clamp_image(self.to_image(pos))
        if self.cur:
            if self.cur.kind in ("Pen", "Highlight"):
                self.cur.pts.append(p)
            else:
                self.cur.pts[1] = self._constrain(self.cur.kind, self.cur.pts[0], p) if shift else p
        elif self._drag and self.sel is not None:
            g, start, pts, _ = self._drag
            if g is None:
                d = self.to_image(pos) - start
                self.sel.pts = [q + d for q in pts]
            else:
                self.sel.pts[g] = self._constrain(self.sel.kind, pts[1 - g], p) if shift else p
        else:
            if self.owner.tool == "Move":
                self.setCursor(Qt.PointingHandCursor if self._grip(pos) is not None
                               else Qt.SizeAllCursor if self._pick(pos) else Qt.ArrowCursor)
            return
        self.update()

    def mouseReleaseEvent(self, e):
        if self.cur:
            s, self.cur = self.cur, None
            r = QPolygonF([self.to_widget(q) for q in s.pts]).boundingRect()
            if s.kind in ("Pen", "Highlight") or max(r.width(), r.height()) > 4:    # not a stray click
                if len(s.pts) == 1:
                    s.pts.append(s.pts[0] + QPointF(0.01, 0))      # a dot
                self.add(s)
            self.update()
        elif self._drag:
            _, _, pts, before = self._drag
            if self.sel is not None and self.sel.pts != pts:
                self._undo.append(before)
                self._redo.clear()
            self._drag = None

    def mouseDoubleClickEvent(self, e):
        s = self._pick(e.position())
        if self.owner.tool == "Move" and s is not None and s.kind == "Text":
            self._drag = None
            self._open_editor(s.pts[0], s.color, s.width, s.text, s)
        else:
            self.mousePressEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace) and self.sel is not None:
            self.delete_selected()
        elif e.key() == Qt.Key_Escape and (self.editor is not None or self.sel is not None):
            if self.editor is not None:
                self.editor.deleteLater()
                self.editor = None
            self.sel = None
            self.update()
        else:
            super().keyPressEvent(e)

    def paint_overlay(self, p, t):
        s = self.scale()
        p.save()
        p.setClipRect(t)              # what sticks out of the picture is not saved either
        for sh in self.shapes + ([self.cur] if self.cur else []):
            draw_shape(p, sh, self.to_widget, s)
        p.restore()
        if self.sel in self.shapes and self.owner.tool == "Move":
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(theme.accent(), 1.2, Qt.DashLine))
            p.drawRoundedRect(self._bounds(self.sel), 4, 4)
            if self.sel.kind in ("Arrow", "Rect", "Ellipse"):
                for q in self.sel.pts:
                    handle(p, self.to_widget(q))


def _seg_dist(p: QPointF, a: QPointF, b: QPointF) -> float:
    dx, dy = b.x() - a.x(), b.y() - a.y()
    n = dx * dx + dy * dy
    k = 0.0 if n == 0 else min(1.0, max(0.0, ((p.x() - a.x()) * dx + (p.y() - a.y()) * dy) / n))
    return math.hypot(p.x() - a.x() - k * dx, p.y() - a.y() - k * dy)


class AnnotateWindow(ToolWindow):
    tool_name = "Annotate"
    TOOLS = ["Move", "Arrow", "Rect", "Ellipse", "Pen", "Highlight", "Text", "Step"]
    COLORS = ["#ff3b30", "#ff9500", "#ffcc00", "#34c759", "#007aff", "#af52de", "#ffffff", "#000000"]

    def __init__(self, path, notify):
        super().__init__("Annotate", path, notify, size=(900, 740))
        self.tool, self.color = "Arrow", self.COLORS[0]
        self.view = AnnotateView(qimage_from_pil(open_preview(path, PREVIEW)), self)
        self.body.addWidget(self.view, 1)

        row, self.tgrp = toggle_row(["Move", "Arrow", "Box", "Circle", "Pen", "Marker", "Text", "Step"], 1)
        self.tgrp.idClicked.connect(self._tool)
        for text, fn in (("Delete", self.view.delete_selected), ("Undo", self.view.undo), ("Redo", self.view.redo)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            row.addSpacing(6)
            row.addWidget(b)
            if text == "Delete":
                self.del_btn = b
                b.setVisible(False)
        QShortcut(QKeySequence.Undo, self, activated=self.view.undo)
        QShortcut(QKeySequence.Redo, self, activated=self.view.redo)
        QShortcut(QKeySequence("Ctrl+Y"), self, activated=self.view.redo)
        self.body.addLayout(row)

        crow = QHBoxLayout()
        crow.setSpacing(6)
        self.cgrp = QButtonGroup(self)
        for i, c in enumerate(self.COLORS):
            b = theme.Swatch([c])
            b.setChecked(i == 0)
            b.clicked.connect(lambda _=False, c=c: self._color(c))
            self.cgrp.addButton(b, i)
            crow.addWidget(b)
        crow.addSpacing(16)
        crow.addWidget(QLabel("Size"))
        self.stroke = slider(1, 20, 4)
        self.stroke.setFixedWidth(160)
        self.stroke.sliderPressed.connect(lambda: self.view.sel is not None and self.view.checkpoint())
        self.stroke.valueChanged.connect(
            lambda v: self.view.restyle_selected(width=v / self.view.base_scale(), record=False))
        crow.addWidget(self.stroke)
        crow.addStretch(1)
        self.hint = tip("")
        crow.addWidget(self.hint)
        self.body.addLayout(crow)
        self.body.addLayout(self.footer("Save", self.save))
        self._tool(1)

    def _tool(self, i):
        self.view._commit_text()
        self.tool = self.TOOLS[i]
        moving = self.tool == "Move"
        self.del_btn.setVisible(moving)
        if not moving:
            self.view.sel = None
        self.view.setCursor(Qt.ArrowCursor if moving else Qt.IBeamCursor if self.tool == "Text" else Qt.CrossCursor)
        self.hint.setText({"Move": "Drag to move · ⌫ deletes · double-click edits text",
                           "Text": "Click where the text should go", "Step": "Click to place the next number",
                           "Arrow": "Drag from tail to tip · Shift: straight", "Rect": "Drag · Shift: square",
                           "Ellipse": "Drag · Shift: circle"}.get(self.tool, "Draw freely"))
        self.view.update()

    def _color(self, c):
        self.color = c
        self.view.restyle_selected(color=c)

    def show_style(self, s: Shape):
        """Selecting a shape shows its colour and size in the controls."""
        name = s.color.name()
        if name in self.COLORS:
            self.color = name
            self.cgrp.button(self.COLORS.index(name)).setChecked(True)
        self.stroke.blockSignals(True)
        self.stroke.setValue(round(s.width * self.view.base_scale()))
        self.stroke.blockSignals(False)

    def save(self):
        self.view._commit_text()
        shapes = [s.copy() for s in self.view.shapes]
        if not shapes:
            self.close()
            return
        path, pw, ph = self.path, self.view.image.width(), self.view.image.height()
        counts: dict[str, int] = {}
        for s in shapes:
            counts[s.kind] = counts.get(s.kind, 0) + 1
        names = {"Arrow": "arrow", "Rect": "box", "Ellipse": "circle", "Pen": "stroke", "Highlight": "highlight",
                 "Text": "label", "Step": "step"}
        extra = ", ".join(f"{n} {names[t]}{'s' if n > 1 else ''}" for t, n in counts.items())

        def work():
            img = qimage_from_pil(open_image(path))
            kx, ky = img.width() / pw, img.height() / ph
            p = QPainter(img)
            p.setRenderHint(QPainter.Antialiasing)
            p.setRenderHint(QPainter.TextAntialiasing)
            for sh in shapes:
                draw_shape(p, sh, lambda q: QPointF(q.x() * kx, q.y() * ky), kx)
            p.end()
            return [imaging.save_like(pil_from_qimage(img), path, "Annotated")]
        self.run(work, "Saving annotations…", extra)


# ================================================================ REDACT
class RedactView(ImageView):
    """Drag over something to hide it. Areas stay adjustable: click one to move it, pull its
    corners, or delete it."""

    def __init__(self, image: QImage, owner: "RedactWindow"):
        super().__init__(image)
        self.owner = owner
        self.rects: list[QRectF] = []
        self.sel: int | None = None
        self._undo: list[list[QRectF]] = []
        self._redo: list[list[QRectF]] = []
        self._drag: tuple | None = None       # (mode, start point, original rect, state before)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.CrossCursor)

    def _state(self) -> list[QRectF]:
        return [QRectF(r) for r in self.rects]

    def _swap_state(self, src, dst):
        if src:
            dst.append(self._state())
            self.rects = src.pop()
            self.sel = None
            self.owner.refresh()
            self.update()

    def undo(self):
        self._swap_state(self._undo, self._redo)

    def redo(self):
        self._swap_state(self._redo, self._undo)

    def _remember(self, state):
        self._undo.append(state)
        self._redo.clear()

    def delete_selected(self):
        if self.sel is not None:
            self._remember(self._state())
            self.rects.pop(self.sel)
            self.sel = None
            self.owner.refresh()
            self.update()

    def _corner(self, pos: QPointF) -> str | None:
        if self.sel is None:
            return None
        r = self.rect_to_widget(self.rects[self.sel])
        for k, q in (("br", r.bottomRight()), ("tl", r.topLeft()), ("tr", r.topRight()), ("bl", r.bottomLeft())):
            if math.hypot(q.x() - pos.x(), q.y() - pos.y()) <= 11:
                return k
        return None

    def _at(self, p: QPointF) -> int | None:
        return next((i for i in range(len(self.rects) - 1, -1, -1) if self.rects[i].contains(p)), None)

    def mousePressEvent(self, e):
        self.setFocus()
        if e.button() != Qt.LeftButton:
            return
        p, before = self.clamp_image(self.to_image(e.position())), self._state()
        k = self._corner(e.position())
        if k:
            r = self.rects[self.sel]
            fixed = {"br": r.topLeft(), "tl": r.bottomRight(), "tr": r.bottomLeft(), "bl": r.topRight()}[k]
            self._drag = ("size", fixed, QRectF(r), before)
        elif (i := self._at(self.to_image(e.position()))) is not None:
            self.sel = i
            self._drag = ("move", p, QRectF(self.rects[i]), before)
        elif self.target_rect().contains(e.position()):
            self.rects.append(QRectF(p, p))
            self.sel = len(self.rects) - 1
            self._drag = ("size", p, QRectF(p, p), before)
        else:
            self.sel = None
        self.update()

    def mouseMoveEvent(self, e):
        if self._drag is None:
            k = self._corner(e.position())
            self.setCursor((Qt.SizeFDiagCursor if k in ("br", "tl") else Qt.SizeBDiagCursor) if k
                           else Qt.SizeAllCursor if self._at(self.to_image(e.position())) is not None else Qt.CrossCursor)
            return
        mode, a, r0, _ = self._drag
        p = self.clamp_image(self.to_image(e.position()))
        if mode == "size":
            r = QRectF(a, p).normalized()
        else:
            r = r0.translated(p - a)
            r.moveLeft(min(max(r.left(), 0), self.image.width() - r.width()))
            r.moveTop(min(max(r.top(), 0), self.image.height() - r.height()))
        self.rects[self.sel] = r
        self.owner.refresh()
        self.update()

    def mouseReleaseEvent(self, e):
        if self._drag is None:
            return
        _, _, _, before = self._drag
        self._drag = None
        r = self.rects[self.sel]
        if r.width() * self.scale() < 4 or r.height() * self.scale() < 4:       # a stray click
            self.rects, self.sel = before, None
        elif self.rects != before:
            self._remember(before)
        self.owner.refresh()
        self.update()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Delete, Qt.Key_Backspace):
            self.delete_selected()
        elif e.key() == Qt.Key_Escape and self.sel is not None:
            self.sel = None
            self.update()
        else:
            super().keyPressEvent(e)

    def paint_overlay(self, p, t):
        for i, r in enumerate(self.rects):
            w = self.rect_to_widget(r)
            on = i == self.sel
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(theme.accent() if on else QColor(255, 255, 255, 120), 1.5 if on else 1))
            p.drawRect(w)
            if on:
                for q in (w.topLeft(), w.topRight(), w.bottomLeft(), w.bottomRight()):
                    handle(p, q)


class RedactWindow(ToolWindow):
    tool_name = "Redact"
    MODES = ["Black box", "Pixelate", "Blur"]

    def __init__(self, path, notify):
        super().__init__("Redact", path, notify, size=(860, 740))
        self.base = open_preview(path, PREVIEW)
        fw, fh = image_size(path)
        self.kx, self.ky = fw / self.base.width, fh / self.base.height
        self.view = RedactView(qimage_from_pil(self.base), self)
        self.body.addWidget(self.view, 1)
        row, self.mode = toggle_row(self.MODES)
        self.mode.idClicked.connect(lambda _: self.refresh())
        for text, fn in (("Delete", self.view.delete_selected), ("Undo", self.view.undo), ("Redo", self.view.redo)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            row.addSpacing(6)
            row.addWidget(b)
        QShortcut(QKeySequence.Undo, self, activated=self.view.undo)
        QShortcut(QKeySequence.Redo, self, activated=self.view.redo)
        self.body.addLayout(row)
        self.body.addWidget(tip("Drag over what you want hidden, then move or resize the area if needed. "
                                "In the saved copy it can’t be undone."))
        self.body.addLayout(self.footer("Save", self.save))
        self.worker = LatestWorker(self)
        self.worker.result.connect(lambda _t, img: self.view.set_image(img))

    def _mode(self):
        return ["black", "pixelate", "blur"][self.mode.checkedId()]

    def _boxes(self, kx: float, ky: float):
        """Areas in pixels, rounded outwards: nothing at the edge of an area may stay readable."""
        return [(math.floor(r.left() * kx), math.floor(r.top() * ky), math.ceil(r.right() * kx), math.ceil(r.bottom() * ky))
                for r in self.view.rects if r.width() > 0 and r.height() > 0]

    def refresh(self):
        base, boxes, mode, scale = self.base, self._boxes(1.0, 1.0), self._mode(), 1 / self.kx
        self.worker.submit(lambda: qimage_from_pil(imaging.redact(base, boxes, mode, scale)))
        n = len(self.view.rects)
        self.subtitle.setText(f"{self.path.name}  ·  {n} area{'s' if n != 1 else ''} hidden" if n else self.path.name)

    def closeEvent(self, e):
        self.worker.close()
        super().closeEvent(e)

    def save(self):
        boxes, mode, path = self._boxes(self.kx, self.ky), self._mode(), self.path
        if not boxes:
            self.close()
            return
        label = {"black": "black boxes", "pixelate": "pixelated", "blur": "blurred"}[mode]

        def work():
            return [imaging.save_like(imaging.redact(open_image(path), boxes, mode), path, "Redacted")]
        self.run(work, "Redacting…", f"{len(boxes)} area{'s' if len(boxes) != 1 else ''} {label}")


# ================================================================ EDIT
class EditWindow(ToolWindow):
    """Light / colour / rotate. The preview follows the sliders continuously: every change is
    handed to a worker thread that only ever works on the newest request (see jobs.py), first as
    a quick low-resolution draft, then, once the slider rests, as a sharp full-resolution frame
    sized to the pixels the preview really has."""

    tool_name = "Edit"

    def __init__(self, path, notify):
        super().__init__("Edit", path, notify, size=(920, 820))
        self.src = open_preview(path, 2000)           # decoded once; every frame resamples from it
        self.full_size = image_size(path)
        self.adj = imaging.Adjust()
        self.comparing = False
        self._bases: dict[tuple[int, int, bool], Image.Image] = {}   # resized sources (worker thread only)

        self.preview = LivePreview()
        self.body.addWidget(self.preview, 1)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        self.sl = {
            "brightness": slider(-100, 100, 0), "contrast": slider(-100, 100, 0),
            "saturation": slider(-100, 100, 0), "warmth": slider(-100, 100, 0),
            "sharpness": slider(-100, 100, 0),
        }
        for i, (k, s_) in enumerate(self.sl.items()):
            slider_row(grid, i, k.capitalize(), s_, lambda v: f"{v:+d}")
            s_.valueChanged.connect(self._moved)
        self.size_sl = slider(5, 100, 100)
        slider_row(grid, len(self.sl), "Size", self.size_sl, lambda v: f"{v}%")
        self.size_sl.valueChanged.connect(self._size_label)
        self.dim_label = QLabel()
        self.dim_label.setObjectName("dim")
        grid.addWidget(self.dim_label, len(self.sl) + 1, 1)
        self.body.addLayout(grid)

        row = QHBoxLayout()
        auto = QPushButton("Auto")
        auto.setToolTip("Automatic light and colour")
        auto.clicked.connect(self.auto)
        row.addWidget(auto)
        for text, fn in (("Rotate left", lambda: self._rot(-90)), ("Rotate right", lambda: self._rot(90)),
                         ("Flip horizontal", lambda: self._flip("h")), ("Flip vertical", lambda: self._flip("v"))):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        self.gray = QCheckBox("Black && white")
        self.gray.toggled.connect(lambda _: self.render(False))
        row.addSpacing(6)
        row.addWidget(self.gray)
        row.addStretch(1)
        self.preview.held.connect(self._compare)
        self.preview.setToolTip("Hold the mouse button to see the original")
        row.addWidget(tip("Hold the picture to see the original"))
        self.body.addLayout(row)
        self.body.addLayout(self.footer("Save", self.save, self.reset))

        self.worker = LatestWorker(self)
        self.worker.result.connect(self._show)
        self._settle = QTimer(self, singleShot=True, interval=140, timeout=lambda: self.render(False))
        self._size_label()

    # ---- live preview
    def _moved(self, _=None):
        self.render(True)         # quick low-res draft right away (follows the slider) ...
        self._settle.start()      # ... and the sharp frame once it rests

    def render(self, draft: bool = False):
        tw, th = self.preview.target_px()
        src, comparing, full_long = self.src, self.comparing, max(self.full_size)
        adj = dataclasses.replace(self._collect(False))
        bases = self._bases

        def job():
            w, h = src.size
            if adj.rotate % 180:
                w, h = h, w
            s = min(1.0, tw / w, th / h)                    # fit the pixels the widget really has
            if draft:
                s = min(s, 720 / max(w, h))
            size = (max(1, round(src.width * s)), max(1, round(src.height * s)))
            key = (*size, draft)
            base = bases.get(key)
            if base is None:
                base = src if size == src.size else src.resize(size, Image.BILINEAR if draft else Image.LANCZOS)
                if len(bases) > 4:
                    bases.clear()
                bases[key] = base
            look = imaging.Adjust(rotate=adj.rotate, flip_h=adj.flip_h, flip_v=adj.flip_v) if comparing else adj
            out = imaging.apply_adjust(base, look, scale=max(base.size) / full_long)
            return qimage_from_pil(out)
        self.worker.submit(job)

    def _show(self, _token, img):
        self.preview.set_image(img)

    def _compare(self, on: bool):
        self.comparing = on
        self.render(False)

    def auto(self):
        a = imaging.auto_enhance(self.src)
        vals = {"brightness": a.brightness - 1, "contrast": a.contrast - 1, "saturation": a.saturation - 1,
                "sharpness": (a.sharpness - 1) / 2}
        for k, v in vals.items():
            self.sl[k].setValue(int(round(v * 100)))

    def _size_label(self):
        p = self.size_sl.value() / 100
        w, h = self.full_size
        if self.adj.rotate % 180:
            w, h = h, w
        self.dim_label.setText(f"{round(w * p)} × {round(h * p)} px")

    def _rot(self, d):
        self.adj.rotate = (self.adj.rotate + d) % 360
        self._size_label()
        self.render(False)

    def _flip(self, axis):
        # flips are stored before the rotation: on a picture turned sideways the axes swap
        if (axis == "h") != bool(self.adj.rotate % 180):
            self.adj.flip_h = not self.adj.flip_h
        else:
            self.adj.flip_v = not self.adj.flip_v
        self.render(False)

    def _collect(self, resize: bool) -> imaging.Adjust:
        f = lambda k: 1 + self.sl[k].value() / 100
        a = self.adj
        a.brightness, a.contrast, a.saturation = f("brightness"), f("contrast"), f("saturation")
        a.sharpness = 1 + self.sl["sharpness"].value() / 50
        a.warmth = self.sl["warmth"].value() / 100
        a.grayscale = self.gray.isChecked()
        a.resize_pct = self.size_sl.value() if resize else 100
        return a

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if hasattr(self, "_settle"):
            self._settle.start()

    def showEvent(self, e):
        super().showEvent(e)
        QTimer.singleShot(0, lambda: self.render(False))

    def closeEvent(self, e):
        self.worker.close()
        super().closeEvent(e)

    def reset(self):
        for s_ in self.sl.values():
            s_.blockSignals(True)
            s_.setValue(0)
            s_.blockSignals(False)
            s_.valueChanged.emit(0)       # refresh the value labels
        self.size_sl.setValue(100)
        self.gray.setChecked(False)
        self.adj = imaging.Adjust()
        self._size_label()
        self.render(False)

    def _summary(self) -> str:
        bits = [f"{k} {s_.value():+d}" for k, s_ in self.sl.items() if s_.value()]
        if self.adj.rotate:
            bits.append(f"rotated {self.adj.rotate}°")
        if self.adj.flip_h or self.adj.flip_v:
            bits.append("flipped")
        if self.gray.isChecked():
            bits.append("B&W")
        return ", ".join(bits[:4])

    def save(self):
        adj = imaging.Adjust(**vars(self._collect(True)))
        path = self.path

        def work():
            return [imaging.save_like(imaging.apply_adjust(open_image(path), adj), path, "Edited")]
        self.run(work, "Applying edits…", self._summary())


# ================================================================ METADATA
class MetadataWindow(ToolWindow):
    tool_name = "Metadata"

    def __init__(self, path, notify, is_pdf: bool = False):
        super().__init__("Metadata", path, notify, size=(640, 380))
        self.is_pdf = is_pdf
        info = imaging.read_pdf_metadata(path) if is_pdf else imaging.read_image_metadata(path)
        summary = {} if is_pdf else imaging.metadata_summary(path)
        self.n_fields, self.has_gps = (len(info), False) if is_pdf else imaging.count_metadata(path)

        card = theme.Card()
        cl = QGridLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setHorizontalSpacing(16)
        rows = summary or {k: v for k, v in info.items() if k in ("title", "author", "creator", "producer", "Pages")}
        if not rows:
            rows = {"": "No personal metadata found."}
        for i, (k, v) in enumerate(rows.items()):
            kl = QLabel(k)
            kl.setObjectName("dim")
            cl.addWidget(kl, i, 0)
            vl = QLabel(v)
            vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            cl.addWidget(vl, i, 1)
            if k == "Location":
                vl.setObjectName("warn")
                mb = QPushButton("Open map")
                lat, lon = v.split(", ")
                mb.clicked.connect(lambda _=False, a=lat, b=lon: QDesktopServices.openUrl(
                    QUrl(f"https://www.openstreetmap.org/?mlat={a}&mlon={b}#map=15/{a}/{b}")))
                cl.addWidget(mb, i, 2)
        self.body.addWidget(card)
        if self.has_gps:
            warn = QLabel("⚠  This photo reveals where it was taken.")
            warn.setObjectName("warn")
            self.body.addWidget(warn)

        self.toggle = QCheckBox(f"Show all {self.n_fields} fields")
        self.body.addWidget(self.toggle, 0, Qt.AlignLeft)
        self.toggle.setVisible(self.n_fields > 0)
        t = QTableWidget(len(info), 2)
        t.setHorizontalHeaderLabels(["Field", "Value"])
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        for r, (k, v) in enumerate(info.items()):
            t.setItem(r, 0, QTableWidgetItem(k))
            t.setItem(r, 1, QTableWidgetItem(v))
        t.setVisible(False)

        def show_all(on):
            t.setVisible(on)
            self.resize(self.width(), 640 if on else 380)
        self.toggle.toggled.connect(show_all)
        self.body.addWidget(t, 1)
        self.body.addStretch(0)

        extra = []
        if self.has_gps:
            loc = QPushButton("Remove location only")
            loc.clicked.connect(self.strip_location)
            extra.append(loc)
        self.body.addLayout(self.footer("Remove all metadata", self.strip, None, extra))

    def strip(self):
        path, is_pdf = self.path, self.is_pdf
        detail = f"removed {self.n_fields} field{'s' if self.n_fields != 1 else ''}" + (" incl. GPS location" if self.has_gps else "")

        def work():
            return [imaging.strip_pdf_metadata(path) if is_pdf else imaging.strip_image_metadata(path)]
        self.run(work, "Removing metadata…", detail)

    def strip_location(self):
        path = self.path
        self.run(lambda: [imaging.strip_location(path)], "Removing location…", "GPS removed, camera info kept")


# ================================================================ COMPRESS
class CompressWindow(ToolWindow):
    """Whole picture, before and after, with a divider to drag. An approximate result (from a
    reduced copy) follows the slider at once; then the real file is encoded in the background, so
    the picture and the size shown are exactly what will be saved."""

    tool_name = "Compress"
    SIDES = [("Original size", None), ("Max 3840 px", 3840), ("Max 2560 px", 2560),
             ("Max 1920 px", 1920), ("Max 1280 px", 1280), ("Max 800 px", 800)]
    TARGETS = [("2 MB", 2_000_000), ("1 MB", 1_000_000), ("500 KB", 500_000), ("200 KB", 200_000), ("100 KB", 100_000)]
    DRAFT = 900

    def __init__(self, paths, notify):
        super().__init__("Compress", paths, notify, size=(860, 760))
        self.orig_total = sum(file_size(p) for p in self.paths)
        self.orig1 = file_size(self.path)
        self.pv = open_preview(self.path, PREVIEW)
        self.small = self.pv.copy()
        self.small.thumbnail((self.DRAFT, self.DRAFT), Image.LANCZOS)
        self.full_long = max(image_size(self.path))
        self._full: Image.Image | None = None      # decoded on the exact worker, once

        self.view = CompareView(qimage_from_pil(self.pv), ("Original", "Compressed"))
        self.body.addWidget(self.view, 1)

        res = QHBoxLayout()
        self.est = QLabel()
        self.est.setObjectName("big")
        self.saving = QLabel()
        self.saving.setObjectName("good")
        res.addWidget(self.est)
        res.addSpacing(12)
        res.addWidget(self.saving)
        res.addStretch(1)
        res.addWidget(tip("Drag the divider · pinch to zoom"))
        self.body.addLayout(res)

        top = QHBoxLayout()
        row, self.mode = toggle_row(["Quality", "Target size"])
        top.addLayout(row)
        self.q_box = QWidget()
        g = QGridLayout(self.q_box)
        g.setContentsMargins(0, 0, 0, 0)
        self.q = slider(10, 95, 72)
        slider_row(g, 0, "", self.q, lambda v: f"{v}")
        top.addWidget(self.q_box, 1)
        self.t_box = QWidget()
        tl = QHBoxLayout(self.t_box)
        tl.setContentsMargins(0, 0, 0, 0)
        trow, self.tgrp = toggle_row([n for n, _ in self.TARGETS], 2)
        tl.addWidget(QLabel("Each file under"))
        tl.addLayout(trow)
        self.t_box.setVisible(False)
        top.addWidget(self.t_box, 1)
        self.body.addLayout(top)

        opts = QHBoxLayout()
        opts.addWidget(QLabel("Dimensions"))
        self.side = QComboBox()
        for name, _ in self.SIDES:
            self.side.addItem(name)
        opts.addWidget(self.side)
        opts.addSpacing(16)
        self.webp = QCheckBox("Convert to WebP (usually the smallest)")
        opts.addWidget(self.webp)
        opts.addStretch(1)
        self.body.addLayout(opts)
        label = "Compress" if len(self.paths) == 1 else f"Compress {len(self.paths)} files"
        self.body.addLayout(self.footer(label, self.save))

        self._rev = 0
        self.quick = LatestWorker(self)
        self.quick.result.connect(self._show)
        self.exact = LatestWorker(self)
        self.exact.result.connect(self._show)
        self._settle = QTimer(self, singleShot=True, interval=220, timeout=self._start_exact)
        for sig in (self.q.valueChanged, self.side.currentIndexChanged, self.webp.toggled, self.tgrp.idClicked):
            sig.connect(self.estimate)
        self.mode.idClicked.connect(self._mode)
        self.estimate()

    def _mode(self, i):
        self.q_box.setVisible(i == 0)
        self.t_box.setVisible(i == 1)
        self.estimate()

    def _settings(self):
        side = self.SIDES[self.side.currentIndex()][1]
        target = imaging.lossy_target(self.path, self.webp.isChecked())
        limit = self.TARGETS[self.tgrp.checkedId()][1] if self.mode.checkedId() == 1 else None
        return side, target, limit, self.q.value()

    def estimate(self, *_):
        """Something changed: approximate now, the real thing once the control rests."""
        self._rev += 1
        side, target, limit, q = self._settings()
        small = self.small
        out_long = min(self.full_long, side) if side else self.full_long
        px_ratio = (out_long / max(small.size)) ** 2

        def job():
            quality = self._quality_for(small, target, limit, px_ratio) if limit else q
            data = imaging.encode(small, target, quality)
            return qimage_from_pil(_decode(data)), int(len(data) * px_ratio), quality, target, False
        self.quick.submit(job, self._rev)
        self._settle.start()

    def _start_exact(self):
        side, target, limit, q = self._settings()
        path = self.path

        def job():
            if self._full is None:
                self._full = open_image(path)
            im, quality = self._full, q
            if side and max(im.size) > side:
                im = im.copy()
                im.thumbnail((side, side), Image.LANCZOS)
            if limit:
                quality, s2 = imaging.plan_target_size(im, target, limit)
                if s2:
                    im = im.copy()
                    im.thumbnail((s2, s2), Image.LANCZOS)
            data = imaging.encode(im, target, quality)
            out = _decode(data)
            if max(out.size) > PREVIEW:
                out.thumbnail((PREVIEW, PREVIEW), Image.LANCZOS)
            return qimage_from_pil(out), len(data), quality, target, True
        self.exact.submit(job, self._rev)

    def _show(self, rev, res):
        img, n, quality, target, final = res
        if rev != self._rev and final:
            return                      # settings changed meanwhile
        self.view.set_after(img)
        many = len(self.paths) > 1
        was = self.orig_total if many else self.orig1
        now = int(n * self.orig_total / max(1, self.orig1)) if many else n
        about = "" if final and not many else "≈ "
        self.est.setText(f"{human_size(was)}  →  {about}{human_size(now)}")
        pct = (1 - now / max(1, was)) * 100
        note = f" · quality {quality}" if self.mode.checkedId() == 1 else ""
        if pct >= 1:
            theme.tone(self.saving, "good")
            self.saving.setText(f"{about}{pct:.0f}% smaller · {target}{note}")
        else:
            theme.tone(self.saving, "warn")
            self.saving.setText("Already well compressed. Try smaller dimensions or WebP")

    @staticmethod
    def _quality_for(im, target, limit, px_ratio) -> int:
        lo, hi, best = 30, 92, 30
        while lo <= hi:
            q = (lo + hi) // 2
            if imaging.encode_size(im, target, q) * px_ratio <= limit:
                best, lo = q, q + 1
            else:
                hi = q - 1
        return best

    def closeEvent(self, e):
        self._settle.stop()
        self.quick.close()
        self.exact.close()
        super().closeEvent(e)

    def save(self):
        side, target, limit, q = self._settings()
        webp = self.webp.isChecked()
        paths = list(self.paths)
        if limit:
            label = self.TARGETS[self.tgrp.checkedId()][0]

            def work():
                outs = []
                for p in paths:
                    tgt = imaging.lossy_target(p, webp)
                    im = open_image(p)
                    if side and max(im.size) > side:
                        im.thumbnail((side, side), Image.LANCZOS)
                    quality, s2 = imaging.plan_target_size(im, tgt, limit)
                    outs.append(imaging.compress_to(p, quality, min((x for x in (side, s2) if x), default=None), tgt))
                return outs
            self.run(work, "Compressing…", f"target {label}")
        else:
            self.run(lambda: [imaging.compress_to(p, q, side, imaging.lossy_target(p, webp)) for p in paths],
                     "Compressing…", f"quality {q}")


def _decode(data: bytes) -> Image.Image:
    from .convert import normalise
    im = Image.open(io.BytesIO(data))
    im.load()
    return normalise(im)


# ================================================================ RESIZE
class ResizeWindow(ToolWindow):
    tool_name = "Resize"
    PRESETS = [("25%", "pct", 25), ("50%", "pct", 50), ("75%", "pct", 75), ("100%", "pct", 100),
               ("3840", "long", 3840), ("2560", "long", 2560), ("1920", "long", 1920),
               ("1280", "long", 1280), ("800", "long", 800)]

    def __init__(self, paths, notify):
        super().__init__("Resize", paths, notify, size=(820, 700))
        self.orig = image_size(self.path)
        self.view = ResizeView(qimage_from_pil(open_preview(self.path, PREVIEW)), self.orig)
        self.view.resized.connect(self._dragged)
        self.body.addWidget(self.view, 1)

        row, self.grp = toggle_row([p[0] for p in self.PRESETS], 3)
        self.grp.idClicked.connect(self._preset)
        for i, (_, mode, v) in enumerate(self.PRESETS):
            self.grp.button(i).setToolTip(f"{v}% of the original" if mode == "pct" else f"Longest side {v} px")
        self.body.addLayout(row)
        er = QHBoxLayout()
        self.w = QSpinBox()
        self.h = QSpinBox()
        for s in (self.w, self.h):
            s.setRange(1, ResizeView.MAX_SIDE)
            s.setFixedWidth(100)
        self.lock = QCheckBox("Keep proportions")
        self.lock.setChecked(True)
        self.lock.toggled.connect(self._locked)
        er.addWidget(QLabel("W"))
        er.addWidget(self.w)
        er.addWidget(QLabel("H"))
        er.addWidget(self.h)
        er.addWidget(QLabel("px"))
        er.addSpacing(10)
        er.addWidget(self.lock)
        er.addStretch(1)
        er.addWidget(tip("Corners scale · edges stretch · Shift: free corner"))
        self.body.addLayout(er)
        self.note = QLabel()
        self.note.setObjectName("dim")
        self.body.addWidget(self.note)
        label = "Resize" if len(self.paths) == 1 else f"Resize {len(self.paths)} files"
        self.body.addLayout(self.footer(label, self.save, self.reset))
        self.w.valueChanged.connect(lambda v: self._typed("w", v))
        self.h.valueChanged.connect(lambda v: self._typed("h", v))
        self.reset()

    def reset(self):
        self.lock.setChecked(True)
        self.grp.button(3).setChecked(True)
        self._preset(3)

    def _show(self, w, h, from_view=False):
        for box, v in ((self.w, w), (self.h, h)):
            box.blockSignals(True)
            box.setValue(v)
            box.blockSignals(False)
        if not from_view:
            self.view.set_size(w, h)
        bits = [f"{dims_text(*self.orig)}  →  {dims_text(w, h)} px"]
        if w > self.orig[0] or h > self.orig[1]:
            bits.append("larger than the original, so it will look softer")
        if len(self.paths) > 1:
            bits.append(f"the same change is applied to all {len(self.paths)} files")
        self.note.setText("  ·  ".join(bits))
        self.primary_btn.setEnabled((w, h) != self.orig or len(self.paths) > 1)

    def _uncheck_preset(self):
        b = self.grp.checkedButton()
        if b:
            self.grp.setExclusive(False)
            b.setChecked(False)
            self.grp.setExclusive(True)

    def _free(self, w, h):
        """A size set by hand. Several files: each is scaled by the same factors."""
        self.mode = (("exact", (w, h)) if len(self.paths) == 1
                     else ("scale", (w / self.orig[0], h / self.orig[1])))

    def _set_lock(self, on):
        self.lock.blockSignals(True)
        self.lock.setChecked(on)
        self.lock.blockSignals(False)

    def _locked(self, on):
        if on:            # back to the original proportions, keeping the width
            self._typed("w", self.w.value())

    def _preset(self, i):
        _, mode, val = self.PRESETS[i]
        self.mode = (mode, val)
        self._set_lock(True)
        self._show(*imaging.resize_dims(self.orig, mode, val))

    def _dragged(self, w, h, kept):
        self._uncheck_preset()
        if not kept:
            self._set_lock(False)
        self._free(w, h)
        self._show(w, h, from_view=True)

    def _typed(self, which, v):
        self._uncheck_preset()
        if self.lock.isChecked():
            w, h = imaging.resize_dims(self.orig, which, v)
            self.mode = (which, v)
        else:
            w, h = self.w.value(), self.h.value()
            self._free(w, h)
        self._show(w, h)

    def save(self):
        mode, val = self.mode
        paths = list(self.paths)

        def dims_for(p):
            return val if mode == "exact" else imaging.resize_dims(image_size(p), mode, val)
        self.run(lambda: [imaging.resize_image(p, dims_for(p)) for p in paths], "Resizing…")


# ================================================================ PROTECT (PDF)
class ProtectWindow(ToolWindow):
    tool_name = "Protect"

    def __init__(self, path, notify):
        super().__init__("Password-protect PDF", path, notify, size=(520, 330))
        g = QGridLayout()
        self.pw = QLineEdit()
        self.pw2 = QLineEdit()
        for e in (self.pw, self.pw2):
            e.setEchoMode(QLineEdit.Password)
        g.addWidget(QLabel("Password"), 0, 0)
        g.addWidget(self.pw, 0, 1)
        g.addWidget(QLabel("Confirm"), 1, 0)
        g.addWidget(self.pw2, 1, 1)
        show = QCheckBox("Show")
        show.toggled.connect(lambda on: [e.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password)
                                         for e in (self.pw, self.pw2)])
        g.addWidget(show, 0, 2)
        self.body.addLayout(g)
        self.msg = QLabel("AES-256 encryption. Anyone opening the PDF will need this password.")
        self.msg.setObjectName("dim")
        self.msg.setWordWrap(True)
        self.body.addWidget(self.msg)
        self.body.addStretch(1)
        self.body.addLayout(self.footer("Protect", self.save))
        self.pw.textChanged.connect(self._check)
        self.pw2.textChanged.connect(self._check)
        self._check()
        QTimer.singleShot(0, self.pw.setFocus)

    def _check(self):
        a, b = self.pw.text(), self.pw2.text()
        ok = len(a) >= 4 and a == b
        self.primary_btn.setEnabled(ok)
        if a and len(a) < 4:
            self.msg.setText("Use at least 4 characters.")
        elif b and a != b:
            self.msg.setText("Passwords don't match yet.")
        elif ok:
            strength = "strong" if len(a) >= 12 else "okay" if len(a) >= 8 else "weak"
            self.msg.setText(f"Looks good · {strength} password")
        else:
            self.msg.setText("AES-256 encryption. Anyone opening the PDF will need this password.")

    def save(self):
        pw, path = self.pw.text(), self.path
        self.run(lambda: [imaging.protect_pdf(path, pw)], "Encrypting…")
