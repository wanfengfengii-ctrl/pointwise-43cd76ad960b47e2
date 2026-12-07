from collections.abc import Iterable
from dataclasses import dataclass
import sqlite3

from studio.capture.identity import Take
from studio.capture.takes import list_beat_takes


@dataclass(frozen=True, slots=True)
class BeatEvidence:
    takes: tuple[Take, ...]
    missing: tuple[str, ...]


def collect_beat_evidence(
    db: sqlite3.Connection, edition: int, beat: int, required_inputs: Iterable[str]
) -> BeatEvidence:
    required = sorted(set(required_inputs))
    if not required:
        return BeatEvidence((), ())
    by_input = {take.input: take for take in list_beat_takes(db, edition, beat)}
    confirmed = tuple(by_input[input_id] for input_id in required if input_id in by_input)
    missing = tuple(input_id for input_id in required if input_id not in by_input)
    return BeatEvidence(confirmed, missing)
