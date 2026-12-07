import sqlite3

from studio.sources.devices import Source, parse_identifier


class RoomNotFound(Exception):
    pass


def create_source_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS rooms (
            room TEXT PRIMARY KEY NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS sources (
            input TEXT PRIMARY KEY NOT NULL,
            room TEXT NOT NULL REFERENCES rooms(room),
            kind TEXT NOT NULL CHECK (kind IN ('mic', 'backing')),
            available INTEGER NOT NULL CHECK (available IN (0, 1))
        )
    ''')
    db.execute('CREATE INDEX IF NOT EXISTS sources_by_room ON sources(room, input)')


def ensure_room(db: sqlite3.Connection, room: str) -> None:
    room = parse_identifier(room, 'room')
    db.execute('INSERT INTO rooms(room) VALUES (?) ON CONFLICT(room) DO NOTHING', (room,))


def _source_from_row(row: sqlite3.Row) -> Source:
    return Source(row['room'], row['input'], row['kind'], bool(row['available']))


def list_room_sources(db: sqlite3.Connection, room: str) -> tuple[Source, ...]:
    if db.execute('SELECT 1 FROM rooms WHERE room = ?', (room,)).fetchone() is None:
        raise RoomNotFound(f'unknown room {room}')
    rows = db.execute('''
        SELECT room, input, kind, available FROM sources
        WHERE room = ? ORDER BY input
    ''', (room,))
    return tuple(_source_from_row(row) for row in rows)


def find_source(db: sqlite3.Connection, input_id: str) -> Source | None:
    row = db.execute('''
        SELECT room, input, kind, available FROM sources WHERE input = ?
    ''', (input_id,)).fetchone()
    return None if row is None else _source_from_row(row)


def insert_seed_source(db: sqlite3.Connection, source: Source) -> None:
    db.execute('''
        INSERT INTO sources(input, room, kind, available) VALUES (?, ?, ?, ?)
        ON CONFLICT(input) DO NOTHING
    ''', (source.input, source.room, source.kind, source.available))


def save_source(db: sqlite3.Connection, source: Source) -> None:
    cursor = db.execute('''
        INSERT INTO sources(input, room, kind, available) VALUES (?, ?, ?, ?)
        ON CONFLICT(input) DO UPDATE SET
            kind = excluded.kind,
            available = excluded.available
        WHERE sources.room = excluded.room
    ''', (source.input, source.room, source.kind, source.available))
    if cursor.rowcount == 0:
        raise ValueError(f'input {source.input} belongs to another room')
