#!/usr/bin/env python3
"""Beacon POS print bridge.

Polls the Beacon order Worker for POS and online orders and prints locally:
  front   -> customer receipt (POS orders only)
  kitchen -> kitchen ticket (POS and online orders)
  bar     -> bar ticket, only when the order has drink items

POS orders (source == "pos") print a receipt, kitchen ticket and (for
drinks) a bar ticket. Online (/pay) orders (source == "online", or no
source field on orders saved before the Worker set it) print a kitchen
ticket and (for drinks) a bar ticket, as a backup to the KDS screen —
if the KDS misses the order, the kitchen still gets the paper ticket.
Online orders never print a front receipt (the customer already paid).
On the very first successful poll, every order already
in the Worker is recorded as a baseline and nothing prints; that is
what keeps old/test orders (including #999) off the printers.

State (baseline, seen IDs, per-station print results, pending retries)
is kept in one JSON file and written atomically after every change.
A station is marked printed only after its bytes were handed to the
printer socket without error. Raw TCP port 9100 gives no paper-out /
printed acknowledgement, so "printed" here means "sent successfully".
"""

import argparse
import base64
import json
import logging
import os
import re
import socket
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

try:
    from logo_bitmap import LOGO_BITMAP_B64, LOGO_HEIGHT, LOGO_ROW_BYTES, LOGO_WIDTH
    from font_bitmap import FONT_B64, FONT_BOLD_B64, FONT_CELL_W, FONT_CELL_H
except ImportError:  # when imported as part of a package in tests
    from .logo_bitmap import LOGO_BITMAP_B64, LOGO_HEIGHT, LOGO_ROW_BYTES, LOGO_WIDTH
    from .font_bitmap import FONT_B64, FONT_BOLD_B64, FONT_CELL_W, FONT_CELL_H

LOG = logging.getLogger("beacon-print-bridge")
LINE_WIDTH = 42
RASTER_FULL_BYTES = 72  # 576 dots across 80 mm paper at 203 dpi
STATIONS = ("front", "kitchen", "bar")
ALWAYS_IGNORE_IDS = {"pos-999-1735950000000"}
ALWAYS_IGNORE_NUMBERS = {999}
LOCAL_TZ = ZoneInfo("America/Los_Angeles")

DEFAULT_CONFIG = {
    "worker_base_url": "https://beacon-order-api.beaconpizzataphouse.workers.dev",
    "poll_seconds": 5,
    "http_timeout_seconds": 10,
    "printer_timeout_seconds": 8,
    "max_order_age_minutes": 120,
    "retry_base_seconds": 15,
    "retry_max_seconds": 300,
    "state_path": "/var/lib/beacon-print-bridge/state.json",
    "printers": {
        "front": {"host": "10.0.1.203", "port": 9100},
        "kitchen": {"host": "10.0.1.202", "port": 9100},
        "bar": {"host": "10.0.1.120", "port": 9100},
    },
}


def load_config(path=None):
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if path:
        with open(path, "r", encoding="utf-8") as fh:
            user = json.load(fh)
        for key, value in user.items():
            if key == "printers" and isinstance(value, dict):
                for station, printer in value.items():
                    if station in cfg["printers"] and isinstance(printer, dict):
                        cfg["printers"][station].update(printer)
            else:
                cfg[key] = value
    validate_config(cfg)
    return cfg


def validate_config(cfg):
    if not str(cfg.get("worker_base_url", "")).startswith(("http://", "https://")):
        raise ValueError("worker_base_url must start with http:// or https://")
    for key in ("poll_seconds", "http_timeout_seconds", "printer_timeout_seconds",
                "max_order_age_minutes", "retry_base_seconds", "retry_max_seconds"):
        if not isinstance(cfg.get(key), (int, float)) or cfg[key] <= 0:
            raise ValueError(f"{key} must be a positive number")
    for station in STATIONS:
        printer = cfg.get("printers", {}).get(station, {})
        if not printer.get("host"):
            raise ValueError(f"printers.{station}.host is required")
        port = printer.get("port")
        if not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError(f"printers.{station}.port must be 1-65535")


# ---------------------------------------------------------------------
# Ticket text helpers (ported from beacon-order/worker.js)
# ---------------------------------------------------------------------

def to_ascii(value):
    s = "" if value is None else str(value)
    replacements = {
        "\u2033": '"', "\u2032": "'", "\u00d7": "x", "\u00b7": "-",
        "\u2014": "-", "\u2013": "-", "\u2018": "'", "\u2019": "'",
        "\u201c": '"', "\u201d": '"', "\u2026": "...",
    }
    for old, new in replacements.items():
        s = s.replace(old, new)
    return "".join(ch if 32 <= ord(ch) <= 126 else "?" for ch in s)


def money(cents):
    cents = int(cents or 0)
    sign = "-" if cents < 0 else ""
    return f"{sign}${abs(cents) / 100:.2f}"


