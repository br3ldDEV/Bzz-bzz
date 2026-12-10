import json
import math
import os
import sys
import tempfile
import time

from PySide6.QtCore import (Qt, QTimer, QRectF, QPointF, Signal, QLockFile,
                            QVariantAnimation, QEasingCurve)
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QCheckBox, QComboBox, QFrame,
                               QHBoxLayout, QLabel, QMenu, QPushButton, QScrollArea, QSlider,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

import bzz_dsp as dsp
from bzz_hotkeys import GlobalHotkeys
from bzz_i18n import tr

APP_NAME = "Bzz bzz"
APP_VERSION = "2.0.2"
BASE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
EXE_DIR = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(os.path.abspath(__file__))
IS_PORTABLE = ("--portable" in sys.argv) or os.path.exists(os.path.join(EXE_DIR, "portable.flag"))
CFG_DIR = EXE_DIR if IS_PORTABLE else os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "BzzBzz")
CFG_PATH = os.path.join(CFG_DIR, "config.json")

BLURPLE, GREEN, GOLD, RED = "#5865F2", "#3ba55d", "#c9962d", "#da373c"

PRESETS = {
    "calls": {
        "denoise": True, "denoise_mix": 85, "hpf": True, "hpf_cutoff": 80,
        "compressor": True, "auto": True, "hold_ms": 400, "release_ms": 200,
    },
    "gaming": {
        "denoise": True, "denoise_mix": 100, "hpf": True, "hpf_cutoff": 100,
        "compressor": False, "auto": True, "hold_ms": 250, "release_ms": 140,
    },
    "stream": {
        "denoise": True, "denoise_mix": 65, "hpf": True, "hpf_cutoff": 70,
        "compressor": True, "auto": False, "threshold": -48.0, "hold_ms": 500, "release_ms": 260,
    },
}

STYLE = f"""
QWidget {{ background:#1e1f22; color:#f2f3f5; font-family:'Segoe UI','gg sans',Arial; font-size:14px; }}
QScrollArea {{ border:none; background:#1e1f22; }}
QLabel#h1 {{ font-size:22px; font-weight:700; }}
QLabel#muted {{ color:#b5bac1; font-size:13px; }}
QLabel#warn {{ color:#f0b232; font-size:12px; background:#2e291d; border:1px solid #594a24; border-radius:6px; padding:8px 10px; }}
QLabel#err {{ color:#f23f43; font-size:12px; }}
QLabel#ok {{ color:#3ba55d; font-size:12px; }}
QLabel#title {{ font-size:14px; font-weight:600; }}
QComboBox {{ background:#2b2d31; border:1px solid #111214; border-radius:4px; padding:6px 10px; }}
QComboBox QAbstractItemView {{ background:#2b2d31; selection-background-color:{BLURPLE}; }}
QPushButton {{ background:{BLURPLE}; border:none; border-radius:4px; padding:8px 14px; color:white; font-weight:600; }}
QPushButton:hover {{ background:#4752c4; }}
QPushButton:disabled {{ background:#3c3f45; color:#7a7e87; }}
QPushButton#secondary {{ background:#2b2d31; color:#dbdee1; border:1px solid #3c3f45; font-weight:500; }}
QPushButton#secondary:hover {{ background:#35373c; }}
QPushButton#link {{ background:transparent; color:#b5bac1; text-align:left; padding:4px 0; font-weight:600; }}
QPushButton#link:hover {{ color:#f2f3f5; }}
QPushButton#stop {{ background:{RED}; }}
QPushButton#stop:hover {{ background:#a12828; }}
QFrame#panel {{ background:#26282c; border-radius:6px; }}
QCheckBox::indicator {{ width:16px; height:16px; }}
QSlider::groove:horizontal {{ height:6px; background:#4e5058; border-radius:3px; }}
QSlider::sub-page:horizontal {{ background:{BLURPLE}; border-radius:3px; }}
QSlider::handle:horizontal {{ background:white; width:16px; height:16px; margin:-5px 0; border-radius:8px; }}
"""


def res(name):
    return os.path.join(BASE, name)


