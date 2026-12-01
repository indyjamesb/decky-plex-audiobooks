"""Audiobook progress math.

Plex stores audiobooks as music: an album is a book and each file is a track.
``viewOffset`` is milliseconds into that one file, not into the whole book.
The resume point is therefore the furthest track that still has a saved
offset, plus the durations of the tracks before it. A prefix of files Plex
has marked played (view count set and the offset cleared) is skipped, which
is how a multi-file book continues at the next file.

That layout matches the approach in Music Assistant's Plex provider
(Apache-2.0, music-assistant/server PR 3748). The functions here are original.

Chapters the listener skips between are a separate list. A file with two or
more Plex chapter markers contributes those markers (title and start time).
A file with none, or only one, stays a single chapter named after the file.
Next and previous walk that list. Seeking stays inside the file when the
next chapter is in the same file. Crossing into another file still uses the
per-file progress above. The position reported to Plex is always the offset
in the file, which is what other apps resume.

Chronicle (GPL-3.0) was only used to confirm a public Plex API fact: timeline
``time`` and ``playbackTime`` are progress in milliseconds. No Chronicle code
is copied. See NOTICE.
"""

from __future__ import annotations

from dataclasses import dataclass, field


# A file is finished when playback is within this many milliseconds of its end.
# Short files are not treated as finished just because they are shorter than
# the window; see track_is_complete.
_END_SLOP_MS = 3000

# After a scrobble, Plex often clears viewOffset. A few seconds still counts
# as "cleared" so a 1ms anchor written on the next file is not required here.
_CLEARED_OFFSET_MS = 5000

# Pressing previous restarts the current file unless we are still in this
# opening window, in which case it goes to the previous file.
RESTART_CHAPTER_AFTER_MS = 3000


@dataclass(frozen=True)
class ChapterMark:
    """One chapter marker inside a file. Times are milliseconds from that file's start."""

    title: str
    start_ms: int
    end_ms: int


@dataclass
class AudioTrack:
    """One Plex track (a file, or one chapter if Plex split the book that way).

    ``chapters`` is empty unless this file has two or more markers. Playback
    progress stays on the file either way.
    """

    rating_key: str
    title: str
    index: int = 0
    parent_index: int = 0
    duration_ms: int = 0
    view_offset_ms: int = 0
    view_count: int = 0
    part_key: str = ""
    chapters: list[ChapterMark] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.rating_key = str(self.rating_key or "")
        self.title = self.title or "Untitled"
        self.index = int(self.index or 0)
        self.parent_index = int(self.parent_index or 0)
        self.duration_ms = max(0, int(self.duration_ms or 0))
        self.view_offset_ms = max(0, int(self.view_offset_ms or 0))
        self.view_count = max(0, int(self.view_count or 0))
        self.part_key = self.part_key or ""
        self.chapters = list(self.chapters or [])


@dataclass(frozen=True)
class BookChapter:
    """One row in the chapter list the listener sees.

    ``start_ms`` and ``end_ms`` are offsets inside ``file_index``. ``from_marker``
    is false when this row is the whole file.
    """

    file_index: int
    title: str
    start_ms: int
    end_ms: int
    from_marker: bool


@dataclass(frozen=True)
class ChapterProgress:
    """Where playback is inside the listener's chapter list."""

    index: int
    count: int
    title: str
    position_ms: int
    duration_ms: int
    from_markers: bool


@dataclass(frozen=True)
class Resume:
    """Where to start a book. ``finished`` means every file has been heard."""

    index: int
    offset_ms: int
    finished: bool


def track_is_complete(track: AudioTrack) -> bool:
    """Whether Plex's saved state says this file has been heard through."""

    duration = track.duration_ms
    offset = track.view_offset_ms
    if duration > 0 and offset >= duration:
        return True
    if duration > _END_SLOP_MS and offset >= duration - _END_SLOP_MS:
        return True
    if track.view_count > 0 and offset < _CLEARED_OFFSET_MS:
        return True
    return False


