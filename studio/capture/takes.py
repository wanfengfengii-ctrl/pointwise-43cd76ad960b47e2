import sqlite3

from studio.capture.identity import Take


def create_take_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS takes (
            take_id TEXT PRIMARY KEY NOT NULL,
            edition INTEGER NOT NULL REFERENCES editions(edition),
            input TEXT NOT NULL,
            beat TEXT NOT NULL,
            sample TEXT NOT NULL,
            UNIQUE(edition, input, beat)
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS takes_by_beat ON takes(edition, beat)')


def _take_from_row(row: sqlite3.Row) -> Take:
    return Take(row['edition'], row['take_id'], row['input'], int(row['beat']), int(row['sample']))


def find_take_by_id(db: sqlite3.Connection, take_id: str) -> Take | None:
    row = db.execute('''
        SELECT edition, take_id, input, beat, sample FROM takes WHERE take_id = ?
    ''', (take_id,)).fetchone()
    return None if row is None else _take_from_row(row)


def find_take_by_slot(db: sqlite3.Connection, edition: int, input_id: str, beat: int) -> Take | None:
    row = db.execute('''
        SELECT edition, take_id, input, beat, sample FROM takes
        WHERE edition = ? AND input = ? AND beat = ?
    ''', (edition, input_id, str(beat))).fetchone()
    return None if row is None else _take_from_row(row)


def insert_take(db: sqlite3.Connection, take: Take) -> None:
    db.execute('''
        INSERT INTO takes(edition, take_id, input, beat, sample) VALUES (?, ?, ?, ?, ?)
    ''', (take.edition, take.take_id, take.input, str(take.beat), str(take.sample)))


def list_beat_takes(db: sqlite3.Connection, edition: int, beat: int) -> tuple[Take, ...]:
    rows = db.execute('''
        SELECT edition, take_id, input, beat, sample FROM takes
        WHERE edition = ? AND beat = ? ORDER BY input
    ''', (edition, str(beat)))
    return tuple(_take_from_row(row) for row in rows)
