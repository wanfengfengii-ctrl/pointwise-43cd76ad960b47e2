"""Per-station headroom trial storage and rendering.

Each station keeps its own SQLite database.  A headroom enrollment marks an
edition's beat-1 program output as controlled by a pair permit menu: the plain
program entrance can no longer produce that first receipt without a permitted
offset, while monitor output and other beats keep their original behavior.
"""
import json
import sqlite3

from studio.output.mixing import MissingInputs, clamp_sample
from studio.output.program import render_program
from studio.output.receipts import OutputReceipt
from studio.plans.editions import require_edition
from studio.sources.devices import parse_identifier


STATIONS = ('a', 'b')
TRIAL_BEAT = 1


class HeadroomConflict(Exception):
    pass


def create_headroom_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_enrollments (
            pair TEXT NOT NULL,
            station TEXT NOT NULL,
            edition INTEGER NOT NULL PRIMARY KEY REFERENCES editions(edition)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_permits (
            edition INTEGER NOT NULL REFERENCES editions(edition),
            offset TEXT NOT NULL,
            permit TEXT NOT NULL,
            value INTEGER NOT NULL CHECK (value BETWEEN -10 AND 10),
            PRIMARY KEY (edition, offset)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_receipts (
            edition INTEGER NOT NULL PRIMARY KEY REFERENCES editions(edition),
            receipt INTEGER NOT NULL UNIQUE REFERENCES output_receipts(receipt),
            pair TEXT NOT NULL,
            station TEXT NOT NULL,
            offset TEXT NOT NULL,
            permit TEXT NOT NULL
        )
    ''')


def find_enrollment(db: sqlite3.Connection, edition: int) -> sqlite3.Row | None:
    if edition > (1 << 63) - 1:
        return None
    return db.execute('''
        SELECT pair, station, edition FROM headroom_enrollments WHERE edition = ?
    ''', (edition,)).fetchone()


def list_permits(db: sqlite3.Connection, edition: int) -> tuple[sqlite3.Row, ...]:
    return tuple(db.execute('''
        SELECT edition, offset, permit, value FROM headroom_permits
        WHERE edition = ? ORDER BY rowid
    ''', (edition,)).fetchall())


def find_permit(db: sqlite3.Connection, edition: int, offset: int) -> sqlite3.Row | None:
    return db.execute('''
        SELECT edition, offset, permit, value FROM headroom_permits
        WHERE edition = ? AND offset = ?
    ''', (edition, str(offset))).fetchone()


def find_trial_receipt(db: sqlite3.Connection, edition: int) -> sqlite3.Row | None:
    return db.execute('''
        SELECT edition, receipt, pair, station, offset, permit
        FROM headroom_receipts WHERE edition = ?
    ''', (edition,)).fetchone()


def _base_program(db: sqlite3.Connection, edition):
    return render_program(db, edition, TRIAL_BEAT)


def edition_status(db: sqlite3.Connection, edition: int) -> dict:
    edition_row = require_edition(db, edition)
    enrollment = find_enrollment(db, edition)
    base = _base_program(db, edition_row)
    if isinstance(base, MissingInputs):
        base_value = None
        take_ids: list[str] = []
        missing = list(base.inputs)
    else:
        base_value = base.value
        take_ids = list(base.take_ids)
        missing = []
    trial = find_trial_receipt(db, edition)
    receipt = None
    if trial is not None:
        stored = db.execute('''
            SELECT receipt, edition, output, beat, value, take_ids
            FROM output_receipts WHERE receipt = ?
        ''', (trial['receipt'],)).fetchone()
        if stored is not None:
            receipt = trial_receipt_payload(stored, trial)
    return {
        'edition': edition,
        'enrolled': enrollment is not None,
        'pair': None if enrollment is None else enrollment['pair'],
        'station': None if enrollment is None else enrollment['station'],
        'materials_ready': base_value is not None,
        'missing_inputs': missing,
        'base_value': base_value,
        'take_ids': take_ids,
        'receipt': receipt,
        'permits': [
            {'offset': int(row['offset']), 'permit': row['permit'], 'value': row['value']}
            for row in list_permits(db, edition)
        ],
    }


def trial_receipt_payload(receipt_row: sqlite3.Row, trial_row: sqlite3.Row) -> dict:
    payload = OutputReceipt(
        receipt_row['receipt'], receipt_row['edition'], receipt_row['output'],
        int(receipt_row['beat']), receipt_row['value'],
        tuple(json.loads(receipt_row['take_ids'])),
    ).to_payload()
    payload.update({
        'pair': trial_row['pair'],
        'station': trial_row['station'],
        'offset': int(trial_row['offset']),
        'permit': trial_row['permit'],
    })
    return payload


def _find_plain_beat_one_receipt(db: sqlite3.Connection, edition: int) -> sqlite3.Row | None:
    return db.execute('''
        SELECT r.receipt FROM output_receipts r
        LEFT JOIN headroom_receipts h ON h.receipt = r.receipt
        WHERE r.edition = ? AND r.output = 'program' AND r.beat = ? AND h.receipt IS NULL
    ''', (edition, str(TRIAL_BEAT))).fetchone()


def install_permit(
    db: sqlite3.Connection, pair: str, station: str, edition: int,
    offset: int, permit: str,
) -> dict:
    require_edition(db, edition)
    enrollment = find_enrollment(db, edition)
    if enrollment is None:
        if _find_plain_beat_one_receipt(db, edition) is not None:
            raise HeadroomConflict(
                'an ordinary beat-1 program receipt already exists and cannot become a trial'
            )
        db.execute('''
            INSERT INTO headroom_enrollments(pair, station, edition) VALUES (?, ?, ?)
        ''', (pair, station, edition))
    elif enrollment['pair'] != pair or enrollment['station'] != station:
        raise HeadroomConflict(f'edition {edition} is enrolled by another headroom pair')

    if find_trial_receipt(db, edition) is not None:
        raise HeadroomConflict('the beat-1 trial for this edition has already been played')

    existing = find_permit(db, edition, offset)
    if existing is not None:
        if existing['permit'] != permit:
            raise HeadroomConflict(f'offset {offset} already holds permit {existing["permit"]}')
    else:
        edition_row = require_edition(db, edition)
        base = _base_program(db, edition_row)
        if isinstance(base, MissingInputs):
            raise HeadroomConflict('beat-1 program materials are not ready')
        value = clamp_sample(base.value + offset)
        db.execute('''
            INSERT INTO headroom_permits(edition, offset, permit, value)
            VALUES (?, ?, ?, ?)
        ''', (edition, str(offset), permit, value))
    return edition_status(db, edition)


def parse_install(body: object) -> tuple[str, str, int, int, str]:
    if type(body) is not dict or body.keys() != {
        'pair', 'station', 'edition', 'offset', 'permit'
    }:
        raise ValueError('install requires pair, station, edition, offset and permit')
    pair = parse_identifier(body['pair'], 'pair')
    station = body['station']
    if station not in STATIONS:
        raise ValueError('station must be a or b')
    if type(body['edition']) is not int or body['edition'] < 1:
        raise ValueError('edition must be a positive integer')
    if type(body['offset']) is not int:
        raise ValueError('offset must be an integer')
    permit = parse_identifier(body['permit'], 'permit')
    return pair, station, body['edition'], body['offset'], permit


def play_trial(
    db: sqlite3.Connection, edition: int, offset: int
) -> dict | MissingInputs:
    if type(offset) is not int:
        raise ValueError('offset must be an integer')
    enrollment = find_enrollment(db, edition)
    if enrollment is None:
        raise HeadroomConflict('this edition is not enrolled in a headroom pair')
    trial = find_trial_receipt(db, edition)
    if trial is not None:
        if int(trial['offset']) != offset:
            raise HeadroomConflict('the beat-1 trial has already used a different offset')
        stored = db.execute('''
            SELECT receipt, edition, output, beat, value, take_ids
            FROM output_receipts WHERE receipt = ?
        ''', (trial['receipt'],)).fetchone()
        return trial_receipt_payload(stored, trial)

    permit_row = find_permit(db, edition, offset)
    if permit_row is None:
        raise HeadroomConflict(f'offset {offset} is not permitted for this edition')

    edition_row = require_edition(db, edition)
    result = _base_program(db, edition_row)
    if isinstance(result, MissingInputs):
        return result
    value = clamp_sample(result.value + offset)
    cursor = db.execute('''
        INSERT INTO output_receipts(edition, output, beat, value, take_ids)
        VALUES (?, 'program', ?, ?, ?)
    ''', (edition, str(TRIAL_BEAT), value, json.dumps(list(result.take_ids))))
    receipt_id = cursor.lastrowid
    db.execute('''
        INSERT INTO headroom_receipts(edition, receipt, pair, station, offset, permit)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (
        edition, receipt_id, enrollment['pair'], enrollment['station'],
        str(offset), permit_row['permit'],
    ))
    stored = db.execute('''
        SELECT receipt, edition, output, beat, value, take_ids
        FROM output_receipts WHERE receipt = ?
    ''', (receipt_id,)).fetchone()
    trial_row = find_trial_receipt(db, edition)
    return trial_receipt_payload(stored, trial_row)
