import sqlite3

from studio.capture.identity import parse_beat
from studio.output.mixing import MissingInputs
from studio.output.monitor import render_monitor
from studio.output.program import render_program
from studio.output.receipts import OutputReceipt, find_receipt, store_receipt
from studio.plans.editions import parse_edition_id, require_edition


class InvalidOutputType(Exception):
    pass


_RENDERERS = {'program': render_program, 'monitor': render_monitor}
OUTPUT_TYPES = frozenset(_RENDERERS)


def play_output(
    db: sqlite3.Connection, edition_id: int, output: str, beat: int
) -> OutputReceipt | MissingInputs:
    if not isinstance(output, str) or output not in OUTPUT_TYPES:
        raise InvalidOutputType('output must be program or monitor')
    edition_id = parse_edition_id(edition_id)
    beat = parse_beat(beat)
    edition = require_edition(db, edition_id)
    original = find_receipt(db, edition_id, output, beat)
    if original is not None:
        return original
    result = _RENDERERS[output](db, edition, beat)
    if isinstance(result, MissingInputs):
        return result
    return store_receipt(db, edition_id, output, beat, result.value, result.take_ids)
