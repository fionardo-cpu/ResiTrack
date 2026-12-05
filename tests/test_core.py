"""Offline tests: courier detection, parsers, importer, Shopee signing, and status resolver."""
import csv
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from resitrack import couriers, importer  # noqa: E402
from resitrack.models import (  # noqa: E402
    ST_CANCELED,
    ST_COMPLETED,
    ST_DELIVERED,
    ST_OUT,
    ST_PENDING,
    ST_RTS_BALSIS,
    ST_RTS_REJECTED,
    ST_RTS_RETURN,
    ST_TRANSIT,
    TrackEvent,
    resolve_overall_status,
)
from resitrack.shopee_api import ShopeeClient  # noqa: E402


class FakeResp:
    def __init__(self, data, status=200, ctype="application/json"):
        self._d, self.status_code, self.headers = data, status, {"Content-Type": ctype}

    def json(self):
        return self._d


def test_detect():
    assert couriers.detect_courier("SPXID041234567890") == "SPX"
    assert couriers.detect_courier("x", "SPX Express") == "SPX"
    assert couriers.detect_courier("CM12345678901234", "JNE Reguler") == "JNE"
    assert couriers.detect_courier("10001234567890") == "ANTERAJA"
    assert couriers.detect_courier("P2311230123456") == "POS"
    assert couriers.detect_courier("SHPE261118F7B940021539") == "POS"
    assert couriers.detect_courier("x", "Anteraja Reguler") == "ANTERAJA"
    assert couriers.detect_courier("x", "POS Kargo") == "POS"
    assert couriers.detect_courier("x", "Pos Reguler") == "POS"


def test_importer_user_sample():
    p = os.path.join(os.path.dirname(__file__), "user_data_sample.csv")
    if os.path.exists(p):
        recs, warns = importer.parse_file(p)
        assert len(recs) == 78
        # Check first order
        first = next(r for r in recs if r["order_sn"] == "261028S0CXKJK2")
        assert first["buyer_username"] == "sheilla.17"
        assert first["courier"] == "SPX"
        assert first["resi"] == "SPXID06017101360A"
        assert "MasKo" in first["product"]
        # Check POS order
        pos_rec = next(r for r in recs if r["order_sn"] == "261118KDK8MDWR")
        assert pos_rec["buyer_username"] == "punhj63y21"
        assert pos_rec["courier"] == "POS"
        assert pos_rec["resi"] == "SHPE261118F7B940021539"
        # Check Anteraja order
        ant_rec = next(r for r in recs if r["order_sn"] == "261120RME9FU3Y")
        assert ant_rec["buyer_username"] == "otgzfumq9y"
        assert ant_rec["courier"] == "ANTERAJA"
        assert ant_rec["resi"] == "11004703237411"


def test_spx_parse():
    payload = {"retcode": 0, "data": {"sls_tracking_info": {"records": [
        {"display_flag": 1, "actual_time": 1764000000, "tracking_code": "F600", "milestone_code": 6,
         "buyer_description": "Paket sedang diantar", "current_location": {"location_name": "Jakarta Hub"}},
        {"display_flag": 1, "actual_time": 1763900000, "tracking_code": "F510", "milestone_code": 5,
         "buyer_description": "Tiba di hub"}]}}}
    with mock.patch.object(couriers._session, "get", return_value=FakeResp(payload)):
        r = couriers.track_spx("SPXID1")
    assert r.status == ST_OUT and len(r.events) == 2 and r.events[0].location == "Jakarta Hub"


def test_anteraja_parse():
    payload = {"status": 200, "info": "OK", "content": [{"awb": "100", "history": [
        {"timestamp": "2026-11-20 10:00:00", "message": {"id": "Paket diterima oleh YBS"}, "tracking_code": 250},
        {"timestamp": "2026-11-19 08:00:00", "message": {"id": "Paket dalam perjalanan"}, "tracking_code": 210}]}]}
    with mock.patch.object(couriers._session, "post", return_value=FakeResp(payload)):
        r = couriers.track_anteraja("100")
    assert r.status == ST_DELIVERED and r.last_time == "2026-11-20 10:00"


def test_binderbyte_parse():
    payload = {"status": 200, "data": {"summary": {"status": "ON PROCESS"}, "history": [
        {"date": "2026-11-21 09:00:00", "desc": "DEPARTED FROM TRANSIT [JAKARTA]", "location": "JAKARTA"}]}}
    with mock.patch.object(couriers._session, "get", return_value=FakeResp(payload)):
        r = couriers.track_binderbyte("CM1", "JNE", "key")
    assert r.status == ST_TRANSIT and r.source == "BinderByte"


def test_zpi_parse():
    payload = {
        "project": "logistics:cek-resi:track",
        "data": {
            "ok": True,
            "awb": "0114541900204500",
            "courier": "jne",
            "courierName": "JNE Express",
            "status": "Delivered",
            "delivered": True,
            "history": [
                {"date": "2026-11-22 14:00:00", "description": "DELIVERED TO [YBS]", "location": "JAKARTA"}
            ]
        }
    }
    with mock.patch.object(couriers._session, "get", return_value=FakeResp(payload)):
        r = couriers.track_zpi("0114541900204500", "JNE")
    assert r.status == ST_DELIVERED and "ZPI" in r.source and len(r.events) == 1


def test_resolve_status_completed():
    # Order status Selesai -> ST_COMPLETED (Dana cair)
    res = resolve_overall_status("Selesai", ST_DELIVERED, [TrackEvent("2026-11-20 10:00", "Paket terkirim")])
    assert res == ST_COMPLETED


def test_resolve_status_balsis():
    # BalSis: RTS occurred while package was still at sorting warehouse (never out for delivery!)
    events = [
        TrackEvent("2026-11-22 09:00", "Paket dalam proses retur ke penjual (RTS)", "Jakarta Hub"),
        TrackEvent("2026-11-21 14:00", "Paket tiba di Pusat Sortir", "Jakarta Sorting Center"),
        TrackEvent("2026-11-20 10:00", "Paket diserahkan ke kurir", "Drop Point"),
    ]
    res = resolve_overall_status("Dikirim", "RTS", events)
    assert res == ST_RTS_BALSIS


def test_resolve_status_rejected():
    # Ditolak Pembeli: Courier was assigned to deliver to buyer, then RTS
    events = [
        TrackEvent("2026-11-22 16:00", "Paket kembali ke penjual (RTS)", "Hub"),
        TrackEvent("2026-11-22 14:00", "Pengantaran gagal: Pembeli menolak paket / COD Ditolak", "Alamat Penerima"),
        TrackEvent("2026-11-22 09:00", "Kurir sedang mengantar paket ke alamat penerima", "Hub Tujuan"),
        TrackEvent("2026-11-21 14:00", "Paket tiba di Hub Tujuan", "Hub Tujuan"),
    ]
    res = resolve_overall_status("Dikirim", "RTS", events)
    assert res == ST_RTS_REJECTED


def test_resolve_status_return():
    # Pengembalian barang resmi dari pembeli
    events = [TrackEvent("2026-11-22 10:00", "Paket retur dikirim kembali ke penjual")]
    res = resolve_overall_status("Pengembalian Barang/Dana", "RTS", events)
    assert res == ST_RTS_RETURN


def test_resolve_status_canceled():
    # Pesanan dibatalkan
    res = resolve_overall_status("Batal", ST_PENDING, [])
    assert res == ST_CANCELED


def test_importer_shopee_export():
    d = tempfile.mkdtemp()
    p = os.path.join(d, "Order.all.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["No. Pesanan", "Status Pesanan", "No. Resi", "Opsi Pengiriman", "Username (Pembeli)",
                    "Nama Penerima", "Nama Produk"])
        w.writerow(["251120AAA", "Dikirim", "SPXID0001112223", "SPX Express", "budi99", "Budi", "Kaos"])
        w.writerow(["251120AAA", "Dikirim", "SPXID0001112223", "SPX Express", "budi99", "Budi", "Topi"])
        w.writerow(["251120BBB", "Selesai", "CM9999888877776", "JNE Reguler", "sari_x", "Sari", "Celana"])
        w.writerow(["251120CCC", "Batal", "10001234567890", "Anteraja", "batal_user", "Andi", "Sepatu"])
    recs, warns = importer.parse_file(p)
    assert len(recs) == 3
    spx = next(r for r in recs if r["courier"] == "SPX")
    assert spx["buyer_username"] == "budi99" and "Topi" in spx["product"]
    assert any(r["courier"] == "JNE" and r["order_status"] == "Selesai" for r in recs)
    assert any(r["courier"] == "ANTERAJA" and r["order_status"] == "Batal" for r in recs)


def test_shopee_sign():
    c = ShopeeClient({"shopee_partner_id": "123", "shopee_partner_key": "abc", "shopee_redirect_url": "https://x"})
    url = c.auth_url()
    assert "partner_id=123" in url and "sign=" in url
    code, shop = ShopeeClient.parse_redirect("https://x/?code=abcd&shop_id=999")
    assert (code, shop) == ("abcd", "999")


def test_resolve_status_balsis_hub_terakhir():
    # Hub-level RTS without actual courier delivery dispatch must resolve to BalSis
    events = [
        TrackEvent("2026-11-24 10:00", "Paket dikembalikan ke penjual (RTS)", "Hub Terakhir"),
        TrackEvent("2026-11-23 14:00", "Paket tiba di hub terakhir untuk penyortiran", "Jakarta Hub"),
    ]
    res = resolve_overall_status("Sedang Dikirim", "RTS", events)
    assert res == ST_RTS_BALSIS


def test_zpi_5xx_clean_error():
    from resitrack.models import TrackingError

    class Err523Resp:
        status_code = 523
        text = "<html>cloudflare origin unreachable</html>"

    with mock.patch.object(couriers._session, "get", return_value=Err523Resp()):
        try:
            couriers.track_zpi("SHPE261118F7B940021539", "POS")
            assert False, "Expected TrackingError"
        except TrackingError as e:
            msg = str(e)
            assert "Gateway ZPI" in msg and "cloudflare" not in msg.lower()


def test_db_stale_and_settings_dialog():
    from resitrack.db import DB
    from PySide6.QtWidgets import QApplication
    from resitrack.dialogs import SettingsDialog

    tmp_db = os.path.join(tempfile.mkdtemp(), "test.db")
    db = DB(tmp_db)
    db.upsert({"resi": "SPXID123", "courier": "SPX", "order_status": "Sedang Dikirim"})
    assert len(db.stale_active_resis(60)) == 1
    db.set_archived(["SPXID123"], True)
    assert db.archived_count() == 1
    assert len(db.stale_active_resis(60)) == 0

    _app = QApplication.instance() or QApplication([])
    dlg = SettingsDialog({"theme": "light"}, lambda s: None)
    res = dlg.result_settings()
    assert res["theme"] == "light"


def test_importer_shopee_corrupt_styles_and_inlinestr_xlsx():
    import zipfile

    p = os.path.join(tempfile.mkdtemp(), "shopee_broken_styles.xlsx")
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets>'
        '<sheet name="Ringkasan" sheetId="1" r:id="rId1"/>'
        '<sheet name="orders" sheetId="2" r:id="rId2"/>'
        '</sheets>'
        '</workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="/xl/worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '</Relationships>'
    )
    sheet1 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Catatan Toko</t></is></c></row></sheetData>'
        '</worksheet>'
    )
    # Sheet2 uses sparse column coordinates (A, B, D, F, G, H) and inlineStr (no dimension, corrupt styles.xml)
    sheet2 = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData>'
        '<row r="1">'
        '  <c r="A1" t="inlineStr"><is><t>No. Pesanan</t></is></c>'
        '  <c r="B1" t="inlineStr"><is><t>Status Pesanan</t></is></c>'
        '  <c r="D1" t="inlineStr"><is><t>No. Resi</t></is></c>'
        '  <c r="F1" t="inlineStr"><is><t>Opsi Pengiriman</t></is></c>'
        '  <c r="G1" t="inlineStr"><is><t>Nama Produk</t></is></c>'
        '  <c r="AS1" t="inlineStr"><is><t>Username (Pembeli)</t></is></c>'
        '</row>'
        '<row r="2">'
        '  <c r="A2" t="inlineStr"><is><t>261125ORDER1</t></is></c>'
        '  <c r="B2" t="inlineStr"><is><t>Sedang Dikirim</t></is></c>'
        '  <c r="D2" t="inlineStr"><is><t>SPXID06999111222B</t></is></c>'
        '  <c r="F2" t="inlineStr"><is><t>SPX Hemat</t></is></c>'
        '  <c r="G2" t="inlineStr"><is><t>Sarung Instan Premium</t></is></c>'
        '  <c r="AS2" t="inlineStr"><is><t>buyer_shopee_99</t></is></c>'
        '</row>'
        '<row r="3">'
        '  <c r="A3" t="inlineStr"><is><t>261125ORDER2</t></is></c>'
        '  <c r="B3" t="inlineStr"><is><t>Sedang Dikirim</t></is></c>'
        '  <c r="D3"><v>1.1004703237411E+13</v></c>'
        '  <c r="F3" t="inlineStr"><is><t>Anteraja Economy</t></is></c>'
        '  <c r="G3" t="inlineStr"><is><t>Peci Rajut</t></is></c>'
        '  <c r="AS3" t="inlineStr"><is><t>andi_jaya</t></is></c>'
        '</row>'
        '</sheetData>'
        '</worksheet>'
    )
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", "<corrupt_not_valid_styles_xml")
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)

    recs, warns = importer.parse_file(p)
    assert len(recs) == 2
    assert recs[0]["resi"] == "SPXID06999111222B" and recs[0]["buyer_username"] == "buyer_shopee_99"
    assert recs[0]["product"] == "Sarung Instan Premium"
    assert recs[1]["resi"] == "11004703237411" and recs[1]["courier"] == "ANTERAJA"


def test_importer_ole2_xls_magic_bytes():
    p = os.path.join(tempfile.mkdtemp(), "fake_ole2.xlsx")
    with open(p, "wb") as f:
        f.write(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1corrupt_ole2_payload")
    try:
        importer.parse_file(p)
        assert False, "Expected ValueError on corrupt OLE2"
    except ValueError as e:
        # Must NOT misleadingly fail as CSV header missing
        assert ".xls" in str(e)


def test_importer_duplicate_rows_and_repeated_header():
    p = os.path.join(tempfile.mkdtemp(), "dups.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["No. Pesanan", "Status Pesanan", "No. Resi", "Opsi Pengiriman", "Username (Pembeli)", "Nama Produk", "Nama Variasi"])
        # Order 1 without resi first, then repeated header, then Order 1 with real resi, then exact duplicate
        w.writerow(["261125DUP1", "Perlu Dikirim", "", "SPX Hemat", "user_a", "Produk X", "Hitam"])
        w.writerow(["No. Pesanan", "Status Pesanan", "No. Resi", "Opsi Pengiriman", "Username (Pembeli)", "Nama Produk", "Nama Variasi"])
        w.writerow(["261125DUP1", "Sedang Dikirim", "SPXID06111222333B", "SPX Hemat", "user_a", "Produk X", "Hitam"])
        w.writerow(["261125DUP1", "Sedang Dikirim", "SPXID06111222333B", "SPX Hemat", "user_a", "Produk X", "Putih"])
    recs, _ = importer.parse_file(p)
    assert len(recs) == 1
    assert recs[0]["resi"] == "SPXID06111222333B"
    assert recs[0]["product"] == "Produk X (Hitam · Putih)"


def test_db_dedup_reimport_and_no_status_downgrade():
    from resitrack.db import DB

    tmp_db = os.path.join(tempfile.mkdtemp(), "dedup.db")
    db = DB(tmp_db)

    # 1. Insert placeholder ORDER-SN1
    assert db.upsert({
        "resi": "ORDER-SN1", "order_sn": "SN1", "courier": "SPX",
        "buyer_username": "budi", "product": "Sarung (Hitam)", "order_status": "Perlu Dikirim",
    }) == "new"

    # 2. Import real resi for same SN1 -> must upgrade in-place (still 1 row!)
    assert db.upsert({
        "resi": "SPXID06999888777B", "order_sn": "SN1", "courier": "SPX",
        "buyer_username": "budi", "product": "Sarung (Hitam)", "order_status": "Selesai",
    }) == "updated"
    assert len(db.all()) == 1
    r = db.get("SPXID06999888777B")
    assert r is not None and r["status"] == ST_COMPLETED

    # 3. Re-import exact same record -> must return 'same'
    assert db.upsert({
        "resi": "SPXID06999888777B", "order_sn": "SN1", "courier": "SPX",
        "buyer_username": "budi", "product": "Sarung (Hitam)", "order_status": "Selesai",
    }) == "same"

    # 4. Re-import older export (placeholder + older status 'Sedang Dikirim') -> must skip & NOT downgrade!
    res_old = db.upsert({
        "resi": "ORDER-SN1", "order_sn": "SN1", "courier": "SPX",
        "buyer_username": "budi", "product": "Sarung (Hitam)", "order_status": "Sedang Dikirim",
    })
    assert res_old == "same"
    assert len(db.all()) == 1
    assert db.get("SPXID06999888777B")["status"] == ST_COMPLETED


def test_collapsible_inspector_reopens_on_click():
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "ui_test.db"
    settings_path = tmp / "settings.json"
    settings_path.write_text('{"theme": "light", "inspector_open": true}', encoding="utf-8")

    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = settings_path
        mw_mod.load_settings = lambda: {"theme": "light", "inspector_open": True}
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({
            "resi": "SPXID06000011122B", "courier": "SPX", "order_sn": "SN_UI_1",
            "buyer_username": "test_buyer", "order_status": "Selesai", "status": ST_COMPLETED,
        })

        _app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()
        assert win.inspector.isVisible()

        # Close inspector via header/close action
        win.close_inspector(save=False)
        assert win.inspector.isHidden()

        # Clicking an order row (even already selected) must re-open inspector
        win.table.selectRow(0)
        win._on_table_clicked(win.proxy.index(0, 0))
        assert win.inspector.isVisible()
        win.close()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_db_clear_all():
    import resitrack.db as db_mod

    tmp = Path(tempfile.mkdtemp())
    db = db_mod.DB(tmp / "clear_test.db")
    db.upsert({"resi": "SPX1", "order_sn": "SN1", "courier": "SPX"})
    db.upsert({"resi": "SPX2", "order_sn": "SN2", "courier": "SPX"})
    db.upsert({"resi": "SPX3", "order_sn": "SN3", "courier": "SPX"})
    db.set_archived(["SPX3"], True)

    assert len(db.all(include_archived=True)) == 3
    removed_active = db.clear_all(include_archived=False)
    assert removed_active == 2
    assert len(db.all(include_archived=True)) == 1

    removed_rest = db.clear_all(include_archived=True)
    assert removed_rest == 1
    assert len(db.all(include_archived=True)) == 0


def test_resolve_preserves_explicit_rts_rejected_without_events():
    res = resolve_overall_status("Sedang Dikirim", ST_RTS_REJECTED, [])
    assert res == ST_RTS_REJECTED


def test_add_dialog_skips_invalid_lines_and_db_skips_placeholder_active():
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.dialogs import AddDialog

    _app = QApplication.instance() or QApplication([])
    dlg = AddDialog()
    dlg.text.setPlainText("---\n   \nSPXID041234567890, buyer_ok, SN99\n")
    recs = dlg.records()
    assert len(recs) == 1 and recs[0]["resi"] == "SPXID041234567890"
    dlg.close()

    tmp_db = os.path.join(tempfile.mkdtemp(), "ph_active.db")
    db = DB(tmp_db)
    db.upsert({"resi": "ORDER-SN1", "order_sn": "SN1", "courier": "SPX"})
    db.upsert({"resi": "SPXID1234567890", "order_sn": "SN2", "courier": "SPX"})
    active = db.active_resis()
    assert len(active) == 1 and active[0]["resi"] == "SPXID1234567890"
    db.close()


def test_shopee_client_invalid_partner_id_and_thread_lock():
    from resitrack.shopee_api import ShopeeError

    c = ShopeeClient({"shopee_partner_id": "abc_not_int", "shopee_partner_key": "secret"})
    try:
        _ = c.partner_id
        assert False, "Expected ShopeeError"
    except ShopeeError:
        pass
    assert hasattr(c, "_token_lock")


def test_ui_layout_no_squashing_or_header_overlap():
    from PySide6.QtWidgets import QApplication, QTabWidget
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.dialogs import SettingsDialog

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "layout_test.db"
    settings_path = tmp / "settings.json"
    settings_path.write_text('{"theme": "light", "inspector_open": true}', encoding="utf-8")

    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = settings_path
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({
            "resi": "SPXID06999111222A", "courier": "SPX", "order_sn": "SN_ERR_1",
            "buyer_username": "err_buyer", "order_status": "Sedang Dikirim",
        })
        db.save_tracking("SPXID06999111222A", error="Gateway ZPI sedang gangguan sementara (HTTP 523).")
        db.close()

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.resize(1160, 720)
        win.show()
        app.processEvents()

        # Left sidebar must have NO QScrollArea and all items fit cleanly
        from PySide6.QtWidgets import QScrollArea
        rail = win.findChild(mw_mod.QFrame, "LeftRail")
        assert rail is not None and not rail.findChildren(QScrollArea)
        assert win.btn_theme.geometry().bottom() <= rail.height()

        # Header Tier-1 widgets at minimum window size must never overlap horizontally
        hdr_btns = [win._lbl_view_count, win.btn_import, win.btn_batch_track, win.btn_add, win.btn_toggle_inspector, win.btn_more]
        for a, b in zip(hdr_btns, hdr_btns[1:]):
            assert a.geometry().right() < b.geometry().left(), f"Overlap between {a} and {b}"

        # Header Tier-2 widgets (SegmentedBar, Search, Filter Button) must never overlap
        tier2 = [win._seg_other.parentWidget(), win.search, win.btn_filter]
        for a, b in zip(tier2, tier2[1:]):
            assert a.geometry().right() < b.geometry().left(), f"Tier-2 overlap between {a} and {b}"

        # Sidebar error count must route to Lainnya and match filtered proxy count cleanly
        assert win._seg_active.text() == "Berjalan · 0"
        assert win._seg_done.text() == "Selesai · 0"
        assert win._seg_other.text() == "Lainnya · 1"
        assert win._err_nav_btn.isVisible()
        win._on_nav_clicked("lainnya", "Error")
        app.processEvents()
        assert win.proxy.rowCount() == 1

        # SettingsDialog inputs across all tabs must never squash below 34px
        sd = SettingsDialog(win.settings, lambda s: win._shopee(s), win)
        sd.show()
        tw = sd.findChild(QTabWidget)
        for idx in range(tw.count()):
            tw.setCurrentIndex(idx)
            app.processEvents()
        for widget_name, widget in [
            ("theme_combo", sd.theme_combo), ("auto", sd.auto), ("delay", sd.delay),
            ("bb_key", sd.bb_key), ("pid", sd.pid), ("pkey", sd.pkey),
            ("redirect", sd.redirect), ("redirect_paste", sd.redirect_paste),
        ]:
            assert widget.height() >= 34, f"{widget_name} squashed to height={widget.height()}"
        sd.close()
        win.close()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_lifecycle_categorization_berjalan_vs_selesai():
    from resitrack.db import DB
    from resitrack.models import CAT_ACTIVE, CAT_FINISHED, TrackResult, row_lifecycle

    assert ST_RTS_BALSIS == "Gagal - Balsis"
    assert ST_RTS_REJECTED == "Gagal - Ditolak"

    # "Pengembalian Selesai" must stay Pengembalian (not Selesai / Dana Cair), and resolve to 'selesai'
    st_ret = resolve_overall_status("Pengembalian Selesai", ST_RTS_RETURN, [])
    assert st_ret == ST_RTS_RETURN

    tmp_db = os.path.join(tempfile.mkdtemp(), "lifecycle.db")
    db = DB(tmp_db)
    # Seed legacy status labels and check _migrate normalizes them cleanly
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status) VALUES (?, ?, ?, ?, ?)",
        ("SPX_LEG_1", "SPX", "SN_L1", "Pengiriman Gagal - BalSis", "Sedang Dikirim"),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status) VALUES (?, ?, ?, ?, ?)",
        ("SPX_LEG_2", "SPX", "SN_L2", "Pengiriman Gagal - Ditolak Pembeli", "Sedang Dikirim"),
    )
    db.conn.commit()
    db._migrate()
    assert db.get("SPX_LEG_1")["status"] == ST_RTS_BALSIS
    assert db.get("SPX_LEG_2")["status"] == ST_RTS_REJECTED

    # Balsis still in return transit -> berjalan + included in active_resis()
    assert row_lifecycle(dict(db.get("SPX_LEG_1"))) == CAT_ACTIVE
    active_ids = {r["resi"] for r in db.active_resis()}
    assert "SPX_LEG_1" in active_ids and "SPX_LEG_2" in active_ids

    # Tracking updates with "Paket telah dikembalikan ke penjual" -> automatically moves to selesai + excluded from active_resis
    db.save_tracking(
        "SPX_LEG_1",
        TrackResult(
            resi="SPX_LEG_1",
            courier="SPX",
            status="RTS",
            events=[
                TrackEvent("2026-11-26 10:00", "Paket telah dikembalikan ke penjual", "Jakarta"),
                TrackEvent("2026-11-25 14:00", "Paket dikembalikan ke penjual (RTS)", "Gudang Sortir"),
            ],
        ),
    )
    assert row_lifecycle(dict(db.get("SPX_LEG_1"))) == CAT_FINISHED
    assert "SPX_LEG_1" not in {r["resi"] for r in db.active_resis()}

    # Auto lifecycle transitions from real courier return-delivered event (no manual toggle!)
    db.save_tracking(
        "SPX_LEG_2",
        TrackResult(
            resi="SPX_LEG_2",
            courier="SPX",
            status="RTS",
            events=[
                TrackEvent("2026-11-26 11:00", "Paket telah dikembalikan ke pengirim", "Jakarta"),
                TrackEvent("2026-11-25 14:00", "Kurir sedang mengantar paket ke alamat penerima", "Jakarta"),
            ],
        ),
    )
    assert db.get("SPX_LEG_2")["status"] == ST_RTS_REJECTED
    assert row_lifecycle(dict(db.get("SPX_LEG_2"))) == CAT_FINISHED
    assert "SPX_LEG_2" not in {r["resi"] for r in db.active_resis()}

    # Completed and Canceled -> selesai; Delivered (unsettled) -> berjalan
    db.upsert({"resi": "SPX_DONE", "order_sn": "SN_D", "courier": "SPX", "order_status": "Selesai"})
    db.upsert({"resi": "SPX_CANC", "order_sn": "SN_C", "courier": "SPX", "order_status": "Batal"})
    db.upsert({"resi": "SPX_DELV", "order_sn": "SN_V", "courier": "SPX", "status": ST_DELIVERED, "order_status": "Telah Dikirim"})
    assert row_lifecycle(dict(db.get("SPX_DONE"))) == CAT_FINISHED
    assert row_lifecycle(dict(db.get("SPX_CANC"))) == CAT_FINISHED
    assert row_lifecycle(dict(db.get("SPX_DELV"))) == CAT_ACTIVE
    db.close()


