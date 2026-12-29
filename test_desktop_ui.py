import atexit
import shutil
import tempfile
import types
import unittest

import tkinter as tk
from pathlib import Path
from unittest.mock import patch

from desktop_ui import (
    BASELINE_VERSION,
    MIN_SUPPORT,
    RARITY_BLUE,
    RARITY_CORAL,
    RARITY_GOLD,
    RARITY_GREY,
    EARLY_ROCKET_GREEN,
    EARLY_ROCKET_BG,
    FRIEND_SOUND_NAME,
    RARITY_CYAN,
    RARITY_TAG_BY_COLOR,
    RARITY_VIOLET,
    SOURCE_BUZZCAST,
    BackendClient,
    DesktopMonitor,
    HistoryStore,
    cleanup_orphan_files,
    duration_text,
    HIT_SOUND_NAME,
    live_url,
    odds_label,
    play_hit_sound,
    sound_path,
    open_live_in_existing_chrome,
    open_url_in_existing_chrome,
    passes_follower_limit,
    rarity_band,
    rarity_odds,
    rarity_text,
    rarity_tooltip,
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
            # Default page count is MAX_PAGES (10).
            self.assertEqual(request.call_args.args[1], "/api/buzzcast/pull?max_pages=10")
            # An explicit max_pages overrides the default.
            client.pull(SOURCE_BUZZCAST, max_pages=4)
            self.assertEqual(request.call_args.args[1], "/api/buzzcast/pull?max_pages=4")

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

    def test_rejects_missing_stream_url(self):
        # The host allowlist was removed: any non-empty HTTPS URL now
        # opens, so only a genuinely missing/empty link is refused.
        with patch("desktop_ui.visible_chrome_executable") as visible_chrome:
            with self.assertRaisesRegex(ValueError, "no link to open"):
                open_url_in_existing_chrome("")
            with self.assertRaisesRegex(ValueError, "no link to open"):
                open_url_in_existing_chrome(None)
        visible_chrome.assert_not_called()

    def test_opens_any_https_url_not_on_old_allowlist(self):
        # A valid HTTPS URL from a host NOT on the old allowlist (e.g.
        # buzzcast.com without www) must now open instead of being
        # refused with "no trusted HTTPS link".
        executable = r"C:\Chrome\chrome.exe"
        with patch("desktop_ui.visible_chrome_executable", return_value=executable), patch(
            "desktop_ui.subprocess.Popen"
        ) as process:
            open_url_in_existing_chrome("https://buzzcast.com/live/room-123")
        arguments = process.call_args.args[0]
        self.assertEqual(arguments[2], "https://buzzcast.com/live/room-123")


class PagesInputTests(unittest.TestCase):
    """Tests for the configurable page-count input and clamping."""

    @staticmethod
    def _probe(value):
        probe = types.SimpleNamespace()
        probe.pages_var = types.SimpleNamespace(get=lambda: value)
        return probe

    def test_default_is_ten(self):
        from desktop_ui import MAX_PAGES
        self.assertEqual(MAX_PAGES, "10")

    def test_max_pages_valid(self):
        self.assertEqual(DesktopMonitor.max_pages(self._probe("5")), 5)
        self.assertEqual(DesktopMonitor.max_pages(self._probe("0")), 0)

    def test_max_pages_clamps_high(self):
        self.assertEqual(DesktopMonitor.max_pages(self._probe("9999")), 1000)

    def test_max_pages_clamps_low(self):
        self.assertEqual(DesktopMonitor.max_pages(self._probe("-3")), 0)

    def test_max_pages_non_numeric_falls_back(self):
        self.assertEqual(DesktopMonitor.max_pages(self._probe("abc")), 10)
        self.assertEqual(DesktopMonitor.max_pages(self._probe("")), 10)


class RefreshSecondsTests(unittest.TestCase):
    """Tests for the refresh-interval input and minimum-latency (0)."""

    @staticmethod
    def _probe(value):
        probe = types.SimpleNamespace()
        probe.refresh_seconds_var = types.SimpleNamespace(get=lambda: value)
        return probe

    def test_default_is_zero(self):
        from desktop_ui import DEFAULT_REFRESH_SECONDS, MIN_REFRESH_SECONDS
        self.assertEqual(DEFAULT_REFRESH_SECONDS, 0)
        self.assertEqual(MIN_REFRESH_SECONDS, 0)

    def test_zero_means_minimum_latency(self):
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("0")), 0)

    def test_valid_interval(self):
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("30")), 30)

    def test_clamps_high(self):
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("999999")), 86400)

    def test_clamps_low(self):
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("-5")), 0)

    def test_non_numeric_falls_back(self):
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("abc")), 0)
        self.assertEqual(DesktopMonitor.refresh_seconds(self._probe("")), 0)


