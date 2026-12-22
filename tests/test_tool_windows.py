"""Tool windows driven with real mouse events: what the preview shows is what gets saved."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PIL import Image, ImageDraw
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from shiftflow import convert, imaging, tools, window
from shiftflow.glass import pil_from_qimage


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def art(tmp_path):
    """Tall white artwork on transparency (with junk colours hidden under it)."""
    im = Image.new("RGBA", (725, 3173), (255, 90, 0, 0))
    d = ImageDraw.Draw(im)
    d.ellipse((100, 300, 620, 1500), fill=(255, 255, 255, 255))
    d.rectangle((300, 1700, 420, 3000), fill=(200, 210, 255, 255))
    p = tmp_path / "art.png"
    im.save(p)
    return p


def pump(app, sec=0.05, until=None):
    end = time.time() + (8 if until else sec)
    while time.time() < end:
        app.processEvents()
        if until and until():
            return
        time.sleep(0.004)
    assert until is None, "timed out"


def opened(app, cls, path, saved):
    w = cls([str(path)] if cls in (tools.ResizeWindow, tools.CompressWindow) else str(path),
            lambda action, srcs, outs, extra="": saved.extend(outs))
    w.setAttribute(Qt.WA_DontShowOnScreen)
    w.show()
    pump(app)
    return w


def drag(view, a, b, mods=Qt.NoModifier, steps=6):
    def send(kind, pos, btn, btns):
        QApplication.sendEvent(view, QMouseEvent(kind, pos, view.mapToGlobal(pos), btn, btns, mods))
    send(QEvent.MouseButtonPress, a, Qt.LeftButton, Qt.LeftButton)
    for i in range(1, steps + 1):
        send(QEvent.MouseMove, a + (b - a) * (i / steps), Qt.NoButton, Qt.LeftButton)
    send(QEvent.MouseButtonRelease, b, Qt.LeftButton, Qt.NoButton)


def on_grey(im, size):
    base = Image.new("RGBA", size, (110, 110, 110, 255))
    base.alpha_composite(im.convert("RGBA").resize(size, Image.LANCZOS))
    return np.asarray(base.convert("RGB")).astype(int)


def diff(a, b, size=(200, 875)):
    return np.abs(on_grey(a, size) - on_grey(b, size)).mean()


def test_resize_corner_keeps_and_edge_stretches(app, art):
    saved = []
    w = opened(app, tools.ResizeWindow, art, saved)
    v = w.view
    assert not w.primary_btn.isEnabled()                  # nothing to do yet
    c = v._rect(v.cur).center()
    drag(v, v._points()["br"], c + (v._points()["br"] - c) * 0.5)
    pump(app, 0.3)
    W, H = v.size_px()
    assert W == pytest.approx(725 / 2, abs=4) and H == pytest.approx(3173 / 2, abs=16)
    assert w.lock.isChecked() and (w.w.value(), w.h.value()) == (W, H)
    q = v._points()["r"]
    drag(v, q, q + QPointF(40, 0))
    W2, H2 = v.size_px()
    assert W2 > W + 20 and H2 == H and not w.lock.isChecked()
    w.save()
    assert Image.open(saved[0]).size == (W2, H2)


def test_resize_same_factor_for_every_file(app, art, tmp_path):
    other = tmp_path / "b.png"
    Image.new("RGB", (400, 200), "red").save(other)
    saved = []
    w = tools.ResizeWindow([str(art), str(other)], lambda a, s, o, extra="": saved.extend(o))
    w._dragged(725 * 2, 3173, False)
    w.save()
    assert [Image.open(p).size for p in saved] == [(1450, 3173), (800, 200)]


@pytest.mark.parametrize("rot", [0, 90])
def test_crop_full_size_and_ratio(app, art, rot):
    saved = []
    w = opened(app, tools.CropWindow, art, saved)
    if rot:
        w._rotate(rot)
    full = (3173, 725) if rot else (725, 3173)
    assert w.view.out_size() == full and w.crop_box() == (0, 0, *full)
    w.grp.button(3).setChecked(True)                      # 4:3
    w._ratio(3)
    v = w.view
    r = v.rect_to_widget(v.sel)
    drag(v, r.bottomRight(), QPointF(v.width() + 500, v.height() + 500))       # way outside
    s = v.sel
    assert s.right() <= v.image.width() + 1e-6 and s.bottom() <= v.image.height() + 1e-6
    r = v.rect_to_widget(v.sel)
    drag(v, r.topLeft(), r.topLeft() + QPointF(30, 12))
    w.apply()
    W, H = Image.open(saved[0]).size
    assert W / H == pytest.approx(4 / 3, rel=0.01)


def test_crop_saves_what_is_selected(app, art):
    saved = []
    w = opened(app, tools.CropWindow, art, saved)
    v = w.view
    a, b = v.to_widget(QPointF(0, v.image.height())), v.to_widget(QPointF(v.image.width(), v.image.height() * .6))
    drag(v, v.rect_to_widget(v.sel).topLeft(), QPointF(a.x(), b.y()))
    x0, y0, x1, y1 = (round(k) for k in (v.sel.left(), v.sel.top(), v.sel.right(), v.sel.bottom()))
    shown = pil_from_qimage(v.image).crop((x0, y0, x1, y1))
    w.apply()
    assert diff(shown, Image.open(saved[0]), (200, 350)) < 1


def test_annotate_preview_is_saved_and_editable(app, art):
    saved = []
    w = opened(app, tools.AnnotateWindow, art, saved)
    v, t = w.view, w.view.target_rect()
    at = lambda x, y: QPointF(t.left() + t.width() * x, t.top() + t.height() * y)
    drag(v, at(.1, .1), at(.8, .3))                       # arrow
    w._tool(2)
    drag(v, at(.2, .5), at(.9, .7))                       # box
    assert [s.kind for s in v.shapes] == ["Arrow", "Rect"]
    w._tool(0)                                            # Move
    before = QPointF(v.shapes[1].pts[0])
    drag(v, at(.5, .6), at(.5, .8))
    assert v.shapes[1].pts[0].y() > before.y()
    v.undo()
    assert v.shapes[1].pts[0] == before
    v.redo()
    drag(v, at(.45, .2), at(.45, .2))                     # click the arrow, delete it, bring it back
    assert v.sel is v.shapes[0]
    v.delete_selected()
    assert len(v.shapes) == 1
    v.undo()
    assert len(v.shapes) == 2
    shown = v.image.copy()
    from PySide6.QtGui import QPainter
    p = QPainter(shown)
    p.setRenderHint(QPainter.Antialiasing)
    for s in v.shapes:
        tools.draw_shape(p, s, lambda q: q, 1.0)
    p.end()
    w.save()
    assert diff(pil_from_qimage(shown), Image.open(saved[0])) < 1


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_redact_preview_is_saved(app, art, mode):
    saved = []
    w = opened(app, tools.RedactWindow, art, saved)
    w.mode.button(mode).setChecked(True)
    v, t = w.view, w.view.target_rect()
    at = lambda x, y: QPointF(t.left() + t.width() * x, t.top() + t.height() * y)
    drag(v, at(.2, .15), at(.6, .3))
    assert len(v.rects) == 1
    y = v.rects[0].top()
    drag(v, at(.4, .2), at(.4, .3))                       # move it
    assert len(v.rects) == 1 and v.rects[0].top() > y
    pump(app, until=lambda: not w.worker._busy)
    shown = pil_from_qimage(v.image)
    w.save()
    assert diff(shown, Image.open(saved[0])) < 2


def test_edit_preview_is_saved(app, art):
    saved = []
    w = opened(app, tools.EditWindow, art, saved)
    w.sl["contrast"].setValue(-50)
    w.sl["brightness"].setValue(-20)
    w._rot(90)
    w._flip("h")
    w._settle.stop()
    w.render(False)
    pump(app, until=lambda: not w.worker._busy)
    shown = pil_from_qimage(w.preview.image)
    w.save()
    assert diff(shown, Image.open(saved[0]), (875, 200)) < 1.5


def test_edit_flip_after_rotation_is_what_it_says(app, art):
    w = opened(app, tools.EditWindow, art, [])
    w._rot(90)
    seen = imaging.apply_adjust(w.src, w._collect(False))
    w._flip("h")
    after = imaging.apply_adjust(w.src, w._collect(False))
    assert np.array_equal(np.asarray(after), np.asarray(seen)[:, ::-1])
    w.close()


def test_compress_shows_exact_result(app, art):
    saved = []
    w = opened(app, tools.CompressWindow, art, saved)
    pump(app, until=lambda: "≈" not in w.est.text() and w.est.text())
    shown = pil_from_qimage(w.view.after)
    assert shown.getpixel((5, 5))[3] == 0                 # transparency survives in the preview
    text = w.est.text()
    w.save()
    from shiftflow.util import human_size
    assert text.endswith(human_size(saved[0].stat().st_size))
    assert diff(shown, Image.open(saved[0])) < 0.5


def test_background_size_label(app, art):
    w = opened(app, tools.AddBgWindow, art, [])
    pump(app, until=lambda: w.out_label.text())
    out = w._compose_full()
    assert f"{out.width} × {out.height}" in w.out_label.text()
    w.close()


def test_zoom_keeps_point_under_cursor(app, art):
    v = opened(app, tools.RedactWindow, art, []).view
    at = v.to_widget(QPointF(200, 600))
    v.set_zoom(4, at)
    d = v.to_widget(QPointF(200, 600)) - at
    assert abs(d.x()) < v.width() and abs(d.y()) < 2
    assert v.grab().size().width() > 0
    v.set_zoom(1)
    assert v.pan == QPointF()


def test_tricky_formats(tmp_path):
    ramp = np.linspace(0, 65535, 256 * 64).reshape(64, 256).astype("uint16")
    Image.fromarray(ramp).save(tmp_path / "16.png")
    assert np.asarray(convert.open_preview(tmp_path / "16.png")).mean() == pytest.approx(127, abs=1)
    Image.new("RGB", (8, 8), (255, 0, 0)).save(tmp_path / "t.png", transparency=(255, 0, 0))
    assert convert.open_preview(tmp_path / "t.png").getpixel((1, 1))[3] == 0


def test_checkerboard_contrasts_with_artwork(app):
    from shiftflow.glass import qimage_from_pil
    for colour, dark in (((255, 255, 255, 255), True), ((0, 0, 0, 255), False)):
        im = Image.new("RGBA", (300, 300), (0, 0, 0, 0))
        im.paste(colour, (100, 100, 200, 200))
        assert window.backdrop_is_dark(qimage_from_pil(im)) is dark