def test_inline_copy_resi_hit_rect_and_clipboard():
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "copy_test.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({"resi": "SPXID06123456789B", "courier": "SPX", "order_sn": "SN_COPY_1", "order_status": "Sedang Dikirim"})
        db.close()

        _app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()

        cell_rect = QRect(0, 0, 232, 60)
        btn_rect = mw_mod.ResiCellDelegate.copy_button_rect(cell_rect, "SPXID06123456789B")
        assert not btn_rect.isEmpty() and cell_rect.contains(btn_rect)

        win._copy_resi_inline("SPXID06123456789B")
        assert QGuiApplication.clipboard().text() == "SPXID06123456789B"
        assert win.table.copied_resi == "SPXID06123456789B"
        win.close()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_canceled_buyer_vs_system_classification_and_import():
    from resitrack.db import DB
    from resitrack.models import (
        CAT_FINISHED,
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        row_lifecycle,
    )

    assert resolve_overall_status(
        "Batal", "", [], cancel_by="buyer", cancel_reason="Ingin mengubah alamat pengiriman"
    ) == ST_CANCELED_BUYER
    assert resolve_overall_status(
        "Batal", "", [], cancel_by="system", cancel_reason="Terdeteksi melakukan aktivitas tidak wajar"
    ) == ST_CANCELED_SYSTEM
    assert resolve_overall_status(
        "Dibatalkan", "", [], cancel_by="", cancel_reason="Pesanan dibatalkan otomatis oleh sistem karena aktivitas kurang wajar"
    ) == ST_CANCELED_SYSTEM

    p = os.path.join(tempfile.mkdtemp(), "canceled.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["No. Pesanan", "Status Pesanan", "No. Resi", "Dibatalkan Oleh", "Alasan Pembatalan", "Username (Pembeli)"])
        w.writerow(["261126C1", "Batal", "", "Pembeli", "Ingin mengubah alamat pengiriman", "buyer_batal"])
        w.writerow(["261126C2", "Batal", "", "Sistem", "Terdeteksi melakukan aktivitas tidak wajar", "akun_sus"])

    recs, _ = importer.parse_file(p)
    assert len(recs) == 2

    tmp_db = os.path.join(tempfile.mkdtemp(), "cancel_test.db")
    db = DB(tmp_db)
    for rec in recs:
        db.upsert(rec)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, cancel_by, cancel_reason) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("ORDER-OLD", "SPX", "OLD", "Canceled", "Batal", "system", "Aktivitas tidak wajar"),
    )
    db.conn.commit()
    db._migrate()

    r1 = dict(db.get("ORDER-261126C1"))
    r2 = dict(db.get("ORDER-261126C2"))
    r_old = dict(db.get("ORDER-OLD"))
    assert r1["status"] == ST_CANCELED_BUYER and row_lifecycle(r1) == CAT_FINISHED
    assert r1["cancel_reason"] == "Ingin mengubah alamat pengiriman"
    assert r2["status"] == ST_CANCELED_SYSTEM and row_lifecycle(r2) == CAT_FINISHED
    assert r_old["status"] == ST_CANCELED_SYSTEM

    # ShopeeClient.sync preserves canceled orders without tracking number using ORDER-{sn}
    c = ShopeeClient({"shopee_partner_id": "1", "shopee_partner_key": "k", "shopee_refresh_token": "r", "shopee_shop_id": "2"})
    with mock.patch.object(c, "order_list", return_value=["SN_CANC"]), \
         mock.patch.object(c, "order_details", return_value=[{
             "order_sn": "SN_CANC",
             "order_status": "CANCELLED",
             "cancel_by": "system",
             "cancel_reason": "Unusual activity detected",
             "buyer_username": "x",
             "shipping_carrier": "SPX",
             "package_list": [{}],
             "item_list": [
                 {"item_name": "Sarung", "model_name": "Hitam", "model_quantity_purchased": 1},
                 {"item_name": "Sarung", "model_name": "Putih", "model_quantity_purchased": 2},
             ],
         }]), \
         mock.patch.object(c, "tracking_number", return_value=""), \
         mock.patch.object(c, "escrow_detail", return_value={}):
        synced = c.sync(7)
    assert len(synced) == 1
    assert synced[0]["resi"] == "ORDER-SN_CANC"
    assert synced[0]["cancel_by"] == "system"
    assert synced[0]["product"] == "Sarung (Hitam · Putih x2)"
    db.close()


def test_product_variant_grouping_minimalist():
    from resitrack.db import DB
    from resitrack.models import merge_products

    grouped = merge_products(
        "MasKo - Sarung Instan (Hitam,Standar)",
        "MasKo - Sarung Instan (Putih,Standar); Peci Rajut (All Size)",
    )
    assert grouped == "MasKo - Sarung Instan (Hitam,Standar · Putih,Standar); Peci Rajut (All Size)"
    # Re-merging an already present variant is idempotent
    assert merge_products(grouped, "MasKo - Sarung Instan (Hitam,Standar)") == grouped

    tmp_db = os.path.join(tempfile.mkdtemp(), "prod_group.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, product) VALUES (?, ?, ?, ?)",
        ("SPX_P1", "SPX", "SN_P1", "MasKo - Sarung (Hitam,Standar); MasKo - Sarung (Putih,Standar)"),
    )
    db.conn.commit()
    db._migrate()
    assert db.get("SPX_P1")["product"] == "MasKo - Sarung (Hitam,Standar · Putih,Standar)"
    assert db.upsert({
        "resi": "SPX_P1", "courier": "SPX", "order_sn": "SN_P1", "product": "MasKo - Sarung (Hitam,Standar)",
    }) == "same"
    db.close()


def test_spx_real_rts_completion_and_postponement_and_delivered():
    from resitrack.db import DB
    from resitrack.models import CAT_ACTIVE, CAT_FINISHED, TrackResult, row_lifecycle

    # 1. SPX F999 "Pesanan dikembalikan ke Agen / Pengirim" without delivery attempt -> Gagal - Balsis + Selesai
    evs_balsis_done = [
        TrackEvent("2026-10-26 15:10", "Pesanan dikembalikan ke Agen / Pengirim", "Kayugeritan First Mile Hub"),
        TrackEvent("2026-10-26 15:08", "Pesanan sedang dikembalikan ke alamat Pengirim.", "Kayugeritan First Mile Hub"),
        TrackEvent("2026-10-21 09:17", "Pesanan diproses di lokasi sortir Kota Surabaya, Surabaya DC.", "Surabaya DC"),
    ]
    st_b = resolve_overall_status("Batal", "RETUR", evs_balsis_done)
    assert st_b == ST_RTS_BALSIS
    assert row_lifecycle({"status": st_b, "order_status": "Batal", "events_json": '[{"description":"Pesanan dikembalikan ke Agen / Pengirim","location":"Kayugeritan First Mile Hub"}]'}) == CAT_FINISHED

    # 2. SPX F999 after buyer rejection -> Gagal - Ditolak + Selesai
    evs_rej_done = [
        TrackEvent("2026-11-21 17:57", "Pesanan dikembalikan ke Agen / Pengirim", "Kedungwuni 3 First Mile Hub"),
        TrackEvent("2026-11-21 16:50", "Pesanan sedang dikembalikan ke alamat Pengirim.", "Kedungwuni 3 First Mile Hub"),
        TrackEvent("2026-11-18 10:34", "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikembalikan ke pengirim.", "Coblong Hub"),
        TrackEvent("2026-11-18 09:01", "Pesanan dalam proses pengantaran.", "Coblong Hub"),
    ]
    st_r = resolve_overall_status("Batal", "RETUR", evs_rej_done)
    assert st_r == ST_RTS_REJECTED
    import json as _json
    assert row_lifecycle({"status": st_r, "order_status": "Batal", "events_json": _json.dumps([e.__dict__ for e in evs_rej_done])}) == CAT_FINISHED

    # 3. Still in return transit F680 ("Pesanan sedang dikembalikan ke alamat Pengirim.") -> Gagal - Balsis + Berjalan
    evs_balsis_active = [
        TrackEvent("2026-11-21 17:43", "Pesanan sedang dikembalikan ke alamat Pengirim.", "Kedungwuni 4 First Mile Hub"),
        TrackEvent("2026-11-11 04:38", "Pengembalian Pesanan sedang dalam perjalanan menuju lokasi selanjutnya Maros DC.", ""),
        TrackEvent("2026-11-08 05:18", "Pesanan diproses di lokasi sortir Kab. Maros, Maros DC.", "Maros DC"),
    ]
    st_ba = resolve_overall_status("Batal", "RETUR", evs_balsis_active)
    assert st_ba == ST_RTS_BALSIS
    assert row_lifecycle({"status": st_ba, "order_status": "Batal", "events_json": _json.dumps([e.__dict__ for e in evs_balsis_active])}) == CAT_ACTIVE

    # 4. SPX F650 temporary redelivery postponement (dumyya pattern) must NOT be ST_FAILED / Gagal - Balsis -> ST_OUT
    payload_delay = {"retcode": 0, "data": {"sls_tracking_info": {"records": [
        {"display_flag": 1, "actual_time": 1764145080, "tracking_code": "F650", "milestone_code": 6,
         "milestone_name": "Out for delivery", "tracking_name": "Delivery Attempt Failed",
         "buyer_description": "Pengiriman ditunda karena Pembeli tidak ditempat / tidak dapat dihubungi. Pesanan akan dikirim ulang.",
         "current_location": {"location_name": "Pabean Cantikan Hub"}},
        {"display_flag": 1, "actual_time": 1764137340, "tracking_code": "F600", "milestone_code": 6,
         "milestone_name": "Out for delivery", "tracking_name": "Out For Delivery",
         "buyer_description": "Pesanan dalam proses pengantaran.",
         "current_location": {"location_name": "Pabean Cantikan Hub"}},
    ]}}}
    with mock.patch.object(couriers._session, "get", return_value=FakeResp(payload_delay)):
        tr_delay = couriers.track_spx("SPXID_DELAY")
    assert tr_delay.status == ST_OUT
    resolved_delay = resolve_overall_status("Sedang Dikirim", tr_delay.status, tr_delay.events)
    assert resolved_delay == ST_OUT

    # DB._migrate() heals pre-existing false-positive Gagal - Balsis rows with F650 redelivery events
    tmp_db = os.path.join(tempfile.mkdtemp(), "heal_rts.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, events_json) VALUES (?, ?, ?, ?, ?, ?)",
        ("SPXID_DELAY", "SPX", "SN_D1", ST_RTS_BALSIS, "Sedang Dikirim", _json.dumps([e.__dict__ for e in tr_delay.events])),
    )
    db.conn.commit()
    db._migrate()
    assert db.get("SPXID_DELAY")["status"] == ST_OUT
    db.close()

    # 5. SPX Delivered wording ("Pesanan tiba di alamat tujuan. diterima di Depan pintu.")
    assert resolve_overall_status(
        "Telah Dikirim",
        ST_TRANSIT,
        [TrackEvent("2026-11-25 16:08", "Pesanan tiba di alamat tujuan. diterima di Depan pintu.", "")],
    ) == ST_DELIVERED


def test_real_shopee_excel_cancel_and_failed_delivery_reimport():
    from resitrack.db import DB
    from resitrack.models import (
        CAT_ACTIVE,
        CAT_FINISHED,
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        row_lifecycle,
    )

    p = os.path.join(tempfile.mkdtemp(), "Order.all.real.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "No. Pesanan", "Status Pesanan", "Alasan Pembatalan",
            "Status Pembatalan/ Pengembalian", "No. Resi", "Opsi Pengiriman", "Username (Pembeli)",
        ])
        w.writerow([
            "SN_SYS1", "Batal", "Dibatalkan secara otomatis oleh sistem Shopee. Alasan: Lainnya",
            "", "SPXID06328776617B", "SPX Hemat", "ngantoexx",
        ])
        w.writerow([
            "SN_BUY1", "Batal", "Dibatalkan oleh Pembeli. Alasan: Ubah Pesanan yang Ada",
            "", "", "SPX Hemat", "aambarrrr",
        ])
        w.writerow([
            "SN_FAIL1", "Batal", "Dibatalkan secara otomatis oleh sistem Shopee. Alasan: Pengiriman gagal",
            "", "SPXID06567450746B", "SPX Hemat", "farasiser",
        ])

    recs, _ = importer.parse_file(p)
    assert len(recs) == 3
    sys_rec = next(r for r in recs if r["order_sn"] == "SN_SYS1")
    buy_rec = next(r for r in recs if r["order_sn"] == "SN_BUY1")
    fail_rec = next(r for r in recs if r["order_sn"] == "SN_FAIL1")
    assert sys_rec["cancel_by"] == "system"
    assert buy_rec["cancel_by"] == "buyer"
    assert fail_rec["cancel_by"] == "system"

    tmp_db = os.path.join(tempfile.mkdtemp(), "reimport_heal.db")
    db = DB(tmp_db)
    # Seed legacy rows imported BEFORE cancel_by/cancel_reason existed (like user's current DB)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, status, order_status, events_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("SPXID06328776617B", "SPX", "SN_SYS1", "ngantoexx", ST_CANCELED_BUYER, "Batal",
         '[{"time":"2026-11-22 06:21","description":"Pengirim telah mengatur pengiriman. Menunggu pesanan diserahkan ke pihak jasa kirim.","location":""}]'),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, status, order_status) VALUES (?, ?, ?, ?, ?, ?)",
        ("ORDER-SN_BUY1", "SPX", "SN_BUY1", "aambarrrr", ST_CANCELED_BUYER, "Batal"),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, status, order_status) VALUES (?, ?, ?, ?, ?, ?)",
        ("SPXID06567450746B", "SPX", "SN_FAIL1", "farasiser", ST_CANCELED_BUYER, "Batal"),
    )
    db.conn.commit()

    for rec in recs:
        db.upsert(rec)

    r_sys = dict(db.get("SPXID06328776617B"))
    r_buy = dict(db.get("ORDER-SN_BUY1"))
    r_fail = dict(db.get("SPXID06567450746B"))

    assert r_sys["status"] == ST_CANCELED_SYSTEM and row_lifecycle(r_sys) == CAT_FINISHED
    assert r_buy["status"] == ST_CANCELED_BUYER and row_lifecycle(r_buy) == CAT_FINISHED
    # Untracked "Pengiriman gagal" transitions to ST_TRANSIT (Berjalan) so active_resis() tracks it!
    assert r_fail["status"] == ST_TRANSIT and row_lifecycle(r_fail) == CAT_ACTIVE
    assert "SPXID06567450746B" in {r["resi"] for r in db.active_resis()}
    db.close()


def test_payment_method_totals_fee_breakdown_and_inspector():
    import json
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.inspector import InspectorPanel
    from resitrack.models import (
        format_idr,
        is_cod_payment,
        parse_idr,
        payment_details_dict,
        payment_short_label,
    )

    assert parse_idr("100.500") == 100500
    assert parse_idr("7.288") == 7288
    assert parse_idr("1010") == 1010
    assert parse_idr("Rp 87.000") == 87000
    assert parse_idr("87000.00") == 87000
    assert parse_idr("N") == 0 and parse_idr("") == 0
    assert format_idr(469700) == "Rp469.700"
    assert is_cod_payment("COD (Bayar di Tempat)") and not is_cod_payment("QRIS")
    assert payment_short_label("COD (Bayar di Tempat)") == "COD"
    assert payment_short_label("QRIS") == "QRIS"
    assert payment_short_label("Saldo ShopeePay") == "ShopeePay"

    # Multi-item Shopee export: Subtotal Pesanan sums across rows; order-level fees/total do NOT sum
    p = os.path.join(tempfile.mkdtemp(), "pay_multi.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([
            "No. Pesanan", "Status Pesanan", "No. Resi", "Username (Pembeli)",
            "Nama Produk", "Nama Variasi", "Metode Pembayaran", "Subtotal Pesanan",
            "Voucher Ditanggung Penjual", "Ongkos Kirim Dibayar oleh Pembeli",
            "Estimasi Potongan Biaya Pengiriman", "Total Pembayaran", "Perkiraan Ongkos Kirim",
        ])
        # Multi-item COD order (total=469700 = 4*124000 + 1700 - 28000)
        for v in ("Hitam", "Putih", "Navy", "Abu"):
            w.writerow([
                "261028S0CXKJK2", "Sedang Dikirim", "SPXID06017101360A", "sheilla.17",
                "Sarung Instan", v, "COD (Bayar di Tempat)", "124.000",
                "28.000", "1.700", "60.000", "469.700", "61.700",
            ])
        # Multi-item QRIS order with Rp1.000 service fee (total=45000 = 2*25000 - 6000 + 1000)
        for v in ("Koko A", "Koko B"):
            w.writerow([
                "261016R5VHFMRT", "Selesai", "SPXID06111222333A", "qris_buyer",
                "Sarung", v, "QRIS", "25.000", "6.000", "0", "22.000", "45.000", "22.000",
            ])

    recs, _ = importer.parse_file(p)
    assert len(recs) == 2

    cod_rec = next(r for r in recs if r["order_sn"] == "261028S0CXKJK2")
    assert cod_rec["payment_method"] == "COD (Bayar di Tempat)"
    assert cod_rec["total_payment"] == 469700
    cod_d = payment_details_dict(cod_rec)
    assert cod_d["product_subtotal"] == 496000
    assert cod_d["seller_voucher"] == 28000
    assert cod_d["buyer_shipping"] == 1700
    assert cod_d["shipping_discount"] == 60000
    assert cod_d["shipping_est"] == 61700
    assert "service_fee" not in cod_d

    qris_rec = next(r for r in recs if r["order_sn"] == "261016R5VHFMRT")
    assert qris_rec["payment_method"] == "QRIS"
    assert qris_rec["total_payment"] == 45000
    qris_d = payment_details_dict(qris_rec)
    assert qris_d["product_subtotal"] == 50000
    assert qris_d["seller_voucher"] == 6000
    assert qris_d["service_fee"] == 1000

    # Re-import enrichment populates payment fields on existing DB rows without duplicating
    tmp_db = os.path.join(tempfile.mkdtemp(), "pay_enrich.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, order_status, status) VALUES (?, ?, ?, ?, ?, ?)",
        ("SPXID06017101360A", "SPX", "261028S0CXKJK2", "sheilla.17", "Sedang Dikirim", ST_TRANSIT),
    )
    db.conn.commit()
    assert db.upsert(cod_rec) == "updated"
    assert len(db.all()) == 1
    row_cod = dict(db.get("SPXID06017101360A"))
    assert row_cod["payment_method"] == "COD (Bayar di Tempat)"
    assert row_cod["total_payment"] == 469700
    assert json.loads(row_cod["payment_details_json"])["product_subtotal"] == 496000

    # Manual row without payment data hides _payment_card; row with payment data shows it
    db.upsert({"resi": "SPXID_NO_PAY", "courier": "SPX", "order_sn": "SN_NOPAY", "order_status": "Sedang Dikirim"})
    row_nopay = dict(db.get("SPXID_NO_PAY"))

    _app = QApplication.instance() or QApplication([])
    insp = InspectorPanel()
    insp.set_rows([row_cod])
    assert not insp._payment_card.isHidden()
    assert insp._lbl_pay_total.text() == "Rp469.700"
    assert insp._pay_method_badge.text() == "COD"
    assert insp._pay_grid.rowCount() >= 3

    insp.set_rows([row_nopay])
    assert insp._payment_card.isHidden()
    insp.close()

    # ShopeeClient.sync preserves payment_method (including cod flag), total_amount, and details
    c = ShopeeClient({"shopee_partner_id": "1", "shopee_partner_key": "k", "shopee_refresh_token": "r", "shopee_shop_id": "2"})
    with mock.patch.object(c, "order_list", return_value=["SN_API_PAY"]), \
         mock.patch.object(c, "order_details", return_value=[{
             "order_sn": "SN_API_PAY",
             "order_status": "SHIPPED",
             "payment_method": "",
             "cod": True,
             "total_amount": 95000,
             "estimated_shipping_fee": 14000,
             "buyer_username": "api_buyer",
             "shipping_carrier": "SPX",
             "package_list": [{}],
             "item_list": [{"item_name": "Sarung", "model_name": "Hitam", "model_quantity_purchased": 1, "model_discounted_price": 95000}],
         }]), \
         mock.patch.object(c, "tracking_number", return_value="SPXID06999111000B"), \
         mock.patch.object(c, "escrow_detail", return_value={}):
        synced = c.sync(7)
    assert synced[0]["payment_method"] == "COD (Bayar di Tempat)"
    assert synced[0]["total_payment"] == 95000
    assert payment_details_dict(synced[0])["product_subtotal"] == 95000
    db.close()


def test_menunggu_pickup_and_lainnya_category():
    import json
    from resitrack.db import DB
    from resitrack.models import CAT_ACTIVE, CAT_OTHER, ST_ERROR, effective_status, row_lifecycle

    # 1. Pre-pickup SPX F000 single event -> ST_PENDING (Menunggu Pickup), CAT_ACTIVE
    pre_ev = [
        TrackEvent("2026-11-26 10:00", "Pengirim telah mengatur pengiriman. Menunggu pesanan diserahkan ke pihak jasa kirim.", "")
    ]
    assert resolve_overall_status("Perlu Dikirim", ST_PENDING, pre_ev) == ST_PENDING
    assert resolve_overall_status("Sedang Dikirim", ST_PENDING, pre_ev) == ST_PENDING

    # 2. Unarranged Shopee order (ORDER-{sn}, empty events) -> ST_PENDING
    assert resolve_overall_status("Perlu Dikirim", "", []) == ST_PENDING
    assert resolve_overall_status("Sedang Dikemas", "", []) == ST_PENDING

    # 3. Handed over to courier -> ST_TRANSIT (Dalam Perjalanan)
    handed_evs = [
        TrackEvent("2026-11-26 14:00", "Pesanan telah diserahkan ke jasa kirim untuk diproses.", ""),
        TrackEvent("2026-11-26 10:00", "Pengirim telah mengatur pengiriman. Menunggu pesanan diserahkan ke pihak jasa kirim.", ""),
    ]
    assert resolve_overall_status("Sedang Dikirim", ST_TRANSIT, handed_evs) == ST_TRANSIT

    # 4. DB._migrate heals pre-existing ST_TRANSIT row with only pre-pickup event back to ST_PENDING
    tmp_db = os.path.join(tempfile.mkdtemp(), "pickup_heal.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, status, order_status, last_event, events_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "SPXID06700625619B", "SPX", "261126B01KKCNG", "sakinah21a", ST_TRANSIT, "Perlu Dikirim",
            pre_ev[0].description, json.dumps([e.__dict__ for e in pre_ev]),
        ),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, status, order_status, last_event, events_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "SPXID06662308453B", "SPX", "261125FARAS61", "faras61", ST_TRANSIT, "Sedang Dikirim",
            handed_evs[0].description, json.dumps([e.__dict__ for e in handed_evs]),
        ),
    )
    db.upsert({"resi": "SHPE_ERR_1", "courier": "POS", "order_sn": "SN_ERR", "order_status": "Sedang Dikirim"})
    db.save_tracking("SHPE_ERR_1", error="Gateway ZPI sedang gangguan sementara (HTTP 523).")
    db.conn.commit()
    db._migrate()

    r_pre = dict(db.get("SPXID06700625619B"))
    r_hand = dict(db.get("SPXID06662308453B"))
    r_err = dict(db.get("SHPE_ERR_1"))
    assert r_pre["status"] == ST_PENDING and row_lifecycle(r_pre) == CAT_ACTIVE
    assert r_hand["status"] == ST_TRANSIT and row_lifecycle(r_hand) == CAT_ACTIVE
    assert effective_status(r_err) == ST_ERROR and row_lifecycle(r_err) == CAT_OTHER

    # Tracking errors in CAT_OTHER stay eligible for retry via active_resis()
    assert "SHPE_ERR_1" in {r["resi"] for r in db.active_resis()}
    db.close()

    # 5. ShopeeClient.sync preserves READY_TO_SHIP without tracking number as ORDER-{sn}
    c = ShopeeClient({"shopee_partner_id": "1", "shopee_partner_key": "k", "shopee_refresh_token": "r", "shopee_shop_id": "2"})
    with mock.patch.object(c, "order_list", return_value=["SN_WAIT"]), \
         mock.patch.object(c, "order_details", return_value=[{
             "order_sn": "SN_WAIT",
             "order_status": "READY_TO_SHIP",
             "buyer_username": "wait_buyer",
             "shipping_carrier": "SPX",
             "package_list": [{}],
             "item_list": [{"item_name": "Sarung", "model_name": "Hitam", "model_quantity_purchased": 1}],
         }]), \
         mock.patch.object(c, "tracking_number", return_value=""), \
         mock.patch.object(c, "escrow_detail", return_value={}):
        synced = c.sync(7)
    assert len(synced) == 1 and synced[0]["resi"] == "ORDER-SN_WAIT"