def make_tray_icon(state):
    """Draw a colored status dot over the base icon (green / gold / red)."""
    base_pm = QPixmap(res("icon512.png"))
    if base_pm.isNull():
        return QIcon(res("icon.ico"))
    pm = base_pm.scaled(64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    color = {"active": GREEN, "bypass": GOLD, "muted": RED}.get(state, GREEN)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#1e1f22"))
    p.drawEllipse(QPointF(50, 50), 13, 13)
    p.setBrush(QColor(color))
    p.drawEllipse(QPointF(50, 50), 10, 10)
    p.end()
    return QIcon(pm)


class AnimatedBeeIcon(QWidget):
    """Header bee icon that gently floats and emits soft sound ripples on voice."""

    def __init__(self, pixmap_path):
        super().__init__()
        self._pm = QPixmap(pixmap_path).scaled(40, 40, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._phase = 0.0
        self._ripple = 0.0
        self._voice = False
        self._muted = False
        self._energy = 0.0
        self.setFixedSize(56, 56)

    def set_state(self, level_db, voice, muted):
        self._voice = voice
        self._muted = muted
        target = max(0.0, min(1.0, (level_db + 70.0) / 55.0)) if not muted else 0.0
        self._energy = 0.72 * self._energy + 0.28 * target
        self._phase += 0.14 if voice else 0.06
        if voice and not muted:
            self._ripple = (self._ripple + 0.045) % 1.0
        else:
            self._ripple = max(0.0, self._ripple - 0.06)
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        cx, cy = self.width() / 2.0, self.height() / 2.0

        # Expanding voice ripple ring
        if self._muted:
            pen = QPen(QColor(218, 55, 60, 140), 2.0)
            p.setPen(pen)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), 22.0, 22.0)
        elif self._ripple > 0.01:
            r = 16.0 + self._ripple * 11.0
            alpha = int((1.0 - self._ripple) * (90 + 130 * self._energy))
            col = QColor(59, 165, 93, max(0, min(255, alpha)))
            p.setPen(QPen(col, 2.0))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, cy), r, r)

        # Gentle floating bob + slight buzz tilt when speaking
        bob = math.sin(self._phase) * (2.6 if self._voice else 1.4)
        tilt = math.sin(self._phase * 2.3) * (6.0 * self._energy) if self._voice else 0.0
        p.save()
        p.translate(cx, cy + bob)
        if tilt:
            p.rotate(tilt)
        if not self._pm.isNull():
            p.drawPixmap(int(-self._pm.width() / 2), int(-self._pm.height() / 2), self._pm)
        p.restore()


class Toggle(QAbstractButton):
    def __init__(self, checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(42, 24)
        self.setCursor(Qt.PointingHandCursor)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._start_anim)

    def _on_anim(self, val):
        self._pos = float(val)
        self.update()

    def _start_anim(self, checked):
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        t = self._pos
        r = int(0x80 + (0x23 - 0x80) * t)
        g = int(0x84 + (0xa5 - 0x84) * t)
        b = int(0x8e + (0x59 - 0x8e) * t)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(r, g, b))
        p.drawRoundedRect(QRectF(0, 0, 42, 24), 12, 12)
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(12.0 + 18.0 * t, 12.0), 9.0, 9.0)


class ThresholdSlider(QWidget):
    changed = Signal(float)
    M = 10

    def __init__(self):
        super().__init__()
        self.value_db = -50.0
        self.level_db = dsp.DB_MIN
        self.gate_open = False
        self.manual = True
        self.setFixedHeight(30)
        self.setCursor(Qt.PointingHandCursor)

    def _x(self, db):
        span = dsp.DB_MAX - dsp.DB_MIN
        return self.M + (db - dsp.DB_MIN) / span * (self.width() - 2 * self.M)

    def _db(self, x):
        span = dsp.DB_MAX - dsp.DB_MIN
        v = dsp.DB_MIN + (x - self.M) / (self.width() - 2 * self.M) * span
        return max(dsp.DB_MIN, min(dsp.DB_MAX, v))

    def set_live(self, level, gate_open):
        self.level_db, self.gate_open = level, gate_open
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        cy, h = self.height() / 2, 6
        x0, x1 = self.M, self.width() - self.M
        hx = self._x(self.value_db)
        lx = self._x(self.level_db)
        p.setPen(Qt.NoPen)
        if self.manual:
            p.setBrush(QColor("#6b5520"))
            p.drawRoundedRect(QRectF(x0, cy - h / 2, hx - x0, h), 3, 3)
            p.setBrush(QColor("#1f5a35"))
            p.drawRoundedRect(QRectF(hx, cy - h / 2, x1 - hx, h), 3, 3)
            p.setBrush(QColor(GOLD))
            p.drawRoundedRect(QRectF(x0, cy - h / 2, max(0, min(lx, hx) - x0), h), 3, 3)
            if lx > hx:
                p.setBrush(QColor(GREEN))
                p.drawRect(QRectF(hx, cy - h / 2, lx - hx, h))
            p.setBrush(QColor("white"))
            p.drawEllipse(QPointF(hx, cy), 9, 9)
        else:
            p.setBrush(QColor("#34363c"))
            p.drawRoundedRect(QRectF(x0, cy - h / 2, x1 - x0, h), 3, 3)
            p.setBrush(QColor(GREEN if self.gate_open else GOLD))
            p.drawRoundedRect(QRectF(x0, cy - h / 2, max(0, lx - x0), h), 3, 3)

    def _set_from_mouse(self, x):
        if not self.manual:
            return
        self.value_db = round(self._db(x), 1)
        self.changed.emit(self.value_db)
        self.update()

    def mousePressEvent(self, e):
        self._set_from_mouse(e.position().x())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self._set_from_mouse(e.position().x())