def divider():
    return "-" * LINE_WIDTH


def lr(left, right):
    left, right = str(left), str(right)
    if len(left) + 1 + len(right) > LINE_WIDTH:
        left = left[: LINE_WIDTH - 1 - len(right)]
    return left + " " * (LINE_WIDTH - len(left) - len(right)) + right


def wrap_lines(text, indent=0, width=LINE_WIDTH):
    avail = width - indent
    lines, cur = [], ""
    for word in str(text or "").split():
        while len(word) > avail:
            if cur:
                lines.append(" " * indent + cur)
                cur = ""
            lines.append(" " * indent + word[:avail])
            word = word[avail:]
        if not cur:
            cur = word
        elif len(cur) + 1 + len(word) > avail:
            lines.append(" " * indent + cur)
            cur = word
        else:
            cur = cur + " " + word
    if cur:
        lines.append(" " * indent + cur)
    return lines


def parse_time(order):
    raw = order.get("createdAt") or order.get("placedAt")
    try:
        if isinstance(raw, (int, float)):
            return datetime.fromtimestamp(raw / 1000, tz=timezone.utc)
        if isinstance(raw, str) and raw:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (ValueError, OverflowError, OSError):
        pass
    return None


def print_when(order):
    dt = parse_time(order)
    if dt is None:
        return ""
    return dt.astimezone(LOCAL_TZ).strftime("%b %-d, %Y, %-I:%M %p")


def print_date_time(order):
    dt = parse_time(order)
    if dt is None:
        return "", ""
    local = dt.astimezone(LOCAL_TZ)
    return local.strftime("%b %-d, %Y"), local.strftime("%-I:%M %p")


def type_label(order):
    return "DINE-IN" if order.get("type") == "dine-in" else "TAKEOUT"


def item_detail(item):
    detail = item.get("detail") if isinstance(item.get("detail"), str) else ""
    if detail:
        return detail
    mods = item.get("mods") or []
    names = [m.get("name") for m in mods if isinstance(m, dict) and m.get("name")]
    return "+ " + ", ".join(names) if names else ""


def split_side_detail(detail):
    """Split item detail into (inline detail, [side segments]).

    Side sauces have nothing to do with making the item, so the kitchen
    ticket collects them at the very bottom under SIDES instead of
    inline under the pizza next to cooking notes like "extra crispy".
    """
    sides = []

    def grab(match):
        sides.append(match.group(0).strip())
        return ""

    inline = re.sub(r"Side sauces?:[^·.]*", grab, str(detail or ""), flags=re.I)
    inline = re.sub(r"\s*·\s*·\s*", " · ", inline)
    inline = re.sub(r"\.\s*\.", ".", inline)
    inline = re.sub(r"\s{2,}", " ", inline).strip(" ·.")
    return inline, sides


def plain_item_lines(item, station="kitchen", sides=None):
    # Kitchen/bar ticket lines, large print for readability across the
    # kitchen: item name double-size bold; modifiers (detail) and
    # special notes double-size and red (kitchen two-color ribbon only)
    # so the crew can't miss them. Side sauces are collected into
    # `sides` for the bottom SIDES section. Double-width halves the
    # columns, so wrap at 21.
    red = "red" if station == "kitchen" else None
    lines = []
    # Size first: '1x 12" Classic Pepperoni' — crew grabs the right
    # dough before reading the rest.
    size = str(item["size"]) + " " if item.get("size") else ""
    name = f"{item.get('qty', 1)}x {size}{item.get('name', 'Item')}"
    lines.extend({"t": "text", "s": line, "size": 2, "bold": True}
                 for line in wrap_lines(name, 0, 21))
    detail, item_sides = split_side_detail(item_detail(item))
    if sides is not None:
        sides.extend(item_sides)
    elif item_sides:
        detail = " · ".join(part for part in [detail, *item_sides] if part)
    if detail:
        # Whole:/Left:/Right: each start on their own line so a
        # half-and-half reads at a glance.
        segments = re.split(r"[;.]\s+(?=(?:Whole|Left|Right):)", detail)
        for segment in segments:
            lines.extend({"t": "text", "s": line, "size": 2, "color": red}
                         for line in wrap_lines(segment, 1, 21))
    if item.get("notes"):
        lines.extend({"t": "text", "s": line, "size": 2, "color": red, "bold": True}
                     for line in wrap_lines("Note: " + str(item["notes"]), 1, 21))
    return lines


def mod_prefixes(detail):
    result = {}
    text = str(detail or "")
    if text.startswith("+ "):
        text = text[2:]
    text = text.split(" \u00b7 ")[0]
    for segment in text.split(". "):
        for half in ("Left", "Right"):
            prefix = half + ":"
            if segment.startswith(prefix):
                for name in segment[len(prefix):].split(","):
                    name = name.strip()
                    if name:
                        result[name] = half
    return result