def test_duplicate_recipient_detection_and_virtual_copy_view():
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import (
        CAT_ACTIVE,
        CAT_FINISHED,
        CAT_OTHER,
        FILTER_DUPLICATE,
        duplicate_resi_map,
        recipient_dup_key,
    )

    # 1. Masked PII requires same city (no cross-city collision), unmasked matches normalized +62/0 phone
    r1 = {"resi": "R1", "recipient_name": "S******t", "recipient_phone": "******51", "city": "KAB. BERAU, KALIMANTAN TIMUR"}
    r2 = {"resi": "R2", "recipient_name": "s******t", "recipient_phone": "******51", "city": "Kab. Berau, Kalimantan Timur"}
    r_other_city = {"resi": "R3", "recipient_name": "S******t", "recipient_phone": "******51", "city": "KOTA BOGOR, JAWA BARAT"}
    dmap = duplicate_resi_map([r1, r2, r_other_city])
    assert set(dmap.keys()) == {"R1", "R2"}
    assert "R3" not in dmap

    u1 = {"resi": "U1", "recipient_name": "Budi Santoso", "recipient_phone": "0812-3456-7890", "city": "A"}
    u2 = {"resi": "U2", "recipient_name": "budi santoso", "recipient_phone": "+6281234567890", "city": "B"}
    assert recipient_dup_key(u1) == recipient_dup_key(u2)
    assert set(duplicate_resi_map([u1, u2]).keys()) == {"U1", "U2"}

    # 2. MainWindow UI: duplicates copied to LAINNYA -> Duplikat while staying in Berjalan & Selesai
    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "dup_ui.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({
            "resi": "SPX_D1", "courier": "SPX", "order_sn": "SN_D1",
            "buyer_username": "buyer_new", "recipient_name": "S******t", "recipient_phone": "******51",
            "city": "KAB. BERAU", "order_status": "Sedang Dikirim",
        })
        db.upsert({
            "resi": "SPX_D2", "courier": "SPX", "order_sn": "SN_D2",
            "buyer_username": "buyer_old", "recipient_name": "S******t", "recipient_phone": "******51",
            "city": "KAB. BERAU", "order_status": "Selesai",
        })
        db.upsert({
            "resi": "SPX_UNIQ", "courier": "SPX", "order_sn": "SN_UNIQ",
            "buyer_username": "unique_buyer", "recipient_name": "A****i", "recipient_phone": "******99",
            "city": "KOTA BANDUNG", "order_status": "Sedang Dikirim",
        })
        db.upsert({
            "resi": "POS_ERR", "courier": "POS", "order_sn": "SN_ERR",
            "buyer_username": "err_buyer", "recipient_name": "E****n", "recipient_phone": "******11",
            "city": "KOTA JAKARTA", "order_status": "Sedang Dikirim",
        })
        db.save_tracking("POS_ERR", error="Gateway ZPI gangguan")
        db.close()

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()
        app.processEvents()

        # Counts MUST NOT remove duplicates from Berjalan or Selesai!
        assert win._seg_all.text() == "Semua · 4"
        assert win._seg_active.text() == "Berjalan · 2"
        assert win._seg_done.text() == "Selesai · 1"
        assert win._seg_other.text() == "Lainnya · 1"
        assert win._dup_nav_btn._cnt.text() == "2"

        # Original Berjalan & Selesai still contain their respective duplicate orders
        win._on_nav_clicked(CAT_ACTIVE, "")
        app.processEvents()
        assert win.proxy.rowCount() == 2

        win._on_nav_clicked(CAT_FINISHED, "")
        app.processEvents()
        assert win.proxy.rowCount() == 1

        # Duplikat virtual copy list shows both SPX_D1 & SPX_D2 together
        win._on_nav_clicked(CAT_OTHER, FILTER_DUPLICATE)
        app.processEvents()
        assert win.proxy.rowCount() == 2

        # Inspector shows _dup_card for duplicate and hides for unique
        win._select_and_focus_resi("SPX_D1")
        app.processEvents()
        assert not win.inspector._dup_card.isHidden()

        win._select_and_focus_resi("SPX_UNIQ")
        app.processEvents()
        assert win.inspector._dup_card.isHidden()
        win.close()
        app.processEvents()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_workspace_checklist_filter_and_non_scroll_sidebar():
    from PySide6.QtWidgets import QApplication, QScrollArea
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import (
        CAT_OTHER,
        FILTER_DUPLICATE,
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        ST_COMPLETED,
        ST_RTS_BALSIS,
        TrackEvent,
    )

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "chk_filter.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        # Group 1 (3 orders)
        db.upsert({
            "resi": "SPX_D_ACT", "courier": "SPX", "order_sn": "SN1", "buyer_username": "b1",
            "recipient_name": "S******t", "recipient_phone": "******51", "city": "BERAU",
            "order_status": "Sedang Dikirim", "payment_method": "COD (Bayar di Tempat)",
        })
        db.upsert({
            "resi": "SPX_D_CSYS", "courier": "SPX", "order_sn": "SN2", "buyer_username": "b2",
            "recipient_name": "S******t", "recipient_phone": "******51", "city": "BERAU",
            "order_status": "Batal", "cancel_by": "system", "payment_method": "COD (Bayar di Tempat)",
        })
        db.upsert({
            "resi": "SPX_D_CBUY", "courier": "SPX", "order_sn": "SN3", "buyer_username": "b3",
            "recipient_name": "S******t", "recipient_phone": "******51", "city": "BERAU",
            "order_status": "Batal", "cancel_by": "buyer", "payment_method": "QRIS",
        })
        # Group 2 (2 orders)
        db.upsert({
            "resi": "JNE_D_BAL", "courier": "JNE", "order_sn": "SN4", "buyer_username": "b4",
            "recipient_name": "A****i", "recipient_phone": "******22", "city": "BANDUNG",
            "order_status": "Batal", "status": "RTS", "payment_method": "QRIS",
        })
        db.upsert({
            "resi": "JNE_D_DONE", "courier": "JNE", "order_sn": "SN5", "buyer_username": "b5",
            "recipient_name": "A****i", "recipient_phone": "******22", "city": "BANDUNG",
            "order_status": "Selesai", "payment_method": "COD (Bayar di Tempat)",
        })
        # Unique order (1 order)
        db.upsert({
            "resi": "POS_UNIQ", "courier": "POS", "order_sn": "SN6", "buyer_username": "b6",
            "recipient_name": "U****q", "recipient_phone": "******99", "city": "SURABAYA",
            "order_status": "Sedang Dikirim", "payment_method": "Saldo ShopeePay",
        })
        db.close()

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()
        app.processEvents()

        # Non-scrolling rail & taller window
        rail = win.findChild(mw_mod.QFrame, "LeftRail")
        assert rail is not None and not rail.findChildren(QScrollArea)
        assert win.height() >= 740

        # Enter Duplikat view -> 5 duplicate orders
        win._on_nav_clicked(CAT_OTHER, FILTER_DUPLICATE)
        app.processEvents()
        assert win.proxy.rowCount() == 5

        # 1. Exclude Canceled (Pembeli & Sistem) inside Duplikat -> 3 non-canceled duplicate orders
        win._filter_popover._btn_no_canc.setChecked(True)
        win._filter_popover.apply_no_canceled_preset()
        app.processEvents()
        assert win.proxy.rowCount() == 3
        assert win.btn_filter.text() == "Filter · 1"
        assert win._filter_bar.isVisible()

        # 2. Also check Courier=JNE + Payment=QRIS -> only JNE_D_BAL
        win._filter_popover._courier_checks["JNE"].setChecked(True)
        win._filter_popover._pay_checks["QRIS"].setChecked(True)
        app.processEvents()
        assert win.proxy.rowCount() == 1
        assert win.proxy.index(0, 0).data(mw_mod.Qt.UserRole) == "JNE_D_BAL"
        assert win.btn_filter.text() == "Filter · 3"

        # 3. Reset all -> back to 5 in Duplikat and chip bar hidden
        win._filter_popover.reset_all()
        app.processEvents()
        assert win.proxy.rowCount() == 5
        assert win.btn_filter.text() == "Filter"
        assert win._filter_bar.isHidden()

        # 4. In Semua Pesanan: include Status=[Gagal - Balsis, Selesai] + Hanya Duplikat -> 2 orders
        win._on_nav_clicked("", "")
        win._filter_popover._st_checks[ST_RTS_BALSIS].setChecked(True)
        win._filter_popover._st_checks[ST_COMPLETED].setChecked(True)
        win._filter_popover._set_dup_mode("only")
        app.processEvents()
        assert win.proxy.rowCount() == 2

        # 5. Clear status + Non-Duplikat -> POS_UNIQ only
        win._filter_popover.clear_group("statuses")
        win._filter_popover._set_dup_mode("non_dup")
        app.processEvents()
        assert win.proxy.rowCount() == 1
        assert win.proxy.index(0, 0).data(mw_mod.Qt.UserRole) == "POS_UNIQ"

        win.close()
        app.processEvents()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_anteraja_dropoff_not_delivered_and_out_for_delivery():
    import json
    from resitrack.db import DB
    from resitrack.models import ST_OUT, classify

    drop_evs = [
        TrackEvent("2026-11-27 14:16", "Paket sudah diterima di drop point Mitra AnterAja.", ""),
        TrackEvent("2026-11-27 14:15", "Tugas pickup sudah diambil alih oleh SATRIA dan paket akan segera pickup.", ""),
    ]
    assert classify(drop_evs[0].description) == ST_TRANSIT
    assert resolve_overall_status("Sedang Dikirim", "", drop_evs) == ST_TRANSIT
    # Even if an upstream aggregator wrongly flagged delivered, facility receipt guard protects it
    assert resolve_overall_status("Sedang Dikirim", ST_DELIVERED, drop_evs) == ST_TRANSIT

    for facility_txt in (
        "Paket telah diterima di gudang sortir Pekalongan",
        "Paket diterima oleh agen SPX Express",
        "Received at sorting hub Jakarta",
        "Paket diterima di counter JNE",
    ):
        assert classify(facility_txt) == ST_TRANSIT, f"False delivered on {facility_txt!r}"

    # Genuine buyer deliveries (including SPX with Hub in location field) stay ST_DELIVERED
    spx_delv = [TrackEvent("2026-11-25 09:57", "Pesanan tiba di alamat tujuan. diterima di Atas rak sepatu.", "Mapanget Hub")]
    assert resolve_overall_status("Telah Dikirim", ST_DELIVERED, spx_delv) == ST_DELIVERED
    ant_delv = [TrackEvent("2026-11-27 09:03", "Delivery sukses oleh SATRIA dan paket telah diterima oleh arly(Penerima Asli ).", "")]
    assert resolve_overall_status("Telah Dikirim", ST_DELIVERED, ant_delv) == ST_DELIVERED
    assert resolve_overall_status("Telah Dikirim", "", [TrackEvent("2026-11-27 10:00", "Paket diterima oleh Siti (Keluarga)", "")]) == ST_DELIVERED

    # Anteraja out for delivery -> ST_OUT
    satria_out = [TrackEvent("2026-11-27 10:00", "SATRIA sudah ditugaskan dan paket akan segera diantar ke penerima.", "")]
    assert resolve_overall_status("Sedang Dikirim", "", satria_out) == ST_OUT

    # DB._migrate heals pre-existing false ST_DELIVERED drop-point row & ST_TRANSIT out-for-delivery row
    tmp_db = os.path.join(tempfile.mkdtemp(), "dropoff_heal.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, last_event, events_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("11004737246544", "ANTERAJA", "SN_DROP", ST_DELIVERED, "Sedang Dikirim", drop_evs[0].description, json.dumps([e.__dict__ for e in drop_evs])),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, last_event, events_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("11004720644465", "ANTERAJA", "SN_SATRIA", ST_TRANSIT, "Sedang Dikirim", satria_out[0].description, json.dumps([e.__dict__ for e in satria_out])),
    )
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, last_event, events_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("SPX_GEN_DELV", "SPX", "SN_SPX_D", ST_DELIVERED, "Telah Dikirim", spx_delv[0].description, json.dumps([e.__dict__ for e in spx_delv])),
    )
    db.conn.commit()
    db._migrate()
    assert db.get("11004737246544")["status"] == ST_TRANSIT
    assert db.get("11004720644465")["status"] == ST_OUT
    assert db.get("SPX_GEN_DELV")["status"] == ST_DELIVERED
    db.close()


def test_clickable_duplicate_badge_popover_and_group_filter():
    from PySide6.QtCore import QPoint, QRect
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "dup_popover.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({
            "resi": "SPX_G1", "courier": "SPX", "order_sn": "SN_G1", "buyer_username": "buyer_1",
            "recipient_name": "R****a", "recipient_phone": "******88", "city": "KOTA SEMARANG",
            "order_status": "Sedang Dikirim", "total_payment": 110000,
        })
        db.upsert({
            "resi": "SPX_G2", "courier": "SPX", "order_sn": "SN_G2", "buyer_username": "buyer_2",
            "recipient_name": "R****a", "recipient_phone": "******88", "city": "KOTA SEMARANG",
            "order_status": "Selesai", "total_payment": 125000,
        })
        db.upsert({
            "resi": "SPX_G3", "courier": "SPX", "order_sn": "SN_G3", "buyer_username": "buyer_3",
            "recipient_name": "R****a", "recipient_phone": "******88", "city": "KOTA SEMARANG",
            "order_status": "Batal", "cancel_by": "system",
        })
        db.upsert({
            "resi": "SPX_SOLO", "courier": "SPX", "order_sn": "SN_SOLO", "buyer_username": "solo",
            "recipient_name": "Z****n", "recipient_phone": "******10", "city": "KOTA SOLO",
            "order_status": "Sedang Dikirim",
        })
        db.close()

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()
        app.processEvents()

        # Verify hit-rect helper returns non-empty rect for duplicate rows & empty for solo row
        cell = QRect(0, 0, 166, 60)
        dup_rect = mw_mod.StatusPillDelegate.dup_badge_rect(cell, {"_dup_count": 3}, ST_TRANSIT, win.table.font())
        solo_rect = mw_mod.StatusPillDelegate.dup_badge_rect(cell, {"_dup_count": 0}, ST_TRANSIT, win.table.font())
        assert not dup_rect.isEmpty() and cell.contains(dup_rect)
        assert solo_rect.isEmpty()

        # Clicking badge opens popover listing all 3x duplicates
        win._on_duplicate_badge_clicked("SPX_G1", QPoint(300, 300))
        app.processEvents()
        assert win._dup_popover.isVisible()
        assert win._dup_popover._lbl_title.text() == "Duplikat Penerima · 3x"
        assert win._dup_popover._list_lay.count() == 3

        # Clicking an order inside popover selects & focuses it cleanly
        win._dup_popover._on_item_clicked("SPX_G2")
        app.processEvents()
        assert not win._dup_popover.isVisible()
        assert [r["resi"] for r in win.selected_rows()] == ["SPX_G2"]

        # Clicking "Filter di tabel" filters main table to those 3 duplicates even from Berjalan view
        win._on_nav_clicked("berjalan", "")
        app.processEvents()
        win._on_duplicate_badge_clicked("SPX_G1", QPoint(300, 300))
        app.processEvents()
        win._dup_popover._on_filter_clicked()
        app.processEvents()
        assert win.proxy.rowCount() == 3
        assert win._filter_bar.isVisible()

        # Clearing dup group filter restores all 4 rows
        win._clear_dup_group_filter()
        app.processEvents()
        assert win.proxy.rowCount() == 4
        assert win._filter_bar.isHidden()

        win.close()
        app.processEvents()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_order_date_parsing_import_backfill_and_presets():
    from datetime import date, timedelta
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.inspector import InspectorPanel
    from resitrack.models import (
        format_date_short,
        infer_date_from_order_sn,
        parse_date_str,
        resolve_date_range,
        row_order_date,
    )

    assert parse_date_str("2026-11-26 14:30:05") == "2026-11-26 14:30"
    assert parse_date_str("26/11/2026") == "2026-11-26"
    assert parse_date_str("N") == "" and parse_date_str("") == ""
    assert infer_date_from_order_sn("261127ABC12345") == "2026-11-27"
    assert infer_date_from_order_sn("251231XYZ999") == "2025-12-31"
    assert infer_date_from_order_sn("999999ABC12345") == ""
    assert infer_date_from_order_sn("SHORT") == ""

    assert row_order_date({"order_date": "2026-11-20 08:15", "order_sn": "261127ABC12345"}) == date(2026, 11, 20)
    assert row_order_date({"order_date": "", "order_sn": "261125ABC12345", "created_at": "2026-11-27"}) == date(2026, 11, 25)
    assert format_date_short(date(2026, 11, 27)) == "27 Nov 2026"

    ref = date(2026, 11, 27)  # Friday
    assert resolve_date_range("today", today=ref) == (date(2026, 11, 27), date(2026, 11, 27))
    assert resolve_date_range("yesterday", today=ref) == (date(2026, 11, 26), date(2026, 11, 26))
    assert resolve_date_range("this_week", today=ref) == (date(2026, 11, 23), date(2026, 11, 27))
    assert resolve_date_range("last_7d", today=ref) == (date(2026, 11, 21), date(2026, 11, 27))
    assert resolve_date_range("this_month", today=ref) == (date(2026, 11, 1), date(2026, 11, 27))
    assert resolve_date_range("last_month", today=ref) == (date(2026, 10, 1), date(2026, 10, 31))
    assert resolve_date_range("custom", date(2026, 11, 27), date(2026, 11, 10), today=ref) == (date(2026, 11, 10), date(2026, 11, 27))

    # CSV import parses Waktu Pesanan Dibuat -> order_date
    p = os.path.join(tempfile.mkdtemp(), "dates.csv")
    with open(p, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["No. Pesanan", "Status Pesanan", "No. Resi", "Waktu Pesanan Dibuat", "Username (Pembeli)"])
        w.writerow(["261120TEST001", "Sedang Dikirim", "SPXID06999000111A", "2026-11-20 09:42", "buyer_dt"])
    recs, _ = importer.parse_file(p)
    assert recs[0]["order_date"] == "2026-11-20 09:42"

    # DB._migrate backfills order_date from order_sn YYMMDD for legacy rows
    tmp_db = os.path.join(tempfile.mkdtemp(), "date_backfill.db")
    db = DB(tmp_db)
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, status, order_status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        ("SPX_BF_1", "SPX", "261018VUMMDDDD", ST_TRANSIT, "Sedang Dikirim", "2026-11-27 10:00"),
    )
    db.conn.commit()
    db._migrate()
    bf = dict(db.get("SPX_BF_1"))
    assert bf["order_date"] == "2026-10-18"
    db.upsert(recs[0])
    row_imp = dict(db.get("SPXID06999000111A"))
    assert row_imp["order_date"] == "2026-11-20 09:42"

    _app = QApplication.instance() or QApplication([])
    insp = InspectorPanel()
    insp.set_rows([row_imp])
    assert insp._lbl_order_date.text() == "20 Nov 2026, 09:42"
    insp.close()
    db.close()