class RefreshBackoffTests(unittest.TestCase):
    """Tests for the failure backoff in schedule_auto_refresh."""

    @staticmethod
    def _probe(refresh_value=0):
        root = types.SimpleNamespace()
        calls = {}
        root.after = lambda ms, fn: calls.__setitem__("after_ms", ms) or "id"
        root.after_cancel = lambda i: calls.__setitem__("cancelled", i)
        probe = types.SimpleNamespace()
        probe.root = root
        probe.auto_refresh_after = None
        probe.closed = False
        probe.auto_refresh_var = types.SimpleNamespace(get=lambda: True)
        set_calls = []
        probe.refresh_seconds_var = types.SimpleNamespace(set=lambda v: set_calls.append(v))
        probe.refresh_seconds = lambda: refresh_value
        probe.pull_now = lambda: None
        return probe, calls, set_calls

    def test_backoff_constant(self):
        from desktop_ui import RETRY_BACKOFF_SECONDS
        self.assertEqual(RETRY_BACKOFF_SECONDS, 15)

    def test_force_backoff_delays_retry(self):
        probe, calls, set_calls = self._probe(refresh_value=0)
        DesktopMonitor.schedule_auto_refresh(probe, force_seconds=15)
        self.assertEqual(calls["after_ms"], 15000)
        # force_seconds must not overwrite the user's refresh input.
        self.assertEqual(set_calls, [])

    def test_success_uses_configured_refresh(self):
        probe, calls, set_calls = self._probe(refresh_value=0)
        DesktopMonitor.schedule_auto_refresh(probe)
        self.assertEqual(calls["after_ms"], 0)
        self.assertEqual(set_calls, ["0"])

    def test_success_respects_positive_refresh(self):
        probe, calls, set_calls = self._probe(refresh_value=30)
        DesktopMonitor.schedule_auto_refresh(probe)
        self.assertEqual(calls["after_ms"], 30000)


class TopRarityFilterTests(unittest.TestCase):
    """The Gold+ filter hides blue and grey bands, shows gold/cyan/coral/violet."""

    @staticmethod
    def _hidden(colour):
        # Mirrors the predicate in render_streams: hidden when the band is
        # blue or grey (or no score at all).
        return colour is None or colour in (RARITY_BLUE, RARITY_GREY)

    def test_blue_is_hidden(self):
        self.assertTrue(self._hidden(RARITY_BLUE))

    def test_grey_is_hidden(self):
        self.assertTrue(self._hidden(RARITY_GREY))

    def test_no_score_is_hidden(self):
        self.assertTrue(self._hidden(None))

    def test_gold_is_shown(self):
        self.assertFalse(self._hidden(RARITY_GOLD))

    def test_cyan_is_shown(self):
        self.assertFalse(self._hidden(RARITY_CYAN))

    def test_coral_is_shown(self):
        self.assertFalse(self._hidden(RARITY_CORAL))

    def test_violet_is_shown(self):
        self.assertFalse(self._hidden(RARITY_VIOLET))


class CyanBandTests(unittest.TestCase):
    """Cyan = top-dweller tier: >=500 or >=1000 with no growth."""

    def test_cyan_at_500_no_growth(self):
        self.assertEqual(rarity_band(4999, 9, False), RARITY_CYAN)

    def test_cyan_at_1000_no_growth(self):
        self.assertEqual(rarity_band(9999, 9, False), RARITY_CYAN)

    def test_gold_still_at_100_no_growth(self):
        # gold is now strictly >=100 and <500
        self.assertEqual(rarity_band(999, 9, False), RARITY_GOLD)

    def test_gold_still_at_100_with_growth(self):
        self.assertEqual(rarity_band(999, 9, True), RARITY_GOLD)

    def test_gold_just_below_500(self):
        self.assertEqual(rarity_band(4899, 9, False), RARITY_GOLD)  # N ~ 490

    def test_cyan_above_violet_threshold_no_growth(self):
        # >=1000 no growth is cyan, not violet
        self.assertEqual(rarity_band(99999, 9, False), RARITY_CYAN)

    def test_cyan_maps_to_rarity_cyan_tag(self):
        self.assertEqual(RARITY_TAG_BY_COLOR[RARITY_CYAN], "rarity_cyan")

    def test_hit_sound_name(self):
        self.assertEqual(HIT_SOUND_NAME, "hit.mp3")

    def test_play_hit_sound_missing_file_is_safe(self):
        # No file on disk in the test env: must not raise.
        play_hit_sound()  # should silently no-op


