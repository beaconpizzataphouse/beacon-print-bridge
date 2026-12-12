#!/usr/bin/env python3
"""Automated tests for the Beacon print bridge. No network, no printers."""

import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bridge  # noqa: E402

NOW = datetime(2026, 12, 8, 19, 30, tzinfo=timezone.utc)


def pos_order(number=101, minutes_ago=1, drinks=True):
    created = NOW - timedelta(minutes=minutes_ago)
    items = [{
        "name": "Pepperoni Pizza", "size": "16\u2033", "qty": 1,
        "priceCents": 2195, "category": "pizza",
        "detail": "Whole: Pepperoni. Right: Mushrooms",
        "mods": [{"name": "Pepperoni", "priceCents": 0},
                 {"name": "Mushrooms", "priceCents": 45}],
        "notes": "",
    }]
    if drinks:
        items.append({
            "name": "Coors Light", "size": "Pint", "qty": 2,
            "priceCents": 550, "category": "drink",
            "detail": "", "mods": [], "notes": "",
        })
    return {
        "orderId": f"pos-{number}-{int(created.timestamp() * 1000)}",
        "number": number,
        "source": "pos",
        "type": "dine-in",
        "customerName": "Table 4",
        "employee": "Bernie",
        "items": items,
        "subtotalCents": 3295,
        "discountCents": 0,
        "payMethod": "card",
        "taxCents": 198,
        "totalCents": 3493,
        "amountCents": 3493,
        "paid": False,
        "createdAt": bridge.iso(created),
    }