def test_simultaneous_include_exclude_and_date_filter_ui():
    from datetime import date, timedelta
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import (
        CAT_FINISHED,
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        ST_COMPLETED,
    )

    today = date.today()
    yesterday = today - timedelta(days=1)
    week_start = today - timedelta(days=today.weekday())
    last_month_day = today.replace(day=1) - timedelta(days=2)

    tmp = Path(tempfile.mkdtemp())
    db_path = tmp / "dual_date.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mw_mod.load_settings = lambda: dict(cfg.DEFAULTS)
        mw_mod.save_settings = lambda s: None

        db = db_mod.DB(db_path)
        db.upsert({
            "resi": "SPX_TODAY_COD_DONE", "courier": "SPX", "order_sn": "SN1", "buyer_username": "b1",
            "order_status": "Selesai", "payment_method": "COD (Bayar di Tempat)",
            "order_date": today.strftime("%Y-%m-%d 10:00"),
        })
        db.upsert({
            "resi": "SPX_YEST_QRIS_DONE", "courier": "SPX", "order_sn": "SN2", "buyer_username": "b2",
            "order_status": "Selesai", "payment_method": "QRIS",
            "order_date": yesterday.strftime("%Y-%m-%d 11:00"),
        })
        db.upsert({
            "resi": "JNE_WK_COD_DONE", "courier": "JNE", "order_sn": "SN3", "buyer_username": "b3",
            "order_status": "Selesai", "payment_method": "COD (Bayar di Tempat)",
            "order_date": week_start.strftime("%Y-%m-%d 09:00"),
        })
        db.upsert({
            "resi": "SPX_LM_CANC_SYS", "courier": "SPX", "order_sn": "SN4", "buyer_username": "b4",
            "order_status": "Batal", "cancel_by": "system", "payment_method": "COD (Bayar di Tempat)",
            "order_date": last_month_day.strftime("%Y-%m-%d 15:00"),
        })
        db.upsert({
            "resi": "SPX_TODAY_CANC_BUY", "courier": "SPX", "order_sn": "SN5", "buyer_username": "b5",
            "order_status": "Batal", "cancel_by": "buyer", "payment_method": "COD (Bayar di Tempat)",
            "order_date": today.strftime("%Y-%m-%d 08:00"),
        })
        db.close()

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.show()
        app.processEvents()

        # 1. Verify minimalist compact size, toggle close on Filter click, and tri-state cycling
        import time as _time
        pop = win._filter_popover
        assert pop.width() <= 360 and pop.sizeHint().height() <= 400
        assert pop._tabs_stack.count() == 3

        assert not pop.isVisible()
        win._open_filter_popover()
        app.processEvents()
        assert pop.isVisible()
        # Clicking Filter while open closes it
        win._open_filter_popover()
        app.processEvents()
        assert not pop.isVisible()
        # Simulate Qt.Popup auto-dismiss when clicking the Filter button -> must stay closed on release
        pop.show()
        pop.hide()
        pop._closed_by_anchor = True
        pop._closed_at = _time.monotonic()
        win._open_filter_popover()
        app.processEvents()
        assert not pop.isVisible()
        # Next click opens it normally again
        win._open_filter_popover()
        app.processEvents()
        assert pop.isVisible()
        pop.hide()

        spx_chip = pop._courier_checks["SPX"]
        assert spx_chip.filter_mode == ""
        spx_chip.click()
        assert spx_chip.filter_mode == "include" and spx_chip.text() == "✓ SPX"
        spx_chip.click()
        assert spx_chip.filter_mode == "exclude" and spx_chip.text() == "✕ SPX"
        spx_chip.click()
        assert spx_chip.filter_mode == "" and spx_chip.text() == "SPX"

        # 2. Simultaneous ✓ Tampilkan (Kategori=Selesai, Kurir=SPX) + ✕ Kecualikan (Canceled, QRIS)
        pop._set_tab(2)  # Lainnya
        pop._lc_checks[CAT_FINISHED].click()       # 1x -> include
        pop._courier_checks["SPX"].click()         # 1x -> include
        pop._pay_checks["QRIS"].click()            # 1x -> include
        pop._pay_checks["QRIS"].click()            # 2x -> exclude
        pop._set_tab(0)  # Status
        pop._btn_no_canc.setChecked(True)
        pop.apply_no_canceled_preset()
        app.processEvents()

        # Include Selesai + Include SPX + Exclude Canceled + Exclude QRIS -> ONLY SPX_TODAY_COD_DONE
        assert win.proxy.rowCount() == 1
        assert win.proxy.index(0, 0).data(mw_mod.Qt.UserRole) == "SPX_TODAY_COD_DONE"
        assert pop._tab_status.text() == "Status · 2"
        assert pop._tab_other.text() == "Lainnya · 3"

        # 3. Removing ONLY exclude payment (QRIS) keeps Include (Selesai + SPX) and Exclude Canceled active -> 2 rows!
        pop.clear_group("payments_exc")
        app.processEvents()
        assert win.proxy.rowCount() == 2
        vis_resis = {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())}
        assert vis_resis == {"SPX_TODAY_COD_DONE", "SPX_YEST_QRIS_DONE"}

        # 4. Date presets via Tanggal tab: Reset all -> Hari Ini (Today) -> 2 orders
        pop.reset_all()
        pop._set_tab(1)
        pop._set_date_preset("today")
        app.processEvents()
        assert pop._tab_date.text() == "Tanggal · 1"
        assert win.proxy.rowCount() == 2
        assert {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(2)} == {"SPX_TODAY_COD_DONE", "SPX_TODAY_CANC_BUY"}

        # Bulan Lalu (Last Month) — handles week_start/yesterday crossing month boundary
        pop._set_date_preset("last_month")
        app.processEvents()
        expected_lm = {"SPX_LM_CANC_SYS"}
        if week_start.month == last_month_day.month and week_start.year == last_month_day.year:
            expected_lm.add("JNE_WK_COD_DONE")
        if yesterday.month == last_month_day.month and yesterday.year == last_month_day.year:
            expected_lm.add("SPX_YEST_QRIS_DONE")
        got_lm = {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())}
        assert got_lm == expected_lm

        # Custom date range [yesterday .. today] -> 3 orders (2 today + 1 yesterday)
        pop._set_date_preset("custom")
        assert not pop._date_range_row.isHidden()
        pop._dt_from.setDate(QDate(yesterday.year, yesterday.month, yesterday.day))
        pop._dt_to.setDate(QDate(today.year, today.month, today.day))
        app.processEvents()
        expected_custom = {"SPX_TODAY_COD_DONE", "SPX_YEST_QRIS_DONE", "SPX_TODAY_CANC_BUY"}
        if week_start == yesterday or week_start == today:
            expected_custom.add("JNE_WK_COD_DONE")
        got_custom = {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())}
        assert got_custom == expected_custom

        # Clearing date restores all 5 rows
        pop.clear_group("date")
        app.processEvents()
        assert win.proxy.rowCount() == 5

        win.close()
        app.processEvents()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_shopee_realtime_incremental_sync_and_last_updated_label():
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.dialogs import SettingsDialog
    from resitrack.workers import ShopeeSyncWorker

    # 1. DB status rank must allow SHIPPED -> TO_CONFIRM_RECEIVE -> COMPLETED
    tmp = Path(tempfile.mkdtemp())
    db = db_mod.DB(tmp / "rt_sync.db")
    assert db.upsert({"resi": "SPX_RT_1", "courier": "SPX", "order_sn": "SN_RT_1", "order_status": "SHIPPED"}) == "new"
    assert db.upsert({"resi": "SPX_RT_1", "courier": "SPX", "order_sn": "SN_RT_1", "order_status": "TO_CONFIRM_RECEIVE"}) == "updated"
    assert db.get("SPX_RT_1")["order_status"] == "TO_CONFIRM_RECEIVE"
    assert db.upsert({"resi": "SPX_RT_1", "courier": "SPX", "order_sn": "SN_RT_1", "order_status": "COMPLETED"}) == "updated"
    assert db.get("SPX_RT_1")["status"] == ST_COMPLETED

    # 2. ShopeeClient incremental update_time order_list & short-circuit empty sync
    c = ShopeeClient({"shopee_partner_id": "1", "shopee_partner_key": "k", "shopee_refresh_token": "r", "shopee_shop_id": "2"})
    calls = []

    def fake_get(path, params, _retry=True):
        calls.append((path, dict(params)))
        if path == "/api/v2/order/get_order_list":
            return {"order_list": [], "more": False}
        raise AssertionError(f"Unexpected API call {path}")

    with mock.patch.object(c, "get", side_effect=fake_get):
        import time as _t
        recent_ts = int(_t.time()) - 3600
        recs = c.sync(days=1, since_ts=recent_ts, time_range_field="update_time")
    assert recs == []
    assert len(calls) == 1
    assert calls[0][1]["time_range_field"] == "update_time"
    assert calls[0][1]["time_from"] == recent_ts

    # 3. ShopeeSyncWorker emits sync_completed with new/updated counts & changed_resis
    with mock.patch.object(c, "sync", return_value=[
        {"resi": "SPX_NEW_1", "courier": "SPX", "order_sn": "SN_NEW_1", "order_status": "SHIPPED", "buyer_username": "b_new"}
    ]):
        w = ShopeeSyncWorker(db, c, days=1, since_ts=1795000000, time_range_field="update_time")
        got_sync = []
        w.signals.sync_completed.connect(lambda n, u, rs: got_sync.append((n, u, list(rs))))
        w.run()
    assert got_sync == [(1, 0, ["SPX_NEW_1"])]
    assert db.get("SPX_NEW_1") is not None
    db.close()

    # 4. MainWindow realtime timer, _lbl_last_sync header visibility & non-overlap, SettingsDialog controls
    db_path = tmp / "mw_rt.db"
    old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
    old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
    try:
        cfg.DB_PATH = db_path
        cfg.SETTINGS_PATH = tmp / "settings.json"
        mock_settings = dict(
            cfg.DEFAULTS,
            shopee_partner_id="2056203",
            shopee_partner_key="secret",
            shopee_refresh_token="ref",
            shopee_shop_id="1584195830",
            shopee_auto_sync_enabled=True,
            shopee_auto_sync_minutes=2,
        )
        mw_mod.load_settings = lambda: dict(mock_settings)
        mw_mod.save_settings = lambda s: mock_settings.update(s)

        app = QApplication.instance() or QApplication([])
        win = mw_mod.MainWindow(auto_sync=False)
        win.resize(1160, 720)
        win.show()
        app.processEvents()

        # Simulate enabled auto-sync timer & recorded last sync
        win._auto_sync_enabled = True
        win._apply_timer()
        assert win._shopee_sync_timer.isActive()
        assert win._shopee_sync_timer.interval() == 120000
        win._record_last_sync(shopee_synced=True)
        app.processEvents()

        assert win._lbl_last_sync.isVisible()
        assert win._lbl_last_sync.text().startswith("Diperbarui ")
        assert win._lbl_last_sync.geometry().right() < win.btn_import.geometry().left()
        assert mock_settings["shopee_last_sync_at"]
        assert mock_settings["shopee_last_sync_ts"] > 0

        sd = SettingsDialog(win.settings, lambda s: win._shopee(s), win)
        sd.show()
        app.processEvents()
        assert sd.shopee_auto_sync.isChecked()
        assert sd.shopee_sync_interval.value() == 2
        assert sd.shopee_sync_interval.height() >= 34
        sd.close()

        win._auto_sync_enabled = False
        win._shopee_sync_timer.stop()
        win.close()
        app.processEvents()
    finally:
        cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
        mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_shopee_pii_mask_no_fake_duplicates_and_escrow_enrichment():
    import json
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.inspector import InspectorPanel
    from resitrack.models import (
        compute_duplicate_groups,
        duplicate_resi_map,
        is_masked_blank,
        payment_details_dict,
        recipient_dup_key,
    )

    # 1. Purely masked PII ('****') must never group as duplicates, while partial Excel PII works
    for v in ("", "-", "****", "******", "****, ****"):
        assert is_masked_blank(v), f"Expected masked blank for {v!r}"
    for v in ("J******r", "******50", "S******t", "KAB. BERAU"):
        assert not is_masked_blank(v), f"Expected partial PII for {v!r}"

    api_rows = [
        {"resi": "R_API_1", "recipient_name": "****", "recipient_phone": "****", "city": "****"},
        {"resi": "R_API_2", "recipient_name": "****", "recipient_phone": "****", "city": "****"},
        {"resi": "R_API_3", "recipient_name": "", "recipient_phone": "", "city": ""},
    ]
    assert compute_duplicate_groups(api_rows) == {}
    assert duplicate_resi_map(api_rows) == {}
    assert recipient_dup_key(api_rows[0]) == ""

    xls_rows = [
        {"resi": "R_X1", "recipient_name": "S******t", "recipient_phone": "******51", "city": "KAB. BERAU"},
        {"resi": "R_X2", "recipient_name": "S******t", "recipient_phone": "******51", "city": "KAB. BERAU"},
    ]
    assert set(duplicate_resi_map(xls_rows).keys()) == {"R_X1", "R_X2"}

    # 2. DB._migrate scrubs existing '****' and upsert preserves Excel partial PII against '****' overwrites
    db = DB(os.path.join(tempfile.mkdtemp(), "pii_scrub.db"))
    db.conn.execute(
        "INSERT INTO shipments (resi, courier, order_sn, buyer_username, recipient_name, recipient_phone, city, order_source, order_status, status) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("SPX_MASK_1", "SPX", "SN_M1", "balqis.humaira", "****", "****", "****", "shopee_api", "SHIPPED", ST_TRANSIT),
    )
    db.conn.commit()
    db._migrate()
    r_m = dict(db.get("SPX_MASK_1"))
    assert r_m["recipient_name"] == "" and r_m["recipient_phone"] == "" and r_m["city"] == ""

    # Excel partial import enriches Shopee API row cleanly
    assert db.upsert({
        "resi": "SPX_MASK_1", "order_sn": "SN_M1", "recipient_name": "B****a",
        "recipient_phone": "******11", "city": "KAB. BULUNGAN",
        "payment_details_json": json.dumps({"product_subtotal": 124000, "shipping_est": 52700}),
    }) == "updated"
    # Later Shopee API sync with '****' MUST NOT overwrite Excel partial PII, while merging escrow JSON!
    db.upsert({
        "resi": "SPX_MASK_1", "order_sn": "SN_M1", "order_source": "shopee_api",
        "recipient_name": "****", "recipient_phone": "****", "city": "****",
        "payment_details_json": json.dumps({"seller_voucher": 7000, "seller_fees": 10318, "escrow_amount": 106682}),
    })
    r_after = dict(db.get("SPX_MASK_1"))
    assert r_after["recipient_name"] == "B****a"
    assert r_after["recipient_phone"] == "******11"
    assert r_after["city"] == "KAB. BULUNGAN"
    pd_merged = payment_details_dict(r_after)
    assert pd_merged["product_subtotal"] == 124000
    assert pd_merged["escrow_amount"] == 106682
    assert pd_merged["seller_fees"] == 10318

    # 3. ShopeeClient.sync pulls escrow_detail + message_to_seller and scrubs '****'
    c = ShopeeClient({"shopee_partner_id": "1", "shopee_partner_key": "k", "shopee_refresh_token": "r", "shopee_shop_id": "2"})
    escrow_payload = {
        "buyer_payment_info": {
            "buyer_total_amount": 119200,
            "merchant_subtotal": 124000,
            "buyer_service_fee": 1000,
            "seller_voucher": -7000,
            "shipping_fee": 0,
        },
        "order_income": {
            "commission_fee": 6143,
            "service_fee": 2340,
            "seller_order_processing_fee": 1250,
            "withholding_tax": 585,
            "shopee_shipping_rebate": 52700,
            "escrow_amount_after_adjustment": 106682,
        },
    }
    with mock.patch.object(c, "order_list", return_value=["SN_ESC_1"]), \
         mock.patch.object(c, "order_details", return_value=[{
             "order_sn": "SN_ESC_1",
             "order_status": "SHIPPED",
             "cod": True,
             "payment_method": "Cash on Delivery",
             "total_amount": 119200,
             "actual_shipping_fee": 52700,
             "buyer_username": "balqis.humaira",
             "message_to_seller": "Tolong bungkus rapi",
             "recipient_address": {"name": "****", "phone": "****", "city": "****", "state": "****"},
             "shipping_carrier": "SPX",
             "package_list": [{}],
             "item_list": [{"item_name": "Sarung", "model_name": "Hitam", "model_quantity_purchased": 1, "model_discounted_price": 124000}],
         }]), \
         mock.patch.object(c, "tracking_number", return_value="SPXID_ESC_1"), \
         mock.patch.object(c, "escrow_detail", return_value=escrow_payload):
        synced = c.sync(7)
    assert len(synced) == 1
    rec = synced[0]
    assert rec["recipient_name"] == "" and rec["recipient_phone"] == "" and rec["city"] == ""
    assert rec["note"] == "Tolong bungkus rapi"
    pd_s = payment_details_dict(rec)
    assert pd_s["seller_voucher"] == 7000
    assert pd_s["service_fee"] == 1000
    assert pd_s["shipping_discount"] == 52700
    assert pd_s["seller_fees"] == 10318
    assert pd_s["escrow_amount"] == 106682

    _app = QApplication.instance() or QApplication([])
    insp = InspectorPanel()
    insp.set_rows([rec])
    assert insp._lbl_recipient.text().startswith("Disensor Shopee API")
    assert insp._lbl_city.text() == "Disensor Shopee API"
    # Verify Dana Cair Penjual appears inside payment grid
    pay_texts = [
        insp._pay_grid.itemAt(i).widget().text()
        for i in range(insp._pay_grid.count())
        if insp._pay_grid.itemAt(i) and insp._pay_grid.itemAt(i).widget()
    ]
    assert "Dana Cair Penjual" in pay_texts and "Rp106.682" in pay_texts
    insp.close()
    db.close()


def test_recipient_subtext_under_buyer_and_pii_upgrade():
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.inspector import InspectorPanel
    from resitrack.main_window import BuyerCellDelegate

    assert BuyerCellDelegate.sub_text({
        "order_sn": "2611245NTCVVA1",
        "recipient_name": "M******o",
        "recipient_phone": "******73",
    }) == ("M******o (******73)", True)
    assert BuyerCellDelegate.sub_text({
        "order_sn": "2611245NTCVVA2",
        "recipient_name": "Budi",
        "recipient_phone": "08123456789",
    }) == ("Budi (08123456789)", True)
    assert BuyerCellDelegate.sub_text({
        "order_sn": "2611245NTCVVA3",
        "recipient_name": "****",
        "recipient_phone": "****",
    }) == ("2611245NTCVVA3", False)
    assert BuyerCellDelegate.sub_text({
        "order_sn": "2611245NTCVVA4",
        "recipient_name": "",
        "recipient_phone": "",
    }) == ("2611245NTCVVA4", False)

    _app = QApplication.instance() or QApplication([])
    insp = InspectorPanel()
    insp.set_rows([{
        "resi": "SPX123",
        "courier": "SPX",
        "order_sn": "2611245NTCVVA1",
        "buyer_username": "naanndaaaa",
        "recipient_name": "M******o",
        "recipient_phone": "******73",
        "city": "KOTA CIREBON",
        "order_source": "csv",
        "order_status": "Dikirim",
    }])
    assert insp._lbl_buyer_sub.text() == "M******o (******73)"
    insp.set_rows([{
        "resi": "SPX124",
        "courier": "SPX",
        "order_sn": "2611245NTCVVA3",
        "buyer_username": "abqa.abqa",
        "recipient_name": "****",
        "recipient_phone": "****",
        "city": "****",
        "order_source": "shopee_api",
        "order_status": "SHIPPED",
    }])
    assert insp._lbl_buyer_sub.text() == "Pembeli Shopee"
    insp.close()

    with tempfile.TemporaryDirectory() as td:
        db = DB(Path(td) / "test.db")
        try:
            # 1. Start with partial Excel row
            db.upsert({
                "resi": "SPXUPG01",
                "courier": "SPX",
                "order_sn": "261124UPG01",
                "buyer_username": "naanndaaaa",
                "recipient_name": "M******o",
                "recipient_phone": "******73",
                "city": "KOTA CIREBON*",
                "order_source": "csv",
                "order_status": "Perlu Dikirim",
            })
            # 2. API sync with "****" must preserve Excel partials
            db.upsert({
                "resi": "SPXUPG01",
                "courier": "SPX",
                "order_sn": "261124UPG01",
                "buyer_username": "naanndaaaa",
                "recipient_name": "****",
                "recipient_phone": "****",
                "city": "****",
                "order_source": "shopee_api",
                "order_status": "SHIPPED",
            })
            r = db.get("SPXUPG01")
            assert r["recipient_name"] == "M******o"
            assert r["recipient_phone"] == "******73"
            assert r["city"] == "KOTA CIREBON*"

            # 3. API sync after PII is enabled upgrades partials to full unmasked PII
            db.upsert({
                "resi": "SPXUPG01",
                "courier": "SPX",
                "order_sn": "261124UPG01",
                "buyer_username": "naanndaaaa",
                "recipient_name": "Mulyono",
                "recipient_phone": "0812345673",
                "city": "KOTA CIREBON, JAWA BARAT",
                "order_source": "shopee_api",
                "order_status": "SHIPPED",
            })
            r = db.get("SPXUPG01")
            assert r["recipient_name"] == "Mulyono"
            assert r["recipient_phone"] == "0812345673"
            assert r["city"] == "KOTA CIREBON, JAWA BARAT"

            # 4. Subsequent Excel re-import with partials must NOT downgrade full unmasked PII
            db.upsert({
                "resi": "SPXUPG01",
                "courier": "SPX",
                "order_sn": "261124UPG01",
                "buyer_username": "naanndaaaa",
                "recipient_name": "M******o",
                "recipient_phone": "******73",
                "city": "KOTA CIREBON*",
                "order_source": "csv",
                "order_status": "Perlu Dikirim",
            })
            r = db.get("SPXUPG01")
            assert r["recipient_name"] == "Mulyono"
            assert r["recipient_phone"] == "0812345673"
            assert r["city"] == "KOTA CIREBON, JAWA BARAT"
        finally:
            db.close()


def test_shopee_sync_date_range_dialog_and_chunking():
    from datetime import date, datetime
    from unittest import mock
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication
    from resitrack.db import DB
    from resitrack.dialogs import ShopeeSyncDialog
    from resitrack.shopee_api import ShopeeClient
    from resitrack.workers import ShopeeSyncWorker

    _app = QApplication.instance() or QApplication([])
    dlg = ShopeeSyncDialog()
    today = date.today()

    # Default preset is last_15d -> (today - 14 days, today)
    d1, d2 = dlg.date_range()
    assert (d2 - d1).days + 1 == 15
    assert d2 == today

    # Named presets work cleanly on a fixed reference day
    ref = date(2026, 11, 27)
    dlg.apply_preset("today", today=ref)
    assert dlg.date_range() == (date(2026, 11, 27), date(2026, 11, 27))
    assert "1 hari" in dlg._lbl_summary.text()

    dlg.apply_preset("yesterday", today=ref)
    assert dlg.date_range() == (date(2026, 11, 26), date(2026, 11, 26))

    dlg.apply_preset("last_7d", today=ref)
    assert dlg.date_range() == (date(2026, 11, 21), date(2026, 11, 27))

    dlg.apply_preset("this_month", today=ref)
    assert dlg.date_range() == (date(2026, 11, 1), date(2026, 11, 27))

    dlg.apply_preset("last_month", today=ref)
    assert dlg.date_range() == (date(2026, 10, 1), date(2026, 10, 31))

    # Reversed custom date inputs normalize automatically and yield exact 00:00:00..23:59:59 timestamps
    dlg.dt_from.setDate(QDate(2026, 10, 20))
    dlg.dt_to.setDate(QDate(2026, 10, 10))
    assert dlg.date_range() == (date(2026, 10, 10), date(2026, 10, 20))
    assert dlg._active_preset == ""
    ts1, ts2 = dlg.timestamp_range()
    assert ts1 == int(datetime(2026, 10, 10, 0, 0, 0).timestamp())
    assert ts2 == int(datetime(2026, 10, 20, 23, 59, 59).timestamp())
    dlg.close()

    # ShopeeClient.order_list chunks a 31-day historical window strictly within [since_ts, until_ts]
    c = ShopeeClient({
        "shopee_partner_id": "123",
        "shopee_partner_key": "secret",
        "shopee_shop_id": "99",
        "shopee_refresh_token": "tok",
    })
    hist_start = int(datetime(2026, 10, 1, 0, 0, 0).timestamp())
    hist_end = int(datetime(2026, 10, 31, 23, 59, 59).timestamp())
    windows: list[tuple[int, int]] = []

    def fake_get(path, params):
        if path == "/api/v2/order/get_order_list":
            windows.append((params["time_from"], params["time_to"]))
            return {"order_list": [{"order_sn": f"SN_{len(windows)}", "order_status": "SHIPPED"}], "more": False}
        return {}

    with mock.patch("time.time", return_value=hist_end + 86400 * 10), mock.patch.object(c, "get", side_effect=fake_get):
        sns = c.order_list(since_ts=hist_start, until_ts=hist_end, time_range_field="create_time")
    assert len(windows) == 3  # 31 days in <=15-day windows: 15d + 15d + ~1d
    assert windows[0][0] == hist_start
    assert windows[-1][1] == hist_end
    for wf, wt in windows:
        assert wt - wf < 15 * 86400
    assert sns == ["SN_1", "SN_2", "SN_3"]

    # Future until_ts clamps cleanly to `now`
    fake_now = 1795700000
    future_windows: list[tuple[int, int]] = []

    def fake_get_future(path, params):
        future_windows.append((params["time_from"], params["time_to"]))
        return {"order_list": [], "more": False}

    with mock.patch("time.time", return_value=fake_now), mock.patch.object(c, "get", side_effect=fake_get_future):
        c.order_list(since_ts=fake_now - 3600, until_ts=fake_now + 50000)
    assert future_windows == [(fake_now - 3600, fake_now)]

    # ShopeeSyncWorker forwards both since_ts and until_ts to client.sync()
    with tempfile.TemporaryDirectory() as td:
        db = DB(Path(td) / "sync_worker.db")
        try:
            mock_client = mock.MagicMock()
            mock_client.sync.return_value = []
            w = ShopeeSyncWorker(
                db, mock_client, days=11, since_ts=hist_start, until_ts=hist_end, time_range_field="create_time"
            )
            w.run()
            mock_client.sync.assert_called_once()
            _, kwargs = mock_client.sync.call_args
            assert kwargs["since_ts"] == hist_start
            assert kwargs["until_ts"] == hist_end
            assert kwargs["time_range_field"] == "create_time"
        finally:
            db.close()


