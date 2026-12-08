"""Small Qt / pyqtgraph building blocks shared by the PicoDAQ panels."""
import numpy as np
import pyqtgraph as pg
from pyqtgraph.Qt import QtCore, QtWidgets

from .settings import Setting

BLUE, RED, GREY = "#1f77b4", "#d62728", "#666666"
CH_COLORS = ["#1f77b4", "#d62728", "#2ca02c", "#9467bd"]


def spin(lo, hi, val, dec=1, step=None, suffix="", prefix=""):
    s = QtWidgets.QDoubleSpinBox()
    s.setRange(lo, hi)
    s.setDecimals(dec)
    s.setValue(val)
    if step:
        s.setSingleStep(step)
    s.setSuffix(suffix)
    s.setPrefix(prefix)
    s.setKeyboardTracking(False)
    return s


def ispin(lo, hi, val, suffix="", prefix=""):
    s = QtWidgets.QSpinBox()
    s.setRange(int(lo), int(hi))
    s.setValue(int(val))
    s.setSuffix(suffix)
    s.setPrefix(prefix)
    s.setKeyboardTracking(False)
    return s


def hbox(*widgets, stretch_end=True, margins=0):
    w = QtWidgets.QWidget()
    h = QtWidgets.QHBoxLayout(w)
    h.setContentsMargins(margins, margins, margins, margins)
    for x in widgets:
        if isinstance(x, str):
            h.addWidget(QtWidgets.QLabel(x))
        else:
            h.addWidget(x)
    if stretch_end:
        h.addStretch(1)
    return w