class SegmentBar(QWidget):
    N = 48

    def __init__(self):
        super().__init__()
        self.frac = 0.0
        self._peak = 0.0
        self._peak_vel = 0.0
        self._phase = 0.0
        self.muted = False
        self.setFixedHeight(34)

    def set_level(self, db, muted=False):
        target = max(0.0, min(1.0, (db + 80.0) / 80.0))
        # Fast attack, smooth exponential decay
        alpha = 0.55 if target > self.frac else 0.22
        self.frac += (target - self.frac) * alpha
        if self.frac >= self._peak:
            self._peak = self.frac
            self._peak_vel = 0.0
        else:
            self._peak_vel += 0.0022
            self._peak = max(self.frac, self._peak - self._peak_vel)
        self._phase += 0.14
        self.muted = muted
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setPen(Qt.NoPen)
        w = self.width() / self.N
        lit = int(self.frac * self.N + 0.5)
        peak_i = int(self._peak * self.N)
        for i in range(self.N):
            if self.muted:
                if i < lit:
                    pulse = int(175 + 55 * math.sin(self._phase))
                    col = QColor(pulse, 55, 60)
                else:
                    col = QColor("#4e5058")
            elif i < lit:
                ratio = i / self.N
                if ratio > 0.85:
                    col = QColor(RED)
                elif ratio > 0.65:
                    col = QColor(GOLD)
                else:
                    col = QColor(GREEN)
            elif i == peak_i and peak_i > 1:
                col = QColor("#f2f3f5")
            else:
                col = QColor("#4e5058")
            p.setBrush(col)
            p.drawRoundedRect(QRectF(i * w + 1, 2, max(2, w - 3), self.height() - 4), 1.5, 1.5)


def row(*widgets, stretch_first=True, spacing=8):
    box = QHBoxLayout()
    box.setContentsMargins(0, 0, 0, 0)
    box.setSpacing(spacing)
    for i, w in enumerate(widgets):
        box.addWidget(w, 1 if (i == 0 and stretch_first) else 0)
    return box


def lbl(text="", name=None, wrap=True):
    l = QLabel(text)
    if name:
        l.setObjectName(name)
    l.setWordWrap(wrap)
    return l


