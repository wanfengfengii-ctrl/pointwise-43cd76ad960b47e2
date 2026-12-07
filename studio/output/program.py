import sqlite3

from studio.capture.evidence import collect_beat_evidence
from studio.output.mixing import MissingInputs, MixResult, mix_beat
from studio.output.receipts import OutputReceipt, list_program_receipts
from studio.plans.editions import Edition


def render_program(db: sqlite3.Connection, edition: Edition, beat: int) -> MixResult | MissingInputs:
    gains = edition.route.program
    evidence = collect_beat_evidence(db, edition.edition, beat, (input_id for input_id, _ in gains))
    return mix_beat(gains, evidence)


def issued_program_beats(
    db: sqlite3.Connection, edition: int, end_beat: int
) -> tuple[OutputReceipt, ...]:
    return list_program_receipts(db, edition, end_beat)