def receipt_mods_line(item):
    mods = item.get("mods") or []
    if not mods:
        return ""
    prefixes = mod_prefixes(item.get("detail") or "")
    parts = []
    for mod in mods:
        if not isinstance(mod, dict) or not mod.get("name"):
            continue
        name = "sandwich is dry" if mod["name"] == "Dry" else str(mod["name"])
        label = f"{prefixes[mod['name']]} {name}" if mod["name"] in prefixes else name
        cents = mod.get("priceCents") if isinstance(mod.get("priceCents"), int) else 0
        parts.append(f"{label} ({money(cents)})" if cents > 0 else label)
    return ", ".join(parts)


def receipt_item_lines(item):
    size = to_ascii(item["size"]) + " " if item.get("size") else ""
    name = f"{size}{item.get('name', 'Item')} x {item.get('qty', 1)}"
    total = int(item.get("priceCents") or 0) * int(item.get("qty") or 1)
    lines = [{"t": "text", "s": lr(to_ascii(name), money(total))}]
    mods = receipt_mods_line(item)
    if mods:
        lines.extend({"t": "text", "s": line} for line in wrap_lines(mods, 3))
    if item.get("notes"):
        lines.extend({"t": "text", "s": line}
                     for line in wrap_lines("Note: " + str(item["notes"]), 3))
    return lines


def receipt_doc(order):
    employee = order.get("employee") if isinstance(order.get("employee"), str) else ""
    date, time_text = print_date_time(order)
    doc = [
        {"t": "raster"},
        {"t": "text", "s": "Beacon Pizza and Tap House LLC.", "bold": True},
        {"t": "text", "s": lr("30401 N Old Highway 95", date)},
        {"t": "text", "s": lr("Athol, ID 83801-5261", time_text)},
        {"t": "text", "s": lr("(208) 561-5333", employee)},
        {"t": "text", "s": "www.BeaconPizzaTapHouse.com"},
        {"t": "text", "s": divider()},
        {"t": "text", "s": f"Ticket: #{order.get('number', '')}" +
         (f"  {order['customerName']}" if order.get("customerName") else "")},
        {"t": "text", "s": divider()},
        {"t": "text", "s": "FOR HERE" if order.get("type") == "dine-in" else "TAKEOUT",
         "align": "center", "bold": True},
        {"t": "text", "s": divider()},
    ]
    for item in order.get("items") or []:
        doc.extend(receipt_item_lines(item))
    doc.append({"t": "text", "s": divider()})
    if isinstance(order.get("subtotalCents"), int):
        doc.append({"t": "text", "s": lr("Subtotal", money(order["subtotalCents"]))})
    if int(order.get("discountCents") or 0) > 0:
        doc.append({"t": "text", "s": lr("Cash discount (3%)",
                                          money(-int(order["discountCents"])))})
    if isinstance(order.get("taxCents"), int):
        doc.append({"t": "text", "s": lr("Sales Tax", money(order["taxCents"]))})
    total = order.get("totalCents", order.get("amountCents", 0))
    doc.append({"t": "text", "s": lr("Total", money(total)), "bold": True})
    doc.append({"t": "text", "s": divider()})
    notice = ("Menu prices are our standard prices for payment by card. "
              "Pay cash and receive a 3% discount. No surcharge is added "
              "to card payments.")
    doc.extend({"t": "text", "s": line, "align": "center"} for line in wrap_lines(notice))
    doc.append({"t": "blank", "n": 1})
    gratuity = "Parties of 8 or more automatic 18% gratuity will be added."
    doc.extend({"t": "text", "s": line, "align": "center"} for line in wrap_lines(gratuity))
    doc.extend([
        {"t": "blank", "n": 1},
        {"t": "text", "s": "Thank you!!!", "align": "center", "bold": True},
        {"t": "blank", "n": 2},
        {"t": "cut"},
    ])
    return doc


def station_doc(order, station):
    if station == "front":
        return receipt_doc(order)
    items = order.get("items") or []
    if station == "bar":
        items = [it for it in items if isinstance(it, dict) and it.get("category") == "drink"]
    employee = order.get("employee") if isinstance(order.get("employee"), str) else ""
    phone = order.get("customerPhone") if isinstance(order.get("customerPhone"), str) else ""
    doc = [
        {"t": "text", "s": f"ORDER #{order.get('number', '')}",
         "align": "center", "bold": True, "size": 3},
        {"t": "text", "s": "*** KITCHEN ***" if station == "kitchen" else "*** BAR ***",
         "align": "center", "bold": True, "size": 2},
        {"t": "text", "s": f"{type_label(order)}  {order.get('customerName') or ''}",
         "bold": True, "h": 2},
    ]
    if phone:
        doc.append({"t": "text", "s": f"Phone: {phone}", "h": 2})
    doc.append({"t": "text", "s": print_when(order), "h": 2})
    if order.get("source") != "pos":
        pickup = order.get("pickupTime") if isinstance(order.get("pickupTime"), str) else ""
        doc.append({"t": "text", "s": f"ONLINE ORDER - Pickup {pickup}" if pickup else "ONLINE ORDER",
                    "align": "center", "bold": True, "h": 2,
                    "color": "red" if station == "kitchen" else None})
    if employee:
        doc.append({"t": "text", "s": "Server: " + employee})
    doc.append({"t": "text", "s": divider()})
    sides = []
    for item in items:
        doc.extend(plain_item_lines(item, station, sides))
    if sides:
        # Sides at the very bottom, away from cooking instructions.
        doc.append({"t": "text", "s": divider()})
        doc.append({"t": "text", "s": "*** SIDES ***",
                    "align": "center", "bold": True, "size": 2})
        for side in sides:
            doc.extend({"t": "text", "s": line, "size": 2,
                        "color": "red" if station == "kitchen" else None}
                       for line in wrap_lines(side, 1, 21))
    doc.extend([{"t": "text", "s": divider()}, {"t": "blank", "n": 2}, {"t": "cut"}])
    return doc