def test_db_cross_source_dedup_merge_and_multi_file_import():
    import json
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import payment_details_dict

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db = db_mod.DB(tmp / "dedup_merge.db")
        try:
            # 1. Case/whitespace normalization prevents duplicates
            assert db.upsert({
                "resi": "SPXID123",
                "courier": "SPX",
                "order_sn": "SN_DUP_1",
                "buyer_username": "syukrinnah",
                "order_source": "shopee_api",
                "order_status": "SHIPPED",
            }) == "new"
            assert db.upsert({
                "resi": "spxid-123 ",
                "courier": "SPX",
                "order_sn": " sn_dup_1 ",
                "buyer_username": "syukrinnah",
                "recipient_name": "M******n",
                "recipient_phone": "******70",
                "order_source": "csv",
                "order_status": "Sedang Dikirim",
            }) == "updated"
            rows_all = db.all(True)
            assert len(rows_all) == 1
            assert rows_all[0]["resi"] == "SPXID123"
            assert rows_all[0]["order_sn"] == "SN_DUP_1"
            assert rows_all[0]["recipient_name"] == "M******n"
            assert rows_all[0]["recipient_phone"] == "******70"

            # 2. Cross-row collision: Row A (ORDER-SN_COL_1 with escrow) + Row B (SPXCOL1 without order_sn with tracking)
            assert db.upsert({
                "resi": "ORDER-SN_COL_1",
                "courier": "SPX",
                "order_sn": "SN_COL_1",
                "buyer_username": "faras61",
                "order_source": "shopee_api",
                "order_status": "SHIPPED",
                "payment_details_json": json.dumps({"escrow_amount": 178636, "seller_fees": 16364}),
            }) == "new"
            assert db.upsert({
                "resi": "SPXCOL1",
                "courier": "SPX",
                "order_sn": "",
                "order_source": "manual",
            }) == "new"
            db.conn.execute(
                "UPDATE shipments SET last_event=?, last_event_time=?, tracking_source=?, events_json=?, last_checked=? WHERE resi=?",
                (
                    "Paket tiba di hub",
                    "2026-11-27 11:00",
                    "Shopee Open API",
                    json.dumps([{"time": "2026-11-27 11:00", "description": "Paket tiba di hub", "location": ""}]),
                    "2026-11-27 11:05",
                    "SPXCOL1",
                ),
            )
            db.conn.commit()
            assert len(db.conn.execute("SELECT * FROM shipments WHERE order_sn='SN_COL_1' OR resi='SPXCOL1'").fetchall()) == 2

            # Upsert linking SPXCOL1 + SN_COL_1 merges BOTH rows cleanly into 1 row
            assert db.upsert({
                "resi": "SPXCOL1",
                "courier": "SPX",
                "order_sn": "SN_COL_1",
                "buyer_username": "faras61",
                "recipient_name": "K**i",
                "recipient_phone": "******07",
                "order_source": "csv",
                "order_status": "Sedang Dikirim",
            }) == "updated"
            col_rows = db.conn.execute("SELECT * FROM shipments WHERE order_sn='SN_COL_1' OR resi='SPXCOL1'").fetchall()
            assert len(col_rows) == 1
            merged = dict(col_rows[0])
            assert merged["resi"] == "SPXCOL1"
            assert merged["order_sn"] == "SN_COL_1"
            assert merged["recipient_name"] == "K**i"
            assert merged["recipient_phone"] == "******07"
            assert merged["last_event"] == "Paket tiba di hub"
            assert merged["last_checked"] == "2026-11-27 11:05"
            assert payment_details_dict(merged)["escrow_amount"] == 178636
        finally:
            db.close()

        # 3. MainWindow._import_paths handles multiple files in one batch without duplicating
        db_path = tmp / "mw_multi.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": true}', encoding="utf-8")
        csv1 = tmp / "batch1.csv"
        csv2 = tmp / "batch2.csv"
        csv1.write_text(
            "No. Resi,Opsi Pengiriman,No. Pesanan,Username (Pembeli),Nama Penerima,No. Telepon,Status Pesanan\n"
            "SPXMUL1,SPX Express,261127MUL01,syukrinnah,M******n,******70,Sedang Dikirim\n"
            "SPXMUL2,SPX Express,261127MUL02,faras61,K**i,******07,Sedang Dikirim\n",
            encoding="utf-8-sig",
        )
        csv2.write_text(
            "No. Resi,Opsi Pengiriman,No. Pesanan,Username (Pembeli),Nama Penerima,No. Telepon,Status Pesanan\n"
            "SPXMUL2,SPX Express,261127MUL02,faras61,K**i,******07,Selesai\n"
            "SPXMUL3,SPX Express,261127MUL03,yulianasihab,A******q,******15,Sedang Dikirim\n",
            encoding="utf-8-sig",
        )

        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0)
            mw_mod.save_settings = lambda s: None

            db_mw = db_mod.DB(db_path)
            # Pre-seed SPXMUL3 as a Shopee API order missing recipient info
            db_mw.upsert({
                "resi": "SPXMUL3",
                "courier": "SPX",
                "order_sn": "261127MUL03",
                "buyer_username": "yulianasihab",
                "order_source": "shopee_api",
                "order_status": "SHIPPED",
            })
            db_mw.close()

            _app = QApplication.instance() or QApplication([])
            win = mw_mod.MainWindow(auto_sync=False)
            win.track_rows = lambda *a, **kw: None
            try:
                win._import_paths([str(csv1), str(csv2)])
                all_rows = [dict(r) for r in win.db.all(True)]
                assert len(all_rows) == 3
                assert win.model.rowCount() == 3
                by_sn = {r["order_sn"]: r for r in all_rows}
                assert by_sn["261127MUL01"]["recipient_name"] == "M******n"
                assert by_sn["261127MUL02"]["order_status"] == "Selesai"
                assert by_sn["261127MUL03"]["recipient_name"] == "A******q"
                assert by_sn["261127MUL03"]["recipient_phone"] == "******15"
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_rejected_redelivery_vs_delivered_vs_returning_to_seller():
    import json as _json
    from resitrack.db import DB
    from resitrack.models import CAT_FINISHED, classify, row_lifecycle
    from resitrack.shopee_api import ShopeeClient

    # 1. Rejected on attempt #1 but scheduled for redelivery -> ST_OUT ("Sedang Diantar")
    rej_redeliv = [
        TrackEvent("2026-11-27 09:02", "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikirim ulang.", "Arso Hub"),
        TrackEvent("2026-11-27 08:11", "Pesanan dalam proses pengantaran.", "Arso Hub"),
    ]
    assert classify(rej_redeliv[0].description) == ST_OUT
    assert resolve_overall_status("Sedang Dikirim", "GAGAL", rej_redeliv) == ST_OUT
    assert resolve_overall_status("Sedang Dikirim", ST_RTS_REJECTED, rej_redeliv) == ST_OUT

    # Verify track_spx & ShopeeClient.tracking_info classify redelivery after rejection as ST_OUT
    spx_payload = {"retcode": 0, "data": {"sls_tracking_info": {"records": [
        {"display_flag": 1, "actual_time": 1795744920, "tracking_code": "F650", "milestone_code": 6,
         "milestone_name": "Out for delivery", "tracking_name": "Delivery Attempt Failed",
         "buyer_description": "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikirim ulang.",
         "current_location": {"location_name": "Arso Hub"}},
    ]}}}
    with mock.patch.object(couriers._session, "get", return_value=FakeResp(spx_payload)):
        tr_spx = couriers.track_spx("SPXREJREDELIV")
    assert tr_spx.status == ST_OUT

    cl = ShopeeClient({
        "shopee_partner_id": "123", "shopee_partner_key": "sec",
        "shopee_shop_id": "1", "shopee_refresh_token": "rtok",
    })
    with mock.patch.object(cl, "get", return_value={
        "logistics_status": "LOGISTICS_DELIVERY_FAILED",
        "tracking_info": [
            {"update_time": 1795744920, "description": "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikirim ulang."},
            {"update_time": 1795741860, "description": "Pesanan dalam proses pengantaran."},
        ],
    }):
        tr_api = cl.tracking_info("SN_RED", "SPXREJREDELIV", "SPX")
    assert tr_api.status == ST_OUT
    assert resolve_overall_status("SHIPPED", tr_api.status, tr_api.events) == ST_OUT

    # 2. Rejected on attempt #1, redelivered, and finally delivered to buyer -> ST_DELIVERED
    rej_then_deliv = [
        TrackEvent("2026-11-27 14:15", "Pesanan tiba di alamat tujuan. diterima oleh Yang bersangkutan.", "Arso Hub"),
        TrackEvent("2026-11-27 11:00", "Pesanan dalam proses pengantaran.", "Arso Hub"),
        TrackEvent("2026-11-27 09:02", "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikirim ulang.", "Arso Hub"),
        TrackEvent("2026-11-27 08:11", "Pesanan dalam proses pengantaran.", "Arso Hub"),
    ]
    assert resolve_overall_status("Telah Dikirim", ST_RTS_REJECTED, rej_then_deliv) == ST_DELIVERED
    with mock.patch.object(cl, "get", return_value={
        "logistics_status": "LOGISTICS_DELIVERY_FAILED",
        "tracking_info": [{"update_time": 1795763700, "description": rej_then_deliv[0].description}]
        + [{"update_time": 1795744920, "description": rej_then_deliv[2].description}],
    }):
        tr_api_del = cl.tracking_info("SN_DEL", "SPXREJDEL", "SPX")
    assert tr_api_del.status == ST_DELIVERED
    assert resolve_overall_status("TO_CONFIRM_RECEIVE", tr_api_del.status, tr_api_del.events) == ST_DELIVERED

    # 3. Rejected by buyer AND returning to seller/sender -> ST_RTS_REJECTED ("Gagal - Ditolak")
    returning_evs = [
        TrackEvent("2026-11-27 14:31", "Pesanan telah dikirim dari lokasi sortir terakhir KCP ARSO 99368. untuk dikembalikan ke Pengirim.", "Arso Hub"),
        TrackEvent("2026-11-27 12:57", "Pesanan gagal dikirim dan akan dikembalikan ke Pengirim.", "Arso Hub"),
        TrackEvent("2026-11-27 09:02", "Pengiriman ditunda karena Pesanan ditolak pembeli. Pesanan akan dikirim ulang.", "Arso Hub"),
        TrackEvent("2026-11-27 08:11", "Pesanan dalam proses pengantaran.", "Arso Hub"),
    ]
    assert resolve_overall_status("SHIPPED", ST_TRANSIT, returning_evs) == ST_RTS_REJECTED

    # 4. Return completed (received by seller/sender) -> must NEVER be ST_DELIVERED, stays ST_RTS_REJECTED + Selesai
    ret_done_evs = [
        TrackEvent("2026-11-28 10:00", "Paket diterima kembali oleh penjual", "Pekalongan"),
        TrackEvent("2026-11-27 12:57", "Pesanan gagal dikirim dan akan dikembalikan ke Pengirim.", "Arso Hub"),
        TrackEvent("2026-11-27 08:11", "Pesanan dalam proses pengantaran.", "Arso Hub"),
    ]
    st_ret_done = resolve_overall_status("Batal", ST_DELIVERED, ret_done_evs)
    assert st_ret_done == ST_RTS_REJECTED
    assert row_lifecycle({"status": st_ret_done, "order_status": "Batal", "events_json": _json.dumps([e.__dict__ for e in ret_done_evs])}) == CAT_FINISHED

    # 5. DB._migrate heals pre-existing false ST_RTS_REJECTED rows whose latest event is redelivery or delivered
    with tempfile.TemporaryDirectory() as td:
        db = DB(Path(td) / "heal_rej.db")
        try:
            db.conn.execute(
                "INSERT INTO shipments (resi, courier, order_sn, status, order_status, events_json) VALUES (?, ?, ?, ?, ?, ?)",
                ("SPX_HEAL_REDEL", "SPX", "SN_HR1", ST_RTS_REJECTED, "SHIPPED", _json.dumps([e.__dict__ for e in rej_redeliv])),
            )
            db.conn.execute(
                "INSERT INTO shipments (resi, courier, order_sn, status, order_status, events_json) VALUES (?, ?, ?, ?, ?, ?)",
                ("SPX_HEAL_DELIV", "SPX", "SN_HD1", ST_RTS_REJECTED, "SHIPPED", _json.dumps([e.__dict__ for e in rej_then_deliv])),
            )
            db.conn.commit()
            db._migrate()
            assert db.get("SPX_HEAL_REDEL")["status"] == ST_OUT
            assert db.get("SPX_HEAL_DELIV")["status"] == ST_DELIVERED
        finally:
            db.close()


def test_scalev_import_enrichment_and_filtering():
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack import importer
    from resitrack.models import scalev_matches_masked

    # 1. scalev_matches_masked checks front/back initials and last 2 digits of phone
    assert scalev_matches_masked("Mama Dea Jihan", "085366468810", "M******n", "******10") == (True, True)
    assert scalev_matches_masked("Azwar Sp (penerimafahri)", "085245272510", "A******i", "******10") == (True, True)
    assert scalev_matches_masked("Firdaus", "447366839363", "F*****s", "******50") == (True, False)
    assert scalev_matches_masked("Budi Santoso", "081234567899", "M******n", "******10") == (False, False)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        scalev_csv = tmp / "scalev_handover.csv"
        scalev_csv.write_text(
            "no;invoice;business_name;receipt;name;phone;address;subdistrict;city;province;postal_code;courier;courier_service;courier_aggregator_code;is_repeat;utm_source;shipment_status;platform;external_id\n"
            "1;261012YHWCPUS;MasKo;#SPXID06095438780A;Mama Dea Jihan;6285366468810;Jl. Merdeka No. 12;Balikpapan Kota;KOTA BALIKPAPAN;KALIMANTAN TIMUR;76111;SPX Express;Reguler;mengantar;false;;;scalev;\n"
            "2;261015TLYIPMH;MasKo;#SPXID06215606243A;Cahyo Dwi Susanto;6285101852750;Jl. Darmo No. 5;Wonokromo;KOTA SURABAYA;JAWA TIMUR;60241;SPX Express;Reguler;mengantar;false;ig;;scalev;\n"
            "3;261015NOSHIP;MasKo;#SPXUNSHIPPED1;Belum Dikirim User;6281111111111;Jl. Pending No. 1;Coblong;KOTA BANDUNG;JAWA BARAT;40132;SPX Express;Reguler;mengantar;false;;pending;scalev;\n"
            "4;261015NORESI;MasKo;;Tanpa Resi User;6282222222222;Jl. Kosong No. 2;;;;;SPX Express;Reguler;mengantar;false;;;scalev;\n"
            "5;261015NOTINDB;MasKo;#SPXNOTINDB999;Bukan Shopee User;6283333333333;Jl. Luar No. 3;Gubeng;KOTA SURABAYA;JAWA TIMUR;;SPX Express;Reguler;mengantar;false;;;scalev;\n"
            "6;261015MISMATCH;MasKo;#SPXMISMATCH01;Salah Orang;6284444444499;Jl. Salah No. 4;Tebet;JAKARTA SELATAN;DKI JAKARTA;;SPX Express;Reguler;mengantar;false;;;scalev;\n",
            encoding="utf-8",
        )
        shopee_csv = tmp / "shopee_export.csv"
        shopee_csv.write_text(
            "No. Resi,No. Pesanan,Username (Pembeli),Status Pesanan,Nama Penerima,No. Telepon\n"
            "SPXID06095438780A,261014JUFJQEYH,4zi99dswng,Selesai,M******n,******10\n",
            encoding="utf-8-sig",
        )

        # 2. Header auto-detection distinguishes Scalev vs Shopee
        assert importer.is_scalev_file(scalev_csv) is True
        assert importer.is_scalev_file(shopee_csv) is False

        # 3. parse_scalev_file strips '#', normalizes 628->08, keeps resi-bearing rows regardless of Scalev status
        recs, p_stats, warns = importer.parse_scalev_file(scalev_csv)
        assert p_stats["skipped_no_resi"] == 1
        assert p_stats["skipped_unshipped"] == 0
        assert [r["resi"] for r in recs] == [
            "SPXID06095438780A",
            "SPXID06215606243A",
            "SPXUNSHIPPED1",
            "SPXNOTINDB999",
            "SPXMISMATCH01",
        ]
        assert recs[0]["recipient_phone"] == "085366468810"
        assert recs[0]["recipient_address"] == "Jl. Merdeka No. 12, Balikpapan Kota"
        assert recs[0]["city"] == "KOTA BALIKPAPAN, KALIMANTAN TIMUR"
        assert len(warns) == 1

        # 4. DB.enrich_from_scalev enriches matching Shopee rows directly (regardless of Scalev status), never inserts non-Shopee
        db = db_mod.DB(tmp / "scalev_enrich.db")
        try:
            db.upsert({
                "resi": "SPXID06095438780A", "courier": "SPX", "order_sn": "261014JUFJQEYH",
                "buyer_username": "4zi99dswng", "recipient_name": "M******n", "recipient_phone": "******10",
                "city": "KOTA BALIKPAPAN", "product": "Sarung", "order_source": "csv", "order_status": "Selesai",
            })
            db.upsert({
                "resi": "SPXID06215606243A", "courier": "SPX", "order_sn": "261016QJ08F2MF",
                "buyer_username": "fiona.men", "recipient_name": "", "recipient_phone": "",
                "city": "", "product": "Sarung", "order_source": "shopee_api", "order_status": "SHIPPED",
            })
            # Existing READY_TO_SHIP & other masked Shopee rows WITH matching resi enrich directly (no extra mismatch gate)
            db.upsert({
                "resi": "SPXNOTINDB999", "courier": "SPX", "order_sn": "261016PENDING",
                "buyer_username": "pend_user", "order_source": "shopee_api", "order_status": "READY_TO_SHIP",
            })
            db.upsert({
                "resi": "SPXMISMATCH01", "courier": "SPX", "order_sn": "261016MIS01",
                "buyer_username": "mis_user", "recipient_name": "R****i", "recipient_phone": "******22",
                "order_source": "csv", "order_status": "SHIPPED",
            })
            # Test real not_found resi (never inserted into Shopee DB)
            enrich_input = recs + [{"resi": "SPXDOESNOTEXIST", "recipient_name": "Ghost", "recipient_phone": "08999", "recipient_address": "Jl. Hantu No. 9", "shipment_status": ""}]
            st = db.enrich_from_scalev(enrich_input)
            assert st["updated"] == 4
            assert st["not_found"] == 2
            assert len(db.all(True)) == 4

            r1 = db.get("SPXID06095438780A")
            assert r1["recipient_name"] == "Mama Dea Jihan"
            assert r1["recipient_phone"] == "085366468810"
            assert r1["recipient_address"] == "Jl. Merdeka No. 12, Balikpapan Kota"
            assert r1["buyer_username"] == "4zi99dswng"
            assert r1["city"] == "KOTA BALIKPAPAN"  # existing Shopee city is preserved

            r2 = db.get("SPXID06215606243A")
            assert r2["recipient_name"] == "Cahyo Dwi Susanto"
            assert r2["recipient_phone"] == "085101852750"
            assert r2["recipient_address"] == "Jl. Darmo No. 5, Wonokromo"
            assert r2["city"] == "KOTA SURABAYA, JAWA TIMUR"  # empty Shopee API city filled from Scalev

            # Resi-matched READY_TO_SHIP & previously masked rows are enriched directly without blocking
            assert db.get("SPXNOTINDB999")["recipient_name"] == "Bukan Shopee User"
            assert db.get("SPXNOTINDB999")["recipient_address"] == "Jl. Luar No. 3, Gubeng"
            assert db.get("SPXMISMATCH01")["recipient_name"] == "Salah Orang"
            assert db.get("SPXMISMATCH01")["recipient_address"] == "Jl. Salah No. 4, Tebet"

            # Subsequent API '****' and Excel masked re-import must NOT overwrite enriched Scalev PII/address
            db.upsert({
                "resi": "SPXID06095438780A", "order_sn": "261014JUFJQEYH",
                "recipient_name": "****", "recipient_phone": "****", "recipient_address": "****",
                "order_source": "shopee_api", "order_status": "COMPLETED",
            })
            db.upsert({
                "resi": "SPXID06095438780A", "order_sn": "261014JUFJQEYH",
                "recipient_name": "M******n", "recipient_phone": "******10",
                "order_source": "csv", "order_status": "Selesai",
            })
            assert db.get("SPXID06095438780A")["recipient_name"] == "Mama Dea Jihan"
            assert db.get("SPXID06095438780A")["recipient_phone"] == "085366468810"
            assert db.get("SPXID06095438780A")["recipient_address"] == "Jl. Merdeka No. 12, Balikpapan Kota"

            # Verify format_street_address strips duplicate city/province/postal code cleanly
            from resitrack.models import format_street_address
            assert (
                format_street_address(
                    "Komp. Perumahan BJV 3 Blok D-10 Jl. Bintara Jaya VIII Bekasi, Bekasi Barat, Kota Bekasi, Jawa Barat",
                    "KOTA BEKASI, JAWA BARAT",
                )
                == "Komp. Perumahan BJV 3 Blok D-10 Jl. Bintara Jaya VIII Bekasi, Bekasi Barat"
            )
            assert (
                format_street_address(
                    "Perum Griya, Cibinong, Kabupaten Bogor, Jawa Barat 16914",
                    "KAB. BOGOR, JAWA BARAT",
                )
                == "Perum Griya, Cibinong"
            )
            assert (
                format_street_address(
                    "Jl. Gatot Subroto, Cilacap, Kab. Cilacap, Jawa Tengah",
                    "KAB. CILACAP, JAWA TENGAH",
                )
                == "Jl. Gatot Subroto, Cilacap"
            )

            # Verify InspectorPanel shows Alamat trimmed up to kecamatan (even for legacy stored rows) and hides when empty
            from resitrack.inspector import InspectorPanel
            _app = QApplication.instance() or QApplication([])
            insp = InspectorPanel()
            try:
                insp.set_rows([dict(r2)])
                assert not insp._k_address.isHidden()
                assert not insp._lbl_address.isHidden()
                assert insp._lbl_address.text() == "Jl. Darmo No. 5, Wonokromo"
                assert insp._lbl_city.text() == "KOTA SURABAYA, JAWA TIMUR"
                legacy_row = {
                    **dict(r2),
                    "city": "KOTA BEKASI, JAWA BARAT",
                    "recipient_address": "Komp. Perumahan BJV 3 Blok D-10 Jl. Bintara Jaya VIII Bekasi, Bekasi Barat, Kota Bekasi, Jawa Barat",
                }
                insp.set_rows([legacy_row])
                assert insp._lbl_city.text() == "KOTA BEKASI, JAWA BARAT"
                assert insp._lbl_address.text() == "Komp. Perumahan BJV 3 Blok D-10 Jl. Bintara Jaya VIII Bekasi, Bekasi Barat"
                insp.set_rows([{**dict(r2), "recipient_address": ""}])
                assert insp._k_address.isHidden()
                assert insp._lbl_address.isHidden()
            finally:
                insp.close()
        finally:
            db.close()

        # Duplicate resi within Scalev prefers non-canceled row regardless of row order
        scalev_clean = tmp / "scalev_clean.csv"
        scalev_clean.write_text(
            "no;invoice;business_name;receipt;name;phone;courier;shipment_status;platform;external_id\n"
            "1;INV0;MasKo;#SPXID06095438780A;Mama Dea DupCanceled;6285366468810;JNE;canceled;scalev;\n"
            "2;INV1;MasKo;#SPXID06095438780A;Mama Dea Jihan;6285366468810;JNE;;scalev;\n"
            "3;INV3;MasKo;#SPXONLYSCALEV;Tidak Ada Di Shopee;6281999999999;SPX Express;;scalev;\n",
            encoding="utf-8",
        )
        # Regression: Scalev order_with_product row with order_status='ready' & valid shipment_receipt still enriches blank Shopee API row
        scalev_ready_csv = tmp / "scalev_order_with_product.csv"
        scalev_ready_csv.write_text(
            "order_id;business_name;order_status;name;phone;address;province;city;subdistrict;postal_code;shipment_receipt\n"
            "261201HTDRTDF;MasKo;ready;Eko Pranata;6285381846060;Kantor notaris Eko Pranata Jalan Lintas Sumatera;Sumatera Utara;Kabupaten Labuhan Batu;Bilah Hulu;;SPXID06609397256C\n",
            encoding="utf-8",
        )
        ready_recs, ready_fb, ready_st, _ = importer.parse_scalev_with_fallback(scalev_ready_csv)
        assert ready_st["parsed"] == 1
        assert ready_recs[0]["resi"] == "SPXID06609397256C"
        db_ready = db_mod.DB(tmp / "scalev_ready.db")
        try:
            db_ready.upsert({
                "resi": "SPXID06609397256C", "courier": "SPX", "order_sn": "261201RB035HVB",
                "buyer_username": "andreya.4", "order_source": "shopee_api", "order_status": "SHIPPED",
            })
            st_r = db_ready.enrich_from_scalev(ready_recs, fallback_candidates=ready_fb)
            assert st_r["updated"] == 1
            r_eko = db_ready.get("SPXID06609397256C")
            assert r_eko["recipient_name"] == "Eko Pranata"
            assert r_eko["recipient_phone"] == "085381846060"
            assert r_eko["city"] == "Kabupaten Labuhan Batu, Sumatera Utara"
            assert r_eko["recipient_address"] == "Kantor notaris Eko Pranata Jalan Lintas Sumatera, Bilah Hulu"
        finally:
            db_ready.close()
        assert scalev_matches_masked("", "0812345610", "M******n", "******10") == (False, True)

        # Mixed full (Scalev-enriched) + masked (Shopee) rows unify in compute_duplicate_groups,
        # whereas another unmasked customer ('Hendra Kusuma') stays separate.
        from resitrack.models import compute_duplicate_groups
        mixed_groups = compute_duplicate_groups([
            {
                "resi": "SPX_FULL_1",
                "recipient_name": "Herman Iskandar",
                "recipient_phone": "081284764223",
                "city": "KAB. BOGOR, JAWA BARAT",
            },
            {
                "resi": "SPX_MASK_1",
                "recipient_name": "H******r",
                "recipient_phone": "******23",
                "city": "KAB. BOGOR, JAWA BARAT",
            },
            {
                "resi": "SPX_OTHER_FULL",
                "recipient_name": "Hendra Kusuma",
                "recipient_phone": "089999999923",
                "city": "KAB. BOGOR, JAWA BARAT",
            },
        ])
        assert len(mixed_groups) == 1
        only_grp = list(mixed_groups.values())[0]
        assert {r["resi"] for r in only_grp} == {"SPX_FULL_1", "SPX_MASK_1"}

        # Two distinct full customers sharing exact masked initials + suffix never falsely merge
        assert compute_duplicate_groups([
            {
                "resi": "SPX_F1",
                "recipient_name": "Herman Iskandar",
                "recipient_phone": "081284764223",
                "city": "KAB. BOGOR, JAWA BARAT",
            },
            {
                "resi": "SPX_F2",
                "recipient_name": "Hendra Nasir",
                "recipient_phone": "089999999923",
                "city": "KAB. BOGOR, JAWA BARAT",
            },
        ]) == {}

        # If Scalev has a conflicting duplicate row for an already unmasked row, enrich_from_scalev never overwrites it
        db_dup_chk = db_mod.DB(tmp / "scalev_no_overwrite.db")
        try:
            db_dup_chk.upsert({
                "resi": "SPXID_LOCK", "courier": "SPX", "order_sn": "261014LOCK1",
                "recipient_name": "Mama Dea Jihan", "recipient_phone": "085366468810",
                "order_source": "csv", "order_status": "SHIPPED",
            })
            st_lock = db_dup_chk.enrich_from_scalev([
                {"resi": "SPXID_LOCK", "recipient_name": "Mama Dea Lain", "recipient_phone": "085366468899", "shipment_status": ""},
            ])
            assert st_lock["unchanged"] == 1
            assert db_dup_chk.get("SPXID_LOCK")["recipient_name"] == "Mama Dea Jihan"
            assert db_dup_chk.get("SPXID_LOCK")["recipient_phone"] == "085366468810"

            # Two-stage Order Export CSV (with store_name, shipment_receipt, customer_*, destination_*)
            # fills empty recipient_address directly on resi match without overwriting already-unmasked name/phone
            order_export_csv = tmp / "scalev_order_export.csv"
            order_export_csv.write_text(
                "order_id,store_name,handler_name,utm_source,is_repeat,shipment_receipt,customer_name,customer_phone,customer_address,destination_subdistrict,destination_city,destination_province,destination_postal_code,shipment_status\n"
                "ORD-1,Toko Utama,Admin1,ig,false,#SPXID_LOCK,Mama Dea Jihan,6285366468810,Jl. Sudirman No. 88,Tampan,KOTA PEKANBARU,RIAU,28293,shipped\n"
                "ORD-2,Toko Utama,Admin1,ig,false,#SPXID_LOCK2,Orang Lain,6289999999999,Jl. Palsu No. 1,Tampan,KOTA PEKANBARU,RIAU,28293,shipped\n",
                encoding="utf-8",
            )
            assert importer.is_scalev_file(order_export_csv) is True
            exp_recs, exp_stats, _ = importer.parse_scalev_file(order_export_csv)
            assert exp_stats["parsed"] == 2
            assert exp_recs[0]["recipient_name"] == "Mama Dea Jihan"  # must not pick store_name
            db_dup_chk.upsert({
                "resi": "SPXID_LOCK2", "courier": "SPX", "order_sn": "261014LOCK2",
                "recipient_name": "Nur Hidayat", "recipient_phone": "085263757855",
                "order_source": "csv", "order_status": "SHIPPED",
            })
            st_exp = db_dup_chk.enrich_from_scalev(exp_recs)
            assert st_exp["updated"] == 2
            assert db_dup_chk.get("SPXID_LOCK")["recipient_address"] == "Jl. Sudirman No. 88, Tampan"
            assert db_dup_chk.get("SPXID_LOCK2")["recipient_name"] == "Nur Hidayat"
            assert db_dup_chk.get("SPXID_LOCK2")["recipient_address"] == "Jl. Palsu No. 1, Tampan"
        finally:
            db_dup_chk.close()
        db_path = tmp / "mw_scalev.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": true}', encoding="utf-8")
        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0)
            mw_mod.save_settings = lambda s: None

            db_mw = db_mod.DB(db_path)
            db_mw.upsert({
                "resi": "SPXID06095438780A", "courier": "SPX", "order_sn": "261014JUFJQEYH",
                "buyer_username": "4zi99dswng", "order_source": "shopee_api", "order_status": "SHIPPED",
            })
            db_mw.close()

            _app = QApplication.instance() or QApplication([])
            win = mw_mod.MainWindow(auto_sync=False)
            win.track_rows = lambda *a, **kw: None
            try:
                assert hasattr(win, "_act_import_scalev")
                assert hasattr(win, "_act_scalev")
                win._import_paths([str(scalev_clean)])
                rows_now = [dict(r) for r in win.db.all(True)]
                assert len(rows_now) == 1
                assert rows_now[0]["recipient_name"] == "Mama Dea Jihan"
                assert rows_now[0]["recipient_phone"] == "085366468810"
                assert rows_now[0]["courier"] == "SPX"  # Scalev 'JNE' never overrides Shopee's SPX courier
                assert "1 data customer dilengkapi" in win.statusBar().currentMessage()
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_order_date_sorting_and_status_cell_timestamp():
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtWidgets import QApplication, QStyleOptionViewItem
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import ST_RTS_BALSIS, ST_TRANSIT, format_order_time, row_order_timestamp

    # 1. Verify canonical timestamp + full/compact/date Indonesian formatting
    row_full = {"order_date": "2026-11-29 10:40", "order_sn": "261129ABC12345"}
    assert row_order_timestamp(row_full) == "2026-11-29 10:40"
    assert format_order_time(row_full, "full") == "29 Nov 2026, 10:40"
    assert format_order_time(row_full, "compact") == "29 Nov, 10:40"
    assert format_order_time(row_full, "date") == "29 Nov"

    row_sn_only = {"order_date": "", "order_sn": "261125ABC12345", "created_at": "2026-12-01 18:00"}
    assert row_order_timestamp(row_sn_only) == "2026-11-25 00:00"
    assert format_order_time(row_sn_only, "full") == "25 Nov 2026"
    assert format_order_time(row_sn_only, "compact") == "25 Nov"
    assert format_order_time(row_sn_only, "date") == "25 Nov"

    assert row_order_timestamp({}) == ""
    assert format_order_time({}, "full") == ""

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "sort_test.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": false}', encoding="utf-8")

        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0)
            mw_mod.save_settings = lambda s: None

            # Insert newer order FIRST and older order LAST (higher id/created_at for older order!)
            db = db_mod.DB(db_path)
            try:
                db.upsert({
                    "resi": "SPX_MID", "courier": "SPX", "order_sn": "261128MID00001",
                    "buyer_username": "mid_buyer", "order_date": "2026-11-28 09:15",
                    "order_status": "SHIPPED",
                })
                db.upsert({
                    "resi": "SPX_NEW", "courier": "SPX", "order_sn": "261130NEW00001",
                    "buyer_username": "new_buyer", "order_date": "2026-11-30 14:20",
                    "order_status": "SHIPPED",
                })
                db.upsert({
                    "resi": "SPX_OLD", "courier": "SPX", "order_sn": "261120OLD00001",
                    "buyer_username": "old_buyer", "order_date": "2026-11-20 08:05",
                    "order_status": "SHIPPED",
                })
                assert [r["resi"] for r in db.all(True)] == ["SPX_NEW", "SPX_MID", "SPX_OLD"]
            finally:
                db.close()

            app = QApplication.instance() or QApplication([])
            win = mw_mod.MainWindow(auto_sync=False)
            try:
                # Table model rows must be sorted strictly newest order_date first
                ordered_resis = [win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())]
                assert ordered_resis == ["SPX_NEW", "SPX_MID", "SPX_OLD"]

                # ResiCellDelegate sub_label_text shows price + order creation time (NO redundant status text)
                del_resi = win._delegates[mw_mod.COL["resi"]]
                del_status = win._delegates[mw_mod.COL["status"]]
                sub_paid = del_resi.sub_label_text({
                    "total_payment": 45000,
                    "order_date": "2026-11-29 10:40",
                    "order_status": "SHIPPED",
                })
                assert sub_paid == "Rp45.000 · 29 Nov 2026, 10:40"
                assert "SHIPPED" not in sub_paid and "Dalam Perjalanan" not in sub_paid
                assert del_resi.sub_label_text({
                    "total_payment": 0,
                    "order_date": "2026-11-29 10:40",
                    "order_status": "SHIPPED",
                }) == "29 Nov 2026, 10:40"

                cell_resi = QRect(0, 0, 268, 60)
                cell_status = QRect(0, 0, 166, 60)
                dup_rect = mw_mod.StatusPillDelegate.dup_badge_rect(
                    cell_status, {"_dup_count": 3, "order_date": "2026-11-29 10:40"}, ST_RTS_BALSIS, win.table.font()
                )
                assert not dup_rect.isEmpty() and cell_status.contains(dup_rect)

                pm_r = QPixmap(268, 60)
                pm_s = QPixmap(166, 60)
                opt_r = QStyleOptionViewItem()
                opt_r.rect = cell_resi
                opt_r.font = win.table.font()
                opt_s = QStyleOptionViewItem()
                opt_s.rect = cell_status
                opt_s.font = win.table.font()
                p_r = QPainter(pm_r)
                p_s = QPainter(pm_s)
                try:
                    for row_idx in range(win.proxy.rowCount()):
                        del_resi.paint(p_r, opt_r, win.proxy.index(row_idx, mw_mod.COL["resi"]))
                        del_status.paint(p_s, opt_s, win.proxy.index(row_idx, mw_mod.COL["status"]))
                finally:
                    p_r.end()
                    p_s.end()
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_standardized_shopee_status_labels():
    from PySide6.QtWidgets import QApplication
    from resitrack.inspector import InspectorPanel
    from resitrack.models import (
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        ST_COMPLETED,
        ST_DELIVERED,
        ST_ERROR,
        ST_OUT,
        ST_PENDING,
        ST_RTS_BALSIS,
        ST_RTS_REJECTED,
        ST_RTS_RETURN,
        ST_TRANSIT,
        format_shopee_status,
    )

    assert format_shopee_status({"status": ST_TRANSIT, "order_status": "SHIPPED"}) == "Dalam Perjalanan"
    assert format_shopee_status({"status": ST_TRANSIT, "order_status": "Sedang Dikirim"}) == "Dalam Perjalanan"
    assert format_shopee_status({"status": ST_OUT, "order_status": "SHIPPED"}) == "Sedang Diantar"
    assert format_shopee_status({"status": ST_DELIVERED, "order_status": "TO_CONFIRM_RECEIVE"}) == "Terkirim"
    assert format_shopee_status({"status": ST_COMPLETED, "order_status": "COMPLETED"}) == "Selesai · Dana Cair"
    assert format_shopee_status({"status": ST_PENDING, "order_status": "READY_TO_SHIP"}) == "Menunggu Pickup"
    assert format_shopee_status({"status": ST_RTS_BALSIS, "order_status": "SHIPPED"}) == "Gagal - Balsis"
    assert format_shopee_status({"status": ST_RTS_REJECTED, "order_status": "SHIPPED"}) == "Gagal - Ditolak"
    assert format_shopee_status({"status": ST_RTS_RETURN, "order_status": "TO_RETURN"}) == "Pengembalian"
    assert format_shopee_status({"status": ST_CANCELED_BUYER, "order_status": "CANCELLED"}) == "Canceled - Pembeli"
    assert format_shopee_status({"status": ST_CANCELED_SYSTEM, "order_status": "CANCELLED"}) == "Canceled - Sistem"
    assert format_shopee_status({"status": ST_ERROR, "order_status": "SHIPPED", "error": "timeout"}) == "Dalam Perjalanan"

    assert format_shopee_status("TO_CONFIRM_RECEIVE") == "Terkirim"
    assert format_shopee_status("COMPLETED") == "Selesai · Dana Cair"
    assert format_shopee_status("READY_TO_SHIP") == "Menunggu Pickup"
    assert format_shopee_status("Sedang Dikirim") == "Dalam Perjalanan"

    _app = QApplication.instance() or QApplication([])
    insp = InspectorPanel()
    try:
        insp.set_rows([{
            "resi": "SPX001", "courier": "SPX", "order_sn": "261129TEST01",
            "buyer_username": "dindadanur", "order_status": "TO_CONFIRM_RECEIVE", "status": ST_DELIVERED,
        }])
        assert insp._lbl_shop_status.text() == "Terkirim"

        insp.set_rows([{
            "resi": "SPX002", "courier": "SPX", "order_sn": "261129TEST02",
            "buyer_username": "sarifatinaja", "order_status": "COMPLETED", "status": ST_COMPLETED,
        }])
        assert insp._lbl_shop_status.text() == "Selesai · Dana Cair"
    finally:
        insp.close()


