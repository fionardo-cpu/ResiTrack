"""Clean minimalist dialogs: Add Waybills & Settings."""
from __future__ import annotations

import webbrowser
from datetime import date, datetime, timedelta

from PySide6.QtCore import QDate, QRegularExpression, Qt
from PySide6.QtGui import QIcon, QRegularExpressionValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .config import assets_dir
from .couriers import detect_courier, normalize_resi
from .icons import svg_icon
from .models import COURIERS, format_date_short, resolve_date_range
from .scalev_api import ScalevClient
from .theme import apply_spinbox_cursors, apply_ui_cursors, apply_windows_titlebar_theme, get_tokens

ICON_PATH = assets_dir() / "icon.png"


def _parent_is_dark(parent) -> bool:
    return getattr(parent, "current_theme", "light") == "dark"


def _style_form(form: QFormLayout) -> None:
    """Apply consistent DKV spacing & full-width growth to every QFormLayout."""
    form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    form.setFormAlignment(Qt.AlignTop)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(12)


class AddDialog(QDialog):
    """Input resi baru (satuan atau banyak baris sekaligus)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tambah Nomor Resi")
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.resize(540, 460)
        self.setMinimumSize(460, 400)
        is_dark = _parent_is_dark(parent)
        apply_windows_titlebar_theme(self, is_dark)
        t = get_tokens(is_dark)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(14)

        info = QLabel(
            "Masukkan 1 resi per baris. Bisa langsung sertakan username &amp; no. pesanan "
            "dengan format: <code>resi, username, no_pesanan</code><br>"
            f"<span style='color:{t['text_muted']}; font-size:11.5px;'>"
            "Contoh: <code>SPXID041234567890, toko_budi, 251120ABCDEF12</code></span>"
        )
        info.setWordWrap(True)
        lay.addWidget(info)

        self.text = QPlainTextEdit()
        self.text.setCursor(Qt.IBeamCursor)
        self.text.setPlaceholderText(
            "SPXID041234567890\n"
            "CM12345678901234, buyer_sari\n"
            "10001234567890, pembeli_setia, 251120XXXX"
        )
        lay.addWidget(self.text, 1)

        form = QFormLayout()
        _style_form(form)
        self.courier = QComboBox()
        self.courier.setCursor(Qt.PointingHandCursor)
        self.courier.setMinimumHeight(36)
        self.courier.addItems(["(Deteksi Otomatis)"] + COURIERS)
        form.addRow("Ekspedisi:", self.courier)

        self.username = QLineEdit()
        self.username.setCursor(Qt.IBeamCursor)
        self.username.setMinimumHeight(36)
        self.username.setPlaceholderText("Dipakai jika baris di atas tidak berisi username")
        form.addRow("Username Buyer:", self.username)
        lay.addLayout(form)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = bb.button(QDialogButtonBox.Ok)
        cancel_btn = bb.button(QDialogButtonBox.Cancel)
        ok_btn.setText("Simpan Resi")
        cancel_btn.setText("Batal")
        ok_btn.setObjectName("PrimaryBtn")
        cancel_btn.setObjectName("SecondaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        bb.accepted.connect(self._on_accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        apply_ui_cursors(self)

    def _on_accept(self):
        if not self.records():
            QMessageBox.warning(self, "Input Kosong", "Masukkan minimal satu nomor resi yang valid.")
            return
        self.accept()

    def records(self) -> list[dict]:
        forced = self.courier.currentText() if self.courier.currentIndex() > 0 else ""
        out = []
        for line in self.text.toPlainText().splitlines():
            parts = [p.strip() for p in line.replace(";", ",").replace("\t", ",").split(",")]
            if not parts or not parts[0]:
                continue
            resi = normalize_resi(parts[0])
            if not resi:
                continue
            out.append({
                "resi": resi,
                "courier": forced or detect_courier(resi),
                "buyer_username": (parts[1] if len(parts) > 1 else "") or self.username.text().strip(),
                "order_sn": parts[2] if len(parts) > 2 else "",
                "order_source": "manual",
            })
        return out


class SettingsDialog(QDialog):
    def __init__(self, settings: dict, shopee_client_factory, parent=None, scalev_factory=None):
        super().__init__(parent)
        self.s = dict(settings)
        self.factory = shopee_client_factory
        self.scalev_factory = scalev_factory or (lambda s: ScalevClient(s))
        self._is_dark = _parent_is_dark(parent)
        self.setWindowTitle("Pengaturan ResiTrack")
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.resize(680, 680)
        self.setMinimumSize(620, 580)

        apply_windows_titlebar_theme(self, self._is_dark)
        t = get_tokens(self._is_dark)

        tabs = QTabWidget()
        tabs.tabBar().setCursor(Qt.PointingHandCursor)

        # ---- Tab 1: Tampilan & Umum
        w_gen = QWidget()
        f_gen = QFormLayout(w_gen)
        f_gen.setContentsMargins(18, 20, 18, 18)
        _style_form(f_gen)

        self.theme_combo = QComboBox()
        self.theme_combo.setCursor(Qt.PointingHandCursor)
        self.theme_combo.setMinimumHeight(36)
        self.theme_combo.addItem("Tema Terang (Light Mode)", "light")
        self.theme_combo.addItem("Tema Gelap (Dark Mode)", "dark")
        current_theme = self.s.get("theme", "light")
        self.theme_combo.setCurrentIndex(1 if current_theme == "dark" else 0)
        f_gen.addRow("Pilihan Tema:", self.theme_combo)

        self.auto = QSpinBox()
        self.auto.setMinimumHeight(36)
        self.auto.setRange(0, 1440)
        self.auto.setSuffix(" menit (0 = mati)")
        self.auto.setValue(int(self.s.get("auto_refresh_minutes", 15)))
        apply_spinbox_cursors(self.auto)
        auto_wrap = QVBoxLayout()
        auto_wrap.setSpacing(4)
        auto_wrap.addWidget(self.auto)
        auto_hint = QLabel("Interval sinkronisasi otomatis status kurir di latar belakang.")
        auto_hint.setObjectName("MutedText")
        auto_wrap.addWidget(auto_hint)
        f_gen.addRow("Auto lacak ulang:", auto_wrap)

        self.delay = QDoubleSpinBox()
        self.delay.setMinimumHeight(36)
        self.delay.setRange(0, 10)
        self.delay.setSingleStep(0.5)
        self.delay.setSuffix(" detik")
        self.delay.setValue(float(self.s.get("request_delay_seconds", 1.0)))
        apply_spinbox_cursors(self.delay)
        delay_wrap = QVBoxLayout()
        delay_wrap.setSpacing(4)
        delay_wrap.addWidget(self.delay)
        delay_hint = QLabel("Jeda sopan antar permintaan kurir saat melacak banyak paket.")
        delay_hint.setObjectName("MutedText")
        delay_wrap.addWidget(delay_hint)
        f_gen.addRow("Jeda antar cek:", delay_wrap)

        tabs.addTab(w_gen, svg_icon("sliders", t["text_secondary"], 15), "Tampilan && Umum")

        # ---- Tab 2: Ekspedisi / Gateway
        w_cour = QWidget()
        v_cour = QVBoxLayout(w_cour)
        v_cour.setContentsMargins(18, 20, 18, 18)
        v_cour.setSpacing(16)

        cour_card = QFrame()
        cour_card.setObjectName("InfoCard")
        cc_lay = QVBoxLayout(cour_card)
        cc_lay.setContentsMargins(14, 12, 14, 12)
        info_cour = QLabel(
            "<b>Status Koneksi Ekspedisi:</b><br>"
            "• <b>SPX &amp; Anteraja:</b> Terhubung langsung ke endpoint publik kurir (gratis &amp; instan).<br>"
            "• <b>JNE &amp; POS:</b> Menggunakan gateway komunitas ZPI secara otomatis.<br>"
            "• <b>BinderByte (Opsional):</b> Isi API key pribadi sebagai cadangan untuk JNE/POS."
        )
        info_cour.setWordWrap(True)
        cc_lay.addWidget(info_cour)
        v_cour.addWidget(cour_card)

        f_cour = QFormLayout()
        _style_form(f_cour)

        self.bb_key = QLineEdit(self.s.get("binderbyte_api_key", ""))
        self.bb_key.setCursor(Qt.IBeamCursor)
        self.bb_key.setMinimumHeight(36)
        self.bb_key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.bb_key.setPlaceholderText("Masukkan API key BinderByte (opsional)")
        f_cour.addRow("API Key BinderByte:", self.bb_key)

        self.bb_fb = QCheckBox("Gunakan BinderByte sebagai cadangan saat endpoint utama gagal")
        self.bb_fb.setCursor(Qt.PointingHandCursor)
        self.bb_fb.setChecked(bool(self.s.get("use_binderbyte_fallback", True)))
        f_cour.addRow("", self.bb_fb)

        v_cour.addLayout(f_cour)
        v_cour.addStretch(1)
        tabs.addTab(w_cour, svg_icon("truck", t["text_secondary"], 15), "Ekspedisi")

        # ---- Tab 3: Shopee Open Platform (Scroll-protected, crisp DKV cards)
        shp_scroll = QScrollArea()
        shp_scroll.setWidgetResizable(True)
        shp_scroll.setFrameShape(QFrame.NoFrame)
        shp_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        w_shp = QWidget()
        v_shp = QVBoxLayout(w_shp)
        v_shp.setSizeConstraint(QLayout.SetMinimumSize)
        v_shp.setContentsMargins(18, 18, 18, 18)
        v_shp.setSpacing(14)

        info_shp = QLabel(
            "Sambungkan dengan <b>Shopee Open Platform</b> agar pesanan dan <b>username buyer</b> "
            "ditarik otomatis.<br>"
            f"Daftar di <a href='https://open.shopee.com' style='color:{t['accent']}; text-decoration:none;'>"
            "open.shopee.com</a> (Seller In-House System), lalu isi kredensial aplikasi di bawah:"
        )
        info_shp.setWordWrap(True)
        info_shp.setOpenExternalLinks(True)
        v_shp.addWidget(info_shp)

        lbl_cred = QLabel("KREDENSIAL APLIKASI")
        lbl_cred.setObjectName("SectionOverline")
        v_shp.addWidget(lbl_cred)

        f_shp = QFormLayout()
        _style_form(f_shp)

        self.pid = QLineEdit(str(self.s.get("shopee_partner_id", "")))
        self.pid.setCursor(Qt.IBeamCursor)
        self.pid.setMinimumHeight(36)
        self.pid.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,18}"), self.pid))
        self.pid.setPlaceholderText("Contoh: 1234567")

        self.pkey = QLineEdit(self.s.get("shopee_partner_key", ""))
        self.pkey.setCursor(Qt.IBeamCursor)
        self.pkey.setMinimumHeight(36)
        self.pkey.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.pkey.setPlaceholderText("Kunci rahasia dari Shopee Console")

        self.redirect = QLineEdit(self.s.get("shopee_redirect_url", "https://www.google.com"))
        self.redirect.setCursor(Qt.IBeamCursor)
        self.redirect.setMinimumHeight(36)

        self.sandbox = QCheckBox("Gunakan server pengujian (Sandbox / test-stable)")
        self.sandbox.setCursor(Qt.PointingHandCursor)
        self.sandbox.setChecked(bool(self.s.get("shopee_sandbox", False)))

        self.use_trk = QCheckBox("Prioritaskan lacak via Shopee API jika pesanan memiliki No. Pesanan")
        self.use_trk.setCursor(Qt.PointingHandCursor)
        self.use_trk.setChecked(bool(self.s.get("shopee_use_tracking_api", True)))

        self.shopee_auto_sync = QCheckBox("Sinkron otomatis pesanan && resi baru secara realtime")
        self.shopee_auto_sync.setCursor(Qt.PointingHandCursor)
        self.shopee_auto_sync.setChecked(bool(self.s.get("shopee_auto_sync_enabled", True)))

        self.shopee_sync_interval = QSpinBox()
        self.shopee_sync_interval.setMinimumHeight(36)
        self.shopee_sync_interval.setRange(1, 60)
        self.shopee_sync_interval.setSuffix(" menit")
        self.shopee_sync_interval.setValue(max(1, int(self.s.get("shopee_auto_sync_minutes", 2) or 2)))
        apply_spinbox_cursors(self.shopee_sync_interval)

        f_shp.addRow("Partner ID:", self.pid)
        f_shp.addRow("Partner Key:", self.pkey)
        f_shp.addRow("Redirect URL:", self.redirect)
        f_shp.addRow("", self.sandbox)
        f_shp.addRow("", self.use_trk)
        f_shp.addRow("", self.shopee_auto_sync)
        f_shp.addRow("Cek Shopee tiap:", self.shopee_sync_interval)
        v_shp.addLayout(f_shp)

        auth_card = QFrame()
        auth_card.setObjectName("InfoCard")
        ac_lay = QVBoxLayout(auth_card)
        ac_lay.setContentsMargins(16, 14, 16, 14)
        ac_lay.setSpacing(10)

        auth_hdr = QHBoxLayout()
        auth_hdr.setSpacing(8)
        lbl_auth = QLabel("OTORISASI TOKO")
        lbl_auth.setObjectName("SectionOverline")
        self.shopee_state = QLabel()
        self.btn_disconnect = QPushButton("Putuskan")
        self.btn_disconnect.setObjectName("DangerBtn")
        self.btn_disconnect.setCursor(Qt.PointingHandCursor)
        self.btn_disconnect.setMinimumHeight(28)
        self.btn_disconnect.clicked.connect(self.disconnect_shop)

        auth_hdr.addWidget(lbl_auth)
        auth_hdr.addWidget(self.shopee_state)
        auth_hdr.addStretch(1)
        auth_hdr.addWidget(self.btn_disconnect)
        ac_lay.addLayout(auth_hdr)

        b_auth = QPushButton("1. Buka Link Otorisasi Toko")
        b_auth.setObjectName("SecondaryBtn")
        b_auth.setCursor(Qt.PointingHandCursor)
        b_auth.setMinimumHeight(36)
        b_auth.clicked.connect(self.open_auth)
        ac_lay.addWidget(b_auth)

        self.redirect_paste = QLineEdit()
        self.redirect_paste.setCursor(Qt.IBeamCursor)
        self.redirect_paste.setMinimumHeight(36)
        self.redirect_paste.setPlaceholderText("2. Tempel URL hasil redirect browser (?code=...&shop_id=...)")
        ac_lay.addWidget(self.redirect_paste)

        b_conn = QPushButton("3. Hubungkan Toko Sekarang")
        b_conn.setObjectName("PrimaryBtn")
        b_conn.setCursor(Qt.PointingHandCursor)
        b_conn.setMinimumHeight(36)
        b_conn.clicked.connect(self.connect_shop)
        ac_lay.addWidget(b_conn)

        v_shp.addWidget(auth_card)
        v_shp.addStretch(1)

        self._update_state()
        shp_scroll.setWidget(w_shp)
        tabs.addTab(shp_scroll, svg_icon("shopping-bag", t["text_secondary"], 15), "Shopee API")

        # ---- Tab 4: Scalev Open API v3
        scl_scroll = QScrollArea()
        scl_scroll.setWidgetResizable(True)
        scl_scroll.setFrameShape(QFrame.NoFrame)
        scl_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        w_scl = QWidget()
        v_scl = QVBoxLayout(w_scl)
        v_scl.setSizeConstraint(QLayout.SetMinimumSize)
        v_scl.setContentsMargins(18, 18, 18, 18)
        v_scl.setSpacing(14)

        scl_card = QFrame()
        scl_card.setObjectName("InfoCard")
        sc_lay = QVBoxLayout(scl_card)
        sc_lay.setContentsMargins(14, 12, 14, 12)
        info_scl = QLabel(
            "Sambungkan <b>Scalev Open API v3</b> agar nama, nomor HP, tujuan &amp; alamat customer "
            "dilengkapi otomatis secara realtime.<br>"
            "Buat API Key di dashboard Scalev (<i>Settings &gt; Developers &gt; Create API Key</i>) dengan akses <b>Read-Only</b>:<br>"
            "• <b>Wajib:</b> <code>order:list</code>, <code>order:read</code><br>"
            "• <b>Opsional (disarankan):</b> <code>customer:list</code>, <code>customer:read</code>, <code>business:read</code><br>"
            "• Tidak perlu centang <code>create</code> / <code>update</code> / <code>delete</code> / <code>change_status</code> / pixel / WABA."
        )
        info_scl.setWordWrap(True)
        sc_lay.addWidget(info_scl)
        v_scl.addWidget(scl_card)

        f_scl = QFormLayout()
        _style_form(f_scl)

        self.scalev_key = QLineEdit(str(self.s.get("scalev_api_key", "")))
        self.scalev_key.setCursor(Qt.IBeamCursor)
        self.scalev_key.setMinimumHeight(36)
        self.scalev_key.setEchoMode(QLineEdit.PasswordEchoOnEdit)
        self.scalev_key.setPlaceholderText("Tempel API Key Scalev (Bearer token)")

        self.scalev_host = QLineEdit(str(self.s.get("scalev_api_host", "https://api.scalev.com")))
        self.scalev_host.setCursor(Qt.IBeamCursor)
        self.scalev_host.setMinimumHeight(36)
        self.scalev_host.setPlaceholderText("https://api.scalev.com")

        self.scalev_auto_sync = QCheckBox("Sinkron otomatis nama, no. HP && alamat customer dari Scalev API")
        self.scalev_auto_sync.setCursor(Qt.PointingHandCursor)
        self.scalev_auto_sync.setChecked(bool(self.s.get("scalev_auto_sync_enabled", True)))

        self.scalev_sync_days = QSpinBox()
        self.scalev_sync_days.setMinimumHeight(36)
        self.scalev_sync_days.setRange(1, 365)
        self.scalev_sync_days.setSuffix(" hari")
        self.scalev_sync_days.setValue(max(1, int(self.s.get("scalev_sync_days", 30) or 30)))
        apply_spinbox_cursors(self.scalev_sync_days)

        f_scl.addRow("API Key Scalev:", self.scalev_key)
        f_scl.addRow("Host Scalev API:", self.scalev_host)
        f_scl.addRow("", self.scalev_auto_sync)
        f_scl.addRow("Rentang tarik:", self.scalev_sync_days)
        v_scl.addLayout(f_scl)

        scl_test_card = QFrame()
        scl_test_card.setObjectName("InfoCard")
        st_lay = QHBoxLayout(scl_test_card)
        st_lay.setContentsMargins(16, 12, 16, 12)
        st_lay.setSpacing(10)
        self.scalev_state = QLabel()
        self.btn_test_scalev = QPushButton("Tes Koneksi Scalev")
        self.btn_test_scalev.setObjectName("SecondaryBtn")
        self.btn_test_scalev.setCursor(Qt.PointingHandCursor)
        self.btn_test_scalev.setMinimumHeight(34)
        self.btn_test_scalev.clicked.connect(self.test_scalev)
        st_lay.addWidget(self.scalev_state)
        st_lay.addStretch(1)
        st_lay.addWidget(self.btn_test_scalev)
        v_scl.addWidget(scl_test_card)
        v_scl.addStretch(1)

        self._update_scalev_state()
        scl_scroll.setWidget(w_scl)
        tabs.addTab(scl_scroll, svg_icon("user", t["text_secondary"], 15), "Scalev API")

        # Bottom Buttons
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(14)
        lay.addWidget(tabs, 1)

        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        save_btn = bb.button(QDialogButtonBox.Save)
        cancel_btn = bb.button(QDialogButtonBox.Cancel)
        save_btn.setText("Simpan Pengaturan")
        cancel_btn.setText("Tutup")
        save_btn.setObjectName("PrimaryBtn")
        cancel_btn.setObjectName("SecondaryBtn")
        save_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        bb.accepted.connect(self._save)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        apply_ui_cursors(self)

    def _collect(self):
        self.s["theme"] = self.theme_combo.currentData()
        self.s["auto_refresh_minutes"] = self.auto.value()
        self.s["request_delay_seconds"] = self.delay.value()
        self.s["binderbyte_api_key"] = self.bb_key.text().strip()
        self.s["use_binderbyte_fallback"] = self.bb_fb.isChecked()

        new_pid = self.pid.text().strip()
        new_pkey = self.pkey.text().strip()
        new_sandbox = self.sandbox.isChecked()
        cred_changed = (
            new_pid != str(self.s.get("shopee_partner_id", ""))
            or new_pkey != str(self.s.get("shopee_partner_key", ""))
            or new_sandbox != bool(self.s.get("shopee_sandbox", False))
        )
        if cred_changed:
            self.s["shopee_access_token"] = ""
            self.s["shopee_refresh_token"] = ""
            self.s["shopee_shop_id"] = ""
            self.s["shopee_token_expire_at"] = 0

        self.s["shopee_partner_id"] = new_pid
        self.s["shopee_partner_key"] = new_pkey
        self.s["shopee_redirect_url"] = self.redirect.text().strip() or "https://www.google.com"
        self.s["shopee_sandbox"] = new_sandbox
        self.s["shopee_use_tracking_api"] = self.use_trk.isChecked()
        self.s["shopee_auto_sync_enabled"] = self.shopee_auto_sync.isChecked()
        self.s["shopee_auto_sync_minutes"] = max(1, int(self.shopee_sync_interval.value()))

        self.s["scalev_api_key"] = self.scalev_key.text().strip()
        self.s["scalev_api_host"] = (self.scalev_host.text().strip() or "https://api.scalev.com").rstrip("/")
        self.s["scalev_auto_sync_enabled"] = self.scalev_auto_sync.isChecked()
        self.s["scalev_sync_days"] = max(1, int(self.scalev_sync_days.value()))

    def _update_scalev_state(self):
        t = get_tokens(self._is_dark)
        configured = bool(self.scalev_key.text().strip()) if hasattr(self, "scalev_key") else bool(self.s.get("scalev_api_key"))
        if configured:
            bg = "#0E2D1C" if self._is_dark else "#F0FDF4"
            fg = "#86EFAC" if self._is_dark else "#15803D"
            self.scalev_state.setText("API Key terisi")
            self.scalev_state.setStyleSheet(
                f"background-color: {bg}; color: {fg}; border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 600;"
            )
        else:
            self.scalev_state.setText("Belum dikonfigurasi")
            self.scalev_state.setStyleSheet(
                f"background-color: {t['bg_surface']}; color: {t['text_muted']}; "
                f"border: 1px solid {t['border_hairline']}; border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 600;"
            )

    def test_scalev(self):
        self._collect()
        self._update_scalev_state()
        c = self.scalev_factory(self.s)
        if c is None or not c.configured():
            QMessageBox.warning(self, "Scalev API", "Isi API Key Scalev terlebih dahulu.")
            return
        try:
            msg = c.test_connection()
            QMessageBox.information(self, "Scalev API Terhubung", msg)
        except Exception as e:
            QMessageBox.critical(self, "Koneksi Scalev Gagal", str(e))

    def _update_state(self):
        t = get_tokens(self._is_dark)
        connected = bool(self.s.get("shopee_refresh_token") and self.s.get("shopee_shop_id"))
        if connected:
            bg = "#0E2D1C" if self._is_dark else "#F0FDF4"
            fg = "#86EFAC" if self._is_dark else "#15803D"
            self.shopee_state.setText(f"Terhubung · shop_id {self.s['shopee_shop_id']}")
            self.shopee_state.setStyleSheet(
                f"background-color: {bg}; color: {fg}; border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 600;"
            )
            self.btn_disconnect.show()
        else:
            self.shopee_state.setText("Belum tersambung")
            self.shopee_state.setStyleSheet(
                f"background-color: {t['bg_surface']}; color: {t['text_muted']}; "
                f"border: 1px solid {t['border_hairline']}; border-radius: 8px; "
                "padding: 3px 9px; font-size: 11px; font-weight: 600;"
            )
            self.btn_disconnect.hide()

    def open_auth(self):
        self._collect()
        c = self.factory(self.s)
        if c is None or not c.configured():
            QMessageBox.warning(self, "Shopee API", "Isi Partner ID dan Partner Key dulu ya sebelum buka link otorisasi.")
            return
        try:
            url = c.auth_url()
        except Exception as e:
            QMessageBox.warning(self, "Shopee API", f"Kredensial tidak valid: {e}")
            return
        webbrowser.open(url)

    def connect_shop(self):
        self._collect()
        c = self.factory(self.s)
        if c is None or not c.configured():
            QMessageBox.warning(self, "Shopee API", "Isi Partner ID dan Partner Key terlebih dahulu.")
            return
        try:
            code, shop_id = c.parse_redirect(self.redirect_paste.text())
            c.exchange_code(code, shop_id)
            self.s.update(c.s)
            self.redirect_paste.clear()
            QMessageBox.information(
                self,
                "Shopee Berhasil Terhubung",
                f"Mantap! Toko dengan shop_id {shop_id} sudah berhasil tersambung.",
            )
        except Exception as e:
            QMessageBox.critical(self, "Koneksi Gagal", f"Gagal menghubungkan toko: {e}")
        self._update_state()

    def disconnect_shop(self):
        if QMessageBox.question(
            self,
            "Putuskan Koneksi Shopee",
            "Putuskan otorisasi toko Shopee dari aplikasi ini?\nAnda bisa menghubungkannya kembali kapan saja.",
        ) != QMessageBox.Yes:
            return
        self.s["shopee_access_token"] = ""
        self.s["shopee_refresh_token"] = ""
        self.s["shopee_shop_id"] = ""
        self.s["shopee_token_expire_at"] = 0
        self._update_state()

    def _save(self):
        self._collect()
        self.accept()

    def result_settings(self) -> dict:
        return self.s


class ShopeeSyncDialog(QDialog):
    """Minimalist date-range picker for pulling orders from Shopee Open Platform API."""

    _PRESETS = (
        ("today", "Hari Ini"),
        ("yesterday", "Kemarin"),
        ("last_7d", "7 Hari"),
        ("last_15d", "15 Hari"),
        ("this_month", "Bulan Ini"),
        ("last_month", "Bulan Lalu"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Tarik Pesanan Shopee")
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setMinimumWidth(420)
        self._is_dark = _parent_is_dark(parent)
        apply_windows_titlebar_theme(self, self._is_dark)
        self._updating = False
        self._active_preset = "last_15d"
        self._preset_btns: dict[str, QPushButton] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(14)

        desc = QLabel("Pilih rentang tanggal pesanan yang ingin ditarik dari Shopee Open API.")
        desc.setObjectName("MutedText")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        preset_hdr = QLabel("PILIH CEPAT")
        preset_hdr.setObjectName("SectionOverline")
        lay.addWidget(preset_hdr)

        preset_grid = QGridLayout()
        preset_grid.setSpacing(8)
        for idx, (key, title) in enumerate(self._PRESETS):
            btn = QPushButton(title)
            btn.setCheckable(True)
            btn.setFixedHeight(30)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _checked=False, k=key: self.apply_preset(k))
            self._preset_btns[key] = btn
            preset_grid.addWidget(btn, idx // 3, idx % 3)
        lay.addLayout(preset_grid)

        date_row = QHBoxLayout()
        date_row.setSpacing(12)
        max_qd = QDate.currentDate()

        def _make_date_col(label_txt: str) -> QDateEdit:
            col = QVBoxLayout()
            col.setSpacing(5)
            lbl = QLabel(label_txt)
            lbl.setObjectName("MutedText")
            de = QDateEdit()
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd MMM yyyy")
            de.setMaximumDate(max_qd)
            de.setMinimumHeight(36)
            apply_spinbox_cursors(de)
            de.dateChanged.connect(self._on_date_edited)
            col.addWidget(lbl)
            col.addWidget(de)
            date_row.addLayout(col, 1)
            return de

        self.dt_from = _make_date_col("Dari Tanggal")
        self.dt_to = _make_date_col("Sampai Tanggal")
        lay.addLayout(date_row)

        self._lbl_summary = QLabel()
        self._lbl_summary.setObjectName("MutedText")
        self._lbl_summary.setWordWrap(True)
        lay.addWidget(self._lbl_summary)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = bb.button(QDialogButtonBox.Ok)
        cancel_btn = bb.button(QDialogButtonBox.Cancel)
        ok_btn.setText("Tarik Pesanan")
        cancel_btn.setText("Batal")
        ok_btn.setObjectName("PrimaryBtn")
        cancel_btn.setObjectName("SecondaryBtn")
        ok_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        self.apply_preset("last_15d")
        apply_ui_cursors(self)

    def _style_presets(self) -> None:
        t = get_tokens(self._is_dark)
        for key, btn in self._preset_btns.items():
            active = (key == self._active_preset)
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {t['accent_soft']}; color: {t['accent']}; "
                    f"border: 1px solid {t['accent']}; border-radius: 7px; font-size: 12px; font-weight: 600; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background-color: {t['bg_subtle']}; color: {t['text_secondary']}; "
                    f"border: 1px solid {t['border_hairline']}; border-radius: 7px; font-size: 12px; font-weight: 500; }}"
                    f"QPushButton:hover {{ border-color: {t['border_hover']}; color: {t['text_primary']}; }}"
                )

    def _on_date_edited(self, *_args) -> None:
        if self._updating:
            return
        self._active_preset = ""
        self._style_presets()
        self._refresh_summary()

    def apply_preset(self, key: str, today: date | None = None) -> None:
        """Apply a named preset ('today'|'yesterday'|'last_7d'|'last_15d'|'this_month'|'last_month')."""
        ref = today or date.today()
        if key == "last_15d":
            d1, d2 = ref - timedelta(days=14), ref
        else:
            d1, d2 = resolve_date_range(key, today=ref)
            if d1 is None or d2 is None:
                d1, d2 = ref - timedelta(days=14), ref
        self._updating = True
        try:
            self.dt_from.setDate(QDate(d1.year, d1.month, d1.day))
            self.dt_to.setDate(QDate(d2.year, d2.month, d2.day))
        finally:
            self._updating = False
        self._active_preset = key
        self._style_presets()
        self._refresh_summary()

    def date_range(self) -> tuple[date, date]:
        """Return normalized (start_date, end_date) with start_date <= end_date."""
        qf = self.dt_from.date()
        qt = self.dt_to.date()
        d1 = date(qf.year(), qf.month(), qf.day())
        d2 = date(qt.year(), qt.month(), qt.day())
        if d1 > d2:
            d1, d2 = d2, d1
        return d1, d2

    def timestamp_range(self) -> tuple[int, int]:
        """Return local day-boundary Unix timestamps (start 00:00:00, end 23:59:59)."""
        d1, d2 = self.date_range()
        ts1 = int(datetime(d1.year, d1.month, d1.day, 0, 0, 0).timestamp())
        ts2 = int(datetime(d2.year, d2.month, d2.day, 23, 59, 59).timestamp())
        return ts1, ts2

    def _refresh_summary(self) -> None:
        d1, d2 = self.date_range()
        span = (d2 - d1).days + 1
        base = format_date_short(d1) if d1 == d2 else f"{format_date_short(d1)} – {format_date_short(d2)}"
        txt = f"{base} ({span} hari)"
        if span > 90:
            txt += " · rentang panjang bisa memakan waktu lebih lama"
        self._lbl_summary.setText(txt)


class TextPromptDialog(QDialog):
    """Minimalist themed single-line text prompt with consistent IBeam & PointingHand cursors."""

    def __init__(self, parent=None, title: str = "Ubah Data", label: str = "", text: str = "", placeholder: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setMinimumWidth(400)
        is_dark = _parent_is_dark(parent)
        apply_windows_titlebar_theme(self, is_dark)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        if label:
            lbl = QLabel(label)
            lbl.setWordWrap(True)
            lay.addWidget(lbl)

        self.input = QLineEdit(text)
        self.input.setMinimumHeight(36)
        self.input.setClearButtonEnabled(True)
        if placeholder:
            self.input.setPlaceholderText(placeholder)
        lay.addWidget(self.input)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = bb.button(QDialogButtonBox.Ok)
        cancel_btn = bb.button(QDialogButtonBox.Cancel)
        ok_btn.setText("Simpan")
        cancel_btn.setText("Batal")
        ok_btn.setObjectName("PrimaryBtn")
        cancel_btn.setObjectName("SecondaryBtn")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

        apply_ui_cursors(self)
        self.input.setFocus()
        self.input.selectAll()

    @classmethod
    def get_text(cls, parent, title: str, label: str, text: str = "", placeholder: str = "") -> tuple[str, bool]:
        dlg = cls(parent, title=title, label=label, text=text, placeholder=placeholder)
        ok = dlg.exec() == QDialog.Accepted
        return dlg.input.text(), ok


NOTE_PRESETS = ("Order from Shopee", "Spam")


class CustomerNoteDialog(QDialog):
    """Minimalist tag/label selector for unidentified customer orders (presets + conditional custom text)."""

    def __init__(self, parent=None, buyer_label: str = "", current_note: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Label Orderan")
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.setMinimumWidth(380)
        is_dark = _parent_is_dark(parent)
        apply_windows_titlebar_theme(self, is_dark)
        t = get_tokens(is_dark)

        self._cleared = False
        cur = (current_note or "").strip()

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        hdr = QLabel(f"Pilih label untuk {buyer_label}" if buyer_label else "Pilih label orderan")
        hdr.setWordWrap(True)
        hdr.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {t['text_primary']};")
        lay.addWidget(hdr)

        sub = QLabel("Tandai sumber atau kategori orderan agar mudah diidentifikasi.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size: 11px; color: {t['text_muted']};")
        lay.addWidget(sub)

        self._opt_defs = [
            ("Order from Shopee", "Orderan asli dari Shopee (bukan Scalev)", "#F97316"),
            ("Spam", "Orderan terindikasi spam / fiktif", "#EF4444"),
            ("Custom", "Tulis label atau catatan singkat sendiri", "#6366F1"),
        ]
        self._opt_buttons: dict[str, QPushButton] = {}

        opt_wrap = QVBoxLayout()
        opt_wrap.setSpacing(7)
        for key, desc, dot_col in self._opt_defs:
            btn = QPushButton(f"  ●   {key}  —  {desc}")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setMinimumHeight(38)
            btn.setProperty("dot_color", dot_col)
            btn.clicked.connect(lambda _chk=False, k=key: self._select_option(k))
            opt_wrap.addWidget(btn)
            self._opt_buttons[key] = btn
        lay.addLayout(opt_wrap)

        self.custom_input = QLineEdit()
        self.custom_input.setMinimumHeight(36)
        self.custom_input.setClearButtonEnabled(True)
        self.custom_input.setMaxLength(80)
        self.custom_input.setPlaceholderText("Tulis label custom (maks. 80 karakter)...")
        lay.addWidget(self.custom_input)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.clear_btn = QPushButton("Hapus Label")
        self.clear_btn.setObjectName("SecondaryBtn")
        self.clear_btn.setVisible(bool(cur))
        self.clear_btn.clicked.connect(self._on_clear_label)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)

        self.cancel_btn = QPushButton("Batal")
        self.cancel_btn.setObjectName("SecondaryBtn")
        self.cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self.cancel_btn)

        self.save_btn = QPushButton("Simpan")
        self.save_btn.setObjectName("PrimaryBtn")
        self.save_btn.setDefault(True)
        self.save_btn.clicked.connect(self.accept)
        btn_row.addWidget(self.save_btn)
        lay.addLayout(btn_row)

        if cur in NOTE_PRESETS:
            initial_key = cur
        elif cur:
            initial_key = "Custom"
            self.custom_input.setText(cur)
        else:
            initial_key = "Order from Shopee"

        self._select_option(initial_key, focus_input=bool(cur and initial_key == "Custom"))
        apply_ui_cursors(self)

    def _apply_option_styles(self) -> None:
        is_dark = _parent_is_dark(self.parent())
        t = get_tokens(is_dark)
        for key, btn in self._opt_buttons.items():
            active = btn.isChecked()
            dot_col = btn.property("dot_color") or t["accent"]
            if active:
                bg = "#1E222A" if is_dark else "#F8FAFC"
                border = dot_col
                fg = t["text_primary"]
            else:
                bg = t["bg_surface"]
                border = t["border_control"]
                fg = t["text_secondary"]
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 0 12px; border-radius: 8px; "
                f"background: {bg}; border: 1.5px solid {border}; color: {fg}; font-size: 12px; "
                f"font-weight: {'600' if active else '500'}; }}"
                f"QPushButton:hover {{ border-color: {dot_col}; color: {t['text_primary']}; }}"
            )

    def _select_option(self, key: str, focus_input: bool = True) -> None:
        self._selected_key = key
        for k, btn in self._opt_buttons.items():
            btn.setChecked(k == key)
        is_custom = key == "Custom"
        self.custom_input.setVisible(is_custom)
        self._apply_option_styles()
        if is_custom and focus_input:
            self.custom_input.setFocus()
            self.custom_input.selectAll()
        self.adjustSize()

    def _on_clear_label(self) -> None:
        self._cleared = True
        self.accept()

    def selected_note(self) -> str:
        if self._cleared:
            return ""
        if self._selected_key in NOTE_PRESETS:
            return self._selected_key
        return self.custom_input.text().strip()

    @classmethod
    def get_note(cls, parent, buyer_label: str = "", current_note: str = "") -> tuple[str, bool]:
        dlg = cls(parent, buyer_label=buyer_label, current_note=current_note)
        ok = dlg.exec() == QDialog.Accepted
        return dlg.selected_note(), ok


FAQ_ITEMS: list[tuple[str, str, str]] = [
    (
        "Sinkronisasi",
        "Bagaimana cara menghubungkan Shopee Open API dan Scalev API?",
        "Buka Pengaturan di sidebar kiri bawah. Di tab Shopee API, masukkan Partner ID, Partner Key, lalu klik Hubungkan Toko Shopee. Di tab Scalev API, masukkan API Key read-only (scope: order:list, order:read) agar data nama, nomor HP, dan alamat penerima yang disensor Shopee terisi otomatis.",
    ),
    (
        "Sinkronisasi",
        "Mengapa ada data penerima yang masih disensor (A****i) atau kosong?",
        "Shopee Open API menyensor sebagian data PII setelah periode tertentu atau pada status tertentu. Saat Scalev API aktif atau file ekspor Scalev diimpor, ResiTrack mencocokkan nomor resi, inisial nama, 2 digit akhir HP, dan jendela waktu pesanan untuk melengkapi data asli.",
    ),
    (
        "Sinkronisasi",
        "Seberapa sering auto-sync berjalan?",
        "Secara default auto-sync berjalan setiap 15 menit (dapat diatur di Pengaturan). Saat sinkronisasi berjalan, ResiTrack menarik pembaruan terbaru sekaligus menyegarkan status pesanan aktif lama dan jadwal dana cair dari Shopee.",
    ),
    (
        "Filter & Tanggal",
        "Tanggal apa yang dipakai saat memfilter rentang tanggal?",
        "Filter tanggal bersifat kontekstual sesuai menu aktif: menu Selesai · Dana Cair memfilter berdasarkan Tanggal Dana Cair; menu Terkirim memfilter berdasarkan Tanggal Terkirim; menu Canceled memfilter berdasarkan Tanggal Dibatalkan; dan menu lainnya memfilter berdasarkan Tanggal Pesanan Dibuat.",
    ),
    (
        "Filter & Tanggal",
        "Bagaimana cara memilih rentang tanggal di kalender?",
        "Klik tombol Filter > tab Tanggal, lalu klik tanggal pertama sebagai awal rentang dan klik tanggal kedua sebagai akhir rentang. Setelah klik kedua, menu filter otomatis tertutup agar fokus langsung kembali ke workspace.",
    ),
    (
        "Label & Catatan",
        "Kapan tombol edit label/catatan di bawah username pembeli muncul?",
        "Ikon edit kecil hanya muncul pada orderan yang data penerimanya masih disensor atau hanya berupa inisial, sehingga tidak mengganggu orderan yang data penerimanya sudah lengkap.",
    ),
    (
        "Label & Catatan",
        "Apa fungsi pilihan Order from Shopee, Spam, dan Custom?",
        "Opsi Order from Shopee menandai orderan asli Shopee (bukan Scalev), Spam menandai orderan fiktif/spam, dan Custom membuka kolom teks bebas. Semua orderan berlabel Order from Shopee atau Spam otomatis muncul di menu From Shopee dan Spam pada bagian LAINNYA di sidebar kiri.",
    ),
    (
        "Status & Shortcut",
        "Apa bedanya kategori Berjalan, Selesai, dan Lainnya?",
        "Berjalan berisi paket yang masih dalam proses pengiriman (termasuk RTS yang belum kembali ke penjual). Selesai berisi pesanan Dana Cair, RTS selesai/kembali, dan Canceled (Pembeli maupun Sistem). Lainnya berisi Kendala Lacak, Duplikat, serta label From Shopee dan Spam.",
    ),
    (
        "Status & Shortcut",
        "Shortcut & navigasi cepat apa saja yang tersedia?",
        "Klik teks pada baris tabel untuk membuka detail resi di sidebar kanan, klik ikon salin untuk menyalin nomor resi/pesanan/kontak ke clipboard, klik badge Duplikat untuk melihat grup penerima yang sama, atau klik kanan baris untuk arsip, hapus, maupun lacak ulang.",
    ),
]


class FaqDialog(QDialog):
    """Minimalist searchable Panduan & FAQ dialog matching ResiTrack's design system."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Panduan & FAQ — ResiTrack")
        if ICON_PATH.exists():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.resize(620, 560)
        self.setMinimumSize(500, 420)
        is_dark = _parent_is_dark(parent)
        apply_windows_titlebar_theme(self, is_dark)
        t = get_tokens(is_dark)
        self._tokens = t
        self._is_dark = is_dark
        self._active_cat = "Semua"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 16)
        lay.setSpacing(12)

        title = QLabel("Panduan & FAQ")
        title.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {t['text_primary']};")
        lay.addWidget(title)

        sub = QLabel("Ringkasan fitur, sinkronisasi Shopee/Scalev, filter kontekstual, dan label orderan.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"font-size: 12px; color: {t['text_muted']};")
        lay.addWidget(sub)

        self.search_input = QLineEdit()
        self.search_input.setMinimumHeight(34)
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setPlaceholderText("Cari topik (misal: dana cair, spam, scalev, kalender)...")
        self.search_input.textChanged.connect(self._refresh_items)
        lay.addWidget(self.search_input)

        cat_row = QHBoxLayout()
        cat_row.setSpacing(6)
        self._cat_btns: dict[str, QPushButton] = {}
        for cat in ("Semua", "Sinkronisasi", "Filter & Tanggal", "Label & Catatan", "Status & Shortcut"):
            b = QPushButton(cat)
            b.setCheckable(True)
            b.setChecked(cat == "Semua")
            b.setFixedHeight(27)
            b.clicked.connect(lambda _chk=False, c=cat: self._set_cat(c))
            cat_row.addWidget(b)
            self._cat_btns[cat] = b
        cat_row.addStretch(1)
        lay.addLayout(cat_row)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._container = QWidget()
        self._cards_lay = QVBoxLayout(self._container)
        self._cards_lay.setContentsMargins(0, 2, 4, 2)
        self._cards_lay.setSpacing(8)
        self._scroll.setWidget(self._container)
        lay.addWidget(self._scroll, 1)

        self._card_widgets: list[tuple[str, str, str, QFrame]] = []
        for cat, q_txt, a_txt in FAQ_ITEMS:
            card = QFrame()
            card.setStyleSheet(
                f"QFrame {{ background: {t['bg_surface']}; border: 1px solid {t['border_hairline']}; "
                f"border-radius: 9px; }}"
            )
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(14, 11, 14, 11)
            c_lay.setSpacing(5)

            badge = QLabel(cat.upper())
            badge.setStyleSheet(
                f"font-size: 9.5px; font-weight: 700; letter-spacing: 0.4px; "
                f"color: {t['accent']}; border: none; background: transparent;"
            )
            c_lay.addWidget(badge)

            ql = QLabel(q_txt)
            ql.setWordWrap(True)
            ql.setStyleSheet(f"font-size: 12.5px; font-weight: 600; color: {t['text_primary']}; border: none; background: transparent;")
            c_lay.addWidget(ql)

            al = QLabel(a_txt)
            al.setWordWrap(True)
            al.setStyleSheet(f"font-size: 11.5px; line-height: 1.4; color: {t['text_secondary']}; border: none; background: transparent;")
            c_lay.addWidget(al)

            self._cards_lay.addWidget(card)
            self._card_widgets.append((cat, q_txt.lower(), a_txt.lower(), card))

        self._empty_lbl = QLabel("Tidak ada topik FAQ yang cocok dengan pencarian.")
        self._empty_lbl.setAlignment(Qt.AlignCenter)
        self._empty_lbl.setStyleSheet(f"font-size: 12px; color: {t['text_muted']}; padding: 24px;")
        self._empty_lbl.hide()
        self._cards_lay.addWidget(self._empty_lbl)
        self._cards_lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        self.close_btn = QPushButton("Tutup")
        self.close_btn.setObjectName("PrimaryBtn")
        self.close_btn.clicked.connect(self.accept)
        foot.addWidget(self.close_btn)
        lay.addLayout(foot)

        self._style_cat_pills()
        apply_ui_cursors(self)

    def _style_cat_pills(self) -> None:
        t = self._tokens
        for cat, b in self._cat_btns.items():
            active = cat == self._active_cat
            if active:
                b.setStyleSheet(
                    f"QPushButton {{ background: {t['accent_soft']}; color: {t['accent']}; "
                    f"border: 1px solid {t['accent']}; border-radius: 13px; padding: 0 11px; "
                    f"font-size: 11px; font-weight: 600; }}"
                )
            else:
                b.setStyleSheet(
                    f"QPushButton {{ background: {t['bg_surface']}; color: {t['text_secondary']}; "
                    f"border: 1px solid {t['border_control']}; border-radius: 13px; padding: 0 11px; "
                    f"font-size: 11px; font-weight: 500; }}"
                    f"QPushButton:hover {{ color: {t['text_primary']}; border-color: {t['border_hover']}; }}"
                )

    def _set_cat(self, cat: str) -> None:
        self._active_cat = cat
        for c, b in self._cat_btns.items():
            b.setChecked(c == cat)
        self._style_cat_pills()
        self._refresh_items()

    def _refresh_items(self) -> None:
        q = self.search_input.text().strip().lower()
        visible_cnt = 0
        for cat, q_low, a_low, card in self._card_widgets:
            ok_cat = self._active_cat == "Semua" or cat == self._active_cat
            ok_txt = (not q) or (q in q_low) or (q in a_low) or (q in cat.lower())
            show = ok_cat and ok_txt
            card.setVisible(show)
            if show:
                visible_cnt += 1
        self._empty_lbl.setVisible(visible_cnt == 0)
