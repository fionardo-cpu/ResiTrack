"""Shopee-style dual-month 2-click calendar date range picker & preset rail."""
from __future__ import annotations

import calendar
from datetime import date

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .models import format_date_short
from .theme import get_tokens

_MONTHS_FULL_ID = (
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
)

_WEEKDAYS_ID = ("M", "S", "S", "R", "K", "J", "S")

PRESET_RAIL_ITEMS: list[tuple[str, str]] = [
    ("", "Semua"),
    ("today", "Hari Ini"),
    ("yesterday", "Kemarin"),
    ("this_week", "Minggu Ini"),
    ("last_7d", "7 Hari"),
    ("this_month", "Bulan Ini"),
    ("last_month", "Bulan Lalu"),
    ("last_3m", "3 Bulan"),
    ("custom", "Pilih Tanggal  ›"),
]


def _shift_ym(year: int, month: int, delta_months: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta_months
    return idx // 12, (idx % 12) + 1


class _MonthGridWidget(QWidget):
    """Single clickable 6x7 Sunday-first calendar month grid with range highlight & hover preview."""

    date_clicked = Signal(object)
    date_hovered = Signal(object)
    grid_left = Signal()

    _HDR_H = 22
    _CELL_W = 32
    _CELL_H = 28

    def __init__(self, parent=None):
        super().__init__(parent)
        self._year = date.today().year
        self._month = date.today().month
        self._is_dark = False
        self._max_date: date | None = date.today()
        self._range_start: date | None = None
        self._range_end: date | None = None
        self._picking_anchor: date | None = None
        self._hover_date: date | None = None
        self._cells: list[tuple[QRect, date]] = []

        self.setMouseTracking(True)
        self.setFixedSize(self._CELL_W * 7, self._HDR_H + self._CELL_H * 6)

    def set_month(self, year: int, month: int) -> None:
        self._year = year
        self._month = month
        self._rebuild_cells()
        self.update()

    def set_theme(self, is_dark: bool) -> None:
        self._is_dark = is_dark
        self.update()

    def set_selection(
        self,
        start: date | None,
        end: date | None,
        picking_anchor: date | None,
        hover_date: date | None,
        max_date: date | None = None,
    ) -> None:
        self._range_start = start
        self._range_end = end
        self._picking_anchor = picking_anchor
        self._hover_date = hover_date
        if max_date is not None:
            self._max_date = max_date
        self.update()

    def _rebuild_cells(self) -> None:
        self._cells.clear()
        cal = calendar.Calendar(firstweekday=6)  # Sunday-first like Shopee
        day_iter = list(cal.itermonthdates(self._year, self._month))
        for idx, d in enumerate(day_iter[:42]):
            if d.month != self._month:
                continue
            r, c = divmod(idx, 7)
            rect = QRect(c * self._CELL_W, self._HDR_H + r * self._CELL_H, self._CELL_W, self._CELL_H)
            self._cells.append((rect, d))

    def _is_enabled(self, d: date) -> bool:
        return self._max_date is None or d <= self._max_date

    def _date_at(self, pos) -> date | None:
        for rect, d in self._cells:
            if rect.contains(pos):
                return d
        return None

    def mouseMoveEvent(self, event) -> None:
        d = self._date_at(event.position().toPoint())
        if d is not None and self._is_enabled(d):
            if self.cursor().shape() != Qt.PointingHandCursor:
                self.setCursor(Qt.PointingHandCursor)
            if d != self._hover_date:
                self.date_hovered.emit(d)
        else:
            if self.cursor().shape() != Qt.ArrowCursor:
                self.setCursor(Qt.ArrowCursor)
            if self._hover_date is not None:
                self.date_hovered.emit(None)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self.setCursor(Qt.ArrowCursor)
        self.grid_left.emit()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:
        self.setCursor(Qt.ArrowCursor)
        self.grid_left.emit()
        super().hideEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            d = self._date_at(event.position().toPoint())
            if d is not None and self._is_enabled(d):
                self.date_clicked.emit(d)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        if not self._cells:
            self._rebuild_cells()
        t = get_tokens(self._is_dark)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        # Weekday header
        f_wk = QFont(self.font())
        f_wk.setPointSizeF(8.5)
        f_wk.setWeight(QFont.DemiBold)
        p.setFont(f_wk)
        p.setPen(QColor(t["text_muted"]))
        for c, wk in enumerate(_WEEKDAYS_ID):
            p.drawText(
                QRect(c * self._CELL_W, 0, self._CELL_W, self._HDR_H),
                Qt.AlignCenter,
                wk,
            )

        # Active visual range (hover preview if 1st click already happened, else confirmed range)
        if self._picking_anchor is not None:
            other = self._hover_date or self._picking_anchor
            vis_start, vis_end = sorted((self._picking_anchor, other))
        else:
            vis_start, vis_end = self._range_start, self._range_end

        today_d = date.today()
        f_day = QFont(self.font())
        f_day.setPointSize(9)

        accent_col = QColor(t["accent"])
        range_fill = QColor(t["accent"])
        range_fill.setAlpha(46 if self._is_dark else 26)
        hover_bg = QColor(t["bg_hover"])
        disabled_col = QColor(t["text_muted"])
        disabled_col.setAlpha(95 if self._is_dark else 120)

        for rect, d in self._cells:
            enabled = self._is_enabled(d)
            is_endpoint = (vis_start is not None and d == vis_start) or (vis_end is not None and d == vis_end)
            in_range = (
                vis_start is not None
                and vis_end is not None
                and vis_start <= d <= vis_end
            )

            if in_range:
                if is_endpoint and vis_start != vis_end:
                    # Half strip behind endpoint capsule so range joins smoothly
                    half_r = QRect(
                        rect.center().x() if d == vis_start else rect.left(),
                        rect.top() + 2,
                        rect.width() // 2 + 1,
                        rect.height() - 4,
                    )
                    p.fillRect(half_r, range_fill)
                elif not is_endpoint:
                    p.fillRect(rect.adjusted(0, 2, 0, -2), range_fill)

            if is_endpoint:
                cap = rect.adjusted(2, 2, -2, -2)
                p.setPen(Qt.NoPen)
                p.setBrush(accent_col)
                p.drawRoundedRect(cap, 6, 6)
                f_day.setWeight(QFont.Bold)
                p.setFont(f_day)
                p.setPen(QColor(t["accent_text"]))
            elif enabled and d == self._hover_date and not in_range:
                cap = rect.adjusted(2, 2, -2, -2)
                p.setPen(QPen(QColor(t["border_hover"]), 1))
                p.setBrush(hover_bg)
                p.drawRoundedRect(cap, 6, 6)
                f_day.setWeight(QFont.Medium)
                p.setFont(f_day)
                p.setPen(QColor(t["text_primary"]))
            elif not enabled:
                f_day.setWeight(QFont.Normal)
                p.setFont(f_day)
                p.setPen(disabled_col)
            elif d == today_d:
                f_day.setWeight(QFont.Bold)
                p.setFont(f_day)
                p.setPen(accent_col)
            else:
                f_day.setWeight(QFont.Medium if in_range else QFont.Normal)
                p.setFont(f_day)
                p.setPen(QColor(t["accent"] if in_range else t["text_primary"]))

            p.drawText(rect, Qt.AlignCenter, str(d.day))

        p.end()


class DualCalendarRangeWidget(QWidget):
    """Left date preset rail + side-by-side 2-month calendar supporting 2-click range selection."""

    preset_selected = Signal(str)
    range_selected = Signal(object, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_dark = False
        self._basis_label = "Tanggal Pesanan"
        self._active_preset = ""
        self._start: date | None = None
        self._end: date | None = None
        self._anchor: date | None = None
        self._picking_end = False
        self._hover_date: date | None = None

        today_d = date.today()
        # Show previous month on left and current month on right by default
        self._left_ym = _shift_ym(today_d.year, today_d.month, -1)

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # Left Preset Rail
        rail = QWidget()
        rail.setFixedWidth(134)
        r_lay = QVBoxLayout(rail)
        r_lay.setContentsMargins(0, 0, 0, 0)
        r_lay.setSpacing(1)

        self._preset_btns: dict[str, QPushButton] = {}
        for idx, (pkey, plbl) in enumerate(PRESET_RAIL_ITEMS):
            if pkey == "custom":
                div = QFrame()
                div.setObjectName("HairlineH")
                r_lay.addSpacing(2)
                r_lay.addWidget(div)
                r_lay.addSpacing(2)
            b = QPushButton(plbl)
            b.setObjectName("DualFilterChip")
            b.setCheckable(True)
            b.setChecked(pkey == "")
            b.setFixedHeight(25)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _c=False, k=pkey: self._on_rail_clicked(k))
            self._preset_btns[pkey] = b
            r_lay.addWidget(b)
        r_lay.addStretch(1)
        root.addWidget(rail)

        v_sep = QFrame()
        v_sep.setObjectName("HairlineV")
        root.addWidget(v_sep)

        # Right Dual Calendar Area
        cal_host = QWidget()
        c_lay = QVBoxLayout(cal_host)
        c_lay.setContentsMargins(0, 2, 0, 0)
        c_lay.setSpacing(8)

        # Basis banner + active range summary
        top_info = QHBoxLayout()
        top_info.setSpacing(8)
        self._lbl_basis = QLabel("Basis: Tanggal Pesanan")
        self._lbl_basis.setObjectName("MutedText")
        self._lbl_basis.setStyleSheet("font-size: 11px; font-weight: 600;")
        self._lbl_range = QLabel("Semua tanggal")
        self._lbl_range.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._lbl_range.setStyleSheet("font-size: 11px; font-weight: 600;")
        top_info.addWidget(self._lbl_basis)
        top_info.addStretch(1)
        top_info.addWidget(self._lbl_range)
        c_lay.addLayout(top_info)

        # Nav Header (<<  <  Month Year  |  Month Year  >  >>)
        nav = QHBoxLayout()
        nav.setSpacing(4)

        def _nav_btn(txt: str, tip: str, delta: int) -> QPushButton:
            b = QPushButton(txt)
            b.setObjectName("GhostBtn")
            b.setFixedSize(26, 24)
            b.setCursor(Qt.PointingHandCursor)
            b.setToolTip(tip)
            b.setStyleSheet("padding: 0px; font-size: 12px; font-weight: 700;")
            b.clicked.connect(lambda _c=False, d=delta: self._navigate(d))
            return b

        self._btn_py = _nav_btn("«", "Tahun sebelumnya", -12)
        self._btn_pm = _nav_btn("‹", "Bulan sebelumnya", -1)
        self._lbl_m_left = QLabel()
        self._lbl_m_left.setAlignment(Qt.AlignCenter)
        self._lbl_m_left.setStyleSheet("font-size: 12.5px; font-weight: 700;")
        self._lbl_m_right = QLabel()
        self._lbl_m_right.setAlignment(Qt.AlignCenter)
        self._lbl_m_right.setStyleSheet("font-size: 12.5px; font-weight: 700;")
        self._btn_nm = _nav_btn("›", "Bulan berikutnya", 1)
        self._btn_ny = _nav_btn("»", "Tahun berikutnya", 12)

        nav.addWidget(self._btn_py)
        nav.addWidget(self._btn_pm)
        nav.addWidget(self._lbl_m_left, 1)
        nav.addSpacing(12)
        nav.addWidget(self._lbl_m_right, 1)
        nav.addWidget(self._btn_nm)
        nav.addWidget(self._btn_ny)
        c_lay.addLayout(nav)

        # Side-by-side month grids
        grids_row = QHBoxLayout()
        grids_row.setSpacing(14)
        self._grid_left = _MonthGridWidget()
        self._grid_right = _MonthGridWidget()
        for g in (self._grid_left, self._grid_right):
            g.date_clicked.connect(self.click_date)
            g.date_hovered.connect(self._on_hover_date)
            g.grid_left.connect(lambda: self._on_hover_date(None))
        grids_row.addWidget(self._grid_left)
        grids_row.addWidget(self._grid_right)
        c_lay.addLayout(grids_row)

        self._lbl_hint = QLabel("Klik tanggal awal, lalu klik tanggal akhir rentang.")
        self._lbl_hint.setObjectName("MutedText")
        self._lbl_hint.setStyleSheet("font-size: 10.5px;")
        c_lay.addWidget(self._lbl_hint)
        c_lay.addStretch(1)
        root.addWidget(cal_host)

        self._sync_months()
        self._refresh_labels()

    @property
    def preset_buttons(self) -> dict[str, QPushButton]:
        return self._preset_btns

    def set_theme(self, is_dark: bool) -> None:
        self._is_dark = is_dark
        self._grid_left.set_theme(is_dark)
        self._grid_right.set_theme(is_dark)
        self._refresh_labels()

    def set_basis_label(self, label: str) -> None:
        self._basis_label = (label or "Tanggal Pesanan").strip()
        self._refresh_labels()

    def set_preset(self, preset_key: str) -> None:
        self._active_preset = preset_key
        for k, b in self._preset_btns.items():
            active = (k == preset_key)
            b.setChecked(active)
            b.setProperty("mode", "include" if active else "off")
            b.style().unpolish(b)
            b.style().polish(b)
        self._refresh_labels()

    def set_range(self, start: date | None, end: date | None, cancel_picking: bool = True) -> None:
        if start is not None and end is not None and start > end:
            start, end = end, start
        self._start = start
        self._end = end
        if cancel_picking:
            self._picking_end = False
            self._anchor = None
            self._hover_date = None
        if start is not None:
            self._ensure_month_visible(end or start)
        self._sync_grids()
        self._refresh_labels()

    def _ensure_month_visible(self, target: date) -> None:
        ly, lm = self._left_ym
        ry, rm = _shift_ym(ly, lm, 1)
        ty, tm = target.year, target.month
        if (ty, tm) in ((ly, lm), (ry, rm)):
            return
        # Prefer showing target on right calendar if recent/current, else left
        today_ym = (date.today().year, date.today().month)
        if (ty, tm) == today_ym:
            self._left_ym = _shift_ym(ty, tm, -1)
        else:
            self._left_ym = (ty, tm)
        self._sync_months()

    def _navigate(self, delta_months: int) -> None:
        new_ly, new_lm = _shift_ym(self._left_ym[0], self._left_ym[1], delta_months)
        today_d = date.today()
        max_left = _shift_ym(today_d.year, today_d.month, -1)
        if (new_ly, new_lm) > max_left:
            new_ly, new_lm = max_left
        self._left_ym = (new_ly, new_lm)
        self._sync_months()

    def _sync_months(self) -> None:
        ly, lm = self._left_ym
        ry, rm = _shift_ym(ly, lm, 1)
        self._lbl_m_left.setText(f"{_MONTHS_FULL_ID[lm]} {ly}")
        self._lbl_m_right.setText(f"{_MONTHS_FULL_ID[rm]} {ry}")
        self._grid_left.set_month(ly, lm)
        self._grid_right.set_month(ry, rm)
        today_d = date.today()
        max_left = _shift_ym(today_d.year, today_d.month, -1)
        at_max = (ly, lm) >= max_left
        self._btn_nm.setEnabled(not at_max)
        self._btn_ny.setEnabled(not at_max)
        self._sync_grids()

    def _sync_grids(self) -> None:
        anchor = self._anchor if self._picking_end else None
        today_d = date.today()
        self._grid_left.set_selection(self._start, self._end, anchor, self._hover_date, max_date=today_d)
        self._grid_right.set_selection(self._start, self._end, anchor, self._hover_date, max_date=today_d)

    def _on_rail_clicked(self, preset_key: str) -> None:
        self._picking_end = False
        self._anchor = None
        self._hover_date = None
        self.set_preset(preset_key)
        self.preset_selected.emit(preset_key)

    def _on_hover_date(self, d: date | None) -> None:
        self._hover_date = d
        if self._picking_end:
            self._sync_grids()

    def click_date(self, d: date) -> None:
        """Handle date click (1st click = start anchor, 2nd click = end date & emit range_selected)."""
        if d > date.today():
            return
        if not self._picking_end or self._anchor is None:
            self._anchor = d
            self._hover_date = d
            self._picking_end = True
            self.set_preset("custom")
            self._sync_grids()
            self._refresh_labels()
            return
        d1, d2 = sorted((self._anchor, d))
        self._start = d1
        self._end = d2
        self._picking_end = False
        self._anchor = None
        self._hover_date = None
        self.set_preset("custom")
        self._sync_grids()
        self._refresh_labels()
        self.range_selected.emit(d1, d2)

    def _refresh_labels(self) -> None:
        t = get_tokens(self._is_dark)
        self._lbl_basis.setText(f"Basis: {self._basis_label}")
        if self._picking_end and self._anchor is not None:
            self._lbl_range.setText(f"{format_date_short(self._anchor)} – pilih akhir...")
            self._lbl_range.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {t['accent']};")
            self._lbl_hint.setText("Klik tanggal akhir untuk menerapkan rentang.")
        elif self._start is not None and self._end is not None and self._active_preset:
            if self._start == self._end:
                self._lbl_range.setText(format_date_short(self._start))
            else:
                self._lbl_range.setText(f"{format_date_short(self._start)} – {format_date_short(self._end)}")
            self._lbl_range.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {t['accent']};")
            self._lbl_hint.setText("Klik tanggal pertama lalu tanggal kedua untuk mengganti rentang.")
        else:
            self._lbl_range.setText("Semua tanggal")
            self._lbl_range.setStyleSheet(f"font-size: 11px; font-weight: 600; color: {t['text_muted']};")
            self._lbl_hint.setText("Klik tanggal pertama, lalu klik tanggal akhir rentang.")