def test_canceled_and_replaced_resi_identity_fallback_enrichment():
    import resitrack.db as db_mod
    from resitrack import importer
    from resitrack.models import (
        ST_CANCELED_BUYER,
        ST_CANCELED_SYSTEM,
        ST_PENDING,
        city_matches,
        scalev_identity_fallback_match,
    )

    # 1. city_matches handles KAB./KOTA, parenthetical province suffixes, and distinct cities
    assert city_matches("KAB. BULUNGAN (BULONGAN), KALIMANTAN UTARA", "Kabupaten Bulungan, Kalimantan Utara") is True
    assert city_matches("KOTA PANGKAL PINANG, BANGKA BELITUNG", "Pangkal Pinang, Kepulauan Bangka Belitung") is True
    assert city_matches("KOTA PEKANBARU, RIAU", "KOTA BANDUNG, JAWA BARAT") is False

    # 2. scalev_identity_fallback_match enforces initials + last 2 digits + star-length + city
    assert scalev_identity_fallback_match(
        "Nur Hidayat", "085263757855", "N******t", "******55",
        "KOTA PEKANBARU, RIAU", "KOTA PEKANBARU, RIAU",
    ) is True
    # Star-length guard: 6 stars ('A******h', len 8) rejects 4-char 'Ateh' (same initials!), allows >=8
    assert scalev_identity_fallback_match("Ateh", "081262420901", "A******h", "******01") is False
    assert scalev_identity_fallback_match("Abdullah Fakih", "085727150001", "A******h", "******01") is True
    # 3 stars ('A***h', len 5) matches 5-char 'Astih', rejects 8-char 'Asrullah'
    assert scalev_identity_fallback_match("Astih", "081346299994", "A***h", "******94") is True
    assert scalev_identity_fallback_match("Asrullah", "082311177794", "A***h", "******94") is False
    # City guard rejects cross-city false match
    assert scalev_identity_fallback_match(
        "Dodo", "081272268623", "D**o", "******23",
        "KOTA PANGKAL PINANG", "KOTA SURABAYA",
    ) is False

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # 3. Strict 1-unique-customer ambiguity guard prevents any PII leak when 2+ candidates match without city
        db_amb = db_mod.DB(tmp / "fb_ambig.db")
        try:
            db_amb.upsert({
                "resi": "ORDER-AMB1", "courier": "SPX", "order_sn": "261108AMB001",
                "buyer_username": "b_amb", "recipient_name": "D**o", "recipient_phone": "******23",
                "city": "", "order_source": "csv", "order_status": "Batal", "status": ST_CANCELED_BUYER,
            })
            st_amb = db_amb.enrich_from_scalev([], fallback_candidates=[
                {"recipient_name": "Dodo", "recipient_phone": "081272268623", "city": ""},
                {"recipient_name": "Dito", "recipient_phone": "08111177223", "city": ""},
            ])
            assert st_amb["ambiguous"] == 1
            assert st_amb["updated"] == 0
            assert db_amb.get("ORDER-AMB1")["recipient_name"] == "D**o"
        finally:
            db_amb.close()

        # 4. End-to-end: Scalev fallback pool unmasks canceled ORDER-... & replaced-resi rows,
        # skips ST_PENDING, never inserts non-Shopee rows, AND DB._migrate heals peer rows on startup!
        scalev_fb_csv = tmp / "scalev_fb.csv"
        scalev_fb_csv.write_text(
            "no;invoice;business_name;receipt;name;phone;address;subdistrict;city;province;postal_code;shipment_status\n"
            "1;INV1;MasKo;#SPX_NEW_RESI;Dodo;6281272268623;Jl. Pahlawan No. 1;Rangkui;KOTA PANGKAL PINANG;BANGKA BELITUNG;;shipped\n"
            "2;INV2;MasKo;;Dito;628111177223;Jl. Asia Afrika;Lengkong;KOTA BANDUNG;JAWA BARAT;;canceled\n"
            "3;INV3;MasKo;#SPX_NUR_NEW;Nur Hidayat;6285263757855;Jl. Riau No. 9;Tampan;KOTA PEKANBARU;RIAU;;shipped\n"
            "4;INV4;MasKo;#SPX_ONLY_SCALEV;Ghost Buyer;6289999999999;Jl. Luar No. 1;Coblong;KOTA BANDUNG;JAWA BARAT;;shipped\n",
            encoding="utf-8",
        )
        recs, fb_pool, _p_stats, _w = importer.parse_scalev_with_fallback(scalev_fb_csv)
        assert len(recs) == 3  # INV2 canceled skipped from Layer-1 resi records
        assert len(fb_pool) == 4  # INV2 still included in Layer-2 identity pool

        db_fb_path = tmp / "fb_e2e.db"
        db_e2e = db_mod.DB(db_fb_path)
        try:
            # Canceled ORDER-... without resi link (city disambiguates Dodo vs Dito!)
            db_e2e.upsert({
                "resi": "ORDER-261108RN61G2QE", "courier": "SPX", "order_sn": "261108RN61G2QE",
                "buyer_username": "b_dodo", "recipient_name": "D**o", "recipient_phone": "******23",
                "city": "KOTA PANGKAL PINANG, BANGKA BELITUNG", "order_source": "csv",
                "order_status": "Batal", "status": ST_CANCELED_BUYER,
            })
            # Replaced resi canceled order (old resi deleted in Scalev, new resi SPX_NUR_NEW exists in Scalev)
            db_e2e.upsert({
                "resi": "SHPE26112872ABA00328", "courier": "POS", "order_sn": "261128NURCANCEL",
                "buyer_username": "resticobi", "recipient_name": "N******t", "recipient_phone": "******55",
                "city": "KOTA PEKANBARU, RIAU", "order_source": "shopee_api",
                "order_status": "CANCELLED", "cancel_by": "system", "status": ST_CANCELED_SYSTEM,
            })
            # Pre-pickup ST_PENDING order must NEVER be touched even if customer matches
            db_e2e.upsert({
                "resi": "SPX_PEND_1", "courier": "SPX", "order_sn": "261128PEND1",
                "buyer_username": "b_pend", "recipient_name": "N******t", "recipient_phone": "******55",
                "city": "KOTA PEKANBARU, RIAU", "order_source": "csv",
                "order_status": "Perlu Dikirim", "status": ST_PENDING,
            })
            # Row with unmasked DB sibling (will be unmasked on next DB open / _migrate!)
            db_e2e.upsert({
                "resi": "SPX_FULL_PEK", "courier": "SPX", "order_sn": "261128SIBFULL",
                "buyer_username": "b_sib", "recipient_name": "Herman Iskandar", "recipient_phone": "081284764223",
                "city": "KAB. BOGOR, JAWA BARAT", "order_source": "csv", "order_status": "Selesai",
            })
            db_e2e.upsert({
                "resi": "SPX_MASK_SIB", "courier": "SPX", "order_sn": "261128SIBMASK",
                "buyer_username": "b_sib", "recipient_name": "H******r", "recipient_phone": "******23",
                "city": "KAB. BOGOR, JAWA BARAT", "order_source": "csv", "order_status": "Batal",
                "status": ST_CANCELED_BUYER,
            })

            st = db_e2e.enrich_from_scalev(recs, fallback_candidates=fb_pool)
            assert st["fallback_updated"] == 4  # ALL statuses incl. ORDER-..., SHPE..., ST_PENDING & SPX_MASK_SIB
            assert len(db_e2e.all(True)) == 5  # Ghost Buyer NEVER inserted

            r_dodo = db_e2e.get("ORDER-261108RN61G2QE")
            assert r_dodo["recipient_name"] == "Dodo"
            assert r_dodo["recipient_phone"] == "081272268623"
            assert r_dodo["recipient_address"] == "Jl. Pahlawan No. 1, Rangkui"

            r_nur = db_e2e.get("SHPE26112872ABA00328")
            assert r_nur["recipient_name"] == "Nur Hidayat"
            assert r_nur["recipient_phone"] == "085263757855"
            assert r_nur["recipient_address"] == "Jl. Riau No. 9, Tampan"

            assert db_e2e.get("SPX_PEND_1")["recipient_name"] == "Nur Hidayat"  # ALL statuses unmasked cleanly
            assert db_e2e.get("SPX_MASK_SIB")["recipient_name"] == "Herman Iskandar"
        finally:
            db_e2e.close()

        # Startup DB._migrate auto-heals masked sibling on existing DB without re-importing Scalev
        db_mig_path = tmp / "fb_migrate.db"
        db_m1 = db_mod.DB(db_mig_path)
        try:
            db_m1.upsert({
                "resi": "SPX_SIB_LIVE", "courier": "SPX", "order_sn": "261129LIVE1",
                "recipient_name": "Agung Prabowo", "recipient_phone": "085188949116",
                "city": "KAB. KEEROM, PAPUA", "order_source": "csv", "order_status": "Selesai",
            })
            # Simulate legacy masked failed row inserted directly into SQLite
            db_m1.conn.execute(
                "INSERT INTO shipments (resi, courier, order_sn, recipient_name, recipient_phone, city, order_status, status) "
                "VALUES ('SPX_LEGACY_MASK', 'SPX', '261129FAIL1', 'A******o', '******16', 'KAB. KEEROM, PAPUA', 'SHIPPED', 'Gagal - Balsis')"
            )
            db_m1.conn.commit()
        finally:
            db_m1.close()

        db_m2 = db_mod.DB(db_mig_path)
        try:
            healed = db_m2.get("SPX_LEGACY_MASK")
            assert healed["recipient_name"] == "Agung Prabowo"
            assert healed["recipient_phone"] == "085188949116"
        finally:
            db_m2.close()


