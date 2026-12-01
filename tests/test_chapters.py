"""Chapter markers inside a file, and books that are still one chapter per file.

The Lincoln fixture is Plex's chapter list for a single .m4b (album 45687,
track 45688): 60 markers, resume position 2:37:47 inside Chapter 15.
"""

from __future__ import annotations

import json
import os
import unittest

from progress import (
    AudioTrack,
    book_chapters,
    chapter_progress,
    chapter_rows,
    choose_resume,
    next_chapter_target,
    normalize_chapter_marks,
    previous_chapter_target,
    previous_target,
)

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "lincoln_chapters.json")

# Paused position from the server log: 9467332 ms is 2:37:47.
RESUME_MS = 9_467_332
DURATION_MS = 35_608_660
CHAPTER_14_START = 8_662_440
CHAPTER_15_START = 9_422_280
CHAPTER_16_START = 10_116_900
ACK_START = 35_575_200


def lincoln():
    with open(FIXTURE, encoding="utf-8") as handle:
        data = json.load(handle)
    marks = normalize_chapter_marks(
        [(item["title"], item["start_ms"], item["end_ms"]) for item in data["chapters"]],
        data["duration_ms"],
    )
    track = AudioTrack(
        rating_key=data["rating_key"],
        title=data["title"],
        duration_ms=data["duration_ms"],
        view_offset_ms=data["view_offset_ms"],
        view_count=2,
        part_key="/library/parts/92165/file.m4b",
        chapters=marks,
    )
    return data, track


def file_track(duration, key, title, offset=0):
    return AudioTrack(
        rating_key=key,
        title=title,
        duration_ms=duration,
        view_offset_ms=offset,
        part_key=f"/library/parts/{key}",
    )


