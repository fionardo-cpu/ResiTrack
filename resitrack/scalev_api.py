"""Scalev Open API v3 client for customer name, phone & address enrichment."""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

import requests

from .couriers import normalize_resi
from .importer import _compose_scalev_address, _normalize_scalev_phone
from .models import TrackingError


class ScalevError(TrackingError):
    """Raised on Scalev API configuration, authentication, or request failure."""


def _parse_iso_ts(val: Any) -> int:
    """Parse ISO-8601 datetime string or numeric timestamp into UTC/epoch seconds (0 if unknown)."""
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, (int, float)):
        v = int(val)
        return v // 1000 if v > 10_000_000_000 else v
    s = str(val).strip()
    if not s:
        return 0
    try:
        clean = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        return int(dt.timestamp())
    except ValueError:
        pass
    s_base = re.sub(r"\.\d+.*$", "", s).rstrip("Z")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return int(datetime.strptime(s_base[:19], fmt).timestamp())
        except ValueError:
            continue
    return 0


def _pick_first_str(sources: list[dict], keys: tuple[str, ...]) -> str:
    """Return first non-empty string value across candidate dicts and key names."""
    for src in sources:
        if not isinstance(src, dict):
            continue
        for k in keys:
            val = src.get(k)
            if isinstance(val, str):
                s = re.sub(r"\s+", " ", val).strip()
                if s and s.upper() not in ("-", "NONE", "NULL", "NAN"):
                    return s
            elif isinstance(val, (int, float)) and not isinstance(val, bool):
                return str(int(val)) if isinstance(val, float) and val.is_integer() else str(val)
    return ""


