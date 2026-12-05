import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from core.database import EbayDatabase
from core.input_pool import MultiQueuePool, clean_unique_lines
from core.scenarios import run_view_links_session
from core.scrcpy_monitor import format_battery_telemetry, format_ip_and_location_telemetry
from core.u2_driver import _parse_geoip_payload, format_browser_for_ui, normalize_browser_package


class V2FeaturesTests(unittest.TestCase):
    def test_clean_unique_lines_dedups_and_strips(self):
        raw = "  apple  \n\nApple\n banana \n  \nBANANA\norange\n"
        cleaned, dup_cnt, empty_cnt = clean_unique_lines(raw)
        self.assertEqual(cleaned, ["apple", "banana", "orange"])
        self.assertEqual(dup_cnt, 2)
        self.assertEqual(empty_cnt, 2)

    def test_multi_queue_pool_thread_safe_acquire_restore_append(self):
        snapshots = []
        pool = MultiQueuePool(
            queues={"emails": ["a@test.com", "b@test.com"], "links": ["https://ebay.com/itm/1"]},
            on_pool_changed=lambda s: snapshots.append(s),
        )
        self.assertEqual(pool.acquire("emails"), "a@test.com")
        self.assertEqual(pool.remaining_counts()["emails"], 1)
        pool.restore("emails", "a@test.com")
        self.assertEqual(pool.remaining_counts()["emails"], 2)
        added, dup_c, empty_c = pool.append_items("emails", "B@test.com\n\nc@test.com")
        self.assertEqual(added, 1)
        self.assertEqual(dup_c, 1)
        self.assertEqual(empty_c, 1)
        self.assertGreaterEqual(len(snapshots), 3)

    def test_database_accounts_and_history_crud_csv(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            db = EbayDatabase(db_path)

            self.assertTrue(
                db.upsert_account_for_device(
                    "SER001",
                    device_name="Phone 01",
                    email="acc01@example.com",
                    phone="0901000001",
                    changer_tool="MiChanger",
                    browser_package="org.mozilla.firefox",
                    proxy="1.2.3.4:8080:u:p",
                    account_status="active",
                )
            )
            acc = db.get_account_by_serial("SER001")
            self.assertIsNotNone(acc)
            self.assertEqual(acc["email"], "acc01@example.com")
            db.bump_account_session("SER001")
            acc2 = db.get_account_by_serial("SER001")
            self.assertEqual(acc2["total_sessions"], "1")

            rid = db.log_session(
                serial="SER001",
                device_name="Phone 01",
                mode="view_links",
                email="acc01@example.com",
                phone="0901000001",
                keyword_or_link="https://www.ebay.com/itm/123",
                products_viewed=4,
                watchlist_added=1,
                cart_added=1,
                captcha_hit=False,
                public_ip="8.8.8.8",
                country="United States (US)",
                status="fail",
                notes="timeout",
            )
            self.assertGreater(rid, 0)
            failed = db.fetch_failed_history_items()
            self.assertEqual(len(failed), 1)
            self.assertEqual(failed[0]["email"], "acc01@example.com")

            csv_out = Path(tmpdir) / "accounts.csv"
            exported = db.accounts.export_csv(str(csv_out), status_col="account_status")
            self.assertEqual(exported, 1)
            self.assertIn("acc01@example.com", csv_out.read_text(encoding="utf-8-sig"))

    def test_view_links_session_runs_swipes_scroll_cart_watchlist(self):
        device = Mock(device_id="SER001", width=1080, height=2400)
        device.add_to_watchlist.return_value = "added"
        device.add_to_cart.return_value = "added"
        stop_ev = threading.Event()
        with patch("core.scenarios.sleep"), patch("core.scenarios.handle_captcha_if_needed", return_value=True):
            stats = run_view_links_session(
                device,
                ["https://www.ebay.com/itm/111", "https://www.ebay.com/itm/222"],
                reset_browser=True,
                shuffle_links=False,
                image_swipes=2,
                scroll_steps=2,
                dwell_seconds=5,
                add_cart_rate=100,
                add_watchlist_rate=100,
                stop_event=stop_ev,
            )
        self.assertEqual(stats["status"], "success")
        self.assertEqual(stats["viewed"], 2)
        self.assertEqual(stats["cart_added"], 2)
        self.assertEqual(stats["watchlist_added"], 2)
        device.close_browser.assert_called_once_with(clear_data=True)
        self.assertEqual(device.launch_url.call_count, 2)

    def test_geoip_and_telemetry_helpers(self):
        self.assertEqual(normalize_browser_package("Firefox"), "org.mozilla.firefox")
        self.assertEqual(format_browser_for_ui("org.mozilla.firefox"), "Firefox")
        geo = _parse_geoip_payload("ip=1.2.3.4\nloc=US\n")
        self.assertEqual(geo["public_ip"], "1.2.3.4")
        self.assertEqual(geo["country_code"], "US")
        self.assertIn("United States", geo["location"])

        ip_t, _, loc_t, _ = format_ip_and_location_telemetry(geo, "192.168.1.5")
        self.assertIn("1.2.3.4", ip_t)
        self.assertIn("United States", loc_t)

        bat_t, _ = format_battery_telemetry({"level": 88, "is_charging": True, "temperature_c": 31.2})
        self.assertIn("88%", bat_t)
        self.assertIn("31.2", bat_t)


if __name__ == "__main__":
    unittest.main()