def choose_resume(tracks: list[AudioTrack]) -> Resume:
    """Pick a file index and offset from Plex's per-track progress.

    Two signals are combined, and the one further into the book wins:

    * The first file after a leading run of completed files. This catches a
      multi-file book where finished files were scrobbled and the current
      file has not been started yet (offset still 0).
    * The last file whose ``viewOffset`` is still non-zero. This catches a
      pause in the middle of a file, including a single m4b.
    """

    if not tracks:
        return Resume(0, 0, True)

    def score(index: int, offset: int) -> int:
        return sum(item.duration_ms for item in tracks[:index]) + max(0, offset)

    candidates: list[tuple[int, int]] = []

    prefix = 0
    while prefix < len(tracks) and track_is_complete(tracks[prefix]):
        prefix += 1
    if prefix < len(tracks):
        offset = tracks[prefix].view_offset_ms
        duration = tracks[prefix].duration_ms
        if duration > 0:
            offset = min(offset, duration - 1)
        candidates.append((prefix, max(0, offset)))

    last_with_offset: int | None = None
    for index, track in enumerate(tracks):
        if track.view_offset_ms > 0:
            last_with_offset = index
    if last_with_offset is not None:
        track = tracks[last_with_offset]
        if track_is_complete(track):
            if last_with_offset + 1 < len(tracks):
                candidates.append((last_with_offset + 1, 0))
        else:
            offset = track.view_offset_ms
            if track.duration_ms > 0:
                offset = min(offset, track.duration_ms - 1)
            candidates.append((last_with_offset, max(0, offset)))

    if prefix >= len(tracks) or not candidates:
        return Resume(0, 0, True)

    best_index, best_offset = max(
        candidates,
        key=lambda item: (score(item[0], item[1]), item[0]),
    )
    return Resume(best_index, best_offset, False)


def book_position(tracks: list[AudioTrack], index: int, offset_ms: int) -> tuple[int, int]:
    """Return ``(position_ms, duration_ms)`` for the whole book."""

    total = sum(track.duration_ms for track in tracks)
    if not tracks:
        return 0, 0
    index = max(0, min(index, len(tracks) - 1))
    before = sum(track.duration_ms for track in tracks[:index])
    offset = max(0, offset_ms)
    duration = tracks[index].duration_ms
    if duration > 0:
        offset = min(offset, duration)
    position = before + offset
    if total > 0:
        position = min(position, total)
    return position, total


def locate(tracks: list[AudioTrack], position_ms: int) -> tuple[int, int]:
    """Map a book position in milliseconds to ``(track_index, offset_ms)``."""

    if not tracks:
        return 0, 0
    remaining = max(0, int(position_ms))
    for index, track in enumerate(tracks):
        duration = track.duration_ms
        last = index == len(tracks) - 1
        if duration <= 0:
            if last:
                return index, 0
            continue
        if remaining < duration or last:
            if last:
                return index, min(remaining, duration)
            return index, remaining
        remaining -= duration
    return len(tracks) - 1, 0


def skip_position(
    tracks: list[AudioTrack],
    index: int,
    offset_ms: int,
    delta_ms: int,
) -> tuple[int, int]:
    """Move ``delta_ms`` through the book, crossing file boundaries."""

    position, total = book_position(tracks, index, offset_ms)
    if total <= 0:
        return index, max(0, offset_ms + int(delta_ms))
    target = position + int(delta_ms)
    target = max(0, min(target, max(0, total - 1)))
    return locate(tracks, target)


def previous_target(index: int, offset_ms: int) -> tuple[int, int]:
    """Previous-chapter target. Near the start of a file, step back one file."""

    if index <= 0 or offset_ms > RESTART_CHAPTER_AFTER_MS:
        return max(0, index), 0
    return index - 1, 0