def test_realtime_untracked_finished_sync_queue_and_no_click_needed():
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.models import (
        ST_COMPLETED,
        ST_TRANSIT,
        TrackEvent,
        TrackResult,
        format_street_address,
    )

    # 1. format_street_address strips un-comma'd trailing Kabupaten/Kota matching Tujuan
    assert format_street_address("Kec turikale Kabupaten maros", "KAB. MAROS, SULAWESI SELATAN") == "Kec turikale"

    # 2. DB.untracked_finished_resis() & sync_queue_resis() put active first + never-checked Selesai/Canceled behind
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "sync_queue.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": false}', encoding="utf-8")

        db = db_mod.DB(db_path)
        try:
            db.upsert({
                "resi": "SPX_ACT_1", "courier": "SPX", "order_sn": "261129ACT1",
                "buyer_username": "b_act", "order_date": "2026-11-29 10:00", "order_status": "SHIPPED",
            })
            db.upsert({
                "resi": "SPX_DONE_UNTRK", "courier": "SPX", "order_sn": "261107DONE1",
                "buyer_username": "b_done1", "order_date": "2026-11-07 18:00", "order_status": "COMPLETED",
            })
            db.upsert({
                "resi": "SPX_CANC_RESI", "courier": "SPX", "order_sn": "261107CANC1",
                "buyer_username": "b_canc1", "order_date": "2026-11-07 17:00", "order_status": "CANCELLED",
            })
            db.upsert({
                "resi": "ORDER-261107PH1", "courier": "SPX", "order_sn": "261107PH1",
                "buyer_username": "b_ph", "order_date": "2026-11-07 16:00", "order_status": "CANCELLED",
            })

            untrk = [r["resi"] for r in db.untracked_finished_resis()]
            assert untrk == ["SPX_DONE_UNTRK", "SPX_CANC_RESI"]  # excludes SPX_ACT_1 & ORDER-...

            q_ids = [r["resi"] for r in db.sync_queue_resis(include_all_active=True)]
            assert q_ids == ["SPX_ACT_1", "SPX_DONE_UNTRK", "SPX_CANC_RESI"]

            # Once tracked, SPX_DONE_UNTRK is no longer queued in untracked_finished_resis
            db.save_tracking(
                "SPX_DONE_UNTRK",
                TrackResult(
                    resi="SPX_DONE_UNTRK",
                    courier="SPX",
                    status=ST_COMPLETED,
                    last_event="Pesanan tiba di alamat tujuan.",
                    last_time="2026-11-11 18:47",
                    source="Shopee Open API",
                    events=[TrackEvent("2026-11-11 18:47", "Pesanan tiba di alamat tujuan.", "Maros")],
                ),
            )
            assert [r["resi"] for r in db.untracked_finished_resis()] == ["SPX_CANC_RESI"]
        finally:
            db.close()

        # 3. MainWindow.refresh_one() updates model's COL["event"] text & ROW_DATA_ROLE live without needing a click
        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0)
            mw_mod.save_settings = lambda s: None

            _app = QApplication.instance() or QApplication([])
            win = mw_mod.MainWindow(auto_sync=False)
            try:
                assert win.db.get("SPX_ACT_1")["last_event"] == ""
                win.db.save_tracking(
                    "SPX_ACT_1",
                    TrackResult(
                        resi="SPX_ACT_1",
                        courier="SPX",
                        status=ST_TRANSIT,
                        last_event="Paket diproses di Gudang Transit",
                        last_time="2026-12-02 17:10",
                        source="Shopee Open API",
                        events=[TrackEvent("2026-12-02 17:10", "Paket diproses di Gudang Transit", "Jakarta")],
                    ),
                )
                win.refresh_one("SPX_ACT_1")
                for i in range(win.model.rowCount()):
                    if win.model.item(i, 0).data(mw_mod.Qt.UserRole) == "SPX_ACT_1":
                        assert win.model.item(i, mw_mod.COL["event"]).text() == "Paket diproses di Gudang Transit"
                        rd = win.model.item(i, 0).data(mw_mod.ROW_DATA_ROLE)
                        assert rd["last_event"] == "Paket diproses di Gudang Transit"
                        break
                else:
                    raise AssertionError("SPX_ACT_1 row not found in model")
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_scalev_api_client_worker_and_unified_realtime_sync():
    import time
    from PySide6.QtWidgets import QApplication, QTabWidget
    import resitrack.config as cfg
    import resitrack.db as db_mod
    import resitrack.main_window as mw_mod
    from resitrack.dialogs import SettingsDialog
    from resitrack.models import ST_CANCELED_SYSTEM
    from resitrack.scalev_api import ScalevClient, ScalevError
    from resitrack.shopee_api import ShopeeClient
    from resitrack.workers import ScalevSyncWorker

    # 1. ScalevClient cursor pagination + nested/flat extraction + /v3/businesses/{b_uid}/orders fallback + 403 error
    sc = ScalevClient({"scalev_api_key": "sk_test_123", "scalev_api_host": "https://api.scalev.com/"})
    assert sc.configured() is True
    assert sc.host == "https://api.scalev.com"

    def _resp(code: int, body: dict):
        return mock.Mock(status_code=code, text=str(body), json=lambda b=body: b)

    calls = []

    def fake_get(url, params=None, headers=None, timeout=25):
        calls.append((url, dict(params or {}), dict(headers or {})))
        if url.endswith("/v3/orders") and not params.get("next_cursor"):
            return _resp(200, {
                "data": [
                    {
                        "order_id": "261201HTDRTDF",
                        "order_status": "ready",
                        "destination_address": {
                            "name": "Eko Pranata",
                            "phone": "6285381846060",
                            "address": "Kantor notaris Eko Pranata",
                            "subdistrict": "Bilah Hulu",
                            "city": "Kabupaten Labuhan Batu",
                            "province": "Sumatera Utara",
                            "postal_code": "21462",
                        },
                        "shipping_details": {
                            "shipment_receipt": "#SPXID06609397256C",
                            "shipment_status": "ready",
                        },
                    }
                ],
                "has_next": True,
                "next_cursor": "CUR_PAGE_2",
            })
        if url.endswith("/v3/orders") and params.get("next_cursor") == "CUR_PAGE_2":
            return _resp(200, {
                "data": [
                    {
                        "order_id": "261128NURNEW",
                        "customer_name": "Nur Hidayat",
                        "customer_phone": "6285263757855",
                        "address": "Jl. Riau No. 9",
                        "subdistrict": "Tampan",
                        "city": "KOTA PEKANBARU",
                        "province": "RIAU",
                        "shipment_receipt": "SPX_NUR_REPLACE",
                        "order_status": "shipped",
                    }
                ],
                "has_next": False,
                "next_cursor": None,
            })
        if url.endswith("/v3/me"):
            return _resp(200, {"data": {"current_business": {"unique_id": "biz_01", "name": "MasKo"}}})
        return _resp(404, {"error": "not found"})

    with mock.patch.object(sc.http, "get", side_effect=fake_get):
        assert "MasKo" in sc.test_connection()
        recs, fb = sc.sync(days=30, max_pages=10)
        assert len(recs) == 2
        assert recs[0]["resi"] == "SPXID06609397256C"
        assert recs[0]["recipient_name"] == "Eko Pranata"
        assert recs[0]["recipient_phone"] == "085381846060"
        assert recs[0]["recipient_address"] == "Kantor notaris Eko Pranata, Bilah Hulu"
        assert recs[0]["city"] == "Kabupaten Labuhan Batu, Sumatera Utara"
        assert recs[1]["resi"] == "SPX_NUR_REPLACE"
        assert len(fb) == 2

    order_calls = [c for c in calls if c[0].endswith("/v3/orders")]
    assert order_calls and all(
        c[1].get("columns") == ScalevClient.ORDER_LIST_COLUMNS for c in order_calls
    )
    assert all(tok in ScalevClient.ORDER_LIST_COLUMNS for tok in ("shipment_receipt", "destination_address", "shipment_status"))

    # Real Scalev v3 payload shape (top-level shipment_receipt + shipment_status=None + status='shipped') & last_updated_at cutoff
    cutoff_calls = []

    def fake_cutoff_get(url, params=None, headers=None, timeout=25):
        cutoff_calls.append(dict(params or {}))
        if not (params or {}).get("next_cursor"):
            return _resp(200, {
                "data": [{
                    "order_id": "261201HTDRTDF",
                    "status": "shipped",
                    "shipment_status": None,
                    "shipment_receipt": "SPXID06609397256C",
                    "last_updated_at": "2020-01-01T00:00:00Z",
                    "destination_address": {
                        "name": "Eko Pranata",
                        "phone": "6285381846060",
                        "address": "Kantor notaris Eko Pranata P3rsu Jalan Lintas Sumatera 21462 kecamatan Bilah Hulu",
                        "subdistrict": "Bilah Hulu",
                        "city": "Kabupaten Labuhan Batu",
                        "province": "Sumatera Utara",
                    },
                }],
                "has_next": True,
                "next_cursor": "SHOULD_NOT_FETCH_PAGE_2",
            })
        raise AssertionError("Should stop on last_updated_at < cutoff_ts before page 2")

    with mock.patch.object(sc.http, "get", side_effect=fake_cutoff_get):
        recs_cut, _ = sc.sync(days=30, max_pages=10)
        assert len(cutoff_calls) == 1
        assert cutoff_calls[0].get("columns") == ScalevClient.ORDER_LIST_COLUMNS
        assert recs_cut[0]["resi"] == "SPXID06609397256C"
        assert recs_cut[0]["shipment_status"] == "shipped"
        assert recs_cut[0]["city"] == "Kabupaten Labuhan Batu, Sumatera Utara"

    # 404 on /v3/orders triggers /v3/me -> /v3/businesses/{b_uid}/orders fallback automatically
    sc_fb = ScalevClient({"scalev_api_key": "sk_biz_fallback"})

    def fake_biz_get(url, params=None, headers=None, timeout=25):
        if url.endswith("/v3/orders"):
            return _resp(404, {"message": "not found"})
        if url.endswith("/v3/me"):
            return _resp(200, {"data": {"current_business": {"unique_id": "biz_99", "name": "TokoMasKo"}}})
        if url.endswith("/v3/businesses/biz_99/orders"):
            return _resp(200, {"data": {"results": [{"name": "Test Buyer", "phone": "08123", "shipment_receipt": "SPX_BIZ_1"}], "has_next": False}})
        return _resp(404, {})

    with mock.patch.object(sc_fb.http, "get", side_effect=fake_biz_get):
        assert "TokoMasKo" in sc_fb.test_connection()
        recs_biz, _fb2 = sc_fb.sync(days=30, max_pages=5)
        assert [r["resi"] for r in recs_biz] == ["SPX_BIZ_1"]

    # 403 error reports required read-only scopes clearly
    with mock.patch.object(sc.http, "get", return_value=_resp(403, {"error": "forbidden"})):
        try:
            sc.test_connection()
            raise AssertionError("Expected ScalevError on HTTP 403")
        except ScalevError as exc:
            assert "order:list" in str(exc) and "order:read" in str(exc)

    # 2. ShopeeClient.order_list(time_range_field="both") queries both create_time and update_time & deduplicates
    sh = ShopeeClient({"shopee_partner_id": "123", "shopee_partner_key": "k", "shopee_shop_id": "456", "shopee_refresh_token": "r", "shopee_access_token": "a", "shopee_token_expire_at": int(time.time()) + 3600})
    sh_calls = []

    def fake_sh_get(path, params, _retry=True):
        sh_calls.append(params.get("time_range_field"))
        fld = params.get("time_range_field")
        if fld == "create_time":
            return {"order_list": [{"order_sn": "SN_SHARED", "order_status": "SHIPPED"}, {"order_sn": "SN_NEW", "order_status": "READY_TO_SHIP"}], "more": False}
        return {"order_list": [{"order_sn": "SN_SHARED", "order_status": "SHIPPED"}, {"order_sn": "SN_UPD", "order_status": "COMPLETED"}], "more": False}

    with mock.patch.object(sh, "get", side_effect=fake_sh_get):
        sns = sh.order_list(days=1, time_range_field="both")
        assert sh_calls == ["create_time", "update_time"]
        assert sns == ["SN_SHARED", "SN_NEW", "SN_UPD"]

    # 3. ScalevSyncWorker enriches both Layer-1 resi match (even 'ready') and Layer-2 guarded fallback
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "scalev_api_worker.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": false}', encoding="utf-8")

        db = db_mod.DB(db_path)
        try:
            db.upsert({
                "resi": "SPXID06609397256C", "courier": "SPX", "order_sn": "261201RB035HVB",
                "buyer_username": "andreya.4", "order_source": "shopee_api", "order_status": "SHIPPED",
            })
            db.upsert({
                "resi": "SHPE_NUR_CANC", "courier": "POS", "order_sn": "261128NURCANC",
                "buyer_username": "resticobi", "recipient_name": "N******t", "recipient_phone": "******55",
                "city": "KOTA PEKANBARU, RIAU", "order_source": "shopee_api",
                "order_status": "CANCELLED", "cancel_by": "system", "status": ST_CANCELED_SYSTEM,
            })

            with mock.patch.object(sc.http, "get", side_effect=fake_get):
                w = ScalevSyncWorker(db, sc, days=30, max_pages=10)
                done_msgs = []
                w.signals.finished.connect(done_msgs.append)
                w.run()
                assert len(done_msgs) == 1
                assert len(db.all(True)) == 2  # non-Shopee Scalev order never inserted

                r_eko = db.get("SPXID06609397256C")
                assert r_eko["recipient_name"] == "Eko Pranata"
                assert r_eko["recipient_phone"] == "085381846060"
                assert r_eko["recipient_address"] == "Kantor notaris Eko Pranata, Bilah Hulu"
                assert r_eko["city"] == "Kabupaten Labuhan Batu, Sumatera Utara"

                r_nur = db.get("SHPE_NUR_CANC")
                assert r_nur["recipient_name"] == "Nur Hidayat"
                assert r_nur["recipient_phone"] == "085263757855"
                assert r_nur["recipient_address"] == "Jl. Riau No. 9, Tampan"
        finally:
            db.close()

        # 4. SettingsDialog Scalev API tab & MainWindow._on_batch_btn_clicked unified pipeline
        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(
                cfg.DEFAULTS,
                auto_refresh_minutes=0,
                shopee_partner_id="123",
                shopee_partner_key="k",
                shopee_shop_id="456",
                shopee_refresh_token="rt",
                shopee_access_token="at",
                shopee_token_expire_at=int(time.time()) + 3600,
                scalev_api_key="sk_test_123",
            )
            mw_mod.save_settings = lambda s: None

            app = QApplication.instance() or QApplication([])
            win = mw_mod.MainWindow(auto_sync=False)
            try:
                assert hasattr(win, "_act_import_scalev_api")
                assert hasattr(win, "_act_scalev_api")
                assert win._shopee_sync_timer.isActive() or not win._auto_sync_enabled

                sd = SettingsDialog(win.settings, lambda s: win._shopee(s), win, scalev_factory=lambda s: win._scalev(s))
                sd.show()
                tw = sd.findChild(QTabWidget)
                assert tw.count() == 4
                tw.setCurrentIndex(3)
                app.processEvents()
                for w_chk in (sd.scalev_key, sd.scalev_host, sd.scalev_sync_days):
                    assert w_chk.height() >= 34
                sd.scalev_key.setText("  sk_new_key  ")
                sd._collect()
                assert sd.result_settings()["scalev_api_key"] == "sk_new_key"
                sd.close()

                called = []
                win._auto_sync_shopee_realtime = lambda **kw: called.append(kw)
                win._on_batch_btn_clicked()
                assert called == [{"force_lookback_hours": 48, "chain_scalev": True, "chain_track": True, "manual": True}]
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_auto_refresh_default_15_and_ui_cursors():
    import json
    import tempfile
    from pathlib import Path
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QHoverEvent
    from PySide6.QtWidgets import (
        QAbstractItemView,
        QApplication,
        QCheckBox,
        QLineEdit,
        QPushButton,
        QTabWidget,
        QToolButton,
    )
    import resitrack.config as cfg
    import resitrack.main_window as mw_mod
    from resitrack.dialogs import AddDialog, SettingsDialog, ShopeeSyncDialog
    from resitrack.theme import _SpinBoxCursorFilter, build_stylesheet

    assert cfg.DEFAULTS["auto_refresh_minutes"] == 15

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        old_cfg_set = cfg.SETTINGS_PATH
        try:
            # 1. One-time migration from legacy default 60 -> 15
            cfg.SETTINGS_PATH = tmp_path / "legacy.json"
            cfg.SETTINGS_PATH.write_text(json.dumps({"auto_refresh_minutes": 60}), encoding="utf-8")
            s_legacy = cfg.load_settings()
            assert s_legacy["auto_refresh_minutes"] == 15
            assert s_legacy.get("_migrated_auto_refresh_15") is True
            assert json.loads(cfg.SETTINGS_PATH.read_text(encoding="utf-8"))["auto_refresh_minutes"] == 15

            # 2. Preserve custom value (30) and post-migration explicit 60
            cfg.SETTINGS_PATH = tmp_path / "custom.json"
            cfg.SETTINGS_PATH.write_text(json.dumps({"auto_refresh_minutes": 30}), encoding="utf-8")
            assert cfg.load_settings()["auto_refresh_minutes"] == 30

            cfg.SETTINGS_PATH = tmp_path / "explicit60.json"
            cfg.SETTINGS_PATH.write_text(
                json.dumps({"auto_refresh_minutes": 60, "_migrated_auto_refresh_15": True}),
                encoding="utf-8",
            )
            assert cfg.load_settings()["auto_refresh_minutes"] == 60
        finally:
            cfg.SETTINGS_PATH = old_cfg_set

        # 3. Cursor audit across dialogs and MainWindow
        app = QApplication.instance() or QApplication([])
        app.setStyleSheet(build_stylesheet(False))

        db_path = tmp_path / "cursor_test.db"
        settings_path = tmp_path / "cursor_settings.json"
        old_cfg_db = cfg.DB_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0)
            mw_mod.save_settings = lambda s: None

            win = mw_mod.MainWindow(auto_sync=False)
            try:
                # MainWindow controls
                assert win.search.cursor().shape() == Qt.IBeamCursor
                clear_btns = [
                    tb for tb in win.search.findChildren(QToolButton)
                    if tb.defaultAction() and tb.defaultAction().objectName() == "_q_qlineeditclearaction"
                ]
                assert clear_btns and clear_btns[0].cursor().shape() == Qt.PointingHandCursor
                assert win.table.horizontalHeader().cursor().shape() == Qt.PointingHandCursor
                assert win._import_menu.cursor().shape() == Qt.PointingHandCursor
                assert win._more_menu.cursor().shape() == Qt.PointingHandCursor
                row_menu = win._build_row_menu([{"resi": "SPX123", "courier": "SPX"}])
                assert row_menu.cursor().shape() == Qt.PointingHandCursor

                # InspectorPanel cursors
                assert win.inspector._lbl_resi.cursor().shape() == Qt.IBeamCursor
                assert win.inspector._lbl_buyer.cursor().shape() == Qt.IBeamCursor
                assert win.inspector._lbl_buyer_sub.cursor().shape() == Qt.IBeamCursor
                assert win.inspector._btn_copy_resi.cursor().shape() == Qt.PointingHandCursor
                assert win.inspector._btn_refresh.cursor().shape() == Qt.PointingHandCursor

                # FilterPopover QDateEdits & buttons
                win._filter_popover._set_date_preset("custom")
                win._filter_popover.show()
                app.processEvents()
                for de in (win._filter_popover._dt_from, win._filter_popover._dt_to):
                    assert de.lineEdit().cursor().shape() == Qt.IBeamCursor
                    assert not _SpinBoxCursorFilter.is_over_button(de, QPoint(15, de.height() // 2))
                    assert _SpinBoxCursorFilter.is_over_button(de, QPoint(de.width() - 8, de.height() // 2))
                win._filter_popover.hide()

                # SettingsDialog: 15m default + Rentang tarik visible + SpinBox/LineEdit/Combo/CheckBox cursors
                sd = SettingsDialog(dict(cfg.DEFAULTS), lambda s: win._shopee(s), win, scalev_factory=lambda s: win._scalev(s))
                sd.show()
                app.processEvents()
                assert sd.auto.value() == 15

                tw = sd.findChild(QTabWidget)
                assert tw.tabBar().cursor().shape() == Qt.PointingHandCursor

                # Tab 4: Rentang tarik stays visible
                tw.setCurrentIndex(3)
                app.processEvents()
                assert sd.scalev_sync_days.isVisible()

                for tab_idx, sbs in (
                    (0, (sd.auto, sd.delay)),
                    (2, (sd.shopee_sync_interval,)),
                    (3, (sd.scalev_sync_days,)),
                ):
                    tw.setCurrentIndex(tab_idx)
                    app.processEvents()
                    for sb in sbs:
                        assert sb.lineEdit().cursor().shape() == Qt.IBeamCursor
                        p_text = QPoint(20, sb.height() // 2)
                        p_up = QPoint(sb.width() - 8, 6)
                        p_dn = QPoint(sb.width() - 8, sb.height() - 6)
                        assert not _SpinBoxCursorFilter.is_over_button(sb, p_text)
                        assert _SpinBoxCursorFilter.is_over_button(sb, p_up)
                        assert _SpinBoxCursorFilter.is_over_button(sb, p_dn)

                        app.sendEvent(sb, QHoverEvent(QEvent.HoverMove, QPointF(p_up), QPointF(p_text), QPointF(0, 0)))
                        assert sb.cursor().shape() == Qt.PointingHandCursor
                        app.sendEvent(sb, QHoverEvent(QEvent.HoverMove, QPointF(p_text), QPointF(p_up), QPointF(0, 0)))
                        assert sb.cursor().shape() == Qt.IBeamCursor

                assert sd.theme_combo.cursor().shape() == Qt.PointingHandCursor
                assert sd.theme_combo.view().cursor().shape() == Qt.PointingHandCursor
                assert sd.theme_combo.view().viewport().cursor().shape() == Qt.PointingHandCursor
                for le in sd.findChildren(QLineEdit):
                    assert le.cursor().shape() == Qt.IBeamCursor
                for cb in sd.findChildren(QCheckBox):
                    assert cb.cursor().shape() == Qt.PointingHandCursor
                for btn in sd.findChildren(QPushButton):
                    assert btn.cursor().shape() == Qt.PointingHandCursor
                sd.close()

                # ShopeeSyncDialog DateEdits + calendar popup
                ssd = ShopeeSyncDialog(win)
                ssd.show()
                app.processEvents()
                for de in (ssd.dt_from, ssd.dt_to):
                    assert de.lineEdit().cursor().shape() == Qt.IBeamCursor
                    assert not _SpinBoxCursorFilter.is_over_button(de, QPoint(20, de.height() // 2))
                    assert _SpinBoxCursorFilter.is_over_button(de, QPoint(de.width() - 8, de.height() // 2))
                    cal = de.calendarWidget()
                    assert all(tb.cursor().shape() == Qt.PointingHandCursor for tb in cal.findChildren(QToolButton))
                    assert all(v.cursor().shape() == Qt.PointingHandCursor for v in cal.findChildren(QAbstractItemView))
                ssd.close()

                # AddDialog
                ad = AddDialog(win)
                ad.show()
                app.processEvents()
                assert ad.text.cursor().shape() == Qt.IBeamCursor
                assert ad.text.viewport().cursor().shape() == Qt.IBeamCursor
                assert ad.username.cursor().shape() == Qt.IBeamCursor
                assert ad.courier.cursor().shape() == Qt.PointingHandCursor
                assert ad.courier.view().cursor().shape() == Qt.PointingHandCursor
                ad.close()
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_same_window_identity_fallback_different_phone_and_guards():
    import tempfile
    from pathlib import Path
    import resitrack.db as db_mod
    from resitrack.scalev_api import ScalevClient
    from resitrack.models import ST_CANCELED_BUYER, ST_COMPLETED, scalev_same_window_identity_match

    # 1. ScalevClient.extract_records preserves order_ts and order_timestamps
    recs, fbs = ScalevClient.extract_records([
        {
            "order_id": "261120ROBIN1",
            "status": "completed",
            "shipment_receipt": "SPXID06473180919B",
            "created_at": "2026-11-20T07:18:00Z",
            "destination_address": {
                "name": "Robin Soleha",
                "phone": "6285551114110",
                "address": "Jl. Adi Sucipto Tj. Puri",
                "subdistrict": "Sintang",
                "city": "Kabupaten Sintang",
                "province": "Kalimantan Barat",
            },
        },
        {
            "order_id": "261030ABDU1",
            "status": "completed",
            "shipment_receipt": "SPXID06207018369A",
            "created_at": "2026-10-30T16:15:00Z",
            "destination_address": {
                "name": "Abdullah Alkatiri Spi. Msi",
                "phone": "6282177774241",
                "address": "Jln. Asoka Kampung Lama Namlea",
                "subdistrict": "Batabual",
                "city": "Kabupaten Buru",
                "province": "Maluku",
            },
        },
    ])
    assert recs[0]["order_ts"] > 0 and recs[0]["order_timestamps"] == [recs[0]["order_ts"]]
    assert fbs[0]["order_ts"] == recs[0]["order_ts"]

    # 2. Direct helper sanity: 17-min reorder passes; 28-day diff fails
    assert scalev_same_window_identity_match(
        "Robin Soleha", "R******a", "KAB. SINTANG, KALIMANTAN BARAT", "KAB. SINTANG, KALIMANTAN BARAT",
        1795184280, 1795183260,
    )
    assert not scalev_same_window_identity_match(
        "Shakil", "S******l", "Kota Makassar, Sulawesi Selatan", "KOTA MAKASSAR, SULAWESI SELATAN",
        1795867140, 1793447280,
    )

    with tempfile.TemporaryDirectory() as td:
        db = db_mod.DB(Path(td) / "layer3.db")
        try:
            # Target 1: Canceled reorder in Kab. Sintang (17 min diff, different phone ending ..03 vs ..10)
            db.upsert({
                "resi": "SPXID06123953352B",
                "courier": "SPX",
                "buyer_username": "enh2ryl4ij",
                "recipient_name": "R******a",
                "recipient_phone": "******03",
                "city": "KAB. SINTANG, KALIMANTAN BARAT",
                "order_date": "2026-11-20 14:01",
                "status": ST_CANCELED_BUYER,
            })
            # Donor 1 (in DB)
            db.upsert({
                "resi": "SPXID06473180919B",
                "courier": "SPX",
                "buyer_username": "enh2ryl4ij",
                "recipient_name": "Robin Soleha",
                "recipient_phone": "085551114110",
                "city": "KAB. SINTANG, KALIMANTAN BARAT",
                "recipient_address": "Jl. Adi Sucipto Tj. Puri, Sintang",
                "order_date": "2026-11-20 14:18",
                "status": ST_COMPLETED,
            })

            # Target 2: Canceled reorder in Kab. Buru (50 min diff, different phone ending ..59 vs ..41)
            db.upsert({
                "resi": "ORDER-261030243FCEGV",
                "courier": "SPX",
                "buyer_username": "fiona.men",
                "recipient_name": "A******i",
                "recipient_phone": "******59",
                "city": "KAB. BURU, MALUKU",
                "order_date": "2026-10-30 22:25",
                "status": ST_CANCELED_BUYER,
            })
            # Target 3: Makassar 28 days apart (MUST stay masked!)
            db.upsert({
                "resi": "ORDER-2610313U0XG5PC",
                "courier": "SPX",
                "buyer_username": "surayaa.32",
                "recipient_name": "S******l",
                "recipient_phone": "******79",
                "city": "KOTA MAKASSAR, SULAWESI SELATAN",
                "order_date": "2026-10-31 14:48",
                "status": ST_CANCELED_BUYER,
            })
            # Donor 3 (28 days later)
            db.upsert({
                "resi": "SPXID06748058391B",
                "courier": "SPX",
                "buyer_username": "rosawir",
                "recipient_name": "Shakil",
                "recipient_phone": "081342566681",
                "city": "KOTA MAKASSAR, SULAWESI SELATAN",
                "recipient_address": "Jl. Makassar No. 1",
                "order_date": "2026-11-28 11:59",
                "status": ST_COMPLETED,
            })

            res = db.enrich_masked_by_identity(extra_candidates=recs + fbs)
            assert res["updated"] == 2
            assert set(res["updated_resis"]) == {"SPXID06123953352B", "ORDER-261030243FCEGV"}

            r1 = db.get("SPXID06123953352B")
            assert r1["recipient_name"] == "Robin Soleha"
            assert r1["recipient_phone"] == "085551114110"
            assert "Adi Sucipto" in r1["recipient_address"]

            r2 = db.get("ORDER-261030243FCEGV")
            assert r2["recipient_name"] == "Abdullah Alkatiri Spi. Msi"
            assert r2["recipient_phone"] == "082177774241"
            assert "Asoka" in r2["recipient_address"]

            r3 = db.get("ORDER-2610313U0XG5PC")
            assert r3["recipient_name"] == "S******l"

            # 3. Ambiguity guard: 2 distinct R...a customers in same city & 48h window -> skipped!
            db.upsert({
                "resi": "SPX_AMB_TARGET",
                "courier": "SPX",
                "recipient_name": "R******a",
                "recipient_phone": "******99",
                "city": "KAB. SLEMAN, YOGYAKARTA",
                "order_date": "2026-11-15 10:00",
                "status": ST_CANCELED_BUYER,
            })
            amb_cands = [
                {"recipient_name": "Rizka Amelia", "recipient_phone": "081111111101", "city": "KAB. SLEMAN, YOGYAKARTA", "order_date": "2026-11-15 11:00"},
                {"recipient_name": "Rahma Nabila", "recipient_phone": "082222222202", "city": "KAB. SLEMAN, YOGYAKARTA", "order_date": "2026-11-15 12:00"},
            ]
            amb_res = db.enrich_masked_by_identity(extra_candidates=amb_cands)
            assert amb_res["updated"] == 0
            assert amb_res["ambiguous"] >= 1
            assert db.get("SPX_AMB_TARGET")["recipient_name"] == "R******a"
        finally:
            db.close()


def test_escrow_release_contextual_date_filter_dual_calendar_ui_fit_and_note_edit():
    import json
    import tempfile
    from datetime import date, datetime
    from pathlib import Path
    from unittest import mock
    from PySide6.QtCore import QRect
    from PySide6.QtGui import QFont, QFontMetrics
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.main_window as mw_mod
    from resitrack.db import DB
    from resitrack.models import ST_COMPLETED, ST_DELIVERED, ST_TRANSIT, TrackEvent, TrackResult, row_contextual_date
    from resitrack.shopee_api import ShopeeClient
    from resitrack.theme import build_stylesheet

    # 1. ShopeeClient.escrow_release_map + sync() escrow_release_time
    sh = ShopeeClient({
        "shopee_partner_id": "123",
        "shopee_partner_key": "k",
        "shopee_shop_id": "456",
        "shopee_refresh_token": "rt",
        "shopee_access_token": "at",
        "shopee_token_expire_at": 9999999999,
    })
    ts_created = int(datetime(2026, 11, 19, 22, 37).timestamp())
    ts_released = int(datetime(2026, 11, 24, 16, 47).timestamp())

    def fake_get(path, params, _retry=True):
        if path == "/api/v2/order/get_order_list":
            return {"order_list": [{"order_sn": "261119PAYOUT01", "order_status": "COMPLETED"}], "more": False}
        if path == "/api/v2/order/get_order_detail":
            return {
                "order_list": [{
                    "order_sn": "261119PAYOUT01",
                    "order_status": "COMPLETED",
                    "create_time": ts_created,
                    "update_time": ts_released,
                    "buyer_username": "buyer_payout",
                    "shipping_carrier": "SPX",
                    "package_list": [{"package_number": "P1"}],
                    "recipient_address": {"name": "Sari", "phone": "081234567890", "city": "KOTA BEKASI", "state": "JAWA BARAT", "full_address": "Jl. Mawar 1"},
                    "item_list": [{"item_name": "Sarung", "model_name": "Hitam", "model_quantity_purchased": 1, "model_discounted_price": 100000}],
                }]
            }
        if path == "/api/v2/payment/get_escrow_list":
            return {
                "escrow_list": [{"order_sn": "261119PAYOUT01", "escrow_release_time": ts_released, "payout_amount": 95000}],
                "more": False,
            }
        if path == "/api/v2/payment/get_escrow_detail":
            return {"order_income": {"escrow_amount": 95000}}
        if path == "/api/v2/logistics/get_tracking_number":
            return {"tracking_number": "SPXID_PAYOUT_01"}
        return {}

    with mock.patch.object(sh, "get", side_effect=fake_get):
        rel = sh.escrow_release_map(days=10)
        assert rel == {"261119PAYOUT01": "2026-11-24 16:47"}
        recs = sh.sync(days=10)
        assert len(recs) == 1
        assert recs[0]["escrow_release_time"] == "2026-11-24 16:47"
        assert recs[0]["status_time"] == "2026-11-24 16:47"

    # 2. Contextual date filter per active sidebar status
    row_completed = {
        "resi": "SPX_COMP",
        "order_sn": "261119PAYOUT01",
        "order_date": "2026-11-19 22:37",
        "escrow_release_time": "2026-11-24 16:47",
        "status": ST_COMPLETED,
        "events_json": json.dumps([{"time": "2026-11-21 15:00", "description": "Pesanan tiba di alamat tujuan. diterima oleh Sari"}]),
    }
    row_delivered = {
        "resi": "SPX_DELIV",
        "order_sn": "261120DELIV01",
        "order_date": "2026-11-20 10:00",
        "status": ST_DELIVERED,
        "last_event_time": "2026-11-26 14:20",
        "events_json": json.dumps([{"time": "2026-11-26 14:20", "description": "Pesanan tiba di alamat tujuan. diterima oleh Budi"}]),
    }
    assert row_contextual_date(row_completed, "") == date(2026, 11, 19)
    assert row_contextual_date(row_completed, ST_COMPLETED) == date(2026, 11, 24)
    assert row_contextual_date(row_delivered, "") == date(2026, 11, 20)
    assert row_contextual_date(row_delivered, ST_DELIVERED) == date(2026, 11, 26)

    # 3. UI checks: DualCalendarRangeWidget 2-click range, SegBtn fit, Inspector fit, Note edit icon
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "v130.db"
        settings_path = tmp / "settings.json"
        settings_path.write_text('{"theme": "light", "inspector_open": true}', encoding="utf-8")

        db = DB(db_path)
        try:
            db.upsert({
                "resi": "SPXID_PAYOUT_01",
                "courier": "SPX",
                "order_sn": "261119PAYOUT01",
                "buyer_username": "ghizeell",
                "recipient_name": "Ichwan Ridwan Kosasih",
                "recipient_phone": "081320010876",
                "city": "KAB. BEKASI, JAWA BARAT",
                "recipient_address": "Puri Cikarang Hijau Blok F4 no 7 RT 006 RW 010, Cikarang Utara",
                "product": "MasKo - Sarung Instan Kekinian Cover Casing Bisa COD fleksibel (Hitam,Jumbo)",
                "order_date": "2026-11-19 22:37",
                "escrow_release_time": "2026-11-24 16:47",
                "status": ST_COMPLETED,
                "order_status": "COMPLETED",
            })
            db.upsert({
                "resi": "SPXID06729137211B",
                "courier": "SPX",
                "order_sn": "261119PAYOUT02",
                "buyer_username": "nazma42",
                "recipient_name": "Ichwan Ridwan Kosasih",
                "recipient_phone": "081320010876",
                "city": "KAB. BEKASI, JAWA BARAT",
                "order_date": "2026-11-19 21:00",
                "status": ST_COMPLETED,
                "order_status": "COMPLETED",
            })
            # Unidentified customer rows (empty + masked initials)
            db.upsert({
                "resi": "SPX_BLANK_CUST",
                "courier": "SPX",
                "order_sn": "261201RDMG1AY9",
                "buyer_username": "putri2418",
                "order_date": "2026-12-01 22:48",
                "status": ST_TRANSIT,
            })
            db.upsert({
                "resi": "SPX_INIT_CUST",
                "courier": "SPX",
                "order_sn": "261120RXDNYWXH",
                "buyer_username": "enh2ryl4ij",
                "recipient_name": "R******a",
                "recipient_phone": "******03",
                "order_date": "2026-11-20 14:01",
            })
            db.save_tracking(
                "SPX_INIT_CUST",
                TrackResult(
                    resi="SPX_INIT_CUST",
                    courier="SPX",
                    status=ST_DELIVERED,
                    last_event="Pesanan tiba di alamat tujuan.",
                    last_time="2026-11-26 14:20",
                    events=[TrackEvent("2026-11-26 14:20", "Pesanan tiba di alamat tujuan.")],
                ),
            )
            assert db.has_completed_missing_escrow_time() is True
            assert db.update_escrow_release_times({"261119PAYOUT02": "2026-11-25 10:00"}) == 1
        finally:
            db.close()

        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        try:
            cfg.DB_PATH = db_path
            cfg.SETTINGS_PATH = settings_path
            mw_mod.load_settings = lambda: dict(cfg.DEFAULTS, auto_refresh_minutes=0, inspector_open=True)
            mw_mod.save_settings = lambda s: None

            app = QApplication.instance() or QApplication([])
            app.setStyleSheet(build_stylesheet(False))
            win = mw_mod.MainWindow(auto_sync=False)
            try:
                win.resize(1280, 760)
                win.show()
                app.processEvents()

                # Segmented bar fit check (even with 3-digit count "Semua · 376")
                win._seg_all.setText("Semua · 376")
                win._fit_seg_btn(win._seg_all)
                app.processEvents()
                f_b = QFont(win._seg_all.font())
                f_b.setWeight(QFont.DemiBold)
                assert win._seg_all.width() >= QFontMetrics(f_b).horizontalAdvance("Semua · 376") + 20

                # BuyerCellDelegate subtitle & edit-note icon rules
                cell_r = QRect(0, 0, 176, 60)
                row_full = win.db.get("SPXID_PAYOUT_01")
                row_blank = win.db.get("SPX_BLANK_CUST")
                row_init = win.db.get("SPX_INIT_CUST")
                assert mw_mod.BuyerCellDelegate.display_sub_info(row_full) == ("Ichwan Ridwan Kosasih (081320010876)", True, False)
                assert mw_mod.BuyerCellDelegate.note_edit_rect(cell_r, row_full, win.table.font()).isEmpty()

                assert mw_mod.BuyerCellDelegate.display_sub_info(row_blank) == ("", False, True)
                assert not mw_mod.BuyerCellDelegate.note_edit_rect(cell_r, row_blank, win.table.font()).isEmpty()

                assert mw_mod.BuyerCellDelegate.display_sub_info(row_init) == ("", False, True)
                assert not mw_mod.BuyerCellDelegate.note_edit_rect(cell_r, row_init, win.table.font()).isEmpty()

                # Custom note saved via _edit_customer_note replaces blank/censored subtitle
                with mock.patch.object(mw_mod.CustomerNoteDialog, "get_note", return_value=("Order from Shopee", True)):
                    win._edit_customer_note("SPX_BLANK_CUST")
                row_blank_upd = win.db.get("SPX_BLANK_CUST")
                assert mw_mod.BuyerCellDelegate.display_sub_info(row_blank_upd) == ("Order from Shopee", False, True)

                # TextPromptDialog cursors: IBeam on input, PointingHand on clear/Simpan/Batal buttons
                from PySide6.QtWidgets import QDialogButtonBox, QToolButton
                from resitrack.dialogs import TextPromptDialog
                tdlg = TextPromptDialog(win, title="Catatan Orderan", label="Catatan:", text="abc")
                tdlg.show()
                app.processEvents()
                assert tdlg.input.cursor().shape() == mw_mod.Qt.IBeamCursor
                clr_tbs = [tb for tb in tdlg.input.findChildren(QToolButton) if tb.defaultAction() and tb.defaultAction().objectName() == "_q_qlineeditclearaction"]
                assert clr_tbs and clr_tbs[0].cursor().shape() == mw_mod.Qt.PointingHandCursor
                tbb = tdlg.findChild(QDialogButtonBox)
                assert tbb.button(QDialogButtonBox.Ok).cursor().shape() == mw_mod.Qt.PointingHandCursor
                assert tbb.button(QDialogButtonBox.Cancel).cursor().shape() == mw_mod.Qt.PointingHandCursor
                tdlg.close()

                # HoverTableView element-only hand cursor & click-to-open-detail (whitespace stays ArrowCursor & doesn't open)
                from PySide6.QtCore import QPoint, QPointF
                from PySide6.QtGui import QMouseEvent
                win._on_nav_clicked("", "")
                app.processEvents()
                win.close_inspector(save=False)
                assert win.inspector.isHidden()

                idx0 = win.proxy.index(0, mw_mod.COL["buyer"])
                vr0 = win.table.visualRect(idx0)
                pt_text = vr0.topLeft() + QPoint(24, 18)
                pt_empty = QPoint(vr0.right() - 4, vr0.center().y())

                # Empty whitespace -> ArrowCursor & click does NOT open inspector
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseMove, QPointF(pt_empty), QPointF(pt_empty),
                    mw_mod.Qt.NoButton, mw_mod.Qt.NoButton, mw_mod.Qt.NoModifier,
                ))
                assert win.table.viewport().cursor().shape() == mw_mod.Qt.ArrowCursor
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress, QPointF(pt_empty), QPointF(pt_empty),
                    mw_mod.Qt.LeftButton, mw_mod.Qt.LeftButton, mw_mod.Qt.NoModifier,
                ))
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease, QPointF(pt_empty), QPointF(pt_empty),
                    mw_mod.Qt.LeftButton, mw_mod.Qt.NoButton, mw_mod.Qt.NoModifier,
                ))
                assert win.inspector.isHidden()

                # Text element -> PointingHandCursor & click opens inspector
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseMove, QPointF(pt_text), QPointF(pt_text),
                    mw_mod.Qt.NoButton, mw_mod.Qt.NoButton, mw_mod.Qt.NoModifier,
                ))
                assert win.table.viewport().cursor().shape() == mw_mod.Qt.PointingHandCursor
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseButtonPress, QPointF(pt_text), QPointF(pt_text),
                    mw_mod.Qt.LeftButton, mw_mod.Qt.LeftButton, mw_mod.Qt.NoModifier,
                ))
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseButtonRelease, QPointF(pt_text), QPointF(pt_text),
                    mw_mod.Qt.LeftButton, mw_mod.Qt.NoButton, mw_mod.Qt.NoModifier,
                ))
                assert win.inspector.isVisible()

                # Inspector width & right-edge non-clipping + Tgl Dana Cair
                win._select_and_focus_resi("SPXID_PAYOUT_01")
                app.processEvents()
                assert win.inspector._body.width() <= win.inspector._scroll.viewport().width()
                assert win.inspector._courier_tag.geometry().right() <= win.inspector.width()
                assert win.inspector._lbl_escrow_date.isVisible()
                assert "24 Nov 2026" in win.inspector._lbl_escrow_date.text()

                # DualCalendarRangeWidget 2-click range selection + contextual status filtering
                pop = win._filter_popover
                pop._set_tab(1)
                assert pop.width() == 656
                d_start = date(2026, 11, 24)
                d_end = date(2026, 11, 27)
                # Click end first then start -> auto-sorts to d_start..d_end
                pop._cal_picker.click_date(d_end)
                pop._cal_picker.click_date(d_start)
                app.processEvents()

                # Active status = Selesai - Dana Cair (ST_COMPLETED): matches Nov 24 & Nov 25 payout dates!
                win._on_nav_clicked("selesai", ST_COMPLETED)
                app.processEvents()
                vis_comp = {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())}
                assert vis_comp == {"SPXID_PAYOUT_01", "SPXID06729137211B"}

                # Active status = Terkirim (ST_DELIVERED): order created Nov 20, delivered Nov 26 -> matches Nov 24..27!
                win._on_nav_clicked("berjalan", ST_DELIVERED)
                app.processEvents()
                vis_deliv = {win.proxy.index(i, 0).data(mw_mod.Qt.UserRole) for i in range(win.proxy.rowCount())}
                assert vis_deliv == {"SPX_INIT_CUST"}
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