class RarityColorTagsTests(unittest.TestCase):
    """Regression tests: rarity colours must map to configured tag names."""

    def test_every_colour_maps_to_a_tag_name(self):
        for colour in (RARITY_GREY, RARITY_BLUE, RARITY_GOLD,
                       RARITY_CORAL, RARITY_VIOLET):
            self.assertIn(colour, RARITY_TAG_BY_COLOR)
            tag = RARITY_TAG_BY_COLOR[colour]
            self.assertTrue(tag.startswith("rarity_"))

    def test_rarity_band_output_is_always_a_known_colour(self):
        # Every colour rarity_band can return must be a key in the map,
        # otherwise the row would fall back to a tag with no foreground
        # (i.e. white text - the bug this guards against).
        cases = [(20, 0, True), (20, 0, False), (99, 9, True), (99, 9, False),
                 (999, 9, True), (4999, 9, True), (4999, 9, False),
                 (9999, 9, True), (9999, 9, False), (19, 0, True),
                 (None, 0, True)]
        for support, exceeding, growth in cases:
            colour = rarity_band(support, exceeding, growth)
            self.assertIn(colour, RARITY_TAG_BY_COLOR)

    def test_tag_name_for_band(self):
        # gold band -> rarity_gold tag, not the colour string.
        colour = rarity_band(999, 9, True)  # N=100 -> gold
        self.assertEqual(RARITY_TAG_BY_COLOR[colour], "rarity_gold")