def normalize_chapter_marks(
    raw: list[tuple[str, int, int]],
    duration_ms: int,
) -> list[ChapterMark]:
    """Marker chapters for one file, or an empty list when the file stays one chapter.

    Two markers with different start times split the file. One marker, or none,
    does not: a single label covering the whole file would only rename the
    chapter. Starts at or past the file duration are dropped. Each chapter then
    runs until the next marker. The last one runs to the file duration, so a
    marker that Plex ends a few milliseconds past the file still stops at the
    audio.
    """

    duration = max(0, int(duration_ms or 0))
    ordered: list[tuple[int, int, str]] = []
    for title, start, end in raw:
        try:
            start_ms = int(start)
            end_ms = int(end)
        except (TypeError, ValueError):
            continue
        if start_ms < 0:
            start_ms = 0
        if duration > 0 and start_ms >= duration:
            continue
        ordered.append((start_ms, max(0, end_ms), str(title or "").strip()))
    ordered.sort(key=lambda item: (item[0], item[1]))
    deduped: list[tuple[int, int, str]] = []
    for item in ordered:
        if deduped and deduped[-1][0] == item[0]:
            continue
        deduped.append(item)
    if len(deduped) < 2:
        return []
    marks: list[ChapterMark] = []
    last = len(deduped) - 1
    for index, (start_ms, end_ms, title) in enumerate(deduped):
        if index < last:
            end_ms = deduped[index + 1][0]
        elif duration > start_ms:
            end_ms = duration
        elif end_ms <= start_ms:
            end_ms = start_ms
        if end_ms < start_ms:
            end_ms = start_ms
        marks.append(ChapterMark(title or f"Chapter {index + 1}", start_ms, end_ms))
    return marks


def book_chapters(tracks: list[AudioTrack]) -> list[BookChapter]:
    """Chapter list for a book.

    Files that have markers contribute those chapters, in file order. Every
    other file is one chapter. A multi-file book with no markers is therefore
    still one chapter per file.
    """

    rows: list[BookChapter] = []
    for file_index, track in enumerate(tracks):
        marks = list(track.chapters)
        if len(marks) < 2:
            rows.append(BookChapter(
                file_index=file_index,
                title=track.title or "Untitled",
                start_ms=0,
                end_ms=max(0, track.duration_ms),
                from_marker=False,
            ))
            continue
        for mark in marks:
            rows.append(BookChapter(
                file_index=file_index,
                title=mark.title,
                start_ms=mark.start_ms,
                end_ms=mark.end_ms,
                from_marker=True,
            ))
    return rows


def chapter_rows(tracks: list[AudioTrack]) -> list[dict]:
    """Chapter rows for the book page.

    ``index`` is the position in this list. ``file_index`` and ``start_ms`` are
    where Play starts. ``book_start_ms`` is that spot on the whole-book clock.
    """

    rows: list[dict] = []
    for index, chapter in enumerate(book_chapters(tracks)):
        before = sum(item.duration_ms for item in tracks[:chapter.file_index])
        rows.append({
            "title": chapter.title,
            "duration_ms": max(0, chapter.end_ms - chapter.start_ms),
            "index": index,
            "file_index": chapter.file_index,
            "start_ms": chapter.start_ms,
            "book_start_ms": before + chapter.start_ms,
        })
    return rows


def chapter_index_at(chapters: list[BookChapter], file_index: int, offset_ms: int) -> int:
    """Index of the chapter that contains this file position.

    A position before the first marker of the file still belongs to that first
    chapter. A position past the last marker stays on the last chapter.
    """

    if not chapters:
        return 0
    offset = max(0, int(offset_ms))
    best: int | None = None
    first_in_file: int | None = None
    for index, chapter in enumerate(chapters):
        if chapter.file_index < file_index:
            continue
        if chapter.file_index > file_index:
            break
        if first_in_file is None:
            first_in_file = index
        if chapter.start_ms <= offset:
            best = index
        else:
            break
    if best is not None:
        return best
    if first_in_file is not None:
        return first_in_file
    return len(chapters) - 1