def test_escrow_promotion_active_order_sync_and_calendar_autoclose():
    import tempfile
    from PySide6.QtCore import QDate
    from PySide6.QtWidgets import QApplication
    from resitrack.models import ST_CANCELED_BUYER
    from resitrack.db import DB
    from resitrack.shopee_api import ShopeeClient
    from resitrack.workers import ShopeeSyncWorker
    from resitrack.main_window import FilterPopover

    app = QApplication.instance() or QApplication([])

    with tempfile.TemporaryDirectory() as td:
        db_path = os.path.join(td, "test_sync.db")
        db = DB(db_path)
        try:
            def _fetch(resi):
                return db.conn.execute(
                    "SELECT status, order_status, escrow_release_time FROM shipments WHERE resi=?",
                    (resi,),
                ).fetchone()

            # 1. update_escrow_release_times promotes non-RTS/non-canceled active rows
            db.upsert({
                "resi": "SPX1",
                "order_sn": "ORD-DELIV",
                "courier": "SPX",
                "status": ST_DELIVERED,
                "order_status": "TO_CONFIRM_RECEIVE",
                "last_update_source": "Shopee Open API",
            })
            db.upsert({
                "resi": "SPX2",
                "order_sn": "ORD-RTS",
                "courier": "SPX",
                "status": ST_RTS_BALSIS,
                "order_status": "",
                "last_update_source": "Shopee Open API",
            })
            db.upsert({
                "resi": "SPX3",
                "order_sn": "ORD-CANCEL",
                "courier": "SPX",
                "status": ST_CANCELED_BUYER,
                "order_status": "CANCELLED",
                "last_update_source": "Shopee Open API",
            })
            db.update_escrow_release_times({
                "ORD-DELIV": "2026-11-29 14:00",
                "ORD-RTS": "2026-11-29 15:00",
                "ORD-CANCEL": "2026-11-29 16:00",
            })
            r_deliv = _fetch("SPX1")
            r_rts = _fetch("SPX2")
            r_can = _fetch("SPX3")
            assert r_deliv[0] == ST_COMPLETED
            assert r_deliv[1] == "COMPLETED"
            assert r_deliv[2] == "2026-11-29 14:00"
            assert r_rts[0] == ST_RTS_BALSIS
            assert r_can[0] == ST_CANCELED_BUYER

            # 2. active_order_sns & refresh_order_statuses + apply_shopee_order_updates
            db.upsert({
                "resi": "SPX4",
                "order_sn": "ORD-TRANSIT",
                "courier": "SPX",
                "status": ST_TRANSIT,
                "order_status": "SHIPPED",
                "last_update_source": "Shopee Open API",
            })
            db.upsert({
                "resi": "SPX5",
                "order_sn": "ORD-ARCHIVED",
                "courier": "SPX",
                "status": ST_TRANSIT,
                "order_status": "SHIPPED",
                "last_update_source": "Shopee Open API",
            })
            db.conn.execute("UPDATE shipments SET archived=1 WHERE order_sn='ORD-ARCHIVED'")
            db.conn.commit()
            assert set(db.active_order_sns()) == {"ORD-RTS", "ORD-TRANSIT"}

            db.upsert({
                "resi": "SPX6",
                "order_sn": "ORD-STALE",
                "courier": "SPX",
                "status": ST_DELIVERED,
                "order_status": "TO_CONFIRM_RECEIVE",
                "last_update_source": "Shopee Open API",
            })

            shopee_cfg = {
                "shopee_partner_id": "123",
                "shopee_partner_key": "partner_key",
                "shopee_access_token": "access_token",
                "shopee_refresh_token": "refresh_token",
                "shopee_shop_id": "456",
            }
            client = ShopeeClient(dict(shopee_cfg))
            orig_details = ShopeeClient.order_details

            def fake_details(self, order_sns, *args, **kwargs):
                res = []
                for sn in order_sns:
                    if sn == "ORD-TRANSIT":
                        res.append({
                            "order_sn": "ORD-TRANSIT",
                            "order_status": "CANCELLED",
                            "cancel_by": "buyer",
                            "cancel_reason": "Changed mind",
                            "update_time": 1796000000,
                        })
                    elif sn == "ORD-STALE":
                        res.append({
                            "order_sn": "ORD-STALE",
                            "order_status": "COMPLETED",
                            "update_time": 1796000100,
                        })
                    elif sn == "ORD-OLDER":
                        res.append({
                            "order_sn": "ORD-OLDER",
                            "order_status": "COMPLETED",
                            "update_time": 1796000200,
                        })
                return res

            ShopeeClient.order_details = fake_details
            try:
                updates = client.refresh_order_statuses(
                    ["ORD-TRANSIT", "ORD-STALE"],
                    release_map={"ORD-STALE": "2026-11-30 10:00"},
                )
                cnt, _ = db.apply_shopee_order_updates(updates)
                assert cnt == 2
                assert _fetch("SPX4")[0] == ST_CANCELED_BUYER
                assert _fetch("SPX4")[1] == "CANCELLED"
                assert _fetch("SPX6")[0] == ST_COMPLETED
                assert _fetch("SPX6")[1] == "COMPLETED"
                assert _fetch("SPX6")[2] == "2026-11-30 10:00"

                # 3. ShopeeSyncWorker refreshes active_order_sns missing from recent sync()
                db.upsert({
                    "resi": "SPX7",
                    "order_sn": "ORD-OLDER",
                    "courier": "SPX",
                    "status": ST_DELIVERED,
                    "order_status": "TO_CONFIRM_RECEIVE",
                    "last_update_source": "Shopee Open API",
                })
                orig_sync = ShopeeClient.sync
                orig_escrow = ShopeeClient.escrow_release_map
                ShopeeClient.sync = lambda self, *a, **kw: []
                ShopeeClient.escrow_release_map = lambda self, *a, **kw: {"ORD-OLDER": "2026-11-30 12:00"}
                try:
                    worker = ShopeeSyncWorker(
                        db,
                        client,
                        days=2,
                    )
                    worker.run()
                    r_older = _fetch("SPX7")
                    assert r_older[0] == ST_COMPLETED
                    assert r_older[1] == "COMPLETED"
                    assert r_older[2] == "2026-11-30 12:00"
                finally:
                    ShopeeClient.sync = orig_sync
                    ShopeeClient.escrow_release_map = orig_escrow
            finally:
                ShopeeClient.order_details = orig_details
        finally:
            db.close()

    # 4. FilterPopover auto-closes after 2nd date click
    from datetime import date
    pop = FilterPopover()
    try:
        pop.show()
        app.processEvents()
        assert pop.isVisible()
        pop._cal_picker.click_date(date(2026, 11, 29))
        app.processEvents()
        assert pop.isVisible()
        pop._cal_picker.click_date(date(2026, 11, 30))
        app.processEvents()
        assert not pop.isVisible()
    finally:
        pop.close()


def test_customer_note_tag_dialog_and_badge():
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtWidgets import QApplication
    from resitrack.dialogs import CustomerNoteDialog
    from resitrack.main_window import BuyerCellDelegate

    app = QApplication.instance() or QApplication([])

    # Default empty -> Order from Shopee selected, custom_input hidden
    dlg = CustomerNoteDialog(None, buyer_label="buyer_x", current_note="")
    dlg.show()
    app.processEvents()
    try:
        assert dlg._opt_buttons["Order from Shopee"].isChecked()
        assert not dlg.custom_input.isVisible()
        assert not dlg.clear_btn.isVisible()
        assert dlg.selected_note() == "Order from Shopee"
        assert dlg.custom_input.cursor().shape() == Qt.IBeamCursor
        assert dlg.save_btn.cursor().shape() == Qt.PointingHandCursor

        # Switch to Spam -> custom_input stays hidden
        dlg._opt_buttons["Spam"].click()
        app.processEvents()
        assert dlg._opt_buttons["Spam"].isChecked()
        assert not dlg.custom_input.isVisible()
        assert dlg.selected_note() == "Spam"

        # Switch to Custom -> custom_input appears
        dlg._opt_buttons["Custom"].click()
        app.processEvents()
        assert dlg._opt_buttons["Custom"].isChecked()
        assert dlg.custom_input.isVisible()
        dlg.custom_input.setText("  VIP Reseller  ")
        assert dlg.selected_note() == "VIP Reseller"
    finally:
        dlg.close()

    # Existing custom note pre-selects Custom and shows clear_btn
    dlg2 = CustomerNoteDialog(None, buyer_label="buyer_y", current_note="Langganan COD")
    dlg2.show()
    app.processEvents()
    try:
        assert dlg2._opt_buttons["Custom"].isChecked()
        assert dlg2.custom_input.isVisible()
        assert dlg2.custom_input.text() == "Langganan COD"
        assert dlg2.clear_btn.isVisible()
        dlg2._on_clear_label()
        assert dlg2.selected_note() == ""
    finally:
        dlg2.close()

    # Tag styles & non-overlapping edit icon geometry
    s_shp = BuyerCellDelegate.note_tag_style("Order from Shopee", True)
    s_spm = BuyerCellDelegate.note_tag_style("Spam", True)
    s_cst = BuyerCellDelegate.note_tag_style("VIP Reseller", True)
    assert len({s_shp, s_spm, s_cst}) == 3

    cell = QRect(0, 0, 220, 56)
    row = {"buyer_username": "andi", "recipient_name": "A****i", "recipient_phone": "****89", "note": "Order from Shopee"}
    tag_r = BuyerCellDelegate.note_tag_rect(cell, "Order from Shopee", app.font())
    edit_r = BuyerCellDelegate.note_edit_rect(cell, row, app.font())
    assert not tag_r.isEmpty() and not edit_r.isEmpty()
    assert edit_r.left() > tag_r.right()


def test_sidebar_from_shopee_spam_filters_and_faq_dialog():
    import tempfile
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    import resitrack.config as cfg
    import resitrack.main_window as mw_mod
    from resitrack.dialogs import FaqDialog
    from resitrack.models import CAT_OTHER, FILTER_NOTE_SHOPEE, FILTER_NOTE_SPAM, ST_DELIVERED

    app = QApplication.instance() or QApplication([])

    with tempfile.TemporaryDirectory() as td:
        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        cfg.DB_PATH = mw_mod.Path(td) / "rt.db"
        cfg.SETTINGS_PATH = mw_mod.Path(td) / "settings.json"
        mw_mod.load_settings = lambda: {"theme": "dark"}
        mw_mod.save_settings = lambda s: None
        try:
            win = mw_mod.MainWindow(auto_sync=False)
            try:
                win.db.upsert({
                    "resi": "SPX_NOTE_1",
                    "order_sn": "ORD_N1",
                    "courier": "SPX",
                    "buyer_username": "b1",
                    "recipient_name": "A****i",
                    "recipient_phone": "****11",
                    "status": ST_DELIVERED,
                    "note": "Order from Shopee",
                })
                win.db.upsert({
                    "resi": "SPX_NOTE_2",
                    "order_sn": "ORD_N2",
                    "courier": "SPX",
                    "buyer_username": "b2",
                    "recipient_name": "B****o",
                    "recipient_phone": "****22",
                    "status": ST_DELIVERED,
                    "note": "Spam",
                })
                win.db.upsert({
                    "resi": "SPX_NOTE_3",
                    "order_sn": "ORD_N3",
                    "courier": "SPX",
                    "buyer_username": "b3",
                    "recipient_name": "C****u",
                    "recipient_phone": "****33",
                    "status": ST_DELIVERED,
                    "note": "Custom VIP",
                })
                win.reload()
                app.processEvents()

                assert win._note_shopee_nav_btn._cnt.text() == "1"
                assert win._note_spam_nav_btn._cnt.text() == "1"

                win._on_nav_clicked(CAT_OTHER, FILTER_NOTE_SHOPEE)
                app.processEvents()
                assert win.proxy.rowCount() == 1
                assert win.proxy.index(0, mw_mod.COL["resi"]).data() == "SPX_NOTE_1"

                win._on_nav_clicked(CAT_OTHER, FILTER_NOTE_SPAM)
                app.processEvents()
                assert win.proxy.rowCount() == 1
                assert win.proxy.index(0, mw_mod.COL["resi"]).data() == "SPX_NOTE_2"

                # Bottom sidebar layout: Panduan & FAQ, Pengaturan, Tema
                assert win.btn_faq.objectName() == "RailUtilBtn"
                assert win.btn_settings.objectName() == "RailUtilBtn"
                assert win.btn_theme.objectName() == "RailThemeBtn"
                assert win.btn_theme.height() <= win.btn_settings.height()
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save

    # FaqDialog search & category filtering
    faq = FaqDialog(None)
    faq.show()
    app.processEvents()
    try:
        assert faq.search_input.cursor().shape() == Qt.IBeamCursor
        assert faq.close_btn.cursor().shape() == Qt.PointingHandCursor
        all_vis = sum(1 for _, _, _, c in faq._card_widgets if c.isVisible())
        assert all_vis == len(faq._card_widgets)

        faq.search_input.setText("spam")
        app.processEvents()
        spam_vis = sum(1 for _, _, _, c in faq._card_widgets if c.isVisible())
        assert 1 <= spam_vis < all_vis

        faq.search_input.setText("zzzz_tidak_ada_xyz")
        app.processEvents()
        assert faq._empty_lbl.isVisible()
    finally:
        faq.close()


def test_cursor_persistence_wheel_leave_hide_and_theme_switch():
    import tempfile
    from datetime import date
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication, QToolButton
    import resitrack.config as cfg
    import resitrack.main_window as mw_mod
    from resitrack.calendar_picker import DualCalendarRangeWidget
    from resitrack.models import ST_DELIVERED

    app = QApplication.instance() or QApplication([])

    # 1. _MonthGridWidget resets cursor on hideEvent
    cal = DualCalendarRangeWidget()
    cal.show()
    app.processEvents()
    try:
        grid0 = cal._grid_left
        grid0.setCursor(Qt.PointingHandCursor)
        assert grid0.cursor().shape() == Qt.PointingHandCursor
        cal.hide()
        app.processEvents()
        assert grid0.cursor().shape() == Qt.ArrowCursor
    finally:
        cal.close()

    # 2. HoverTableView viewport leave & theme switch preserve cursor rules
    with tempfile.TemporaryDirectory() as td:
        old_cfg_db, old_cfg_set = cfg.DB_PATH, cfg.SETTINGS_PATH
        old_load, old_save = mw_mod.load_settings, mw_mod.save_settings
        cfg.DB_PATH = mw_mod.Path(td) / "rt.db"
        cfg.SETTINGS_PATH = mw_mod.Path(td) / "settings.json"
        mw_mod.load_settings = lambda: {"theme": "dark"}
        mw_mod.save_settings = lambda s: None
        try:
            win = mw_mod.MainWindow(auto_sync=False)
            win.show()
            try:
                win.db.upsert({
                    "resi": "SPX_CUR_1",
                    "order_sn": "ORD_CUR_1",
                    "courier": "SPX",
                    "buyer_username": "buyer_cur",
                    "recipient_name": "Budi Santoso",
                    "recipient_phone": "08123456789",
                    "status": ST_DELIVERED,
                })
                win.reload()
                app.processEvents()

                idx0 = win.proxy.index(0, mw_mod.COL["buyer"])
                vr0 = win.table.visualRect(idx0)
                pt_text = vr0.topLeft() + QPoint(24, 18)
                app.sendEvent(win.table.viewport(), QMouseEvent(
                    QMouseEvent.Type.MouseMove, QPointF(pt_text), QPointF(pt_text),
                    Qt.NoButton, Qt.NoButton, Qt.NoModifier,
                ))
                assert win.table.viewport().cursor().shape() == Qt.PointingHandCursor
                assert win.table.hovered_row == 0

                # Leaving viewport (e.g. onto header/scrollbar) resets hover & cursor
                app.sendEvent(win.table.viewport(), QEvent(QEvent.Type.Leave))
                assert win.table.viewport().cursor().shape() == Qt.ArrowCursor
                assert win.table.hovered_row == -1

                # Theme switch preserves IBeam on search, PointingHand on clear btn & nav buttons
                win.search.setText("SPX")
                win.apply_theme("light")
                app.processEvents()
                assert win.search.cursor().shape() == Qt.IBeamCursor
                clr_tbs = [
                    tb for tb in win.search.findChildren(QToolButton)
                    if tb.defaultAction() and tb.defaultAction().objectName() == "_q_qlineeditclearaction"
                ]
                assert clr_tbs and clr_tbs[0].cursor().shape() == Qt.PointingHandCursor
                assert win.btn_settings.cursor().shape() == Qt.PointingHandCursor
                assert win.btn_faq.cursor().shape() == Qt.PointingHandCursor
            finally:
                win.close()
                win.db.close()
        finally:
            cfg.DB_PATH, cfg.SETTINGS_PATH = old_cfg_db, old_cfg_set
            mw_mod.load_settings, mw_mod.save_settings = old_load, old_save


if __name__ == "__main__":
    import gc
    from PySide6.QtWidgets import QApplication
    from resitrack.icons import clear_cache

    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)

    app = QApplication.instance()
    if app is not None:
        for w in list(app.topLevelWidgets()):
            try:
                w.close()
                w.deleteLater()
            except Exception:
                pass
        app.processEvents()
    clear_cache()
    gc.collect()
