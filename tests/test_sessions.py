from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from config import DEFAULT_BROWSER, SCHEDULE
from core.account_pool import (
    AccountResultStore,
    DeviceResetSpec,
    FileAccountPool,
    create_mail_pool,
    create_phone_pool,
)
from core.adb_manager import ADBDevice
from core.device_reset import reset_device
from core.keyword_prompt import parse_keywords, valid_keyword
from core.otp_client import (
    get_code_from_dongvan_email,
    get_code_from_sms222_url,
    poll_phone_code,
)
from core.scenarios import (
    find_clickable_product_items,
    leave_product_page,
    run_aliexpress_view_phase,
    run_device_session,
)
from core.scheduler import make_schedule, run_scheduler, save_state
from core.session_timer import SessionExpired, SessionStopped, deadline, sleep, stop_signal
from main import run_once, single_instance, worker_task


class SessionAndAliExpressTests(unittest.TestCase):
    def test_schedule_spacing_and_bounds(self):
        for seed in range(100):
            slots = make_schedule(date(2026, 9, 7), SCHEDULE, random.Random(seed))
            times = [datetime.fromisoformat(s["at"]) for s in slots]
            self.assertEqual(len(times), 3)
            reserve = timedelta(minutes=7)
            self.assertGreaterEqual(times[0], datetime(2026, 9, 7, 8))
            self.assertLessEqual(times[-1] + reserve, datetime(2026, 9, 7, 22))
            self.assertTrue(all(b - a >= reserve for a, b in zip(times, times[1:])))

    def test_restart_skips_consumed_and_missed_slots(self):
        now = datetime.now()
        state = {
            "day": now.date().isoformat(),
            "slots": [
                {"at": (now - timedelta(minutes=10)).isoformat(), "status": "pending"},
                {"at": now.isoformat(), "status": "completed"},
                {"at": now.isoformat(), "status": "pending"},
            ],
        }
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
            self.assertEqual(
                [s["status"] for s in json.loads(path.read_text())["slots"]],
                ["missed", "completed", "skipped"],
            )

    def test_wait_is_cut_at_deadline(self):
        token = deadline.set(105)
        try:
            with patch("core.session_timer.time.monotonic", side_effect=[100, 105]), patch(
                "core.session_timer.time.sleep"
            ) as wait:
                with self.assertRaises(SessionExpired):
                    sleep(30)
                wait.assert_called_once_with(5)
        finally:
            deadline.reset(token)

    def test_cancel_does_not_touch_devices(self):
        with patch("main.ask_keyword", return_value=None), patch("main.list_connected_devices") as devices:
            self.assertEqual(run_once(2, 25, 300), "skipped")
            devices.assert_not_called()

    def test_adb_failure_is_not_silenced(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        with patch("core.adb_manager.adb_path", return_value="adb"), patch(
            "core.adb_manager.subprocess.run", return_value=Mock(returncode=1, stderr="device offline")
        ):
            with self.assertRaisesRegex(RuntimeError, "device offline"):
                device.tap(1, 2)

    def test_firefox_compose_url_bar_reading(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        root = ET.fromstring(
            '<hierarchy>'
            '<node resource-id="ADDRESSBAR_URL_BOX" content-desc="https://m.aliexpress.com/item/1005001.html" enabled="true" bounds="[0,80][1080,180]" />'
            '</hierarchy>'
        )
        device.ui_nodes = Mock(return_value=list(root.iter("node")))
        self.assertEqual(device.get_browser_url(), "https://m.aliexpress.com/item/1005001.html")
        self.assertTrue(device.is_on_product_page())

    def test_search_does_not_type_into_login_field(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        xml_nodes = [
            ET.Element(
                "node",
                enabled="true",
                attrib={
                    "enabled": "true",
                    "class": "android.widget.EditText",
                    "resource-id": "email",
                    "text": "",
                    "bounds": "[100,200][500,300]",
                },
            )
        ]
        device.ui_nodes = Mock(return_value=xml_nodes)
        device.type_text = Mock()
        device.search_keyword_web = Mock(return_value=True)
        with patch("core.adb_manager.sleep"):
            device.search_keyword("wireless earbuds")
        device.type_text.assert_not_called()
        device.search_keyword_web.assert_called_once_with("wireless earbuds", None)

    def test_like_or_add_to_cart_dismisses_login_popup(self):
        device = object.__new__(ADBDevice)
        device.device_id = "test"
        pdp_nodes = [
            ET.Element("node", text="Add to Cart", bounds="[100,2000][900,2150]"),
        ]
        popup_nodes = [
            ET.Element("node", text="Sign in"),
            ET.Element("node", text="Register"),
        ]
        device.ui_nodes = Mock(side_effect=[pdp_nodes, popup_nodes])
        device.tap = Mock()
        device.press_back = Mock()
        with patch("core.adb_manager.sleep"), patch("core.adb_manager.random.random", return_value=0.1):
            res = device.like_or_add_to_cart()
        self.assertEqual(res, "login_prompted")
        device.tap.assert_called_once_with(500, 2075)
        device.press_back.assert_called_once()

    def test_keyword_validation_and_multiline(self):
        self.assertTrue(valid_keyword("wireless earbuds 2026"))
        for text in ("", "   ", "x" * 121, "$(whoami)", "điện thoại", "a;b"):
            self.assertFalse(valid_keyword(text))
        self.assertEqual(parse_keywords("earbuds\n\nEarbuds\n usb cable\n"), ["earbuds", "usb cable"])

    def test_second_instance_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.lock"
            with single_instance(path):
                with self.assertRaises(RuntimeError):
                    with single_instance(path):
                        pass

    def test_file_account_pool_acquire_and_restore(self):
        with tempfile.TemporaryDirectory() as d:
            mail_file = Path(d) / "mails.txt"
            phone_file = Path(d) / "phones.txt"
            mail_file.write_text(
                "# header\na@hotmail.com|p1|rt1|cid1\na@hotmail.com|p1|rt1|cid1\nb@hotmail.com|p2|rt2|cid2\n",
                encoding="utf-8",
            )
            phone_file.write_text("6674361332|https://sms222.us?token=t1\n", encoding="utf-8")

            m_pool = create_mail_pool(mail_file)
            p_pool = create_phone_pool(phone_file)

            self.assertEqual(m_pool.remaining(), 2)
            first = m_pool.acquire()
            self.assertEqual(first.email, "a@hotmail.com")
            self.assertEqual(m_pool.remaining(), 1)
            self.assertNotIn("a@hotmail.com", mail_file.read_text(encoding="utf-8"))

            phone = p_pool.acquire()
            self.assertEqual(p_pool.remaining(), 0)
            p_pool.restore(phone)
            self.assertEqual(p_pool.remaining(), 1)
            self.assertIn("6674361332|https://sms222.us?token=t1", phone_file.read_text(encoding="utf-8"))

    def test_parse_mail_line_strips_trailing_recovery_mail(self):
        from core.account_pool import normalize_mail_line, parse_mail_line

        raw = "patriciawalker5wepgrvj@hotmail.com|pw123|M.C536_RT|9e5f94bc-e8a4|patriciawalker@fviainboxes.com"
        acc = parse_mail_line(raw)
        self.assertIsNotNone(acc)
        self.assertEqual(acc.email, "patriciawalker5wepgrvj@hotmail.com")
        self.assertEqual(acc.password, "pw123")
        self.assertEqual(acc.refresh_token, "M.C536_RT")
        self.assertEqual(acc.client_id, "9e5f94bc-e8a4")
        self.assertEqual(
            acc.raw_line,
            "patriciawalker5wepgrvj@hotmail.com|pw123|M.C536_RT|9e5f94bc-e8a4",
        )
        self.assertEqual(normalize_mail_line(raw), acc.raw_line)

    def test_account_result_store_writes_csv_and_sqlite(self):
        with tempfile.TemporaryDirectory() as d:
            csv_path = Path(d) / "accounts.csv"
            db_path = Path(d) / "accounts.db"
            store = AccountResultStore(csv_path, db_path)
            store.save(
                sdt="6674361332",
                email="user@hotmail.com",
                password="Secret!123",
                link="https://sms222.us?token=abc",
                is_mail_added=True,
                account_created=True,
                status="success",
                device_id="dev1",
                note="Reg thanh cong",
            )
            csv_text = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("user@hotmail.com", csv_text)
            self.assertIn("Secret!123", csv_text)
            with closing(sqlite3.connect(str(db_path))) as conn:
                row = conn.execute("SELECT email, status, device_id FROM execution_records").fetchone()
            self.assertEqual(row, ("user@hotmail.com", "success", "dev1"))

    def test_dongvan_email_otp_extraction(self):
        now_vn = datetime(2026, 12, 4, 23, 30, tzinfo=timezone(timedelta(hours=7)))
        fake_resp = Mock()
        fake_resp.json.return_value = {
            "status": True,
            "messages": [
                {
                    "from": "Account@notice.aliexpress.com",
                    "date": "23:29 - 04/12/2026",
                    "subject": "AliExpress verification code: 4829",
                    "message": "<span>654321</span>",
                }
            ],
        }
        sess = Mock()
        sess.post.return_value = fake_resp

        code4 = get_code_from_dongvan_email(
            "u@hotmail.com|pw|rt|cid",
            is_6digit=False,
            now_utc=now_vn.astimezone(timezone.utc),
            session=sess,
        )
        code6 = get_code_from_dongvan_email(
            "u@hotmail.com|pw|rt|cid",
            is_6digit=True,
            now_utc=now_vn.astimezone(timezone.utc),
            session=sess,
        )
        self.assertEqual(code4, "4829")
        self.assertEqual(code6, "654321")

    def test_sms222_avoids_previous_code_per_session(self):
        with patch(
            "core.otp_client.get_code_from_sms222_url",
            side_effect=["111222", "999888"],
        ), patch("core.otp_client.time.sleep"):
            code = poll_phone_code("https://sms222.us?token=x", previous_code="111222", attempts=2, interval=0.5)
        self.assertEqual(code, "999888")

    def test_reset_device_skips_empty_link_and_retries_network_error(self):
        device = Mock(device_id="ser1", detected_browser="org.mozilla.firefox")
        ok_resp = Mock()
        ok_resp.json.return_value = {"Success": True}
        ok_resp.__enter__ = Mock(return_value=ok_resp)
        ok_resp.__exit__ = Mock(return_value=False)

        sess = Mock()
        sess.get.side_effect = [RuntimeError("conn refused"), ok_resp, ok_resp]

        spec = DeviceResetSpec(serial="ser1", changer_tool="OneChanger", sock="1.2.3.4:8080:u:p", change_ip_link="")
        with patch("core.device_reset.time.sleep"), patch("core.device_reset.ensure_wifi_connected", return_value=True):
            reset_device(device, reset_spec=spec, session=sess, log_fn=lambda _m: None)

        self.assertEqual(sess.get.call_count, 3)
        device.clear_browser_data.assert_called_once_with("org.mozilla.firefox")

    def test_run_device_session_runs_2min_view_then_reg(self):
        device = Mock(device_id="dev1", detected_browser=DEFAULT_BROWSER, width=1080, height=2400)
        events = []
        with patch("core.scenarios.reset_device", side_effect=lambda d, **kw: events.append("reset")), patch(
            "core.scenarios.run_aliexpress_view_phase",
            side_effect=lambda d, **kw: events.append(("view", kw["duration_seconds"])),
        ), patch(
            "core.scenarios.register_aliexpress_account",
            side_effect=lambda *a, **kw: (events.append("reg"), True)[1],
        ):
            ok = run_device_session(
                device,
                keyword="wireless earbuds",
                duration_seconds=120,
                mail_pool=Mock(),
                phone_pool=Mock(),
                result_store=Mock(),
            )
        self.assertTrue(ok)
        self.assertEqual(events, ["reset", ("view", 120), "reg"])

    def test_view_phase_finishes_cleanly_on_session_expired(self):
        device = Mock(device_id="dev1", width=1080, height=2400)
        with patch("core.scenarios.warmup_home"), patch(
            "core.scenarios.search_and_browse_flow", side_effect=SessionExpired
        ):
            state = run_aliexpress_view_phase(device, keywords="earbuds", duration_seconds=120)
        self.assertEqual(state["remaining"], 2)
        self.assertIsNone(deadline.get())

    def test_worker_task_uses_firefox_default(self):
        with patch("main.ADBDevice") as dev_cls, patch("main.run_device_session", return_value=True) as run_sess:
            ok = worker_task("ser1", {"keywords": ["usb c cable"], "watchlist": True}, 2, browser="org.mozilla.firefox")
        self.assertTrue(ok)
        dev_cls.assert_called_once_with("ser1", browser="org.mozilla.firefox")
        run_sess.assert_called_once()

    def test_find_clickable_product_items_parses_aliexpress_cards(self):
        root = ET.fromstring(
            '<hierarchy>'
            '<node class="android.widget.Image" enabled="true" text="Wireless Bluetooth Earbuds Noise Cancelling" bounds="[40,600][500,1060]"/>'
            '<node class="android.widget.Image" enabled="true" text="Search" bounds="[40,100][900,170]"/>'
            '</hierarchy>'
        )
        device = Mock(device_id="test", width=1080, height=2400)
        device.ui_nodes.return_value = list(root.iter("node"))
        self.assertEqual(
            find_clickable_product_items(device),
            [(270, 830, "Wireless Bluetooth Earbuds Noise Cancelling")],
        )

    def test_leave_product_page_presses_back_until_off_pdp(self):
        device = Mock(device_id="test")
        device.is_on_product_page.side_effect = [True, False]
        with patch("core.scenarios.sleep"):
            self.assertTrue(leave_product_page(device))
        self.assertEqual(device.press_back.call_count, 2)

    def test_frozen_app_dir_and_bundled_adb_lookup(self):
        import sys
        import config
        from core.adb_manager import adb_path

        with tempfile.TemporaryDirectory() as d:
            fake_exe = Path(d) / "AliExpressPhoneAuto.exe"
            fake_exe.write_bytes(b"MZ")
            res_dir = Path(d) / "Resources"
            res_dir.mkdir()
            (res_dir / "adb.exe").write_bytes(b"MZ")
            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "executable", str(fake_exe)
            ):
                self.assertEqual(config.get_app_dir(), Path(d).resolve())
                with patch("config.BASE_DIR", Path(d).resolve()), patch(
                    "core.adb_manager.BASE_DIR", Path(d).resolve()
                ), patch.dict("os.environ", {"ADB_PATH": ""}):
                    self.assertEqual(adb_path(), str(Path(d).resolve() / "Resources" / "adb.exe"))

    def test_stop_signal_aborts_before_reg_and_main_launches_gui_by_default(self):
        import sys
        import threading
        import main as main_mod

        ev = threading.Event()
        ev.set()
        device = Mock(device_id="dev1", detected_browser=DEFAULT_BROWSER, width=1080, height=2400)
        tok = stop_signal.set(ev)
        try:
            with patch("core.scenarios.reset_device"), patch(
                "core.scenarios.run_aliexpress_view_phase", side_effect=SessionStopped("stopped")
            ), patch("core.scenarios.register_aliexpress_account") as reg:
                self.assertFalse(run_device_session(device, duration_seconds=120))
                reg.assert_not_called()
        finally:
            stop_signal.reset(tok)

        with tempfile.TemporaryDirectory() as d:
            with patch.object(sys, "argv", ["main.py"]), patch(
                "main.BASE_DIR", Path(d)
            ), patch("core.gui_app.launch_gui", return_value=0) as gui_fn:
                self.assertEqual(main_mod.main(), 0)
                gui_fn.assert_called_once()

    def test_register_aliexpress_account_email_flow_without_burning_phone(self):
        from core.aliexpress_reg import register_aliexpress_account

        with tempfile.TemporaryDirectory() as d:
            mail_file = Path(d) / "mails.txt"
            phone_file = Path(d) / "phones.txt"
            mail_file.write_text("alice@hotmail.com|pw|rt|cid\n", encoding="utf-8")
            phone_file.write_text("6674361332|https://sms222.us?token=t1\n", encoding="utf-8")
            m_pool = create_mail_pool(mail_file)
            p_pool = create_phone_pool(phone_file)
            store = AccountResultStore(Path(d) / "accounts.csv", Path(d) / "accounts.db")

            device = Mock(device_id="dev1")
            device.get_u2.return_value.dump_hierarchy.side_effect = [
                '<hierarchy><node text="Trouble signing in?"/></hierarchy>',
                '<hierarchy><node text="Modify email address"/></hierarchy>',
                '<hierarchy><node text="Modify email address"/></hierarchy>',  # _screen_moved_away before poll
                '<hierarchy><node text="Modify email address"/></hierarchy>',  # _screen_moved_away after poll
                '<hierarchy><node text="Update password"/></hierarchy>',
            ]
            device.is_any_element_visible.side_effect = [
                (True, "Modify email address", ""),    # _input_mail_code_step visible
                (False, "", ""),                       # wrong code check
                (True, "Update password", ""),         # _set_account_password check
                (True, "Never save", ""),              # Firefox save prompt
                (True, "Password changed", ""),        # success confirmation
            ]
            device.wait_and_input_text.return_value = True
            device.input_otp_digits.return_value = True
            device.wait_and_tap_selector.return_value = True

            with patch("core.aliexpress_reg.handle_captcha_if_needed", return_value=True), patch(
                "core.aliexpress_reg.poll_mail_code", return_value="4829"
            ), patch("core.aliexpress_reg.time.sleep"):
                ok = register_aliexpress_account(
                    device, m_pool, p_pool, store, password="MyStrong!Pass1", log_fn=lambda _m: None
                )

            self.assertTrue(ok)
            self.assertEqual(m_pool.remaining(), 0)
            self.assertEqual(p_pool.remaining(), 1)
            with closing(sqlite3.connect(str(Path(d) / "accounts.db"))) as conn:
                row = conn.execute("SELECT email, password, status, sdt FROM execution_records").fetchone()
            self.assertEqual(row, ("alice@hotmail.com|pw|rt|cid", "MyStrong!Pass1", "success", ""))

    def test_run_device_session_views_product_links_before_reg(self):
        device = Mock(device_id="dev1", detected_browser=DEFAULT_BROWSER, width=1080, height=2400)
        events = []
        with patch("core.scenarios.reset_device", side_effect=lambda d, **kw: events.append("reset")), patch(
            "core.scenarios.run_view_links_session",
            side_effect=lambda d, links, **kw: (events.append(("view_links", list(links))), {"status": "success"})[1],
        ), patch(
            "core.scenarios.register_aliexpress_account",
            side_effect=lambda *a, **kw: (events.append("reg"), True)[1],
        ):
            ok = run_device_session(
                device,
                links=["https://www.aliexpress.com/item/1005001.html"],
                duration_seconds=120,
                mail_pool=Mock(),
                phone_pool=Mock(),
                result_store=Mock(),
            )
        self.assertTrue(ok)
        self.assertEqual(
            events,
            ["reset", ("view_links", ["https://www.aliexpress.com/item/1005001.html"]), "reg"],
        )

    def test_reg_handles_maintenance_home_relogin_then_sms_and_password(self):
        from core.aliexpress_reg import register_aliexpress_account

        with tempfile.TemporaryDirectory() as d:
            mail_file = Path(d) / "mails.txt"
            phone_file = Path(d) / "phones.txt"
            mail_file.write_text("bob@hotmail.com|pw|rt|cid\n", encoding="utf-8")
            phone_file.write_text("6674361332|https://sms222.us?token=t1\n", encoding="utf-8")
            m_pool = create_mail_pool(mail_file)
            p_pool = create_phone_pool(phone_file)
            store = AccountResultStore(Path(d) / "accounts.csv", Path(d) / "accounts.db")

            device = Mock(device_id="dev1")
            device.get_u2.return_value.dump_hierarchy.side_effect = [
                '<hierarchy><node text="Page under maintenance"/><node text="Keep shopping"/></hierarchy>',
                '<hierarchy><node text="Trouble signing in?"/></hierarchy>',
                '<hierarchy><node text="Email verification code"/></hierarchy>',
                '<hierarchy><node text="Email verification code"/></hierarchy>',  # _screen_moved_away before poll
                '<hierarchy><node text="Email verification code"/></hierarchy>',  # _screen_moved_away after poll
                '<hierarchy><node text="Ship to"/></hierarchy>',
                '<hierarchy><node text="Verify with an SMS code"/></hierarchy>',
                '<hierarchy><node text="Update password"/></hierarchy>',
            ]
            device.is_any_element_visible.side_effect = [
                (True, "Email verification code", ""),   # _input_mail_code_step visible
                (False, "", ""),                         # wrong code check
                (True, "Email added", ""),               # done check after Verify
                (True, "Verify with an SMS code", ""),   # _input_phone_code_step visible
                (False, "", ""),                         # Mobile Number check
                (False, "", ""),                         # Get Code check
                (False, "", ""),                         # split box check
                (False, "", ""),                         # wrong SMS code check
                (False, "", ""),                         # still_sms check
                (True, "Update password", ""),           # ok_after check
                (True, "Update password", ""),           # _set_account_password check
                (True, "Never save", ""),                # Firefox save prompt
                (True, "Password changed", ""),          # success!
            ]
            device.wait_and_input_text.return_value = True
            device.input_otp_digits.return_value = True
            device.wait_and_tap_selector.return_value = True

            with patch("core.aliexpress_reg.handle_captcha_if_needed", return_value=True), patch(
                "core.aliexpress_reg.poll_mail_code", return_value="1122"
            ), patch("core.aliexpress_reg.poll_phone_code", return_value="654321"), patch(
                "core.aliexpress_reg.time.sleep"
            ):
                ok = register_aliexpress_account(
                    device, m_pool, p_pool, store, password="MyStrong!Pass2", log_fn=lambda _m: None
                )

            self.assertTrue(ok)
            tapped_selectors = [call.args[0] for call in device.wait_and_tap_selector.call_args_list]
            self.assertTrue(any("Keep shopping" in s for s in tapped_selectors))
            with closing(sqlite3.connect(str(Path(d) / "accounts.db"))) as conn:
                row = conn.execute("SELECT email, password, status, sdt FROM execution_records").fetchone()
            self.assertEqual(
                row,
                ("bob@hotmail.com|pw|rt|cid", "MyStrong!Pass2", "success", "6674361332|https://sms222.us?token=t1"),
            )

    def test_input_phone_code_step_swaps_phone_after_three_failures(self):
        from core.aliexpress_reg import RegSessionState, _input_phone_code_step

        with tempfile.TemporaryDirectory() as d:
            phones_path = Path(d) / "phones.txt"
            phones_path.write_text(
                "1111111111|https://sms222.us?token=t1\n2222222222|https://sms222.us?token=t2\n",
                encoding="utf-8",
            )
            p_pool = create_phone_pool(phones_path)
            phone1 = p_pool.acquire()
            state = RegSessionState(phone_account=phone1, last_phone_code="000000")

            device = Mock(device_id="dev1")
            device.is_any_element_visible.side_effect = [
                (True, "Verify with an SMS code", ""),   # initial visible
                (False, "", ""),                         # swap0 attempt1 Mobile Number
                (False, "", ""),                         # swap0 attempt1 Get Code
                (False, "", ""),                         # swap0 attempt2 Mobile Number
                (False, "", ""),                         # swap0 attempt2 Get Code
                (False, "", ""),                         # swap0 attempt3 Mobile Number
                (False, "", ""),                         # swap0 attempt3 Get Code
                (True, "edit the number", ""),           # swap1 edit the number
                (False, "", ""),                         # is_split_box
                (False, "", ""),                         # wrong code check
                (False, "", ""),                         # still_sms check
                (True, "Update password", ""),           # ok_after check
            ]
            device.wait_and_input_text.return_value = True
            device.input_otp_digits.return_value = True
            device.wait_and_tap_selector.return_value = True

            with patch("core.aliexpress_reg.handle_captcha_if_needed", return_value=True), patch(
                "core.aliexpress_reg.poll_phone_code",
                side_effect=["", "", "", "998877"],
            ) as mock_poll, patch("core.aliexpress_reg.time.sleep"):
                ok = _input_phone_code_step(
                    device, state, phone1, phone_pool=p_pool, timeout=10, from_email_flow=False, log=lambda _m: None
                )

            self.assertTrue(ok)
            self.assertEqual(state.phone_account.sdt, "2222222222")
            self.assertEqual(state.last_phone_code, "998877")
            self.assertEqual(mock_poll.call_count, 4)
            device.wait_and_input_text.assert_any_call("2222222222", selector="EditText[0]", clear=True, timeout=15)

    def test_updater_version_comparison_and_manifest_check(self):
        from core.updater import check_for_update, is_newer_version, parse_version

        self.assertEqual(parse_version("v2.1.10"), (2, 1, 10))
        self.assertTrue(is_newer_version("2.1.2", "2.1.1"))
        self.assertTrue(is_newer_version("2.1.10", "2.1.2"))
        self.assertFalse(is_newer_version("2.1.1", "2.1.1"))

        fake_resp = Mock()
        fake_resp.json.return_value = {
            "version": "2.2.0",
            "download_url": "https://example.com/AliExpressPhoneAutomation.exe",
            "notes": "Fix bug + update port",
        }
        sess = Mock()
        sess.get.return_value.__enter__ = Mock(return_value=fake_resp)
        sess.get.return_value.__exit__ = Mock(return_value=False)

        info = check_for_update("https://example.com/version.json", current_version="2.1.1", session=sess)
        self.assertIsNotNone(info)
        self.assertEqual(info.version, "2.2.0")
        self.assertEqual(info.download_url, "https://example.com/AliExpressPhoneAutomation.exe")

        fake_resp.json.return_value = {"version": "2.1.1", "download_url": "https://example.com/app.exe"}
        self.assertIsNone(check_for_update("https://example.com/version.json", current_version="2.1.1", session=sess))

    def test_reset_device_uses_custom_changer_base_url(self):
        from core.account_pool import DeviceResetSpec
        from core.device_reset import reset_device

        device = Mock(device_id="SER999")
        spec = DeviceResetSpec(serial="SER999", changer_tool="OneChanger", sock="1.2.3.4:9093:u:p")
        ok_resp = Mock()
        ok_resp.json.return_value = {"Success": True}
        sess = Mock()
        sess.get.return_value.__enter__ = Mock(return_value=ok_resp)
        sess.get.return_value.__exit__ = Mock(return_value=False)

        with patch("core.device_reset.ensure_wifi_connected", return_value=True), patch("core.device_reset.time.sleep"):
            reset_device(
                device,
                reset_spec=spec,
                changer_base_url="http://localhost:60005",
                clear_firefox=False,
                session=sess,
                log_fn=lambda _m: None,
            )

        called_urls = [c.args[0] for c in sess.get.call_args_list]
        self.assertEqual(called_urls, ["http://localhost:60005/change", "http://localhost:60005/configSock"])

    def test_capmonster_client_balance_and_task_polling(self):
        from core.capmonster import CapMonsterClient

        sess = Mock()
        bal_resp = Mock()
        bal_resp.json.return_value = {"errorId": 0, "balance": 9.875}
        create_resp = Mock()
        create_resp.json.return_value = {"errorId": 0, "taskId": "task-123"}
        proc_resp = Mock()
        proc_resp.json.return_value = {"errorId": 0, "status": "processing"}
        ready_resp = Mock()
        ready_resp.json.return_value = {"errorId": 0, "status": "ready", "solution": {"answer": [True, False]}}
        sess.post.side_effect = [bal_resp, create_resp, proc_resp, ready_resp]

        client = CapMonsterClient("cm-key-123", session=sess)
        self.assertAlmostEqual(client.get_balance(), 9.875)
        with patch("core.capmonster.time.sleep"):
            sol = client.solve_complex_image(["b64img"], "recaptcha", {"Task": "cars"})
        self.assertEqual(sol, {"answer": [True, False]})

    def test_capmonster_solve_slider_and_grid_on_device(self):
        from PIL import Image
        from core.capmonster import solve_captcha_on_device

        device = Mock(device_id="SER_CM")
        device.get_screen_size.return_value = (1080, 2400)
        device.get_u2.return_value = None
        device.ui_nodes.return_value = [
            {"text": "Please slide to verify", "bounds": "[120,1100][960,1220]"},
            {"text": ">>", "resource-id": "nc_1_n1z", "bounds": "[120,1100][240,1220]"},
        ]

        fake_client = Mock()
        with patch("core.capmonster._capture_screen_pil", return_value=None), patch(
            "core.capmonster._is_still_captcha", side_effect=[False]
        ), patch("core.capmonster.time.sleep"):
            ok_slider = solve_captcha_on_device(device, "cm-key", client=fake_client, log_fn=lambda _m: None)
        self.assertTrue(ok_slider)
        device.execute_cmd.assert_called_once()

        # Grid 3x3 test
        device.reset_mock()
        device.get_screen_size.return_value = (1080, 2400)
        device.get_u2.return_value = None
        device.ui_nodes.return_value = [
            {"text": "Select all images with traffic lights", "bounds": "[100,400][980,550]"},
            {"text": "Verify", "bounds": "[720,1650][940,1750]"},
        ]
        fake_client.solve_complex_image.return_value = {"answer": [True, False, False, False, True, False, False, False, False]}
        with patch("core.capmonster._capture_screen_pil", return_value=Image.new("RGB", (1080, 2400))), patch(
            "core.capmonster._is_still_captcha", side_effect=[False]
        ), patch("core.capmonster.time.sleep"):
            ok_grid = solve_captcha_on_device(device, "cm-key", client=fake_client, log_fn=lambda _m: None)
        self.assertTrue(ok_grid)
        # 2 cells tapped + 1 Verify button tap = 3 taps
        self.assertEqual(device.tap.call_count, 3)

    def test_handle_captcha_if_needed_skips_without_popup_when_capmonster_fails(self):
        from config import CAPMONSTER_CONFIG
        from core.captcha_handler import handle_captcha_if_needed

        device = Mock(device_id="SER_CM2")
        orig_enabled = CAPMONSTER_CONFIG["enabled"]
        orig_key = CAPMONSTER_CONFIG["api_key"]
        try:
            CAPMONSTER_CONFIG["enabled"] = True
            CAPMONSTER_CONFIG["api_key"] = "cm-key"
            with patch("core.captcha_handler.is_captcha_present", return_value=True), patch(
                "core.captcha_handler.show_captcha_dialog"
            ) as dlg_mock, patch("core.capmonster.solve_captcha_on_device", return_value=False):
                self.assertFalse(handle_captcha_if_needed(device))
                dlg_mock.assert_not_called()

            with patch("core.captcha_handler.is_captcha_present", return_value=True), patch(
                "core.captcha_handler.show_captcha_dialog"
            ) as dlg_mock, patch("core.capmonster.solve_captcha_on_device", return_value=True), patch(
                "core.captcha_handler.time.sleep"
            ):
                self.assertTrue(handle_captcha_if_needed(device))
                dlg_mock.assert_not_called()
        finally:
            CAPMONSTER_CONFIG["enabled"] = orig_enabled
            CAPMONSTER_CONFIG["api_key"] = orig_key


if __name__ == "__main__":
    unittest.main()
