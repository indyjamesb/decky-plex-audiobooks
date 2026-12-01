"""Next and previous while a book is loaded.

A chapter inside the current file is a seek: no scrobble, no stop, the book
stays loaded. Leaving a file, or pressing next on the last chapter of the last
file, still marks that file played. A multi-file book with no markers still
changes files.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

if "decky" not in sys.modules:
    decky = types.ModuleType("decky")

    class _Logger:
        def __init__(self) -> None:
            self.warnings: list[str] = []

        def warning(self, message: str, *args: object) -> None:
            self.warnings.append(message % args if args else message)

        def error(self, *_args: object, **_kwargs: object) -> None:
            return None

        def info(self, *_args: object, **_kwargs: object) -> None:
            return None

        def debug(self, *_args: object, **_kwargs: object) -> None:
            return None

        def log(self, *_args: object, **_kwargs: object) -> None:
            return None

        def setLevel(self, *_args: object, **_kwargs: object) -> None:
            return None

        def isEnabledFor(self, *_args: object, **_kwargs: object) -> bool:
            return True

    decky.logger = _Logger()
    decky.DECKY_PLUGIN_SETTINGS_DIR = "/tmp"
    decky.DECKY_PLUGIN_LOG_DIR = "/tmp"
    sys.modules["decky"] = decky

from main import Plugin  # noqa: E402
from progress import AudioTrack, normalize_chapter_marks  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "lincoln_chapters.json")
RESUME_MS = 9_467_332
DURATION_MS = 35_608_660
CHAPTER_14_START = 8_662_440
CHAPTER_15_START = 9_422_280
CHAPTER_16_START = 10_116_900
ACK_START = 35_575_200


def lincoln_track() -> AudioTrack:
    with open(FIXTURE, encoding="utf-8") as handle:
        data = json.load(handle)
    marks = normalize_chapter_marks(
        [(item["title"], item["start_ms"], item["end_ms"]) for item in data["chapters"]],
        data["duration_ms"],
    )
    return AudioTrack(
        rating_key=data["rating_key"],
        title=data["title"],
        duration_ms=data["duration_ms"],
        view_offset_ms=data["view_offset_ms"],
        view_count=2,
        part_key="/library/parts/92165/file.m4b",
        chapters=marks,
    )


class _Clock:
    def __init__(self, position: int) -> None:
        self.active = True
        self.paused = False
        self.position = position
        self.stopped = 0

    def position_ms(self) -> int:
        return self.position

    def stop(self) -> None:
        self.stopped += 1
        self.active = False

    def process_alive(self) -> bool:
        return self.active


class _Client:
    def __init__(self) -> None:
        self.events: list[tuple] = []
        self.scrobbles: list[tuple[str, bool]] = []
        self.cleared: list[str] = []

    def timeline(self, key, state, position, duration, finishing=False, play_queue_item_id=""):
        self.events.append((state, key, position, duration, finishing))

    def scrobble(self, key, played):
        self.scrobbles.append((key, played))

    def clear_progress(self, key):
        self.cleared.append(key)


class ChapterPlaybackTests(unittest.TestCase):
    def _plugin(self, tracks, index, position):
        plugin = Plugin()
        plugin.book = {"rating_key": "album", "title": tracks[0].title, "author": "Author"}
        plugin.tracks = tracks
        plugin.index = index
        plugin.rest_offset_ms = position
        player = _Clock(position)
        plugin.player = player  # type: ignore[assignment]
        client = _Client()
        calls: list[tuple[int, int]] = []

        async def plex_call(func):
            return func(client)

        async def start(file_index, offset, user_initiated=True):
            calls.append((file_index, offset))
            plugin.index = file_index
            plugin.rest_offset_ms = offset
            player.position = offset
            return {"success": True}

        plugin._plex = plex_call  # type: ignore[method-assign]
        plugin._start_track_locked = start  # type: ignore[method-assign]
        plugin._kick_game_audio = lambda: None  # type: ignore[method-assign]
        return plugin, client, player, calls

    def test_next_from_chapter_15_seeks_inside_the_file(self):
        track = lincoln_track()
        plugin, client, player, calls = self._plugin([track], 0, RESUME_MS)

        result = asyncio.run(plugin.next_chapter())

        self.assertTrue(result["success"])
        self.assertNotIn("end of the book", result.get("message") or "")
        self.assertEqual(calls, [(0, CHAPTER_16_START)])
        self.assertEqual(client.scrobbles, [])
        self.assertEqual(client.events, [])
        self.assertEqual(player.stopped, 0)
        self.assertEqual(len(plugin.tracks), 1)
        self.assertIsNotNone(plugin.book)
        self.assertEqual(track.view_offset_ms, RESUME_MS)
        self.assertEqual(track.view_count, 2)

    def test_previous_later_in_the_chapter_restarts_it(self):
        plugin, client, player, calls = self._plugin([lincoln_track()], 0, RESUME_MS)

        result = asyncio.run(plugin.previous_chapter())

        self.assertTrue(result["success"])
        self.assertEqual(calls, [(0, CHAPTER_15_START)])
        self.assertEqual(client.scrobbles, [])
        self.assertEqual(player.stopped, 0)
        self.assertEqual(len(plugin.tracks), 1)

    def test_previous_near_the_chapter_start_goes_to_the_previous_chapter(self):
        plugin, client, player, calls = self._plugin([lincoln_track()], 0, CHAPTER_15_START + 2_000)

        asyncio.run(plugin.previous_chapter())

        self.assertEqual(calls, [(0, CHAPTER_14_START)])
        self.assertEqual(client.scrobbles, [])
        self.assertEqual(player.stopped, 0)

    def test_next_on_the_last_chapter_ends_the_book_and_keeps_it_loaded(self):
        track = lincoln_track()
        plugin, client, player, calls = self._plugin([track], 0, ACK_START + 5_000)

        result = asyncio.run(plugin.next_chapter())

        self.assertEqual(result, {"success": True, "message": "That's the end of the book."})
        self.assertEqual(calls, [])
        self.assertEqual(client.scrobbles, [("45688", True)])
        self.assertEqual(client.events, [("stopped", "45688", DURATION_MS, DURATION_MS, True)])
        self.assertEqual(player.stopped, 1)
        self.assertEqual(plugin.tracks, [track])
        self.assertIsNotNone(plugin.book)
        self.assertGreaterEqual(track.view_count, 1)
        self.assertEqual(track.view_offset_ms, 0)

    def test_status_at_the_saved_position_is_chapter_15(self):
        plugin, _client, player, _calls = self._plugin([lincoln_track()], 0, RESUME_MS)

        async def read(position):
            player.position = position
            player.active = True
            return await plugin.get_status()

        status = asyncio.run(read(RESUME_MS))
        self.assertEqual(status["chapter_title"], "Chapter 15")
        self.assertEqual(status["chapter_index"], 15)
        self.assertEqual(status["chapter_count"], 60)
        self.assertEqual(status["chapter_source"], "marker")
        self.assertEqual(status["chapter_position_ms"], RESUME_MS - CHAPTER_15_START)
        self.assertEqual(status["chapter_duration_ms"], CHAPTER_16_START - CHAPTER_15_START)
        self.assertEqual(status["book_position_ms"], RESUME_MS)
        self.assertEqual(status["book_duration_ms"], DURATION_MS)
        self.assertTrue(status["has_book"])

        before = asyncio.run(read(CHAPTER_15_START - 1))
        after = asyncio.run(read(CHAPTER_15_START))
        self.assertEqual(before["chapter_title"], "Chapter 14")
        self.assertEqual(after["chapter_title"], "Chapter 15")

    def test_book_page_lists_the_sixty_chapters(self):
        plugin = Plugin()
        plugin.settings["server_url"] = "http://plex.local:32400"
        plugin.settings["token"] = "secret"
        plugin.settings["library_key"] = "4"
        track = lincoln_track()

        class _Books:
            def get_book(self, album_key):
                return (
                    {"rating_key": album_key, "title": track.title, "author": "Author", "thumb": ""},
                    [track],
                )

        async def plex_call(func):
            return func(_Books())

        plugin._plex = plex_call  # type: ignore[method-assign]

        detail = asyncio.run(plugin.get_book("45687"))
        self.assertTrue(detail["success"])
        self.assertEqual(len(detail["tracks"]), 60)
        self.assertEqual(detail["tracks"][15]["title"], "Chapter 15")
        self.assertEqual(detail["tracks"][15]["file_index"], 0)
        self.assertEqual(detail["tracks"][15]["start_ms"], CHAPTER_15_START)
        self.assertEqual(detail["resume_offset_ms"], RESUME_MS)
        self.assertFalse(detail["finished"])


class MultiFilePlaybackTests(unittest.TestCase):
    def _files(self):
        return [
            AudioTrack("f1", "File 1", duration_ms=60_000, part_key="/library/parts/1"),
            AudioTrack("f2", "File 2", duration_ms=60_000, part_key="/library/parts/2"),
            AudioTrack("f3", "File 3", duration_ms=30_000, part_key="/library/parts/3"),
        ]

    def _plugin(self, tracks, index, position):
        plugin = Plugin()
        plugin.book = {"rating_key": "album", "title": "Multi", "author": "Author"}
        plugin.tracks = tracks
        plugin.index = index
        plugin.rest_offset_ms = position
        player = _Clock(position)
        plugin.player = player  # type: ignore[assignment]
        client = _Client()
        calls: list[tuple[int, int]] = []

        async def plex_call(func):
            return func(client)

        async def start(file_index, offset, user_initiated=True):
            calls.append((file_index, offset))
            plugin.index = file_index
            plugin.rest_offset_ms = offset
            return {"success": True}

        plugin._plex = plex_call  # type: ignore[method-assign]
        plugin._start_track_locked = start  # type: ignore[method-assign]
        plugin._kick_game_audio = lambda: None  # type: ignore[method-assign]
        return plugin, client, player, calls

    def test_next_changes_files_and_marks_the_one_you_left(self):
        tracks = self._files()
        plugin, client, player, calls = self._plugin(tracks, 0, 10_000)

        result = asyncio.run(plugin.next_chapter())

        self.assertTrue(result["success"])
        self.assertEqual(calls, [(1, 0)])
        self.assertEqual(client.scrobbles, [("f1", True)])
        self.assertEqual(client.events, [("stopped", "f1", 60_000, 60_000, True)])
        self.assertEqual(player.stopped, 0)
        self.assertEqual(tracks[0].view_offset_ms, 0)
        self.assertGreaterEqual(tracks[0].view_count, 1)
        self.assertEqual(len(plugin.tracks), 3)

    def test_previous_restarts_or_steps_back_a_file(self):
        plugin, client, _player, calls = self._plugin(self._files(), 1, 10_000)
        asyncio.run(plugin.previous_chapter())
        self.assertEqual(calls, [(1, 0)])
        self.assertEqual(client.scrobbles, [])

        plugin, client, _player, calls = self._plugin(self._files(), 1, 1_000)

        async def run():
            result = await plugin.previous_chapter()
            if plugin._align_task is not None:
                await plugin._align_task
            return result

        asyncio.run(run())
        self.assertEqual(calls, [(0, 0)])
        self.assertEqual(client.scrobbles, [])
        self.assertEqual(len(plugin.tracks), 3)

    def test_next_on_the_last_file_ends_the_book_without_unloading(self):
        tracks = self._files()
        plugin, client, player, calls = self._plugin(tracks, 2, 1_000)

        result = asyncio.run(plugin.next_chapter())

        self.assertEqual(result.get("message"), "That's the end of the book.")
        self.assertEqual(calls, [])
        self.assertEqual(client.scrobbles, [("f3", True)])
        self.assertEqual(player.stopped, 1)
        self.assertEqual(len(plugin.tracks), 3)

    def test_status_still_describes_files(self):
        plugin, _client, _player, _calls = self._plugin(self._files(), 1, 12_000)
        status = asyncio.run(plugin.get_status())
        self.assertEqual(status["chapter_source"], "file")
        self.assertEqual(status["chapter_title"], "File 2")
        self.assertEqual(status["chapter_index"], 1)
        self.assertEqual(status["chapter_count"], 3)
        self.assertEqual(status["chapter_position_ms"], 12_000)
        self.assertEqual(status["chapter_duration_ms"], 60_000)
        self.assertEqual(status["book_position_ms"], 72_000)

    def test_next_inside_a_marked_file_does_not_scrobble_it(self):
        plain = AudioTrack("a", "Part One", duration_ms=60_000, part_key="/a")
        marked = AudioTrack("b", "Part Two", duration_ms=60_000, part_key="/b")
        marked.chapters = normalize_chapter_marks(
            [("Opening", 0, 30_000), ("Later", 30_000, 60_000)],
            60_000,
        )
        plugin, client, _player, calls = self._plugin([plain, marked], 1, 10_000)

        asyncio.run(plugin.next_chapter())

        self.assertEqual(calls, [(1, 30_000)])
        self.assertEqual(client.scrobbles, [])
        self.assertEqual(client.events, [])

        plugin, client, _player, calls = self._plugin([plain, marked], 0, 10_000)
        asyncio.run(plugin.next_chapter())
        self.assertEqual(calls, [(1, 0)])
        self.assertEqual(client.scrobbles, [("a", True)])
        self.assertEqual(client.events, [("stopped", "a", 60_000, 60_000, True)])


if __name__ == "__main__":
    unittest.main()
