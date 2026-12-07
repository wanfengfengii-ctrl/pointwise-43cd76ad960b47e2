from dataclasses import dataclass
import sqlite3

from studio.capture.identity import parse_beat
from studio.close.book import Book, find_book_for_edition, store_book
from studio.close.coverage import check_program_coverage
from studio.plans.editions import parse_edition_id, require_edition


class EndBeatConflict(Exception):
    pass


@dataclass(frozen=True, slots=True)
class SealPending:
    missing_beat: int


def seal_book(db: sqlite3.Connection, edition_id: int, end_beat: int) -> Book | SealPending:
    edition_id = parse_edition_id(edition_id)
    end_beat = parse_beat(end_beat, 'end_beat')
    require_edition(db, edition_id)
    existing = find_book_for_edition(db, edition_id)
    if existing is not None:
        if existing.end_beat != end_beat:
            raise EndBeatConflict(f'edition already signed through beat {existing.end_beat}')
        return existing
    coverage = check_program_coverage(db, edition_id, end_beat)
    if coverage.missing_beat is not None:
        return SealPending(coverage.missing_beat)
    return store_book(db, edition_id, end_beat, coverage.receipts)