class ListEdit(QtWidgets.QWidget):
    """A row of float spin boxes for a fixed-length list setting (the ROI triangle)."""

    valueChanged = QtCore.pyqtSignal()

    def __init__(self, spec: Setting):
        super().__init__()
        g = QtWidgets.QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(4)
        self.boxes = []
        for i in range(spec.length):
            unit = " mV" if i % 2 == 0 else " ns"
            b = spin(0, 1e7, spec.default[i], 1, 5 if i % 2 == 0 else 10, unit)
            b.valueChanged.connect(lambda *_: self.valueChanged.emit())
            g.addWidget(QtWidgets.QLabel(f"P{i // 2 + 1}" if i % 2 == 0 else ""), i // 2, 0 if i % 2 == 0 else 2)
            g.addWidget(b, i // 2, 1 if i % 2 == 0 else 3)
            self.boxes.append(b)

    def value(self):
        return [b.value() for b in self.boxes]

    def setValue(self, v):
        for b, x in zip(self.boxes, v):
            b.blockSignals(True)
            b.setValue(float(x))
            b.blockSignals(False)
        self.valueChanged.emit()


def make_widget(spec: Setting):
    """Widget for a schema entry. Its value is read / written with widget_get / widget_set."""
    if spec.kind == "bool":
        w = QtWidgets.QCheckBox(spec.label)
        w.setChecked(spec.default)
    elif spec.kind == "choice":
        w = QtWidgets.QComboBox()
        w.addItems(list(spec.options))
        w.setCurrentIndex(spec.default)
    elif spec.kind == "int":
        w = ispin(spec.lo, spec.hi, spec.default, spec.suffix, spec.prefix)
    elif spec.kind == "float":
        w = spin(spec.lo, spec.hi, spec.default, spec.dec, spec.step, spec.suffix, spec.prefix)
    elif spec.kind == "text":
        w = QtWidgets.QLineEdit(spec.default)
    elif spec.kind == "list":
        w = ListEdit(spec)
    else:
        raise ValueError(spec.kind)
    if spec.help:
        w.setToolTip(spec.help)
    return w


def widget_get(w):
    if isinstance(w, QtWidgets.QCheckBox):
        return w.isChecked()
    if isinstance(w, QtWidgets.QComboBox):
        return w.currentIndex()
    if isinstance(w, QtWidgets.QLineEdit):
        return w.text()
    return w.value()


def widget_set(w, v):
    """Set without emitting change signals."""
    w.blockSignals(True)
    try:
        if isinstance(w, QtWidgets.QCheckBox):
            w.setChecked(bool(v))
        elif isinstance(w, QtWidgets.QComboBox):
            w.setCurrentIndex(int(v))
        elif isinstance(w, QtWidgets.QLineEdit):
            w.setText(str(v))
        elif isinstance(w, ListEdit):
            for b, x in zip(w.boxes, v):
                b.blockSignals(True)
                b.setValue(float(x))
                b.blockSignals(False)
        else:
            w.setValue(v)
    finally:
        w.blockSignals(False)


def on_change(w, fn):
    """Connect `fn()` to the value-changed signal of any widget made by make_widget."""
    if isinstance(w, QtWidgets.QCheckBox):
        w.toggled.connect(lambda *_: fn())
    elif isinstance(w, QtWidgets.QComboBox):
        w.currentIndexChanged.connect(lambda *_: fn())
    elif isinstance(w, QtWidgets.QLineEdit):
        w.editingFinished.connect(lambda *_: fn())
    else:
        w.valueChanged.connect(lambda *_: fn())


def add_form_row(form: QtWidgets.QFormLayout, spec: Setting, w):
    if spec.kind == "bool":
        form.addRow(w)
    else:
        form.addRow(spec.label, w)


class ErrBars(pg.PlotDataItem):
    """Vertical +-error bars with end caps, drawn as pair-connected segments of one PlotDataItem.

    (pg.ErrorBarItem reports a huge bounding box that wrecks autoscaling.) The connect mode has to be given with
    every setData call: pyqtgraph 0.13+ ignores it in the constructor. Being a PlotDataItem it follows log mode.
    """

    def __init__(self, color):
        super().__init__()
        self.setPen(pg.mkPen(color, width=1.2))  # a pen given to the constructor is dropped when there is no data yet

    def setData(self, x=(), y=(), top=(), bottom=(), **_):
        x = np.asarray(x, float)
        y = np.asarray(y, float)
        if x.size == 0:
            super().setData([], [], connect="pairs")
            return
        lo = y - np.asarray(bottom, float)
        hi = y + np.asarray(top, float)
        cap = 0.2 * float(np.median(np.diff(x))) if x.size > 1 else 0.0
        if cap > 0:
            xs = np.concatenate([np.repeat(x, 2), np.repeat(x, 2) + np.tile([-cap, cap], x.size),
                                 np.repeat(x, 2) + np.tile([-cap, cap], x.size)])
            ys = np.concatenate([np.column_stack([lo, hi]).ravel(), np.repeat(lo, 2), np.repeat(hi, 2)])
        else:
            xs = np.repeat(x, 2)
            ys = np.column_stack([lo, hi]).ravel()
        super().setData(xs, ys, connect="pairs")


class Readout(QtWidgets.QFrame):
    """Caption over a large number with a small unit / error line, the headline element of the window."""

    def __init__(self, caption, color, size=30):
        super().__init__()
        self.setFrameShape(QtWidgets.QFrame.StyledPanel)
        self.setStyleSheet(f"QFrame {{ border: 1px solid #cccccc; border-radius: 6px; background: #fafafa; }}"
                           f"QLabel {{ border: none; background: transparent; }}")
        v = QtWidgets.QVBoxLayout(self)
        v.setContentsMargins(12, 4, 12, 6)
        v.setSpacing(0)
        self.cap = QtWidgets.QLabel(caption)
        self.cap.setStyleSheet(f"font-size: 11px; font-weight: bold; color: {color}; letter-spacing: 1px;")
        self.val = QtWidgets.QLabel("-")
        self.val.setStyleSheet(f"font-size: {size}px; font-weight: bold; color: {color};")
        self.val.setAlignment(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter)
        self.sub = QtWidgets.QLabel("")
        self.sub.setStyleSheet(f"font-size: 12px; color: {GREY};")
        v.addWidget(self.cap)
        v.addWidget(self.val)
        v.addWidget(self.sub)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Fixed)

    def set(self, value="-", sub=""):
        self.val.setText(value)
        self.sub.setText(sub)


def fmt_rate(rate, err, scale=1.0, unit="Hz"):
    """'12,345 ± 110 Hz' style text; the number of decimals follows the magnitude."""
    if not np.isfinite(rate):
        return "-", ""
    r, e = rate * scale, err * scale
    dec = 0 if r >= 1000 else 1 if r >= 10 else 3
    return f"{r:,.{dec}f}", f"± {e:,.{dec}f} {unit}"


class PageBar(QtWidgets.QWidget):
    """Exclusive RATE / DETAIL page buttons."""

    changed = QtCore.pyqtSignal(int)

    def __init__(self, names=("RATE", "DETAIL"), tips=("Only the rate-vs-time plot (F1)",
                                                      "Spectra, waveforms and detector metrics (F2)")):
        super().__init__()
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.group = QtWidgets.QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = []
        for i, (n, tip) in enumerate(zip(names, tips)):
            b = QtWidgets.QToolButton()
            b.setText(n)
            b.setCheckable(True)
            b.setMinimumSize(78, 44)
            b.setToolTip(tip)
            radius = "border-top-left-radius: 6px; border-bottom-left-radius: 6px;" if i == 0 else                 "border-top-right-radius: 6px; border-bottom-right-radius: 6px; border-left: none;"
            b.setStyleSheet(
                f"QToolButton {{ font-size: 13px; font-weight: bold; border: 2px solid #bbbbbb; {radius} "
                f"color: #555555; }} QToolButton:checked {{ background: #444444; color: white; border-color: #444444; }}")
            self.group.addButton(b, i)
            h.addWidget(b)
            self.buttons.append(b)
        self.buttons[0].setChecked(True)
        self.group.buttonClicked[int].connect(self.changed.emit)

    def current(self):
        return max(0, self.group.checkedId())

    def set_current(self, i):
        if self.current() != i:
            self.buttons[i].setChecked(True)
            self.changed.emit(i)


class ChannelBar(QtWidgets.QWidget):
    """Exclusive A / B / C / D buttons; disabled (not acquired) channels are greyed out."""

    changed = QtCore.pyqtSignal(int)

    def __init__(self):
        super().__init__()
        h = QtWidgets.QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(2)
        self.group = QtWidgets.QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = []
        for i, n in enumerate("ABCD"):
            b = QtWidgets.QToolButton()
            b.setText(n)
            b.setCheckable(True)
            b.setMinimumSize(44, 44)
            b.setToolTip(f"Show and edit channel {n}")
            b.setStyleSheet(
                f"QToolButton {{ font-size: 18px; font-weight: bold; border: 2px solid #bbbbbb; border-radius: 6px; }}"
                f"QToolButton:checked {{ background: {CH_COLORS[i]}; color: white; border-color: {CH_COLORS[i]}; }}"
                f"QToolButton:disabled {{ color: #bbbbbb; border-color: #e0e0e0; }}")
            self.group.addButton(b, i)
            h.addWidget(b)
            self.buttons.append(b)
        self.buttons[0].setChecked(True)
        self.group.buttonClicked[int].connect(self.changed.emit)

    def current(self):
        return max(0, self.group.checkedId())

    def set_current(self, i):
        if self.current() != i:
            self.buttons[i].setChecked(True)
            self.changed.emit(i)

    def set_enabled_channels(self, enabled):
        for b, on in zip(self.buttons, enabled):
            b.setEnabled(bool(on))