class Main(QWidget):
    def __init__(self, app, tray_only=False):
        super().__init__()
        self._app = app
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(res("icon.ico")))
        self.setMinimumWidth(600)
        self.resize(620, 760)
        self.setStyleSheet(STYLE)

        self.cfg = self._load()
        self.lang = self.cfg.get("lang", "ru")
        self.engine = dsp.Engine(denoiser_id=self.cfg.get("denoiser", "rnnoise"))
        self.testing = False
        self._playing_which = None
        self._last_rec_dir = None
        self._last_reconnect_ts = 0.0
        self._tray_state = None

        self._build()
        self._tray()
        self._apply_texts()
        self._apply_cfg_to_engine()
        self._start_engine()

        self.hotkeys = GlobalHotkeys(self._app, self)
        self.hotkeys.mute_triggered.connect(self._toggle_mute)
        self.hotkeys.denoise_triggered.connect(self._toggle_denoise_hotkey)
        self.hotkeys.set_enabled(self.cfg.get("hotkeys", True), hwnd=self.winId())

        t = QTimer(self)
        t.timeout.connect(self._tick)
        t.start(33)
        if not tray_only:
            self.show()

    def _t(self, key, **kwargs):
        return tr(self.lang, key, **kwargs)

    def _load(self):
        d = {
            "lang": "ru",
            "mic": "", "out": "", "mon": "",
            "gain": 100, "mon_gain": 100,
            "threshold": -50.0, "auto": True,
            "denoise": True, "denoiser": "rnnoise", "denoise_mix": 100,
            "hpf": True, "hpf_cutoff": 80,
            "compressor": False,
            "hold_ms": 400, "release_ms": 200,
            "hotkeys": True,
        }
        try:
            with open(CFG_PATH, encoding="utf-8") as f:
                d.update(json.load(f))
        except Exception:
            pass
        return d

    def _save(self):
        try:
            os.makedirs(CFG_DIR, exist_ok=True)
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        v = QVBoxLayout(content)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(10)

        # Header
        head = QHBoxLayout()
        self.bee_icon = AnimatedBeeIcon(res("icon512.png"))
        head.addWidget(self.bee_icon)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(lbl(APP_NAME, "h1", False))
        self.engine_lbl = lbl("", "muted", False)
        titles.addWidget(self.engine_lbl)
        head.addLayout(titles, 1)

        self.btn_refresh = QPushButton("↻")
        self.btn_refresh.setObjectName("secondary")
        self.btn_refresh.setFixedWidth(38)
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self._refresh_devices)
        head.addWidget(self.btn_refresh)

        self.btn_lang = QPushButton("EN" if self.lang == "ru" else "RU")
        self.btn_lang.setObjectName("secondary")
        self.btn_lang.setFixedWidth(44)
        self.btn_lang.setCursor(Qt.PointingHandCursor)
        self.btn_lang.clicked.connect(self._toggle_lang)
        head.addWidget(self.btn_lang)
        v.addLayout(head)

        # VB-CABLE warning banner
        self.vb_warn = lbl("", "warn", True)
        self.vb_warn.setOpenExternalLinks(True)
        v.addWidget(self.vb_warn)

        # Presets row
        self.lb_presets = lbl("", "title", False)
        self.btn_p_calls = QPushButton()
        self.btn_p_gaming = QPushButton()
        self.btn_p_stream = QPushButton()
        for b, key in ((self.btn_p_calls, "calls"), (self.btn_p_gaming, "gaming"), (self.btn_p_stream, "stream")):
            b.setObjectName("secondary")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self._apply_preset(k))
        pr = QHBoxLayout()
        pr.setSpacing(8)
        pr.addWidget(self.btn_p_calls, 1)
        pr.addWidget(self.btn_p_gaming, 1)
        pr.addWidget(self.btn_p_stream, 1)
        v.addWidget(self.lb_presets)
        v.addLayout(pr)

        # Devices
        self.cb_mic, self.cb_out, self.cb_mon = QComboBox(), QComboBox(), QComboBox()
        self.lb_mic = lbl("", "title", False)
        self.lb_out = lbl("", "title", False)
        self.lb_mon = lbl("", "title", False)
        v.addWidget(self.lb_mic)
        v.addWidget(self.cb_mic)
        v.addWidget(self.lb_out)
        v.addWidget(self.cb_out)
        v.addWidget(self.lb_mon)
        v.addWidget(self.cb_mon)
        self._populate_devices()
        for cb in (self.cb_mic, self.cb_out, self.cb_mon):
            cb.currentIndexChanged.connect(self._devices_changed)

        # Mute button
        self.btn_mute = QPushButton()
        self.btn_mute.setCursor(Qt.PointingHandCursor)
        self.btn_mute.clicked.connect(self._toggle_mute)
        v.addSpacing(4)
        v.addWidget(self.btn_mute)

        # Denoise + Engine + Strength
        self.lb_dn = lbl("", "title")
        self.tg_dn = Toggle(self.cfg["denoise"])
        v.addSpacing(4)
        v.addLayout(row(self.lb_dn, self.tg_dn))

        self.lb_engine = lbl("", "muted", False)
        self.cb_engine = QComboBox()
        self.cb_engine.setMinimumWidth(200)
        self._populate_engines()
        v.addLayout(row(self.lb_engine, self.cb_engine, stretch_first=True))

        self.lb_dn_mix = lbl("", "muted", False)
        self.sl_dn_mix = QSlider(Qt.Horizontal)
        self.sl_dn_mix.setRange(0, 100)
        self.sl_dn_mix.setValue(int(self.cfg["denoise_mix"]))
        v.addWidget(self.lb_dn_mix)
        v.addWidget(self.sl_dn_mix)

        # Voice cleanup toggles (HPF & Compressor)
        self.lb_hpf = lbl("", "title")
        self.tg_hpf = Toggle(self.cfg["hpf"])
        v.addLayout(row(self.lb_hpf, self.tg_hpf))

        self.lb_comp = lbl("", "title")
        self.tg_comp = Toggle(self.cfg["compressor"])
        v.addLayout(row(self.lb_comp, self.tg_comp))

        # Auto sensitivity + threshold
        self.lb_auto = lbl("", "title")
        self.tg_auto = Toggle(self.cfg["auto"])
        v.addLayout(row(self.lb_auto, self.tg_auto))
        self.thr = ThresholdSlider()
        self.thr.value_db = float(self.cfg["threshold"])
        self.thr.manual = not self.cfg["auto"]
        v.addWidget(self.thr)

        # Mic & Monitor gain
        self.sl_gain = QSlider(Qt.Horizontal)
        self.sl_gain.setRange(0, 200)
        self.sl_gain.setValue(int(self.cfg["gain"]))
        self.sl_mon = QSlider(Qt.Horizontal)
        self.sl_mon.setRange(0, 200)
        self.sl_mon.setValue(int(self.cfg["mon_gain"]))
        self.lb_gain, self.lb_mon_gain = lbl("", "title", False), lbl("", "title", False)
        cols = QHBoxLayout()
        for lab, sl in ((self.lb_gain, self.sl_gain), (self.lb_mon_gain, self.sl_mon)):
            c = QVBoxLayout()
            c.addWidget(lab)
            c.addWidget(sl)
            cols.addLayout(c, 1)
            cols.addSpacing(12)
        v.addLayout(cols)

        # Collapsible Advanced Panel
        self.btn_adv = QPushButton()
        self.btn_adv.setObjectName("link")
        self.btn_adv.setCursor(Qt.PointingHandCursor)
        self.btn_adv.clicked.connect(self._toggle_advanced)
        v.addWidget(self.btn_adv)

        self.adv_panel = QFrame()
        self.adv_panel.setObjectName("panel")
        av = QVBoxLayout(self.adv_panel)
        av.setContentsMargins(12, 10, 12, 10)
        av.setSpacing(8)

        self.lb_hpf_cut = lbl("", "muted", False)
        self.sl_hpf_cut = QSlider(Qt.Horizontal)
        self.sl_hpf_cut.setRange(60, 150)
        self.sl_hpf_cut.setValue(int(self.cfg["hpf_cutoff"]))
        av.addWidget(self.lb_hpf_cut)
        av.addWidget(self.sl_hpf_cut)

        self.lb_hold = lbl("", "muted", False)
        self.sl_hold = QSlider(Qt.Horizontal)
        self.sl_hold.setRange(50, 1000)
        self.sl_hold.setSingleStep(50)
        self.sl_hold.setValue(int(self.cfg["hold_ms"]))
        av.addWidget(self.lb_hold)
        av.addWidget(self.sl_hold)

        self.lb_rel = lbl("", "muted", False)
        self.sl_rel = QSlider(Qt.Horizontal)
        self.sl_rel.setRange(50, 600)
        self.sl_rel.setSingleStep(25)
        self.sl_rel.setValue(int(self.cfg["release_ms"]))
        av.addWidget(self.lb_rel)
        av.addWidget(self.sl_rel)

        self.chk_hotkeys = QCheckBox()
        self.chk_hotkeys.setChecked(bool(self.cfg.get("hotkeys", True)))
        av.addWidget(self.chk_hotkeys)
        self.adv_panel.setVisible(False)
        v.addWidget(self.adv_panel)

        # Mic Test & Before/After Recording
        v.addSpacing(4)
        self.btn_test = QPushButton()
        self.btn_test.setCursor(Qt.PointingHandCursor)
        self.bar = SegmentBar()
        v.addLayout(row(self.btn_test, self.bar, stretch_first=False))

        rec_row = QHBoxLayout()
        rec_row.setSpacing(8)
        self.btn_rec = QPushButton()
        self.btn_rec.setCursor(Qt.PointingHandCursor)
        self.btn_rec.clicked.connect(self._record)
        self.btn_play_raw = QPushButton()
        self.btn_play_raw.setObjectName("secondary")
        self.btn_play_raw.setCursor(Qt.PointingHandCursor)
        self.btn_play_raw.setEnabled(False)
        self.btn_play_raw.clicked.connect(lambda: self._toggle_play("raw"))
        self.btn_play_proc = QPushButton()
        self.btn_play_proc.setObjectName("secondary")
        self.btn_play_proc.setCursor(Qt.PointingHandCursor)
        self.btn_play_proc.setEnabled(False)
        self.btn_play_proc.clicked.connect(lambda: self._toggle_play("proc"))
        self.btn_open_dir = QPushButton()
        self.btn_open_dir.setObjectName("secondary")
        self.btn_open_dir.setCursor(Qt.PointingHandCursor)
        self.btn_open_dir.setEnabled(False)
        self.btn_open_dir.clicked.connect(self._open_rec_folder)
        rec_row.addWidget(self.btn_rec, 2)
        rec_row.addWidget(self.btn_play_raw, 1)
        rec_row.addWidget(self.btn_play_proc, 1)
        rec_row.addWidget(self.btn_open_dir, 0)
        v.addLayout(rec_row)

        self.rec_lbl = lbl("", "ok")
        self.rec_lbl.setVisible(False)
        v.addWidget(self.rec_lbl)

        self.err_lbl = lbl("", "err")
        v.addWidget(self.err_lbl)

        self.chk_auto = QCheckBox()
        self.chk_auto.setChecked(self._autostart_get())
        v.addWidget(self.chk_auto)
        v.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        # Signals
        self.tg_dn.toggled.connect(self._settings_changed)
        self.cb_engine.currentIndexChanged.connect(self._engine_changed)
        self.sl_dn_mix.valueChanged.connect(self._settings_changed)
        self.tg_hpf.toggled.connect(self._settings_changed)
        self.tg_comp.toggled.connect(self._settings_changed)
        self.tg_auto.toggled.connect(self._settings_changed)
        self.thr.changed.connect(self._settings_changed)
        self.sl_gain.valueChanged.connect(self._settings_changed)
        self.sl_mon.valueChanged.connect(self._settings_changed)
        self.sl_hpf_cut.valueChanged.connect(self._settings_changed)
        self.sl_hold.valueChanged.connect(self._settings_changed)
        self.sl_rel.valueChanged.connect(self._settings_changed)
        self.chk_hotkeys.toggled.connect(self._hotkeys_toggled)
        self.btn_test.clicked.connect(self._toggle_test)
        self.chk_auto.toggled.connect(self._autostart_set)

    def _populate_engines(self):
        self.cb_engine.blockSignals(True)
        self.cb_engine.clear()
        active_id = getattr(self.engine.denoiser, "id", self.cfg.get("denoiser", "rnnoise"))
        sel_idx = 0
        for idx, (eid, name, _installed) in enumerate(dsp.available_denoisers()):
            self.cb_engine.addItem(name, eid)
            if eid == active_id:
                sel_idx = idx
        self.cb_engine.setCurrentIndex(sel_idx)
        self.cb_engine.blockSignals(False)

    def _populate_devices(self):
        for cb in (self.cb_mic, self.cb_out, self.cb_mon):
            cb.blockSignals(True)
            cb.clear()
        ins, outs = dsp.list_devices("input"), dsp.list_devices("output")
        for i, n in ins:
            self.cb_mic.addItem(n, i)
        self.cb_out.addItem(self._t("no_out"), None)
        for i, n in outs:
            self.cb_out.addItem(n, i)
            self.cb_mon.addItem(n, i)
        self._select(self.cb_mic, self.cfg["mic"], dsp.default_device("input"))
        self._select(self.cb_mon, self.cfg["mon"], dsp.default_device("output"))
        self._select_out()
        self.vb_warn.setVisible(not dsp.has_virtual_cable(outs))
        for cb in (self.cb_mic, self.cb_out, self.cb_mon):
            cb.blockSignals(False)

    def _refresh_devices(self):
        self._populate_devices()
        self._start_engine()

    def _select(self, cb, name, default_idx):
        for k in range(cb.count()):
            if name and cb.itemText(k) == name:
                cb.setCurrentIndex(k)
                return
        for k in range(cb.count()):
            if cb.itemData(k) == default_idx:
                cb.setCurrentIndex(k)
                return

    def _select_out(self):
        name = self.cfg["out"]
        for k in range(self.cb_out.count()):
            if name and self.cb_out.itemText(k) == name:
                self.cb_out.setCurrentIndex(k)
                return
        if name == self._t("no_out"):
            return
        for k in range(self.cb_out.count()):
            if "CABLE Input" in self.cb_out.itemText(k):
                self.cb_out.setCurrentIndex(k)
                return
        self.cb_out.setCurrentIndex(0)

    def _tray(self):
        self.tray = QSystemTrayIcon(make_tray_icon("active"), self)
        self.tray.setToolTip(APP_NAME)
        menu = QMenu()
        self.a_open = QAction(self)
        self.a_open.triggered.connect(self.show_window)
        self.a_mute = QAction(self, checkable=True)
        self.a_mute.triggered.connect(self._toggle_mute)
        self.a_dn = QAction(self, checkable=True)
        self.a_dn.setChecked(self.cfg["denoise"])
        self.a_dn.toggled.connect(self.tg_dn.setChecked)
        self.a_quit = QAction(self)
        self.a_quit.triggered.connect(self.quit_app)
        menu.addAction(self.a_open)
        menu.addAction(self.a_mute)
        menu.addAction(self.a_dn)
        menu.addSeparator()
        menu.addAction(self.a_quit)
        self.tray.setContextMenu(menu)
        self._menu = menu
        self.tray.activated.connect(
            lambda r: self.show_window() if r in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        self.tray.show()

    def _update_tray_icon(self):
        if self.engine.muted:
            state = "muted"
        elif self.engine.denoise:
            state = "active"
        else:
            state = "bypass"
        if state != self._tray_state:
            self._tray_state = state
            self.tray.setIcon(make_tray_icon(state))

    def _apply_texts(self):
        self.btn_refresh.setToolTip(self._t("refresh_devices"))
        self.btn_lang.setText("EN" if self.lang == "ru" else "RU")
        self.vb_warn.setText(self._t("vbcable_warn"))
        self.lb_presets.setText(self._t("presets"))
        self.btn_p_calls.setText(self._t("preset_calls"))
        self.btn_p_gaming.setText(self._t("preset_gaming"))
        self.btn_p_stream.setText(self._t("preset_stream"))
        self.lb_mic.setText(self._t("mic"))
        self.lb_out.setText(self._t("output"))
        self.lb_mon.setText(self._t("monitor"))
        if self.cb_out.count() > 0 and self.cb_out.itemData(0) is None:
            self.cb_out.setItemText(0, self._t("no_out"))
        self.lb_dn.setText(self._t("denoise"))
        self.lb_engine.setText(self._t("denoise_engine"))
        self.lb_hpf.setText(self._t("hpf"))
        self.lb_comp.setText(self._t("compressor"))
        self.lb_auto.setText(self._t("auto_sens"))
        self.btn_adv.setText(self._t("advanced_hide" if self.adv_panel.isVisible() else "advanced_show"))
        self.chk_hotkeys.setText(self._t("hotkeys_enable"))
        self.btn_test.setText(self._t("test_stop" if self.testing else "test_start"))
        if self.btn_rec.isEnabled():
            self.btn_rec.setText(self._t("rec_start"))
        self.btn_open_dir.setText(self._t("open_folder"))
        self.chk_auto.setText(self._t("autostart"))
        self.a_open.setText(self._t("tray_open"))
        self.a_mute.setText(self._t("tray_mute"))
        self.a_dn.setText(self._t("tray_denoise"))
        self.a_quit.setText(self._t("tray_quit"))
        self._populate_engines()
        self._refresh_labels()
        self._refresh_mute_ui()
        self._refresh_play_buttons()

    def _toggle_lang(self):
        self.lang = "en" if self.lang == "ru" else "ru"
        self.cfg["lang"] = self.lang
        self._save()
        self._apply_texts()

    def _toggle_advanced(self):
        vis = not self.adv_panel.isVisible()
        self.adv_panel.setVisible(vis)
        self.btn_adv.setText(self._t("advanced_hide" if vis else "advanced_show"))

    def _apply_preset(self, key):
        p = PRESETS.get(key)
        if not p:
            return
        self.tg_dn.setChecked(p["denoise"])
        self.sl_dn_mix.setValue(p["denoise_mix"])
        self.tg_hpf.setChecked(p["hpf"])
        self.sl_hpf_cut.setValue(p["hpf_cutoff"])
        self.tg_comp.setChecked(p["compressor"])
        self.tg_auto.setChecked(p["auto"])
        if "threshold" in p:
            self.thr.value_db = p["threshold"]
        self.sl_hold.setValue(p["hold_ms"])
        self.sl_rel.setValue(p["release_ms"])
        self._settings_changed()

    def show_window(self):
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        e.ignore()
        self.hide()

    def quit_app(self):
        self.hotkeys.unregister_all()
        self.engine.stop()
        self.tray.hide()
        QApplication.quit()

    def _refresh_labels(self):
        self.lb_gain.setText(self._t("mic_gain", val=self.sl_gain.value()))
        self.lb_mon_gain.setText(self._t("mon_gain", val=self.sl_mon.value()))
        self.lb_dn_mix.setText(self._t("denoise_mix", val=self.sl_dn_mix.value()))
        self.lb_hpf_cut.setText(self._t("hpf_cutoff", val=self.sl_hpf_cut.value()))
        self.lb_hold.setText(self._t("gate_hold", val=self.sl_hold.value()))
        self.lb_rel.setText(self._t("gate_release", val=self.sl_rel.value()))
        if self.engine.muted:
            self.engine_lbl.setText(self._t("engine_status_muted", engine=self.engine.engine_name))
        else:
            self.engine_lbl.setText(
                self._t("engine_status", engine=self.engine.engine_name, latency=self.engine.estimated_latency_ms))

    def _refresh_mute_ui(self):
        m = self.engine.muted
        self.btn_mute.setText(self._t("unmute_btn" if m else "mute_btn"))
        self.btn_mute.setObjectName("stop" if m else "secondary")
        self.btn_mute.style().unpolish(self.btn_mute)
        self.btn_mute.style().polish(self.btn_mute)
        self.a_mute.blockSignals(True)
        self.a_mute.setChecked(m)
        self.a_mute.blockSignals(False)
        self._update_tray_icon()

    def _toggle_mute(self):
        self.engine.muted = not self.engine.muted
        self._refresh_mute_ui()
        self._refresh_labels()

    def _toggle_denoise_hotkey(self):
        self.tg_dn.setChecked(not self.tg_dn.isChecked())

    def _hotkeys_toggled(self, on):
        self.cfg["hotkeys"] = bool(on)
        self._save()
        self.hotkeys.set_enabled(bool(on), hwnd=self.winId())

    def _engine_changed(self, *_):
        eid = self.cb_engine.currentData()
        if not eid:
            return
        self.engine.set_denoiser(eid)
        actual_id = getattr(self.engine.denoiser, "id", eid)
        self.cfg["denoiser"] = actual_id
        self._save()
        if actual_id != eid:
            self._populate_engines()
        self._refresh_labels()

    def _apply_cfg_to_engine(self):
        e = self.engine
        e.denoise = self.tg_dn.isChecked()
        e.denoise_mix = self.sl_dn_mix.value() / 100.0
        e.hpf_enabled = self.tg_hpf.isChecked()
        e.hpf_cutoff = float(self.sl_hpf_cut.value())
        e.compressor_enabled = self.tg_comp.isChecked()
        e.auto = self.tg_auto.isChecked()
        e.threshold_db = self.thr.value_db
        e.mic_gain = self.sl_gain.value() / 100.0
        e.monitor_gain = self.sl_mon.value() / 100.0
        e.hold_ms = self.sl_hold.value()
        e.release_ms = self.sl_rel.value()
        self.thr.manual = not e.auto

    def _settings_changed(self, *_):
        self._apply_cfg_to_engine()
        self.a_dn.blockSignals(True)
        self.a_dn.setChecked(self.tg_dn.isChecked())
        self.a_dn.blockSignals(False)
        self.cfg.update(
            denoise=self.tg_dn.isChecked(),
            denoise_mix=self.sl_dn_mix.value(),
            hpf=self.tg_hpf.isChecked(),
            hpf_cutoff=self.sl_hpf_cut.value(),
            compressor=self.tg_comp.isChecked(),
            auto=self.tg_auto.isChecked(),
            threshold=self.thr.value_db,
            gain=self.sl_gain.value(),
            mon_gain=self.sl_mon.value(),
            hold_ms=self.sl_hold.value(),
            release_ms=self.sl_rel.value(),
        )
        self._save()
        self._refresh_labels()
        self._update_tray_icon()
        self.thr.update()

    def _devices_changed(self, *_):
        self.cfg.update(mic=self.cb_mic.currentText(), out=self.cb_out.currentText(), mon=self.cb_mon.currentText())
        self._save()
        self._start_engine()
        self._refresh_labels()

    def _start_engine(self):
        was = self.testing
        self.engine.start(self.cb_mic.currentData(), self.cb_out.currentData(), self.cb_mon.currentData())
        if was:
            self.engine.set_monitor(True)

    def _toggle_test(self):
        self.testing = not self.testing
        if self.testing and not self.engine.set_monitor(True):
            self.testing = False
        if not self.testing:
            self.engine.set_monitor(False)
        self.btn_test.setText(self._t("test_stop" if self.testing else "test_start"))
        self.btn_test.setObjectName("stop" if self.testing else "")
        self.btn_test.style().unpolish(self.btn_test)
        self.btn_test.style().polish(self.btn_test)

    def _record(self):
        self.engine.stop_playback()
        self._playing_which = None
        self._refresh_play_buttons()
        self.btn_rec.setEnabled(False)
        self._rec_left = 8
        self.btn_rec.setText(f"{self._t('rec_running')} {self._rec_left}s")
        self.engine.rec_start()
        self._rec_timer = QTimer(self)
        self._rec_timer.timeout.connect(self._record_step)
        self._rec_timer.start(1000)

    def _record_step(self):
        self._rec_left -= 1
        if self._rec_left > 0:
            self.btn_rec.setText(f"{self._t('rec_running')} {self._rec_left}s")
        else:
            self._rec_timer.stop()
            self._record_done()

    def _record_done(self):
        desk = os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(desk):
            desk = os.path.expanduser("~")
        self._last_rec_dir = desk
        p_raw = os.path.join(desk, "BzzBzz_before.wav")
        p_proc = os.path.join(desk, "BzzBzz_after.wav")
        ok = self.engine.rec_stop(p_raw, p_proc)
        self.btn_rec.setEnabled(True)
        self.btn_rec.setText(self._t("rec_start"))
        if ok:
            self.btn_play_raw.setEnabled(True)
            self.btn_play_proc.setEnabled(True)
            self.btn_open_dir.setEnabled(True)
            self.rec_lbl.setText(self._t("rec_saved", path=desk))
            self.rec_lbl.setVisible(True)

    def _toggle_play(self, which):
        if self._playing_which == which and self.engine.is_playing_recording:
            self.engine.stop_playback()
            self._playing_which = None
        else:
            mon_dev = self.cb_mon.currentData()
            if self.engine.play_recording(which, device=mon_dev):
                self._playing_which = which
            else:
                self._playing_which = None
        self._refresh_play_buttons()

    def _refresh_play_buttons(self):
        playing = self.engine.is_playing_recording
        if not playing:
            self._playing_which = None
        self.btn_play_raw.setText(self._t("play_stop" if self._playing_which == "raw" else "play_before"))
        self.btn_play_proc.setText(self._t("play_stop" if self._playing_which == "proc" else "play_after"))

    def _open_rec_folder(self):
        if self._last_rec_dir and os.path.isdir(self._last_rec_dir):
            try:
                os.startfile(self._last_rec_dir)
            except Exception:
                pass

    def _tick(self):
        # Auto-reconnect if USB mic stalled/disconnected
        now = time.monotonic()
        if not self.engine.is_stream_healthy() and (now - self._last_reconnect_ts) > 4.0:
            self._last_reconnect_ts = now
            if self.cb_mic.currentData() is not None:
                self.err_lbl.setText(self._t("reconnecting"))
                self._populate_devices()
                self._start_engine()

        if self._playing_which and not self.engine.is_playing_recording:
            self._refresh_play_buttons()

        if not self.isVisible():
            return
        e = self.engine
        self.bee_icon.set_state(e.level_db, e.gate_open, e.muted)
        self.thr.set_live(e.level_db, e.gate_open)
        self.bar.set_level(e.level_db, muted=e.muted)
        self.err_lbl.setText(e.error)
        self._refresh_labels()

    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

    def _autostart_get(self):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY) as k:
                winreg.QueryValueEx(k, "BzzBzz")
            return True
        except Exception:
            return False

    def _autostart_set(self, on):
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                if on:
                    if getattr(sys, "frozen", False):
                        cmd = f'"{sys.executable}" --tray'
                    else:
                        pyw = sys.executable.replace("python.exe", "pythonw.exe")
                        cmd = f'"{pyw}" "{os.path.abspath(__file__)}" --tray'
                    winreg.SetValueEx(k, "BzzBzz", 0, winreg.REG_SZ, cmd)
                else:
                    winreg.DeleteValue(k, "BzzBzz")
        except Exception:
            pass