def online_order():
    order = pos_order(number=102)
    order["orderId"] = "web-device-102"
    order["source"] = "online"
    order["paymentId"] = "pay_test"
    order["pickupTime"] = "6:30 PM"
    return order


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = str(Path(self.tmp.name) / "state.json")
        self.cfg = bridge.load_config(None)
        self.cfg["state_path"] = self.state_path
        self.sent = []  # (station, bytes)

    def tearDown(self):
        self.tmp.cleanup()

    def make_bridge(self, batches, send_fn=None, now=NOW):
        queue = [copy.deepcopy(batch) for batch in batches]

        def fetch(_cfg, _since):
            return queue.pop(0) if queue else []

        def send(_cfg, station, data):
            self.sent.append((station, data))

        store = bridge.StateStore(self.state_path)
        return bridge.Bridge(self.cfg, store, fetch_fn=fetch,
                             send_fn=send_fn or send, now_fn=lambda: now)

    def test_first_startup_baselines_everything_including_999(self):
        test999 = pos_order(number=999)
        test999["orderId"] = "pos-999-1735950000000"
        b = self.make_bridge([[pos_order(), online_order(), test999]])
        summary = b.poll_once()
        self.assertEqual(summary["baseline"], 3)
        self.assertEqual(self.sent, [])
        state = json.loads(Path(self.state_path).read_text())
        self.assertTrue(state["initialized"])

    def test_new_pos_order_prints_all_three_stations(self):
        b = self.make_bridge([[], [pos_order()]])
        b.poll_once()  # baseline (empty)
        summary = b.poll_once()
        self.assertEqual(summary["printed"], 3)
        self.assertEqual([s for s, _ in self.sent], ["front", "kitchen", "bar"])
        # Second poll with the same order must not reprint.
        b2 = self.make_bridge([[pos_order()]])
        self.assertEqual(b2.poll_once()["printed"], 0)
        self.assertEqual(len(self.sent), 3)

    def test_no_drinks_no_bar_ticket(self):
        b = self.make_bridge([[], [pos_order(drinks=False)]])
        b.poll_once()
        b.poll_once()
        self.assertEqual([s for s, _ in self.sent], ["front", "kitchen"])

    def test_online_order_prints_kitchen_and_bar_only(self):
        b = self.make_bridge([[], [online_order()]])
        b.poll_once()
        summary = b.poll_once()
        self.assertEqual(summary["printed"], 2)
        self.assertEqual([s for s, _ in self.sent], ["kitchen", "bar"])
        # No front receipt for a prepaid online order.
        self.assertNotIn("front", [s for s, _ in self.sent])

    def test_legacy_online_order_without_source_prints_kitchen(self):
        order = online_order()
        del order["source"]
        b = self.make_bridge([[], [order]])
        b.poll_once()
        summary = b.poll_once()
        self.assertEqual(summary["printed"], 2)
        self.assertEqual([s for s, _ in self.sent], ["kitchen", "bar"])

    def test_stale_pos_order_ignored(self):
        b = self.make_bridge([[], [pos_order(minutes_ago=121)]])
        b.poll_once()
        summary = b.poll_once()
        self.assertEqual(summary["ignored"], 1)
        self.assertEqual(self.sent, [])

    def test_failed_station_retries_without_reprinting_others(self):
        attempts = {"kitchen": 0}

        def flaky(_cfg, station, data):
            if station == "kitchen":
                attempts["kitchen"] += 1
                if attempts["kitchen"] == 1:
                    raise OSError("printer offline")
            self.sent.append((station, data))

        b = self.make_bridge([[], [pos_order()]], send_fn=flaky)
        b.poll_once()
        summary = b.poll_once()
        self.assertEqual((summary["printed"], summary["failed"]), (2, 1))
        self.assertEqual([s for s, _ in self.sent], ["front", "bar"])

        # Retry is due after retry_base_seconds; a fresh Bridge over the
        # same state file (simulating a restart) prints only kitchen.
        later = NOW + timedelta(seconds=self.cfg["retry_base_seconds"] + 1)
        b2 = self.make_bridge([[]], send_fn=flaky, now=later)
        summary2 = b2.poll_once()
        self.assertEqual(summary2["printed"], 1)
        self.assertEqual([s for s, _ in self.sent], ["front", "bar", "kitchen"])

    def test_receipt_text_and_encoding(self):
        order = pos_order()
        text = bridge.doc_to_text(bridge.receipt_doc(order))
        self.assertIn("Beacon Pizza and Tap House LLC.", text)
        self.assertIn('16" Pepperoni Pizza x 1', text)
        self.assertIn("Right Mushrooms ($0.45)", text)
        self.assertIn("Total", text)
        self.assertIn("$34.93", text)
        data = bridge.doc_to_line_mode(bridge.receipt_doc(order))
        self.assertTrue(data.startswith(b"\x1b@"))
        self.assertIn(b"\x1b*rA", data)       # logo raster
        self.assertTrue(data.endswith(b"\x1bd\x03"))  # partial cut

    def test_kitchen_and_bar_text(self):
        order = pos_order()
        kitchen = bridge.doc_to_text(bridge.station_doc(order, "kitchen"))
        self.assertIn("*** KITCHEN ***", kitchen)
        self.assertIn('1x 16" Pepperoni', kitchen)
        self.assertIn("Server: Bernie", kitchen)
        bar = bridge.doc_to_text(bridge.station_doc(order, "bar"))
        self.assertIn("*** BAR ***", bar)
        self.assertIn("2x Pint Coors Light", bar)
        self.assertNotIn("Pepperoni Pizza", bar)

    def test_send_to_printer_uses_mock_socket(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value = fake
        with mock.patch.object(bridge.socket, "create_connection",
                               return_value=fake) as connect:
            bridge.send_to_printer(self.cfg, "bar", b"hello")
        connect.assert_called_once_with(("10.0.1.120", 9100),
                                        timeout=self.cfg["printer_timeout_seconds"])
        fake.sendall.assert_called_once_with(b"hello")

    def test_front_receipt_is_raster_only(self):
        # Front TSP100III discards text commands; whole receipt must
        # go out as one raster picture.
        data = bridge.encode_for_station(
            "front", bridge.receipt_doc(pos_order()))
        self.assertTrue(data.startswith(b"\x1b*rA"))
        self.assertTrue(data.endswith(b"\x1b\x0c\x00\x1b*rB"))
        self.assertNotIn(b"Beacon Pizza", data)  # no raw text
        kitchen = bridge.encode_for_station(
            "kitchen", bridge.test_doc("kitchen"))
        self.assertIn(b"TEST PAGE", kitchen)  # kitchen stays text

    def test_config_defaults_and_override(self):
        self.assertEqual(self.cfg["printers"]["front"]["host"], "10.0.1.203")
        self.assertEqual(self.cfg["printers"]["kitchen"]["host"], "10.0.1.202")
        self.assertEqual(self.cfg["printers"]["bar"]["host"], "10.0.1.120")
        cfg_path = Path(self.tmp.name) / "config.json"
        cfg_path.write_text(json.dumps(
            {"printers": {"bar": {"host": "10.0.1.55"}}, "poll_seconds": 9}))
        cfg = bridge.load_config(str(cfg_path))
        self.assertEqual(cfg["printers"]["bar"]["host"], "10.0.1.55")
        self.assertEqual(cfg["printers"]["bar"]["port"], 9100)
        self.assertEqual(cfg["poll_seconds"], 9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
