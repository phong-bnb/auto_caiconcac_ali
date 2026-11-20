import json
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from config import SCHEDULE
from core.scheduler import make_schedule, run_scheduler, save_state
from core.session_timer import deadline, SessionExpired, sleep
from core.scenarios import run_device_session
from core.keyword_prompt import valid_keyword, parse_keywords
from core.adb_manager import ADBDevice
from main import run_once, single_instance


class SessionTests(unittest.TestCase):
    def test_schedule_spacing_and_bounds(self):
        for seed in range(100):
            slots = make_schedule(date(2026, 9, 7), SCHEDULE, random.Random(seed))
            times = [datetime.fromisoformat(s["at"]) for s in slots]
            self.assertEqual(len(times), 3)
            reserve = timedelta(minutes=20)
            self.assertGreaterEqual(times[0], datetime(2026, 9, 7, 8))
            self.assertLessEqual(times[-1] + reserve, datetime(2026, 9, 7, 22))
            self.assertTrue(all(b - a >= reserve for a, b in zip(times, times[1:])))

    def test_restart_skips_consumed_and_missed_slots(self):
        now = datetime.now()
        state = {"day": now.date().isoformat(), "slots": [
            {"at": (now - timedelta(minutes=10)).isoformat(), "status": "pending"},
            {"at": now.isoformat(), "status": "completed"},
            {"at": now.isoformat(), "status": "pending"}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            save_state(path, state)
            callback = Mock(return_value="skipped")
            with patch("core.scheduler.time.sleep", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    run_scheduler(SCHEDULE, callback, path)
                with self.assertRaises(KeyboardInterrupt):
                    run_scheduler(SCHEDULE, callback, path)
            callback.assert_called_once()
            self.assertEqual([s["status"] for s in json.loads(path.read_text())["slots"]],
                             ["missed", "completed", "skipped"])

    def test_wait_is_cut_at_deadline(self):
        token = deadline.set(105)
        try:
            with patch("core.session_timer.time.monotonic", side_effect=[100, 105]), patch("core.session_timer.time.sleep") as wait:
                with self.assertRaises(SessionExpired):
                    sleep(30)
                wait.assert_called_once_with(5)
        finally:
            deadline.reset(token)

    def test_keyword_forces_search_and_deadline_cleanup(self):
        device = Mock(device_id="test")
        with patch("core.scenarios.random_delay"), patch("core.scenarios.warmup_home") as warmup, patch("core.scenarios.explore_category_flow") as explore, patch("core.scenarios.search_and_browse_flow", side_effect=SessionExpired) as search, patch("core.scenarios.homepage_feed_flow") as home:
            self.assertTrue(run_device_session(device, "keyboard", 900))
            warmup.assert_called_once_with(device, seconds=3)
            explore.assert_called_once_with(device, category_name="Fashion", watch_state={"remaining": 0})
            search.assert_called_once_with(device, "keyboard", {"remaining": 0})
            home.assert_not_called()
            self.assertIsNone(deadline.get())

    def test_cancel_does_not_touch_devices(self):
        with patch("main.ask_keyword", return_value=None), patch("main.list_connected_devices") as devices:
            self.assertEqual(run_once(15, 25, 300), "skipped")
            devices.assert_not_called()

    def test_adb_failure_is_not_silenced(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        with patch("core.adb_manager.adb_path", return_value="adb"), patch("core.adb_manager.subprocess.run", return_value=Mock(returncode=1, stderr="device offline")):
            with self.assertRaisesRegex(RuntimeError, "device offline"):
                device.tap(1, 2)

    def test_search_uses_ui_bounds_and_entered_keyword(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        xml = '<hierarchy><node package="com.ebay.mobile" enabled="true" class="android.widget.EditText" resource-id="com.ebay.mobile:id/search_src_text" text="old term" bounds="[100,200][500,300]" /></hierarchy>'
        device.execute_cmd = Mock(return_value=xml)
        device.tap = Mock()
        device.type_text = Mock()
        device.press_enter = Mock()
        with patch("core.adb_manager.sleep"):
            device.search_keyword("new term")
        device.tap.assert_called_once_with(300, 250)
        device.type_text.assert_called_once_with("new term")
        device.press_enter.assert_called_once()

    def test_search_does_not_type_into_login_field(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        xml = '<hierarchy><node package="com.ebay.mobile" enabled="true" class="android.widget.EditText" resource-id="email" text="" bounds="[100,200][500,300]" /></hierarchy>'
        device.execute_cmd = Mock(return_value=xml)
        device.type_text = Mock()
        device.search_keyword_web = Mock()
        with patch("core.adb_manager.sleep"):
            device.search_keyword("keyboard")
        device.type_text.assert_not_called()
        device.search_keyword_web.assert_called_once_with("keyboard", None)

    def test_keyword_validation(self):
        self.assertTrue(valid_keyword("men's watch & case"))
        for text in ("", "   ", "x" * 121, "$(whoami)", "điện thoại", "a;b"):
            self.assertFalse(valid_keyword(text))

    def test_second_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.lock"
            with single_instance(path):
                with self.assertRaises(RuntimeError):
                    with single_instance(path):
                        pass

    def test_warmup_waits_three_minutes_before_scrolling_back(self):
        from core.scenarios import warmup_home
        device = Mock(device_id="test", width=1080, height=2400)
        with patch("core.scenarios.time.monotonic", side_effect=[0, 0, 0, 180]), patch("core.scenarios.sleep") as wait:
            warmup_home(device, seconds=180)
        device.open_home_feed.assert_called_once()
        self.assertEqual(device.swipe.call_count, 4)
        self.assertGreaterEqual(wait.call_args_list[0].args[0], 5)

    def test_keywords_are_not_searched_twice(self):
        device = Mock(device_id="test")
        events = []
        with patch("core.scenarios.random_delay"), patch("core.scenarios.warmup_home", side_effect=lambda d, **kw: events.append("warmup")), patch("core.scenarios.explore_category_flow"), patch("core.scenarios.search_and_browse_flow", side_effect=lambda d, key, state: events.append(key)), patch("core.scenarios.browse_search_results", side_effect=SessionExpired) as browse:
            self.assertTrue(run_device_session(device, ["naruto", "Naruto", "watch", "shoes"], 900))
        self.assertEqual(events[:2], ["warmup", "naruto"])
        self.assertCountEqual(events[2:], ["watch", "shoes"])
        browse.assert_called_once()

    def test_one_keyword_continues_results_without_searching_again(self):
        device = Mock(device_id="test")
        with patch("core.scenarios.random_delay"), patch("core.scenarios.warmup_home"), patch("core.scenarios.explore_category_flow"), patch("core.scenarios.search_and_browse_flow") as search, patch("core.scenarios.browse_search_results", side_effect=[None, SessionExpired]) as browse:
            self.assertTrue(run_device_session(device, "naruto", 900))
        search.assert_called_once()
        self.assertEqual(browse.call_count, 2)

    def test_multiline_keywords(self):
        self.assertEqual(parse_keywords("naruto\n\nNaruto\n mens watch\n"), ["naruto", "mens watch"])
        with self.assertRaises(ValueError):
            parse_keywords("\n ")

    def test_watchlist_does_not_remove_saved_item(self):
        device = object.__new__(ADBDevice)
        device.ui_nodes = Mock(return_value=[{"text": "Remove from Watchlist"}])
        device.tap_node = Mock()
        self.assertEqual(device.add_to_watchlist(), "already_saved")
        device.tap_node.assert_not_called()

    def test_watchlist_requires_confirmation(self):
        device = object.__new__(ADBDevice)
        device.ui_nodes = Mock(return_value=[{"text": "Add to watchlist"}])
        device.tap_node = Mock()
        with patch("core.adb_manager.sleep"):
            self.assertEqual(device.add_to_watchlist(), "unconfirmed")
        device.tap_node.assert_called_once()

    def test_watchlist_added(self):
        device = object.__new__(ADBDevice)
        device.ui_nodes = Mock(side_effect=[[{"text": "Add to watchlist"}], [{"text": "Watching"}]])
        device.tap_node = Mock()
        with patch("core.adb_manager.sleep"):
            self.assertEqual(device.add_to_watchlist(), "added")
        device.tap_node.assert_called_once()

    def test_watchlist_budget_shared_between_products(self):
        from core.scenarios import view_product_detail
        for status in ("added", "unconfirmed"):
            device = Mock(device_id="test", width=1080, height=2400)
            device.add_to_watchlist.return_value = status
            state = {"remaining": 1}
            with patch("core.scenarios.sleep"), patch("core.scenarios.random.random", return_value=1):
                view_product_detail(device, state)
                view_product_detail(device, state)
            device.add_to_watchlist.assert_called_once()
            self.assertEqual(state["remaining"], 0)

    def test_worker_receives_keywords_and_watchlist_option(self):
        from main import worker_task
        with patch("main.ADBDevice") as device, patch("main.run_device_session", return_value=True) as run:
            self.assertTrue(worker_task("test", {"keywords": ["naruto", "watch"], "watchlist": True}, 15))
            run.assert_called_once_with(device.return_value, ["naruto", "watch"], 900, add_watchlist=True, category="Fashion")

    def test_find_clickable_product_items_uses_item_cards(self):
        import xml.etree.ElementTree as ET
        from core.scenarios import find_clickable_product_items
        root = ET.fromstring(
            '<hierarchy>'
            '<node class="android.view.View" text="Department (1)" bounds="[0,700][700,800]"/>'
            '<node class="android.view.View" resource-id="item1d90eb6eb8" text="Soft Men T-Shirt Organic" bounds="[0,738][1440,1708]">'
            '<node class="android.widget.Image" text="Soft Men T-Shirt Organic" bounds="[28,766][452,1190]"/>'
            '</node>'
            '<node class="android.view.View" resource-id="itemc39835ce1a" text="Clipped at top" bounds="[0,0][1440,300]">'
            '<node class="android.widget.Image" text="Clipped at top shirt" bounds="[28,0][452,301]"/>'
            '</node>'
            '</hierarchy>')
        device = Mock(device_id="test", width=1440, height=2960)
        device.ui_nodes.return_value = list(root.iter("node"))
        self.assertEqual(find_clickable_product_items(device),
                         [(240, 978, "Soft Men T-Shirt Organic")])

    def test_no_products_means_no_tap(self):
        import xml.etree.ElementTree as ET
        from core.scenarios import find_clickable_product_items
        device = Mock(device_id="test", width=1440, height=2960)
        device.ui_nodes.return_value = [ET.Element("node", text="Buying Format filter button", bounds="[0,700][1440,800]")]
        self.assertEqual(find_clickable_product_items(device), [])

    def test_leave_product_page_presses_back_until_off_pdp(self):
        from core.scenarios import leave_product_page
        device = Mock(device_id="test")
        device.is_on_product_page.side_effect = [True, False]
        with patch("core.scenarios.sleep"):
            self.assertTrue(leave_product_page(device))
        self.assertEqual(device.press_back.call_count, 2)

    def test_category_tiles_and_watch_cards(self):
        import xml.etree.ElementTree as ET
        from core.scenarios import find_category_tiles, find_clickable_product_items
        root = ET.fromstring(
            '<hierarchy>'
            '<node class="android.view.View" clickable="true" text="Shop top categories" bounds="[0,399][1440,1755]">'
            '<node class="android.view.View" clickable="true" content-desc="Shop top categories" bounds="[56,399][1384,498]"/>'
            '<node class="android.view.View" clickable="true" content-desc="Mens" bounds="[508,583][932,1105]"/>'
            '</node>'
            '<node class="android.widget.ToggleButton" clickable="true" text="Watch Tiffany &amp;amp; Co. HardWear Pendant 18K" bounds="[1242,797][1355,910]"/>'
            '<node class="android.view.View" clickable="true" content-desc="Tiffany &amp; Co. HardWear Pendant" bounds="[734,1622][1384,1834]"/>'
            '<node class="android.view.View" clickable="true" content-desc="Up to 30% off luxury pieces" bounds="[762,2074][1355,2201]"/>'
            '</hierarchy>')
        device = Mock(device_id="test", width=1440, height=2960)
        device.ui_nodes.return_value = list(root.iter("node"))
        self.assertEqual(find_category_tiles(device), [(720, 844, "Mens")])
        self.assertEqual(find_clickable_product_items(device),
                         [(1059, 1728, "Tiffany & Co. HardWear Pendant")])


if __name__ == "__main__":
    unittest.main()