class LincolnChapterTests(unittest.TestCase):
    def setUp(self):
        self.data, self.track = lincoln()
        self.chapters = book_chapters([self.track])

    def test_fixture_matches_the_plex_chapter_list(self):
        self.assertEqual(len(self.data["chapters"]), 60)
        self.assertEqual(self.data["duration_ms"], DURATION_MS)
        self.assertEqual(self.data["view_offset_ms"], RESUME_MS)
        self.assertEqual(RESUME_MS // 1000, 2 * 3600 + 37 * 60 + 47)
        by_title = {item["title"]: item for item in self.data["chapters"]}
        self.assertEqual(by_title["Introduction"]["start_ms"], 0)
        self.assertEqual(by_title["Chapter 14"]["start_ms"], CHAPTER_14_START)
        self.assertEqual(by_title["Chapter 15"]["start_ms"], CHAPTER_15_START)
        self.assertEqual(by_title["Chapter 16"]["start_ms"], CHAPTER_16_START)
        self.assertEqual(by_title["Chapter 57"]["start_ms"], 33_740_700)
        self.assertEqual(by_title["Epilogue"]["start_ms"], 34_498_200)
        self.assertEqual(by_title["Acknowledgements"]["start_ms"], ACK_START)
        # Plex ends the last marker 40 ms past the file. The chapter stops at the audio.
        self.assertEqual(by_title["Acknowledgements"]["end_ms"], 35_608_700)
        self.assertEqual(self.chapters[-1].end_ms, DURATION_MS)

    def test_sixty_chapters_keep_plex_titles_and_starts(self):
        titles = [chapter.title for chapter in self.chapters]
        self.assertEqual(len(titles), 60)
        self.assertEqual(titles[0], "Introduction")
        self.assertEqual(titles[15], "Chapter 15")
        self.assertEqual(titles[57], "Chapter 57")
        self.assertEqual(titles[58], "Epilogue")
        self.assertEqual(titles[59], "Acknowledgements")
        self.assertTrue(all(chapter.from_marker and chapter.file_index == 0 for chapter in self.chapters))
        self.assertEqual(self.chapters[15].start_ms, CHAPTER_15_START)
        self.assertEqual(self.chapters[16].start_ms, CHAPTER_16_START)

    def test_resume_at_two_thirty_seven_is_chapter_15(self):
        resume = choose_resume([self.track])
        self.assertEqual((resume.index, resume.offset_ms, resume.finished), (0, RESUME_MS, False))
        place = chapter_progress(self.chapters, resume.index, resume.offset_ms)
        self.assertEqual(place.title, "Chapter 15")
        self.assertEqual(place.index, 15)
        self.assertEqual(place.count, 60)
        self.assertTrue(place.from_markers)
        self.assertEqual(place.position_ms, RESUME_MS - CHAPTER_15_START)
        self.assertEqual(place.duration_ms, CHAPTER_16_START - CHAPTER_15_START)

    def test_current_chapter_follows_the_position(self):
        just_before = chapter_progress(self.chapters, 0, CHAPTER_15_START - 1)
        at_start = chapter_progress(self.chapters, 0, CHAPTER_15_START)
        self.assertEqual(just_before.title, "Chapter 14")
        self.assertEqual(at_start.title, "Chapter 15")
        self.assertEqual(chapter_progress(self.chapters, 0, 0).title, "Introduction")
        self.assertEqual(chapter_progress(self.chapters, 0, ACK_START).title, "Acknowledgements")

    def test_next_from_the_middle_of_chapter_15_seeks_to_chapter_16(self):
        self.assertEqual(next_chapter_target(self.chapters, 0, RESUME_MS), (0, CHAPTER_16_START))

    def test_previous_restarts_the_chapter_once_you_are_past_the_opening(self):
        self.assertEqual(previous_chapter_target(self.chapters, 0, RESUME_MS), (0, CHAPTER_15_START))
        self.assertEqual(
            previous_chapter_target(self.chapters, 0, CHAPTER_15_START + 3_001),
            (0, CHAPTER_15_START),
        )

    def test_previous_near_the_chapter_start_steps_back(self):
        self.assertEqual(
            previous_chapter_target(self.chapters, 0, CHAPTER_15_START + 2_000),
            (0, CHAPTER_14_START),
        )
        self.assertEqual(
            previous_chapter_target(self.chapters, 0, CHAPTER_15_START + 3_000),
            (0, CHAPTER_14_START),
        )

    def test_next_on_the_last_chapter_is_the_end_of_the_book(self):
        self.assertIsNone(next_chapter_target(self.chapters, 0, ACK_START + 1_000))
        self.assertEqual(
            next_chapter_target(self.chapters, 0, self.chapters[57].start_ms + 1_000),
            (0, self.chapters[58].start_ms),
        )
        self.assertEqual(self.chapters[58].title, "Epilogue")

    def test_book_page_rows_seek_inside_the_file(self):
        rows = chapter_rows([self.track])
        self.assertEqual(len(rows), 60)
        chapter_15 = rows[15]
        self.assertEqual(chapter_15["title"], "Chapter 15")
        self.assertEqual(chapter_15["file_index"], 0)
        self.assertEqual(chapter_15["start_ms"], CHAPTER_15_START)
        self.assertEqual(chapter_15["book_start_ms"], CHAPTER_15_START)


class FileChapterTests(unittest.TestCase):
    def setUp(self):
        self.tracks = [
            file_track(60_000, "1", "Chapter 1"),
            file_track(60_000, "2", "Chapter 2"),
            file_track(30_000, "3", "Chapter 3"),
        ]
        self.chapters = book_chapters(self.tracks)

    def test_no_markers_means_one_chapter_per_file(self):
        self.assertEqual(len(self.chapters), 3)
        self.assertTrue(all(not chapter.from_marker and chapter.start_ms == 0 for chapter in self.chapters))
        self.assertEqual([chapter.title for chapter in self.chapters], ["Chapter 1", "Chapter 2", "Chapter 3"])
        self.assertFalse(chapter_progress(self.chapters, 1, 12_000).from_markers)
        rows = chapter_rows(self.tracks)
        self.assertEqual([(row["file_index"], row["start_ms"], row["book_start_ms"]) for row in rows], [
            (0, 0, 0),
            (1, 0, 60_000),
            (2, 0, 120_000),
        ])

    def test_next_and_previous_match_file_to_file_behavior(self):
        self.assertEqual(next_chapter_target(self.chapters, 0, 10_000), (1, 0))
        self.assertEqual(next_chapter_target(self.chapters, 1, 59_000), (2, 0))
        self.assertIsNone(next_chapter_target(self.chapters, 2, 1_000))
        samples = (
            (0, 0),
            (0, 500),
            (0, 3_000),
            (0, 3_001),
            (1, 1_000),
            (1, 10_000),
            (2, 0),
            (2, 2_999),
            (2, 3_000),
            (2, 3_001),
        )
        for index, offset in samples:
            self.assertEqual(
                previous_chapter_target(self.chapters, index, offset),
                previous_target(index, offset),
                (index, offset),
            )

    def test_a_single_marker_does_not_change_the_file(self):
        marked = file_track(10_000, "1", "Whole book")
        marked.chapters = normalize_chapter_marks([("Only", 0, 10_000)], 10_000)
        self.assertEqual(marked.chapters, [])
        rows = book_chapters([marked])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].title, "Whole book")
        self.assertFalse(rows[0].from_marker)


class MixedFileChapterTests(unittest.TestCase):
    """A multi-file book where one file has markers and another does not.

    The list is those markers in file order, and the unmarked file stays one
    chapter. Next inside a file seeks. Next that leaves a file starts the next
    file's first chapter. The file you leave is still what Plex scrobbles;
    that side effect is covered by the playback tests.
    """

    def setUp(self):
        plain = file_track(60_000, "a", "Part One")
        marked = file_track(60_000, "b", "Part Two")
        marked.chapters = normalize_chapter_marks(
            [("Opening", 0, 30_000), ("Later", 30_000, 60_000)],
            60_000,
        )
        self.tracks = [plain, marked]
        self.chapters = book_chapters(self.tracks)

    def test_markers_and_whole_files_share_one_list(self):
        self.assertEqual(
            [(chapter.file_index, chapter.title, chapter.start_ms) for chapter in self.chapters],
            [(0, "Part One", 0), (1, "Opening", 0), (1, "Later", 30_000)],
        )

    def test_next_and_previous_cross_files_only_at_chapter_boundaries(self):
        self.assertEqual(next_chapter_target(self.chapters, 0, 10_000), (1, 0))
        self.assertEqual(next_chapter_target(self.chapters, 1, 10_000), (1, 30_000))
        self.assertIsNone(next_chapter_target(self.chapters, 1, 40_000))
        self.assertEqual(previous_chapter_target(self.chapters, 1, 1_000), (0, 0))
        self.assertEqual(previous_chapter_target(self.chapters, 1, 40_000), (1, 30_000))
        self.assertEqual(previous_chapter_target(self.chapters, 1, 31_000), (1, 0))


if __name__ == "__main__":
    unittest.main()