def chapter_progress(
    chapters: list[BookChapter],
    file_index: int,
    offset_ms: int,
) -> ChapterProgress:
    """Title, index, and position within the current chapter."""

    count = len(chapters)
    if count == 0:
        return ChapterProgress(0, 0, "", 0, 0, False)
    index = chapter_index_at(chapters, file_index, offset_ms)
    chapter = chapters[index]
    span = max(0, chapter.end_ms - chapter.start_ms)
    into = max(0, int(offset_ms) - chapter.start_ms)
    if span > 0:
        into = min(into, span)
    return ChapterProgress(
        index=index,
        count=count,
        title=chapter.title,
        position_ms=into,
        duration_ms=span,
        from_markers=any(item.from_marker for item in chapters),
    )


def next_chapter_target(
    chapters: list[BookChapter],
    file_index: int,
    offset_ms: int,
) -> tuple[int, int] | None:
    """``(file_index, offset_ms)`` of the next chapter, or None on the last one.

    None means the listener is already on the last chapter of the last file.
    The offset is that chapter's start, which is 0 when the chapter is a whole
    file.
    """

    if not chapters:
        return None
    current = chapter_index_at(chapters, file_index, offset_ms)
    if current + 1 >= len(chapters):
        return None
    nxt = chapters[current + 1]
    return nxt.file_index, nxt.start_ms


def previous_chapter_target(
    chapters: list[BookChapter],
    file_index: int,
    offset_ms: int,
) -> tuple[int, int]:
    """Previous-chapter target.

    More than a few seconds into a chapter, restart that chapter. Inside the
    opening window, step back one chapter. The first chapter restarts at its
    start. With no markers this matches :func:`previous_target`: restart the
    file, or step back one file from its opening seconds.
    """

    if not chapters:
        return previous_target(file_index, offset_ms)
    current = chapter_index_at(chapters, file_index, offset_ms)
    chapter = chapters[current]
    into = int(offset_ms) - chapter.start_ms
    if current <= 0 or into > RESTART_CHAPTER_AFTER_MS:
        return chapter.file_index, chapter.start_ms
    previous = chapters[current - 1]
    return previous.file_index, previous.start_ms


def timeline_duration_ms(real_duration_ms: int, position_ms: int, *, finishing: bool) -> int:
    """Duration query value for ``/:/timeline``.

    Plex marks an item watched at about 90% of the duration included in the
    timeline request. A long m4b would flip to "played" and lose its resume
    point well before the end. While the file is still in progress, report a
    longer duration so that threshold stays past the real end. When the file
    actually finishes, report the real duration and scrobble it explicitly.
    """

    real = max(0, int(real_duration_ms))
    if finishing:
        return real
    position = max(0, int(position_ms))
    return max(real * 2, position + real + 1)


def reported_position_ms(position_ms: int, state: str) -> int:
    """Position sent to Plex.

    A playing or paused report of 0 is easy for Plex to drop. One millisecond
    keeps the file as the resume point without an audible seek.
    """

    position = max(0, int(position_ms))
    if state in ("playing", "paused") and position <= 0:
        return 1
    return position


def compute_position_ms(
    base_ms: int,
    started_at: float | None,
    now: float,
    paused_total: float,
    pause_started: float | None,
    speed: float,
    duration_ms: int,
) -> int:
    """Estimate the file position from the clock.

    ffplay has no query socket. Elapsed wall time, minus time spent paused,
    times playback speed, is the position inside the file. ``base_ms`` is the
    offset ffplay was started at.
    """

    if started_at is None:
        position = base_ms
    else:
        end = pause_started if pause_started is not None else now
        elapsed = max(0.0, end - started_at - paused_total)
        rate = speed if speed > 0 else 1.0
        position = int(base_ms + elapsed * rate * 1000)
    position = max(0, position)
    if duration_ms > 0:
        position = min(position, duration_ms)
    return position