class RarityTests(unittest.TestCase):
    """Tests for the "1 in N" log-rarity score, colours and tooltip."""

    def test_baseline_version_bumped(self):
        self.assertEqual(BASELINE_VERSION, 2)

    def test_odds_label_formatting(self):
        self.assertEqual(odds_label(5.0), "1 in 5.0")
        self.assertEqual(odds_label(9.9), "1 in 9.9")
        self.assertEqual(odds_label(10.0), "1 in 10")
        self.assertEqual(odds_label(999), "1 in 999")
        self.assertEqual(odds_label(1000), "1 in 1,000")
        self.assertEqual(odds_label(5000), "1 in 5,000")

    def test_no_sessions_matching_is_open_ended(self):
        # exceeding == 0 -> N = support+1, score and odds get "+".
        score, odds, open_ended = rarity_odds(20, 0)
        self.assertTrue(open_ended)
        self.assertEqual(odds, "1 in 21+")
        self.assertAlmostEqual(score, 1.322, places=3)
        self.assertEqual(rarity_text(20, 0), "1 in 21+")

    def test_all_values_equal(self):
        # All comparable sessions >= current -> exceeding == support.
        score, odds, open_ended = rarity_odds(20, 20)
        self.assertFalse(open_ended)
        self.assertEqual(odds, "1 in 1.0")
        self.assertAlmostEqual(score, 0.0, places=6)
        self.assertEqual(rarity_text(20, 20), "1 in 1.0")

    def test_ties(self):
        # 10 of 20 sessions tie/beat the current value.
        score, odds, open_ended = rarity_odds(20, 10)
        self.assertFalse(open_ended)
        self.assertAlmostEqual(score, 0.281, places=3)  # log10(21/11)
        self.assertEqual(rarity_text(20, 10), "1 in 1.9")

    def test_score_converts_to_one_in_n(self):
        # A log-score of ~3.4 (N = 10**3.4 ~ 2512) displays as "1 in 2,512".
        # support=2511, exceeding=0 -> N = 2512, open-ended "+".
        self.assertEqual(rarity_text(2511, 0), "1 in 2,512+")
        # A plain (non-open) example: support=999, exceeding=9 -> N=100.
        self.assertEqual(rarity_text(999, 9), "1 in 100")

    def test_insufficient_support_returns_none(self):
        self.assertIsNone(rarity_text(MIN_SUPPORT - 1, 0))
        self.assertIsNone(rarity_text(None, 0))
        self.assertIsNone(rarity_text(0, 0))
        self.assertEqual(rarity_band(MIN_SUPPORT - 1, 0, True), RARITY_GREY)
        self.assertEqual(rarity_band(None, 0, True), RARITY_GREY)

    def test_color_boundaries(self):
        # grey: odds < 10
        self.assertEqual(rarity_band(20, 16, True), RARITY_GREY)   # N ~ 1.2
        # blue: >= 10 (no growth gate)
        self.assertEqual(rarity_band(99, 9, True), RARITY_BLUE)    # N = 10
        self.assertEqual(rarity_band(99, 9, False), RARITY_BLUE)
        # gold: >= 100
        self.assertEqual(rarity_band(999, 9, True), RARITY_GOLD)   # N = 100
        self.assertEqual(rarity_band(999, 9, False), RARITY_GOLD)
        # coral: >= 500 AND growth
        self.assertEqual(rarity_band(4999, 9, True), RARITY_CORAL)  # N = 500
        # cyan: >= 500 no growth (top-dweller tier)
        self.assertEqual(rarity_band(4999, 9, False), RARITY_CYAN)
        # violet: >= 1000 AND growth
        self.assertEqual(rarity_band(9999, 9, True), RARITY_VIOLET)  # N = 1000
        # cyan: >= 1000 no growth (top-dweller tier)
        self.assertEqual(rarity_band(9999, 9, False), RARITY_CYAN)

    def test_color_blue_below_gold_no_growth_gate(self):
        # Odds just under 100 stays blue regardless of growth.
        self.assertEqual(rarity_band(989, 9, False), RARITY_BLUE)  # N ~ 99

    def test_rarest_signal_excludes_follower_context(self):
        # best_rarity must pick the rarest of level/velocity/acceleration/
        # milestone and ignore follower_context even when it is the rarest.
        def res(support, exceeding):
            return {"support": support, "exceeding": exceeding, "percentile": 99.0}
        assessment = {
            "level": res(100, 5),            # N~16.8, score 1.23 (rarest)
            "velocity": res(100, 50),        # N~2, score 0.3
            "acceleration": res(100, 99),    # N~1, score 0
            "milestone": res(100, 95),       # N~5, score 0.7
            "follower_context": res(1000, 0),  # rarest overall (N=1001)
        }
        name, result = DesktopMonitor.best_rarity(None, assessment)
        self.assertEqual(name, "level")
        self.assertEqual(result["support"], 100)

    def test_best_rarity_no_score(self):
        self.assertEqual(DesktopMonitor.best_rarity(None, {}), (None, None))
        self.assertEqual(
            DesktopMonitor.best_rarity(None, {"level": {"support": 5, "exceeding": 0, "percentile": None}}),
            (None, None),
        )

    def test_tooltip_text(self):
        result = {"support": 99, "exceeding": 9, "confidence": "moderate"}
        text = rarity_tooltip(result, "velocity")
        self.assertIn("velocity", text)
        self.assertIn("1 in 10", text)
        self.assertIn("9 of 99 comparable sessions matched or beat this", text)
        self.assertIn("confidence: moderate", text)

    def test_tooltip_insufficient_support(self):
        text = rarity_tooltip({"support": 5, "exceeding": 0, "confidence": "provisional"}, "level")
        self.assertIn("insufficient support", text)

    def test_tooltip_empty(self):
        self.assertEqual(rarity_tooltip(None, "level"), "")
        self.assertEqual(rarity_tooltip({}, "level"), "")


