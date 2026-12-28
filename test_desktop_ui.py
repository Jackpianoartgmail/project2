import unittest
from unittest.mock import patch

from desktop_ui import (
    SOURCE_BUZZCAST,
    BackendClient,
    duration_text,
    live_url,
    open_live_in_existing_chrome,
    open_url_in_existing_chrome,
    passes_follower_limit,
    stream_room,
    viewer_band,
)


class DesktopUITests(unittest.TestCase):
    def test_duration_text_uses_live_start_time(self):
        self.assertEqual(duration_text(3600, now=7200), "01:00:00")
        self.assertEqual(duration_text(0), "—")

    def test_viewer_bands(self):
        self.assertEqual(viewer_band(99), "quiet")
        self.assertEqual(viewer_band(100), "hit")
        self.assertEqual(viewer_band(500), "high")
        self.assertEqual(viewer_band(1000), "top")

    def test_maximum_follower_filter(self):
        self.assertTrue(passes_follower_limit(250, 0))
        self.assertTrue(passes_follower_limit(250, 250))
        self.assertFalse(passes_follower_limit(251, 250))
        self.assertTrue(passes_follower_limit(None, 250))

    def test_live_url_encodes_handle(self):
        self.assertEqual(live_url("creator.name"), "https://www.tiktok.com/@creator.name/live")
        self.assertIn("%20", live_url("creator name"))

    def test_buzzcast_stream_maps_to_monitor_fields(self):
        room = stream_room(
            {
                "room_id": "room-1",
                "username": "creator",
                "nickname": "Host",
                "viewer_count": 125,
                "follower_count": 321,
                "start_time": 1798480366000,
                "share_url": "https://s.buzzcast.info/m/d/example",
            },
            SOURCE_BUZZCAST,
        )
        self.assertEqual(room["id_str"], "room-1")
        self.assertEqual(room["user_count"], 125)
        self.assertEqual(room["start_time"], 1798480366000)
        self.assertEqual(room["owner"]["display_id"], "creator")
        self.assertEqual(room["owner"]["follow_info"]["follower_count"], 321)
        self.assertEqual(room["share_url"], "https://s.buzzcast.info/m/d/example")

    def test_buzzcast_pull_uses_its_own_backend_route(self):
        client = BackendClient(".")
        client.base_url = "http://127.0.0.1:8080"
        with patch.object(client, "_request", return_value={}) as request:
            client.pull(SOURCE_BUZZCAST)
        self.assertEqual(request.call_args.args[1], "/api/buzzcast/pull?max_pages=20")

    def test_old_backend_without_buzzcast_route_is_not_reused(self):
        client = BackendClient(".")
        with patch.object(
            client,
            "_request",
            side_effect=[
                {"tracked": [], "blocked": []},
                {"buzzcast_latest": False},
            ],
        ):
            self.assertFalse(client._is_ready("http://127.0.0.1:8080"))

    def test_does_not_launch_chrome_without_an_existing_window(self):
        with patch("desktop_ui.visible_chrome_executable", return_value=None), patch(
            "desktop_ui.subprocess.Popen"
        ) as process:
            with self.assertRaisesRegex(RuntimeError, "no new window was launched"):
                open_live_in_existing_chrome("creator")
        process.assert_not_called()

    def test_existing_chrome_receives_new_tab_command(self):
        executable = r"C:\Chrome\chrome.exe"
        with patch("desktop_ui.visible_chrome_executable", return_value=executable), patch(
            "desktop_ui.subprocess.Popen"
        ) as process:
            open_live_in_existing_chrome("creator")
        arguments = process.call_args.args[0]
        self.assertEqual(arguments[0], executable)
        self.assertIn("--new-tab", arguments)
        self.assertNotIn("--new-window", arguments)

    def test_buzzcast_share_url_opens_in_existing_chrome_tab(self):
        executable = r"C:\Chrome\chrome.exe"
        with patch("desktop_ui.visible_chrome_executable", return_value=executable), patch(
            "desktop_ui.subprocess.Popen"
        ) as process:
            open_url_in_existing_chrome("https://s.buzzcast.info/m/d/NfvR/2TPWh")
        arguments = process.call_args.args[0]
        self.assertEqual(arguments[0], executable)
        self.assertEqual(arguments[1], "--new-tab")
        self.assertEqual(arguments[2], "https://s.buzzcast.info/m/d/NfvR/2TPWh")

    def test_rejects_untrusted_stream_url(self):
        with patch("desktop_ui.visible_chrome_executable") as visible_chrome:
            with self.assertRaisesRegex(ValueError, "trusted HTTPS"):
                open_url_in_existing_chrome("https://example.com/room")
        visible_chrome.assert_not_called()


if __name__ == "__main__":
    unittest.main()