def required_stations(order):
    has_drinks = any(isinstance(it, dict) and it.get("category") == "drink"
                      for it in order.get("items") or [])
    if order.get("source") == "pos":
        stations = ["front", "kitchen"]
    else:
        # Online orders: kitchen ticket (and bar for drinks) as a backup
        # to the KDS screen. No front receipt — the customer already paid.
        stations = ["kitchen"]
    if has_drinks:
        stations.append("bar")
    return stations


def test_doc(station):
    return [
        {"t": "text", "s": "BEACON PRINT BRIDGE", "align": "center", "bold": True, "size": 2},
        {"t": "text", "s": f"TEST PAGE - {station.upper()}", "align": "center", "bold": True},
        {"t": "text", "s": divider()},
        {"t": "text", "s": "If you can read this, this printer"},
        {"t": "text", "s": "received the test page."},
        {"t": "blank", "n": 2},
        {"t": "cut"},
    ]


# ---------------------------------------------------------------------
# Star Line Mode encoding (ported from beacon-order/worker.js)
# ---------------------------------------------------------------------

def doc_to_line_mode(doc):
    out = bytearray(b"\x1b@")  # ESC @ init
    cur_align, cur_bold, cur_wide, cur_tall, cur_red = "left", False, False, False, False
    for op in doc:
        kind = op.get("t")
        if kind == "raw":
            # Verbatim bytes (font-command diagnostics). Caller resets
            # the printer (ESC @) inside the raw bytes; tracked state
            # returns to defaults so later ops re-emit what they need.
            out += op.get("b") or b""
            cur_align, cur_bold, cur_wide, cur_tall, cur_red = "left", False, False, False, False
            continue
        if kind == "cut":
            if cur_red:
                out += b"\x1b5"  # back to black before cut (ESC 5)
                cur_red = False
            if cur_wide:
                out += b"\x1bW\x00"
                cur_wide = False
            if cur_tall:
                out += b"\x1bh\x00"
                cur_tall = False
            out += b"\x1bd\x03"  # ESC d 3 partial cut / feed on tear-bar models
            continue
        if kind == "blank":
            out += b"\n" * int(op.get("n") or 1)
            continue
        if kind == "raster":
            bitmap = base64.b64decode(LOGO_BITMAP_B64)
            pad_left = max(0, (RASTER_FULL_BYTES - LOGO_ROW_BYTES) // 2)
            pad_right = RASTER_FULL_BYTES - pad_left - LOGO_ROW_BYTES
            out += b"\x1b*rA"  # enter raster mode
            for y in range(LOGO_HEIGHT):
                row = bitmap[y * LOGO_ROW_BYTES:(y + 1) * LOGO_ROW_BYTES]
                row = row.ljust(LOGO_ROW_BYTES, b"\x00")
                out += bytes((0x62, RASTER_FULL_BYTES & 0xFF, RASTER_FULL_BYTES >> 8))
                out += b"\x00" * pad_left + row + b"\x00" * pad_right
            out += b"\x1b*rB"  # exit raster mode
            out += b"\x1b@"    # reset text state
            cur_align, cur_bold, cur_wide, cur_tall, cur_red = "left", False, False, False, False
            continue
        align = op.get("align") or "left"
        if align != cur_align:
            cur_align = align
            out += bytes((0x1B, 0x1D, 0x61,
                          1 if align == "center" else 2 if align == "right" else 0))
        bold = bool(op.get("bold"))
        if bold != cur_bold:
            cur_bold = bold
            out += b"\x1bE" if bold else b"\x1bF"
        # Character expansion on Star dot-impact (SP700 kitchen):
        # ESC W 1/0 = double-wide on/off, ESC h 1/0 = double-tall
        # on/off; combined they give double-wide + double-tall (how
        # Square prints its big kitchen ticket). ESC i expansion is
        # thermal-only and does nothing on the SP700. "size" >= 2
        # means both; "w"/"h" >= 2 select one axis (h alone gives
        # tall text without halving characters per line).
        size = int(op.get("size") or 1)
        wide = int(op.get("w") or size) >= 2
        tall = int(op.get("h") or size) >= 2
        if wide != cur_wide:
            cur_wide = wide
            out += b"\x1bW\x01" if wide else b"\x1bW\x00"
        if tall != cur_tall:
            cur_tall = tall
            out += b"\x1bh\x01" if tall else b"\x1bh\x00"
        # Two-color ribbon (SP700 kitchen, Star Line Mode):
        # ESC 4 = red, ESC 5 = black. (ESC r is ESC/POS and garbles
        # this printer in Star Line Mode.)
        red = op.get("color") == "red"
        if red != cur_red:
            cur_red = red
            out += b"\x1b4" if red else b"\x1b5"
        out += to_ascii(op.get("s") or "").encode("ascii", "replace") + b"\n"
    return bytes(out)


_FONT_CACHE = {}


def _font_data(bold):
    key = bool(bold)
    if key not in _FONT_CACHE:
        b64 = FONT_BOLD_B64 if key else FONT_B64
        _FONT_CACHE[key] = zlib.decompress(base64.b64decode(b64))
    return _FONT_CACHE[key]


def doc_to_raster(doc):
    """Render a doc as a picture for the front Star TSP100III.

    That printer is raster-only (STAR Graphic Mode, 576 dots wide):
    it silently discards text commands, which is why the front
    printer swallowed every Pi job while kitchen/bar printed.
    The whole receipt goes out as one raster image using the
    embedded bitmap font (font_bitmap.py), then a cut.
    """
    width_dots = RASTER_FULL_BYTES * 8
    margin = (width_dots - LINE_WIDTH * FONT_CELL_W) // 2
    rows = []

    def blank_rows(n):
        for _ in range(n):
            rows.append(bytearray(RASTER_FULL_BYTES))

    for op in doc:
        kind = op.get("t")
        if kind == "blank":
            blank_rows(FONT_CELL_H * max(1, int(op.get("n") or 1)))
            continue
        if kind == "raster":  # logo bitmap, centered
            bitmap = base64.b64decode(LOGO_BITMAP_B64)
            pad_left = max(0, (RASTER_FULL_BYTES - LOGO_ROW_BYTES) // 2)
            for y in range(LOGO_HEIGHT):
                row = bytearray(RASTER_FULL_BYTES)
                src = bitmap[y * LOGO_ROW_BYTES:(y + 1) * LOGO_ROW_BYTES]
                row[pad_left:pad_left + len(src)] = src
                rows.append(row)
            continue
        if kind != "text":
            continue  # cut/raw: handled at the end / not used on front
        text = to_ascii(op.get("s") or "")
        size = int(op.get("size") or 1)
        sx = 2 if int(op.get("w") or size) >= 2 else 1
        sy = 2 if int(op.get("h") or size) >= 2 else 1
        font = _font_data(op.get("bold"))
        text_w = len(text) * FONT_CELL_W * sx
        align = op.get("align") or "left"
        if align == "center":
            x0 = max(0, (width_dots - text_w) // 2)
        elif align == "right":
            x0 = max(0, width_dots - margin - text_w)
        else:
            x0 = margin
        glyph_bytes = FONT_CELL_H * 2  # 2 bytes per glyph row
        for gy in range(FONT_CELL_H):
            for _ in range(sy):
                row = bytearray(RASTER_FULL_BYTES)
                for cx, ch in enumerate(text):
                    code = ord(ch)
                    if code < 32 or code > 126:
                        code = 63  # '?'
                    off = (code - 32) * glyph_bytes + gy * 2
                    bits = (font[off] << 8) | font[off + 1]
                    if not bits:
                        continue
                    base_x = x0 + cx * FONT_CELL_W * sx
                    for gx in range(FONT_CELL_W):
                        if bits & (1 << (15 - gx)):
                            for dx in range(sx):
                                x = base_x + gx * sx + dx
                                if 0 <= x < width_dots:
                                    row[x >> 3] |= 1 << (7 - (x & 7))
                rows.append(row)
    out = bytearray(b"\x1b*rA")  # enter raster mode
    # Page length 0 = continuous. Without it the FF cut feeds to
    # the default page length, leaving a long blank tail.
    out += b"\x1b*rP0\x00"
    for row in rows:
        out += bytes((0x62, RASTER_FULL_BYTES & 0xFF, RASTER_FULL_BYTES >> 8))
        out += row
    # Graphic Mode ignores ESC d cut. Feed + partial cut is the
    # raster FF mode (default 13: form feed, cut feed, partial
    # cut), executed by ESC FF NUL before quitting raster mode.
    out += b"\x1b\x0c\x00"  # ESC FF NUL: feed and partial cut
    out += b"\x1b*rB"        # quit raster mode
    return bytes(out)


def encode_for_station(station, doc):
    # Front TSP100III is raster-only; kitchen SP700 and bar
    # mC-Print3 take Star Line Mode text.
    if station == "front":
        return doc_to_raster(doc)
    return doc_to_line_mode(doc)


def doc_to_text(doc):
    lines = []
    for op in doc:
        if op.get("t") in ("cut", "raster"):
            continue
        if op.get("t") == "blank":
            lines.extend([""] * int(op.get("n") or 1))
            continue
        text = to_ascii(op.get("s") or "")
        if op.get("align") == "center":
            text = " " * max(0, (LINE_WIDTH - len(text)) // 2) + text
        elif op.get("align") == "right":
            text = " " * max(0, LINE_WIDTH - len(text)) + text
        lines.append(text)
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------
# Persistent state
# ---------------------------------------------------------------------

def empty_state():
    return {
        "version": 1,
        "initialized": False,
        "baseline_at": None,
        "last_poll_started_at": None,
        "seen_order_ids": [],
        "orders": {},  # id -> {order, stations:{name:{status,...}}, ignored_reason}
    }


class StateStore:
    def __init__(self, path):
        self.path = Path(path)
        self.state = self._load()

    def _load(self):
        if not self.path.exists():
            return empty_state()
        with open(self.path, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        base = empty_state()
        base.update(state)
        return base

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".state-", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self.state, fh, indent=1, sort_keys=True)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)


def utc_now():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def order_id(order):
    return str(order.get("orderId") or "")


def is_always_ignored(order):
    return (order_id(order) in ALWAYS_IGNORE_IDS
            or order.get("number") in ALWAYS_IGNORE_NUMBERS)


# ---------------------------------------------------------------------
# Network: Worker fetch + printer send (both replaceable in tests)
# ---------------------------------------------------------------------

def fetch_orders(cfg, since_iso):
    query = urllib.parse.urlencode({"since": since_iso})
    url = cfg["worker_base_url"].rstrip("/") + "/orders?" + query
    # Cloudflare 403s the default Python-urllib User-Agent, which made
    # every poll fail with "HTTP Error 403: Forbidden" and no order
    # ever printed. A named User-Agent passes.
    request = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "User-Agent": "BeaconPrintBridge/1.0",
    })
    with urllib.request.urlopen(request, timeout=cfg["http_timeout_seconds"]) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not payload.get("ok") or not isinstance(payload.get("orders"), list):
        raise ValueError("Worker /orders returned an unexpected payload")
    return payload["orders"]


def send_to_printer(cfg, station, data):
    printer = cfg["printers"][station]
    with socket.create_connection((printer["host"], printer["port"]),
                                  timeout=cfg["printer_timeout_seconds"]) as sock:
        sock.settimeout(cfg["printer_timeout_seconds"])
        sock.sendall(data)
        if len(data) > 4096:
            # Raster jobs (front TSP100III): closing the socket
            # while the printer is still printing discards the
            # rest of the job -- the first test page printed two
            # lines and fed the remainder blank. Hold the
            # connection open, draining status bytes, until the
            # printer has had time to finish.
            hold = min(15.0, 2.0 + len(data) / 15000.0)
            deadline = time.monotonic() + hold
            sock.settimeout(0.25)
            while time.monotonic() < deadline:
                try:
                    if not sock.recv(4096):
                        break
                except (socket.timeout, TimeoutError):
                    continue
                except OSError:
                    break
        try:
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def check_printer(cfg, station):
    printer = cfg["printers"][station]
    with socket.create_connection((printer["host"], printer["port"]),
                                  timeout=cfg["printer_timeout_seconds"]):
        pass


class Bridge:
    def __init__(self, cfg, store, fetch_fn=fetch_orders, send_fn=send_to_printer,
                 dry_run=False, now_fn=utc_now):
        self.cfg = cfg
        self.store = store
        self.fetch_fn = fetch_fn
        self.send_fn = send_fn
        self.dry_run = dry_run
        self.now_fn = now_fn

    def _seen(self):
        return set(self.store.state.get("seen_order_ids") or [])

    def _mark_seen(self, oid):
        seen = self.store.state.setdefault("seen_order_ids", [])
        if oid and oid not in seen:
            seen.append(oid)

    def _record_ignored(self, order, reason):
        oid = order_id(order)
        self._mark_seen(oid)
        self.store.state["orders"][oid] = {
            "number": order.get("number"),
            "ignored_reason": reason,
            "stations": {},
        }

    def poll_once(self):
        """One fetch + ingest + print cycle. Returns a small summary dict."""
        state = self.store.state
        now = self.now_fn()
        if not state.get("initialized"):
            since = "1970-01-01T00:00:00.000Z"
        elif state.get("last_poll_started_at"):
            # Re-ask for a 5-minute overlap so an order created during
            # the previous fetch cannot fall between polls. Seen IDs
            # make the overlap harmless.
            last = datetime.fromisoformat(
                state["last_poll_started_at"].replace("Z", "+00:00"))
            since = iso(last - timedelta(minutes=5))
        else:
            since = iso(now - timedelta(minutes=self.cfg["max_order_age_minutes"]))

        orders = self.fetch_fn(self.cfg, since)
        summary = {"fetched": len(orders), "baseline": 0, "queued": 0,
                   "ignored": 0, "printed": 0, "failed": 0}

        if not state.get("initialized"):
            for order in orders:
                if isinstance(order, dict) and order_id(order):
                    self._record_ignored(order, "baseline-first-startup")
                    summary["baseline"] += 1
            state["initialized"] = True
            state["baseline_at"] = iso(now)
            state["last_poll_started_at"] = iso(now)
            self.store.save()
            LOG.info("First startup: recorded %d existing order(s) as baseline; "
                     "printed nothing.", summary["baseline"])
            return summary

        seen = self._seen()
        max_age = timedelta(minutes=self.cfg["max_order_age_minutes"])
        for order in orders:
            if not isinstance(order, dict):
                continue
            oid = order_id(order)
            if not oid or oid in seen:
                continue
            if is_always_ignored(order):
                self._record_ignored(order, "always-ignored-test-order")
                summary["ignored"] += 1
                continue
            if order.get("source") not in ("pos", "online", None):
                self._record_ignored(order, "unknown-source")
                summary["ignored"] += 1
                continue
            created = parse_time(order)
            if created is None or now - created > max_age:
                self._record_ignored(order, "stale-or-undated")
                summary["ignored"] += 1
                continue
            self._mark_seen(oid)
            state["orders"][oid] = {
                "number": order.get("number"),
                "order": order,
                "stations": {
                    station: {"status": "pending", "attempts": 0,
                              "next_retry_at": None, "printed_at": None,
                              "last_error": None}
                    for station in required_stations(order)
                },
            }
            summary["queued"] += 1

        state["last_poll_started_at"] = iso(now)
        self.store.save()
        printed, failed = self.print_pending(now)
        summary["printed"], summary["failed"] = printed, failed
        return summary

    def print_pending(self, now=None):
        now = now or self.now_fn()
        printed = failed = 0
        max_age = timedelta(minutes=self.cfg["max_order_age_minutes"])
        for oid, record in list(self.store.state.get("orders", {}).items()):
            order = record.get("order")
            if not order:
                continue
            created = parse_time(order)
            for station, job in record.get("stations", {}).items():
                if job.get("status") != "pending":
                    continue
                retry_at = job.get("next_retry_at")
                if retry_at:
                    due = datetime.fromisoformat(retry_at.replace("Z", "+00:00"))
                    if due > now:
                        continue
                if created is None or now - created > max_age:
                    job["status"] = "expired"
                    job["last_error"] = "order too old to print"
                    LOG.warning("Order %s %s expired without printing.", oid, station)
                    self.store.save()
                    continue
                doc = station_doc(order, station)
                try:
                    if self.dry_run:
                        print(f"--- DRY RUN {station} order #{order.get('number')} ---")
                        print(doc_to_text(doc), end="")
                    else:
                        self.send_fn(self.cfg, station, encode_for_station(station, doc))
                except Exception as exc:  # printer offline, bad IP, timeout...
                    job["attempts"] = int(job.get("attempts") or 0) + 1
                    delay = min(
                        self.cfg["retry_max_seconds"],
                        self.cfg["retry_base_seconds"] * (2 ** (job["attempts"] - 1)),
                    )
                    job["next_retry_at"] = iso(now + timedelta(seconds=delay))
                    job["last_error"] = f"{type(exc).__name__}: {exc}"
                    failed += 1
                    LOG.warning("Order %s %s print failed (attempt %d): %s; "
                                "retry in %ss.", oid, station,
                                job["attempts"], exc, delay)
                else:
                    job["status"] = "printed"
                    job["printed_at"] = iso(now)
                    job["next_retry_at"] = None
                    job["last_error"] = None
                    printed += 1
                    LOG.info("Order %s (#%s) sent to %s printer.",
                             oid, order.get("number"), station)
                self.store.save()
        return printed, failed

    def run_forever(self):
        LOG.info("Beacon print bridge started. Polling every %ss; printers: %s",
                 self.cfg["poll_seconds"],
                 ", ".join(f"{s}={self.cfg['printers'][s]['host']}:"
                           f"{self.cfg['printers'][s]['port']}" for s in STATIONS))
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                LOG.warning("Poll failed: %s: %s", type(exc).__name__, exc)
            time.sleep(self.cfg["poll_seconds"])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Beacon POS print bridge")
    parser.add_argument("--config", default="/etc/beacon-print-bridge/config.json",
                        help="config JSON path (default: %(default)s)")
    parser.add_argument("--state", help="override state file path")
    parser.add_argument("--once", action="store_true", help="poll once, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="print ticket text to stdout instead of printers")
    parser.add_argument("--fixture",
                        help="read orders from a JSON fixture instead of the Worker "
                             "(use with --once; combine with --dry-run for a safe test)")
    parser.add_argument("--check-printers", action="store_true",
                        help="TCP-connect to each printer (sends no print data)")
    parser.add_argument("--test-print", choices=[*STATIONS, "all"],
                        help="send a safe test page to one printer, or all")
    parser.add_argument("--sample-ticket", action="store_true",
                        help="print a sample online-order kitchen ticket "
                             "(shows red modifiers / larger font) to the kitchen")
    parser.add_argument("--font-test", action="store_true",
                        help="print font-enlargement diagnostic lines to the kitchen")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config if os.path.exists(args.config) else None)
    if args.state:
        cfg["state_path"] = args.state

    if args.check_printers:
        ok = True
        for station in STATIONS:
            printer = cfg["printers"][station]
            try:
                check_printer(cfg, station)
                print(f"{station}: reachable at {printer['host']}:{printer['port']}")
            except Exception as exc:
                ok = False
                print(f"{station}: NOT reachable at {printer['host']}:{printer['port']} ({exc})")
        return 0 if ok else 1

    if args.test_print:
        stations = STATIONS if args.test_print == "all" else (args.test_print,)
        for station in stations:
            if args.dry_run:
                print(doc_to_text(test_doc(station)), end="")
            else:
                send_to_printer(cfg, station, encode_for_station(station, test_doc(station)))
                print(f"{station}: test page sent")
        return 0

    if args.sample_ticket:
        sample = {
            "number": 999, "source": "online", "type": "pickup",
            "customerName": "Sample Customer",
            "customerPhone": "+1 208-555-1234",
            "pickupTime": "Today at 8:00 PM",
            "createdAt": iso(utc_now()),
            "items": [
                {"name": "Classic Pepperoni", "size": "12\u2033", "qty": 1,
                 "priceCents": 2056, "detail": "Side sauce: Ranch \u00d72",
                 "mods": [{"name": "Ranch", "priceCents": 104}],
                 "notes": "extra crispy", "category": "pizza"},
                {"name": "Build Your Own", "size": "16\u2033", "qty": 1,
                 "priceCents": 2599,
                 "detail": ("Left: Pepperoni, Mushrooms; "
                            "Right: Sausage, Onions \u00b7 "
                            "Side sauce: Blue Cheese"),
                 "mods": [], "notes": "", "category": "pizza"},
                {"name": "Caesar Salad", "size": "", "qty": 1,
                 "priceCents": 1099, "detail": "No croutons",
                 "mods": [], "notes": "", "category": "salad"},
            ],
        }
        doc = station_doc(sample, "kitchen")
        if args.dry_run:
            print(doc_to_text(doc), end="")
        else:
            send_to_printer(cfg, "kitchen", doc_to_line_mode(doc))
            print("kitchen: sample ticket sent")
        return 0

    if args.font_test:
        # One line per enlargement method, ESC @ reset after each, so a
        # single print shows which command actually enlarges text on
        # this printer. Labels name the method.
        tests = [
            (b"", "NORMAL baseline 123"),
            (b"\x1bi\x02\x02", "ESCi22 double 123"),
            (b"\x1bi\x01\x01", "ESCi11 test 123"),
            (b"\x1bi\x05\x05", "ESCi55 big 123"),
            (b"\x1b!\x30", "ESCbang48 dbl 123"),
            (b"\x1b!\x38", "ESCbang56 dblB 123"),
            (b"\x1d!\x11", "GSbang11 dbl 123"),
            (b"\x1d!\x22", "GSbang22 trp 123"),
        ]
        doc = [{"t": "text", "s": "FONT TEST - which line is BIG?",
                "align": "center", "bold": True},
               {"t": "text", "s": divider()}]
        for cmd, label in tests:
            doc.append({"t": "raw",
                        "b": cmd + label.encode("ascii") + b"\n\x1b@"})
        doc.extend([{"t": "text", "s": divider()},
                    {"t": "blank", "n": 2}, {"t": "cut"}])
        if args.dry_run:
            print(doc_to_text(doc), end="")
        else:
            send_to_printer(cfg, "kitchen", doc_to_line_mode(doc))
            print("kitchen: font test sent")
        return 0

    store = StateStore(cfg["state_path"])
    fetch_fn = fetch_orders
    if args.fixture:
        with open(args.fixture, "r", encoding="utf-8") as fh:
            fixture = json.load(fh)
        fixture_orders = fixture["orders"] if isinstance(fixture, dict) else fixture
        fetch_fn = lambda _cfg, _since: fixture_orders  # noqa: E731
    bridge = Bridge(cfg, store, fetch_fn=fetch_fn, dry_run=args.dry_run)
    if args.once:
        summary = bridge.poll_once()
        print(json.dumps(summary, sort_keys=True))
        return 0
    bridge.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