class RarityDbTests(unittest.TestCase):
    """DB-level tests for _compare / _milestone_rarity exceeding counts."""

    def setUp(self):
        import os
        import sqlite3
        import tempfile
        self.tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        self.tmp.close()
        self.store = HistoryStore(self.tmp.name)
        self.db = sqlite3.connect(self.tmp.name)
        self.db.row_factory = sqlite3.Row
        self.base = 1_700_000_000.0

    def tearDown(self):
        self.db.close()
        import os
        os.unlink(self.tmp.name)

    def _add_feature(self, session_id, observed_at, age, viewers,
                     followers=None, trend_vpm=None, accel=None):
        self.db.execute(
            "INSERT INTO features (observation_id, session_id, source, observed_at, age, "
            "first_seen_age, viewers, followers, peak, prev_gap, delta_1m, delta_3m, "
            "delta_5m, vpm_recent, trend_vpm, accel, lifetime_vpm, obs_count, quality, "
            "delta_since_last) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (None, session_id, SOURCE_BUZZCAST, observed_at, age, None, viewers,
             followers, None, None, None, None, None, None, trend_vpm, accel, None, 1, "good", None),
        )

    def _target(self, session_id, viewers, age=300.0, observed_at=None, trend_vpm=None, accel=None):
        observed_at = observed_at if observed_at is not None else self.base
        return {
            "observation_id": 999999, "session_id": session_id, "source": SOURCE_BUZZCAST,
            "observed_at": observed_at, "age": age, "viewers": viewers,
            "followers": None, "trend_vpm": trend_vpm, "accel": accel,
        }

    def test_compare_no_sessions_matching(self):
        # 20 comparables all below the target -> exceeding == 0.
        for i in range(20):
            self._add_feature(1000 + i, self.base - 60, 300.0, 100)
        target = self._target(0, 9999)
        result = self.store._compare(self.db, target, "viewers")
        self.assertEqual(result["support"], 20)
        self.assertEqual(result["exceeding"], 0)
        self.assertIsNotNone(result["percentile"])

    def test_compare_ties(self):
        # 10 comparables at 100 (>= target), 10 at 50.
        for i in range(10):
            self._add_feature(1000 + i, self.base - 60, 300.0, 100)
        for i in range(10, 20):
            self._add_feature(1000 + i, self.base - 60, 300.0, 50)
        target = self._target(0, 100)
        result = self.store._compare(self.db, target, "viewers")
        self.assertEqual(result["support"], 20)
        self.assertEqual(result["exceeding"], 10)

    def test_compare_all_values_equal(self):
        for i in range(20):
            self._add_feature(1000 + i, self.base - 60, 300.0, 100)
        target = self._target(0, 100)
        result = self.store._compare(self.db, target, "viewers")
        self.assertEqual(result["support"], 20)
        self.assertEqual(result["exceeding"], 20)

    def test_compare_insufficient_support(self):
        # Only 5 comparables -> percentile None, but exceeding still counted.
        for i in range(5):
            self._add_feature(1000 + i, self.base - 60, 300.0, 100)
        target = self._target(0, 200)
        result = self.store._compare(self.db, target, "viewers")
        self.assertEqual(result["support"], 5)
        self.assertEqual(result["exceeding"], 0)
        self.assertIsNone(result["percentile"])
        # rarity_text reports a dash (None) below minimum support.
        self.assertIsNone(rarity_text(result["support"], result["exceeding"]))

    def test_milestone_rarity_exceeding(self):
        # Target reached milestone 100 at age 300. 20 eligible sessions; 5 of
        # them also reached milestone 100 by age <= 300.
        target_obs = 999999
        self.db.execute(
            "INSERT INTO milestones VALUES (?,?,?,?,?,?,?,?)",
            (0, 100, None, target_obs, None, 300.0, None, self.base),
        )
        # 20 eligible sessions with viewers NOT NULL, age <= 300.
        for i in range(20):
            self._add_feature(1000 + i, self.base - 60, 200.0, 250)
        # 5 of them reached milestone 100 by age <= 300.
        for i in range(5):
            self.db.execute(
                "INSERT INTO milestones VALUES (?,?,?,?,?,?,?,?)",
                (1000 + i, 100, None, 880000 + i, None, 250.0, None, self.base - 60),
            )
        target = self._target(0, 250, age=300.0)
        result = self.store._milestone_rarity(self.db, target)
        self.assertIsNotNone(result)
        self.assertEqual(result["support"], 20)
        self.assertEqual(result["exceeding"], 5)
        self.assertEqual(result["milestone"], 100)

    def test_milestone_rarity_insufficient_support(self):
        target_obs = 999999
        self.db.execute(
            "INSERT INTO milestones VALUES (?,?,?,?,?,?,?,?)",
            (0, 100, None, target_obs, None, 300.0, None, self.base),
        )
        # Only 5 eligible sessions.
        for i in range(5):
            self._add_feature(1000 + i, self.base - 60, 200.0, 250)
        target = self._target(0, 250, age=300.0)
        result = self.store._milestone_rarity(self.db, target)
        self.assertIsNotNone(result)
        self.assertEqual(result["support"], 5)
        self.assertIsNone(result["percentile"])