class ScalevClient:
    """Read-only Scalev Open API v3 client using Bearer token (`order:list`, `order:read`)."""

    DEFAULT_HOST = "https://api.scalev.com"
    ORDER_LIST_COLUMNS = "shipment_receipt,destination_address,shipment_status"

    def __init__(self, settings: dict):
        self.s = settings
        self.api_key = str(settings.get("scalev_api_key") or "").strip()
        host = str(settings.get("scalev_api_host") or self.DEFAULT_HOST).strip().rstrip("/")
        if host and not host.startswith(("http://", "https://")):
            host = f"https://{host}"
        self.host = host or self.DEFAULT_HOST
        self.http = requests.Session()
        self.http.headers.update({
            "Accept": "application/json",
            "User-Agent": "ResiTrack/1.2",
        })
        if self.api_key:
            self.http.headers["Authorization"] = f"Bearer {self.api_key}"
        self._resolved_orders_path: str = ""

    def configured(self) -> bool:
        return bool(self.api_key)

    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        if not self.configured():
            raise ScalevError("Scalev API Key belum diisi di Pengaturan > Scalev API.")
        url = f"{self.host}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json"}
        try:
            r = self.http.get(url, params=params or {}, headers=headers, timeout=25)
        except requests.RequestException as e:
            raise ScalevError(f"Koneksi ke Scalev gagal: {e}") from e

        if r.status_code == 401:
            raise ScalevError("Scalev API Key tidak valid atau kedaluwarsa (HTTP 401).")
        if r.status_code == 403:
            raise ScalevError(
                "Akses ditolak Scalev API (HTTP 403). Pastikan API Key memiliki scope 'order:list' dan 'order:read'."
            )
        if r.status_code == 404:
            raise ScalevError(f"Endpoint Scalev tidak ditemukan: {path} (HTTP 404).")
        if r.status_code >= 400:
            raise ScalevError(f"Scalev API HTTP {r.status_code}: {(r.text or '')[:180]}")

        try:
            payload = r.json()
        except ValueError as e:
            raise ScalevError(f"Respon Scalev bukan JSON valid (HTTP {r.status_code}).") from e
        return payload if isinstance(payload, dict) else {"data": payload}

    def _resolve_business_info(self) -> tuple[str, str]:
        """Try /v3/me to discover (business_unique_id, business_name); returns ('', '') if unavailable."""
        try:
            me = self._get("/v3/me")
        except ScalevError:
            return "", ""
        data = me.get("data") if isinstance(me.get("data"), dict) else me
        if not isinstance(data, dict):
            return "", ""
        cur_biz = data.get("current_business") or data.get("business") or {}
        if isinstance(cur_biz, dict):
            uid = str(cur_biz.get("unique_id") or cur_biz.get("id") or "").strip()
            bname = str(cur_biz.get("name") or cur_biz.get("business_name") or "").strip()
            if uid:
                return uid, bname
        uid = str(data.get("business_unique_id") or data.get("unique_id") or "").strip()
        bname = str(data.get("business_name") or data.get("name") or "").strip()
        return uid, bname

    def _get_orders_page(self, params: dict) -> dict[str, Any]:
        """Fetch an orders page trying /v3/orders first, falling back to /v3/businesses/{b_uid}/orders on 404."""
        if self._resolved_orders_path:
            return self._get(self._resolved_orders_path, params)
        try:
            resp = self._get("/v3/orders", params)
            self._resolved_orders_path = "/v3/orders"
            return resp
        except ScalevError as e:
            if "HTTP 404" not in str(e):
                raise
            b_uid, _b_name = self._resolve_business_info()
            if not b_uid:
                raise ScalevError(
                    "Endpoint /v3/orders mengembalikan HTTP 404 dan business ID tidak ditemukan "
                    "(aktifkan scope 'business:read' atau periksa Host Scalev API)."
                ) from e
            biz_path = f"/v3/businesses/{b_uid}/orders"
            resp = self._get(biz_path, params)
            self._resolved_orders_path = biz_path
            return resp

    @staticmethod
    def _unpack_page(payload: dict[str, Any]) -> tuple[list[dict], bool, str]:
        """Extract (items, has_next, next_cursor) from standard or nested Scalev v3 response envelopes."""
        raw_data = payload.get("data")
        items: list[dict] = []
        meta = payload
        if isinstance(raw_data, list):
            items = [x for x in raw_data if isinstance(x, dict)]
        elif isinstance(raw_data, dict):
            meta = raw_data
            cand = raw_data.get("results") or raw_data.get("items") or raw_data.get("orders") or raw_data.get("data")
            if isinstance(cand, list):
                items = [x for x in cand if isinstance(x, dict)]
        elif isinstance(payload.get("results"), list):
            items = [x for x in payload["results"] if isinstance(x, dict)]

        has_next = bool(payload.get("has_next") if "has_next" in payload else meta.get("has_next"))
        next_cursor = str(
            payload.get("next_cursor") if payload.get("next_cursor") is not None else (meta.get("next_cursor") or "")
        ).strip()
        if not next_cursor:
            has_next = False
        return items, has_next, next_cursor

    def test_connection(self) -> str:
        """Verify API key & read access and return human-readable status."""
        self._resolved_orders_path = ""
        resp = self._get_orders_page({"page_size": 1, "columns": self.ORDER_LIST_COLUMNS})
        items, _hn, _nc = self._unpack_page(resp)
        _uid, b_name = self._resolve_business_info()
        label = b_name or (f"{len(items)} sampel order terbaca" if items else "order:list aktif")
        return f"Terhubung ke Scalev API ({label})."

    def list_orders(self, days: int = 30, max_pages: int = 40, progress=None) -> list[dict]:
        """Fetch recent orders across cursor-paginated /v3/orders pages."""
        cutoff_ts = int(time.time()) - max(1, int(days)) * 86400 if days and days > 0 else 0
        out: list[dict] = []
        cursor = ""
        seen_cursors: set[str] = set()

        for page in range(1, max(1, int(max_pages)) + 1):
            params: dict[str, Any] = {"page_size": 25, "columns": self.ORDER_LIST_COLUMNS}
            if cursor:
                params["next_cursor"] = cursor
            if progress:
                progress(f"Menarik Scalev API (halaman {page})...")
            payload = self._get_orders_page(params)
            items, has_next, next_cursor = self._unpack_page(payload)
            if not items:
                break
            out.extend(items)

            if cutoff_ts > 0:
                page_ts = [
                    ts for ts in (
                        _parse_iso_ts(
                            o.get("last_updated_at")
                            or o.get("updated_at")
                            or o.get("created_at")
                            or o.get("draft_time")
                            or o.get("shipped_time")
                        )
                        for o in items
                    )
                    if ts > 0
                ]
                if page_ts and max(page_ts) < cutoff_ts:
                    break

            if not has_next or not next_cursor or next_cursor in seen_cursors:
                break
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return out

    @staticmethod
    def extract_records(orders: list[dict]) -> tuple[list[dict], list[dict]]:
        """Normalize Scalev API orders into (resi_records, fallback_customers)."""
        by_resi: dict[str, dict] = {}
        is_canceled_by_resi: dict[str, bool] = {}
        ordered_recs: list[dict] = []
        fb_by_cust: dict[tuple[str, str], dict] = {}
        fallback_customers: list[dict] = []

        for o in orders or []:
            if not isinstance(o, dict):
                continue
            dest = o.get("destination_address") if isinstance(o.get("destination_address"), dict) else {}
            ship = o.get("shipping_details") if isinstance(o.get("shipping_details"), dict) else {}
            shipment = o.get("shipment") if isinstance(o.get("shipment"), dict) else {}
            cust = o.get("customer") if isinstance(o.get("customer"), dict) else {}
            loc = dest.get("location") if isinstance(dest.get("location"), dict) else (
                o.get("location") if isinstance(o.get("location"), dict) else {}
            )

            name_sources = [dest, o, cust]
            addr_sources = [dest, loc, o]
            resi_sources = [ship, shipment, o]

            name = _pick_first_str(name_sources, ("name", "customer_name", "recipient_name", "receiver_name"))
            raw_phone = _pick_first_str(name_sources, ("phone", "customer_phone", "recipient_phone", "whatsapp"))
            phone = _normalize_scalev_phone(raw_phone)

            raw_addr = _pick_first_str(addr_sources, ("address", "street_address", "full_address", "shipping_address"))
            raw_sub = _pick_first_str(addr_sources, ("subdistrict_name", "subdistrict", "kecamatan"))
            raw_city = _pick_first_str(addr_sources, ("city_name", "city", "district_name", "district", "kota"))
            raw_prov = _pick_first_str(addr_sources, ("province_name", "province", "state", "provinsi"))
            raw_zip = _pick_first_str(addr_sources, ("postal_code", "zip_code", "zipcode"))
            full_addr, city_region = _compose_scalev_address(raw_addr, raw_sub, raw_city, raw_prov, raw_zip)
            order_ts = _parse_iso_ts(o.get("created_at") or o.get("draft_time") or o.get("last_updated_at"))

            if name and phone and "*" not in name and "*" not in phone:
                dg = re.sub(r"\D", "", phone)
                if dg.startswith("628") and len(dg) >= 10:
                    dg = "0" + dg[2:]
                if len(dg) >= 2:
                    ck = (name.lower(), dg)
                    cur = fb_by_cust.get(ck)
                    if cur is None:
                        fb_rec = {
                            "recipient_name": name,
                            "recipient_phone": phone,
                            "recipient_address": full_addr,
                            "city": city_region,
                            "order_ts": order_ts,
                            "order_timestamps": [order_ts] if order_ts > 0 else [],
                        }
                        fb_by_cust[ck] = fb_rec
                        fallback_customers.append(fb_rec)
                    else:
                        if full_addr and not cur["recipient_address"]:
                            cur["recipient_address"] = full_addr
                        if city_region and not cur["city"]:
                            cur["city"] = city_region
                        if order_ts > 0:
                            if not cur.get("order_ts"):
                                cur["order_ts"] = order_ts
                            ts_list = cur.setdefault("order_timestamps", [])
                            if order_ts not in ts_list:
                                ts_list.append(order_ts)

            raw_resi = _pick_first_str(resi_sources, ("shipment_receipt", "receipt", "awb", "tracking_number"))
            resi = normalize_resi(raw_resi)
            if not resi or resi in ("-", "NONE", "NULL", "NAN", "0"):
                continue
            if not (name or phone or full_addr or city_region):
                continue

            raw_status = _pick_first_str([ship, o], ("shipment_status", "order_status", "status"))
            st_low = raw_status.lower()
            row_canceled = any(tok in st_low for tok in ("cancel", "batal", "rejected"))

            existing = by_resi.get(resi)
            if existing is None:
                rec = {
                    "resi": resi,
                    "recipient_name": name,
                    "recipient_phone": phone,
                    "recipient_address": full_addr,
                    "city": city_region,
                    "shipment_status": raw_status,
                    "order_ts": order_ts,
                    "order_timestamps": [order_ts] if order_ts > 0 else [],
                }
                by_resi[resi] = rec
                is_canceled_by_resi[resi] = row_canceled
                ordered_recs.append(rec)
            else:
                prev_canceled = is_canceled_by_resi.get(resi, False)
                if prev_canceled and not row_canceled:
                    if name:
                        existing["recipient_name"] = name
                    if phone:
                        existing["recipient_phone"] = phone
                    if full_addr:
                        existing["recipient_address"] = full_addr
                    if city_region:
                        existing["city"] = city_region
                    existing["shipment_status"] = raw_status
                    if order_ts > 0:
                        existing["order_ts"] = order_ts
                    is_canceled_by_resi[resi] = False
                else:
                    if name and not existing["recipient_name"]:
                        existing["recipient_name"] = name
                    if phone and not existing["recipient_phone"]:
                        existing["recipient_phone"] = phone
                    if full_addr and not existing["recipient_address"]:
                        existing["recipient_address"] = full_addr
                    if city_region and not existing["city"]:
                        existing["city"] = city_region
                    if order_ts > 0 and not existing.get("order_ts"):
                        existing["order_ts"] = order_ts
                if order_ts > 0:
                    ts_list = existing.setdefault("order_timestamps", [])
                    if order_ts not in ts_list:
                        ts_list.append(order_ts)

        return ordered_recs, fallback_customers

    def sync(self, days: int = 30, max_pages: int = 40, progress=None) -> tuple[list[dict], list[dict]]:
        """Fetch recent Scalev orders and return (resi_records, fallback_customers)."""
        orders = self.list_orders(days=days, max_pages=max_pages, progress=progress)
        return self.extract_records(orders)