BOOK_SORTS = ("recently_played", "title", "author", "recently_added")
LOG_LEVELS = ("error", "warning", "info", "debug")


def normalize_log_level(level: object) -> str:
    text = str(level or "").strip().lower()
    return text if text in LOG_LEVELS else "info"


PLEX_SORT = {
    "recently_played": "lastViewedAt:desc",
    "title": "titleSort:asc",
    "author": "artist.titleSort:asc",
    "recently_added": "addedAt:desc",
}


def normalize_book_sort(sort_id: object) -> str:
    text = str(sort_id or "")
    return text if text in BOOK_SORTS else "recently_played"


def sort_books(books: list[dict], sort_id: object) -> list[dict]:
    """Order a page of albums.

    Recently played uses ``lastViewedAt``, then ``addedAt``, then title, so a
    book Plex has never opened still has a stable place.
    """

    chosen = normalize_book_sort(sort_id)

    def title_key(book: dict) -> str:
        return str(book.get("title") or "").lower()

    def author_key(book: dict) -> str:
        return str(book.get("author") or "").lower()

    def viewed(book: dict) -> int:
        return int(book.get("last_viewed_at") or 0)

    def added(book: dict) -> int:
        return int(book.get("added_at") or 0)

    if chosen == "title":
        return sorted(books, key=title_key)
    if chosen == "author":
        return sorted(books, key=lambda book: (author_key(book), title_key(book)))
    if chosen == "recently_added":
        return sorted(books, key=lambda book: (-added(book), title_key(book)))
    return sorted(books, key=lambda book: (-viewed(book), -added(book), title_key(book)))


def snap_speed(speed: object) -> float:
    """Nearest 0.05 step from 0.50 through 3.00. 1.2 lands on 1.2 exactly."""

    try:
        value = float(speed)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 1.0
    if value != value:
        return 1.0
    steps = round((value - 0.5) / 0.05)
    steps = max(0, min(50, steps))
    return round(0.5 + steps * 0.05, 2)


def atempo_filters(speed: float) -> list[str]:
    """ffmpeg ``atempo`` chain for a playback rate. Empty at 1x.

    Each ``atempo`` stage is kept between 0.5 and 2.0, where the filter is
    defined to work. 2.5x is ``atempo=2.0,atempo=1.25``.
    """

    rate = float(speed)
    if abs(rate - 1.0) < 0.01 or rate <= 0:
        return []
    parts: list[str] = []
    remaining = rate
    guard = 0
    while remaining > 2.0 and guard < 8:
        parts.append("atempo=2.0")
        remaining /= 2.0
        guard += 1
    guard = 0
    while remaining < 0.5 and guard < 8:
        parts.append("atempo=0.5")
        remaining /= 0.5
        guard += 1
    parts.append(f"atempo={remaining:.4f}")
    return parts


def position_is_natural_end(position_ms: int, duration_ms: int) -> bool:
    """True when the estimated position is at the file's known duration.

    ffplay is started with ``-autoexit``, so a dropped HTTP stream or a
    timeout after sleep also exits 0. That is the end of the chapter only
    when playback has reached the duration Plex reported. Short files have
    to reach the duration itself; longer files allow ``_END_SLOP_MS``.
    """

    duration = max(0, int(duration_ms))
    position = max(0, int(position_ms))
    if duration <= 0:
        return False
    if duration <= _END_SLOP_MS:
        return position >= duration
    return position >= duration - _END_SLOP_MS


def playback_outcome(
    exit_code: int | None,
    position_ms: int,
    duration_ms: int,
) -> str:
    """Classify an ffplay exit as ``ended`` or ``interrupted``.

    ``exit_code`` is recorded by the caller and does not decide the result.
    A clean exit (0) far from the known duration is ``interrupted``: the
    chapter must resume, not be scrobbled. Returns ``ended`` or ``interrupted``.
    """

    del exit_code
    if position_is_natural_end(position_ms, duration_ms):
        return "ended"
    return "interrupted"