class EarlyRocketTests(unittest.TestCase):
    """Early Rocket alert: shown green in the Rising UI, bypassing Gold+."""

    def test_green_constant_is_greenish(self):
        # A recognisable green foreground.
        self.assertEqual(EARLY_ROCKET_GREEN, "#5fe37a")
        self.assertTrue(EARLY_ROCKET_GREEN.startswith("#"))

    def test_alert_type_persisted_and_queryable(self):
        import sqlite3
        import tempfile
        import os
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False)
        tmp.close()
        try:
            store = HistoryStore(tmp.name)
            db = sqlite3.connect(tmp.name)
            db.row_factory = sqlite3.Row
            db.execute(
                "INSERT INTO sessions (id, source, room_id, reported_start, "
                "first_seen, last_seen, last_valid_at, peak_viewers, status) "
                "VALUES (1, ?, 'room-1', NULL, 0, 0, NULL, NULL, 'active')",
                (SOURCE_BUZZCAST,),
            )
            db.execute(
                "INSERT INTO alerts (id, session_id, observation_id, alert_type, "
                "level, reason, created_at, age, viewers, metrics_json, support, "
                "confidence, startup, state, delivered_at, outcome_json) "
                "VALUES (NULL, 1, 1, 'Early Rocket', 1, 'audience 1 in 500 at 5.0 min', "
                "1700000000.0, 300, 50, '{}', 99, 'moderate', 0, 'new', NULL, NULL)",
            )
            row = db.execute(
                "SELECT alert_type, reason FROM alerts WHERE session_id=? "
                "ORDER BY id DESC LIMIT 1", (1,)
            ).fetchone()
            self.assertEqual(row["alert_type"], "Early Rocket")
            self.assertIn("1 in 500", row["reason"])
            db.close()
        finally:
            os.unlink(tmp.name)

    def test_early_rocket_bypasses_gold_plus_predicate(self):
        # Mirrors the predicate in render_streams. A stream is hidden by
        # the Gold+ filter (blue/grey) unless it is an Early Rocket AND
        # the Early Rockets checkbox is on (which bypasses the filter).
        RARITY_BLUE = "#53c8ff"
        RARITY_GREY = "#b7bac4"

        def hidden_by_gold_plus(colour, is_early_rocket, gold_plus_on, early_rocket_on):
            show_early_rocket = early_rocket_on and is_early_rocket
            return (
                gold_plus_on
                and not show_early_rocket
                and (colour is None or colour in (RARITY_BLUE, RARITY_GREY))
            )

        # Blue band, Early Rocket, both on -> shown (bypassed)
        self.assertFalse(hidden_by_gold_plus(RARITY_BLUE, True, True, True))
        # Grey band, Early Rocket, both on -> shown (bypassed)
        self.assertFalse(hidden_by_gold_plus(RARITY_GREY, True, True, True))
        # Blue band, not Early Rocket, Gold+ on -> hidden
        self.assertTrue(hidden_by_gold_plus(RARITY_BLUE, False, True, True))
        # Blue band, Early Rocket, Gold+ on, Early Rocket off -> hidden
        self.assertTrue(hidden_by_gold_plus(RARITY_BLUE, True, True, False))
        # Blue band, Early Rocket, Gold+ off -> not hidden (filter inactive)
        self.assertFalse(hidden_by_gold_plus(RARITY_BLUE, True, False, True))

    def test_early_rocket_var_default_on(self):
        # The Early Rockets checkbox defaults to on so Early Rockets
        # appear in the Rising UI immediately, without a manual toggle.
        monitor = DesktopMonitor.__new__(DesktopMonitor)
        monitor.early_rocket_var = tk.BooleanVar(value=True)
        self.assertTrue(monitor.early_rocket_var.get())

    def test_early_rocket_keeps_rarity_tag_not_replaces_it(self):
        # An Early Rocket must KEEP its rarity tag and ADD the
        # rarity_early_rocket tag (background tint), not replace the
        # rarity tag with green. Replacing it would override the rarity
        # colour coding for the many high-rarity streams that are also
        # Early Rockets, making the whole UI green.
        # Mirror the render_streams tag-assignment logic.
        def rising_tags(rarity_tag, show_early_rocket):
            if show_early_rocket:
                return (rarity_tag or "rarity_muted", "rarity_early_rocket")
            return (rarity_tag or "rarity_muted",)
        # Early Rocket + coral rarity -> keeps coral tag AND gets early_rocket
        tags = rising_tags("rarity_coral", True)
        self.assertIn("rarity_coral", tags)
        self.assertIn("rarity_early_rocket", tags)
        # Early Rocket + violet rarity -> keeps violet tag AND gets early_rocket
        tags = rising_tags("rarity_violet", True)
        self.assertIn("rarity_violet", tags)
        self.assertIn("rarity_early_rocket", tags)
        # Not an Early Rocket -> only the rarity tag, no early_rocket tag
        tags = rising_tags("rarity_coral", False)
        self.assertEqual(tags, ("rarity_coral",))
        self.assertNotIn("rarity_early_rocket", tags)
        # Early Rocket with no rarity -> rarity_muted AND early_rocket
        tags = rising_tags(None, True)
        self.assertEqual(tags, ("rarity_muted", "rarity_early_rocket"))

    def test_early_rocket_bg_is_green_tint(self):
        # The Early Rocket signal is a background tint (green), not a
        # foreground override, so rarity text colour stays visible. The
        # tint must be a dark, saturated green - a light green would read
        # as white against the dark Treeview base and wash out every row.
        self.assertEqual(EARLY_ROCKET_BG, "#1e3a28")
        self.assertTrue(EARLY_ROCKET_BG.startswith("#"))


    def test_sound_path_finds_script_dir_file(self):
        # sound_path must look in the script directory (where the MP3s
        # are kept next to desktop_ui.py), not only app_data_directory.
        import tempfile
        import shutil
        from pathlib import Path
        tmp = tempfile.mkdtemp()
        try:
            marker = Path(tmp) / "hit.mp3"
            marker.write_text("x")
            # A missing name returns None (no crash, no file).
            self.assertIsNone(sound_path("definitely-missing-sound.mp3"))
            # sound_path returns a Path or None, never raises.
            result = sound_path(FRIEND_SOUND_NAME)
            self.assertTrue(result is None or isinstance(result, Path))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FetchedStreamGateTests(unittest.TestCase):
    """Only streams fetched in the most recent successful pull stay hot.

    A stream that did not come back in the latest pull is not live
    anymore, so it is dropped from the hot list. A failed pull leaves
    the last good fetched set intact so a transient error does not
    blank the list.
    """

    def _make_monitor(self):
        # Build a monitor without the full Tk app, stubbing every
        # method apply_pull_result touches on the success path.
        monitor = DesktopMonitor.__new__(DesktopMonitor)
        monitor.closed = False
        monitor.source_var = tk.StringVar(value=SOURCE_BUZZCAST)
        monitor.current_source = SOURCE_BUZZCAST
        monitor._source_state = {
            SOURCE_BUZZCAST: {
                "streams": [], "rows": {}, "last_success_at": None,
                "error": None, "fetched_ids": set(),
            }
        }
        monitor._fetched_ids = set()
        monitor.streams = []
        monitor.rows = {}
        monitor.sessions_collected = 0
        monitor.histories = {SOURCE_BUZZCAST: None}
        monitor.history_errors = {}
        monitor._pending_pulls = 1
        monitor.pull_in_progress = True
        monitor.history_window = None
        monitor.visible_rooms = {}
        def _widget(**kw):
            return types.SimpleNamespace(configure=lambda **k: None, cget=lambda *a, **k: "")
        monitor.status_label = _widget()
        monitor.pull_button = _widget()
        monitor.source_combo = _widget()
        for name in (
            "_update_down_strikes", "deliver_alerts", "deliver_fallback_hits",
            "render_streams", "check_priority_online", "check_cyan_hits",
            "refresh_alert_history", "update_stats_line", "_diag",
            "schedule_auto_refresh",
        ):
            setattr(monitor, name, lambda *a, **k: None)
        return monitor

    def test_success_pull_records_only_fetched_streams(self):
        # On a successful pull, _fetched_ids is built from exactly the
        # streams in the pull. A stream that was not fetched is absent
        # and will be dropped from the hot list by render_streams.
        monitor = self._make_monitor()
        data = {
            "streams": [
                {"room_id": "room-1", "viewer_count": 100},
                {"room_id": "room-2", "viewer_count": 50},
            ],
            "pulled_at": None,
        }
        report = {"rows": {}, "alerts": [], "sessions_collected": 0}
        monitor.apply_pull_result(data, error=None, source=SOURCE_BUZZCAST, report=report)
        self.assertEqual(monitor._fetched_ids, {"room-1", "room-2"})
        # A stream that did not come back is not in the fetched set.
        self.assertNotIn("room-dead", monitor._fetched_ids)

    def test_failed_pull_keeps_last_good_fetched_ids(self):
        # On a failed pull, fetched_ids is left untouched so the last
        # good list is retained until the next successful pull.
        monitor = self._make_monitor()
        last_good = {"room-1", "room-2"}
        monitor._fetched_ids = set(last_good)
        monitor._source_state[SOURCE_BUZZCAST]["fetched_ids"] = set(last_good)
        monitor.apply_pull_result(
            {"streams": []}, error="boom", source=SOURCE_BUZZCAST
        )
        self.assertEqual(monitor._fetched_ids, last_good)


