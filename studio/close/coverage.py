from dataclasses import dataclass
import sqlite3

from studio.output.program import issued_program_beats
from studio.output.receipts import OutputReceipt


@dataclass(frozen=True, slots=True)
class Coverage:
    receipts: tuple[OutputReceipt, ...]
    missing_beat: int | None


def check_program_coverage(db: sqlite3.Connection, edition: int, end_beat: int) -> Coverage:
    receipts = issued_program_beats(db, edition, end_beat)
    for expected, receipt in enumerate(receipts, start=1):
        if receipt.beat != expected:
            return Coverage(receipts, expected)
    next_beat = len(receipts) + 1
    missing_beat = next_beat if next_beat <= end_beat else None
    return Coverage(receipts, missing_beat)