def _run_selftest():
    import traceback
    lines = []
    try:
        import numpy as np
        d = dsp.RNNoiseDenoiser()
        y, p = d.process(np.zeros(dsp.BLOCK, dtype=np.float32) + 0.01)
        assert len(y) == dsp.BLOCK, f"Bad RNNoise output len: {len(y)}"
        s = dsp.SpectralDenoiser()
        ys, _ = s.process(np.zeros(dsp.BLOCK, dtype=np.float32) + 0.01)
        assert len(ys) == dsp.BLOCK
        h = dsp.HighPassFilter(80.0)
        assert len(h.process(ys)) == dsp.BLOCK
        c = dsp.VoiceCompressor()
        assert len(c.process(ys, True)) == dsp.BLOCK
        lines.append(f"SELFTEST OK: RNNoise={d.name}, prob={p}")
        code = 0
    except Exception:
        lines.append("SELFTEST FAILED:\n" + traceback.format_exc())
        code = 1
    out = "\n".join(lines)
    try:
        with open("selftest.log", "w", encoding="utf-8") as f:
            f.write(out)
    except Exception:
        pass
    try:
        print(out)
    except Exception:
        pass
    return code


def main():
    if "--selftest" in sys.argv:
        return _run_selftest()
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("bzzbzz.app")
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    lock = QLockFile(os.path.join(tempfile.gettempdir(), "bzzbzz.lock"))
    if not lock.tryLock(100):
        return 0
    w = Main(app, tray_only="--tray" in sys.argv)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