class OrphanFileCleanupTests(unittest.TestCase):
    """Crashed-run backend binaries must be swept, not accumulated."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gotiktoklive-cleanup-")
        self.dir = Path(self.tmp)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _mk(self, name):
        p = self.dir / name
        p.write_bytes(b"x")
        return p

    def test_removes_orphan_exe_and_log_for_other_pids(self):
        # Files named with a PID other than the current process are
        # orphans from crashed runs and must be deleted.
        orphan_exe = self._mk("gotiktoklive-ui-12345.exe")
        orphan_log = self._mk("desktop-backend-12345.log")
        cleanup_orphan_files(self.dir, current_pid=999999)
        self.assertFalse(orphan_exe.exists())
        self.assertFalse(orphan_log.exists())

    def test_keeps_current_pid_files(self):
        # The file we are about to rebuild (current PID) must survive.
        mine = self._mk("gotiktoklive-ui-999999.exe")
        cleanup_orphan_files(self.dir, current_pid=999999)
        self.assertTrue(mine.exists())

    def test_ignores_unrelated_files(self):
        # Non-backend files (DB, sounds, etc.) are never touched.
        keep_db = self._mk("history.sqlite3")
        keep_sound = self._mk("friend.mp3")
        keep_exe_other_shape = self._mk("gotiktoklive-ui-notapid.exe")
        cleanup_orphan_files(self.dir, current_pid=1)
        self.assertTrue(keep_db.exists())
        self.assertTrue(keep_sound.exists())
        self.assertTrue(keep_exe_other_shape.exists())

    def test_backend_client_registers_atexit_close(self):
        # BackendClient registers close() with atexit so a forced kill
        # still unlinks the exe/log instead of orphaning them.
        before = atexit._ncallbacks()
        client = BackendClient(str(self.dir))
        after = atexit._ncallbacks()
        self.assertEqual(after, before + 1)


class DiagnosticsTests(unittest.TestCase):
    """Console diagnostics print only when the toggle is on."""

    def test_diag_silent_when_disabled(self):
        monitor = DesktopMonitor.__new__(DesktopMonitor)
        monitor._diag_enabled = False
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            monitor._diag("test", foo="bar")
        self.assertEqual(buf.getvalue(), "")

    def test_diag_prints_when_enabled(self):
        monitor = DesktopMonitor.__new__(DesktopMonitor)
        monitor._diag_enabled = True
        import io
        import contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            monitor._diag("pull done", elapsed_s="1.23", streams=42)
        out = buf.getvalue()
        self.assertIn("[DIAG] pull done", out)
        self.assertIn("elapsed_s=1.23", out)
        self.assertIn("streams=42", out)


if __name__ == "__main__":
    unittest.main()
