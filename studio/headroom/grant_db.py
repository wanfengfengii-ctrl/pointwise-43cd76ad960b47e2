"""SQLite storage for the headroom grant (order) service."""
import json
import sqlite3


def create_grant_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_pairs (
            pair TEXT PRIMARY KEY NOT NULL,
            limit_value INTEGER NOT NULL,
            a_url TEXT NOT NULL,
            a_edition INTEGER NOT NULL,
            b_url TEXT NOT NULL,
            b_edition INTEGER NOT NULL
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_requests (
            request_id TEXT PRIMARY KEY NOT NULL,
            pair TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('register', 'add')),
            station TEXT,
            offset TEXT,
            params TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('pending', 'decided')),
            status INTEGER,
            response TEXT
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_permits (
            pair TEXT NOT NULL,
            station TEXT NOT NULL,
            offset TEXT NOT NULL,
            permit TEXT NOT NULL,
            value INTEGER NOT NULL CHECK (value BETWEEN -10 AND 10),
            PRIMARY KEY (pair, station, offset)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_observations (
            pair TEXT NOT NULL,
            station TEXT NOT NULL,
            receipt TEXT NOT NULL,
            value INTEGER NOT NULL,
            PRIMARY KEY (pair, station)
        )
    ''')
    db.execute('''
        CREATE TABLE IF NOT EXISTS headroom_books (
            book INTEGER PRIMARY KEY,
            pair TEXT NOT NULL UNIQUE,
            content TEXT NOT NULL
        )
    ''')


def find_pair(db: sqlite3.Connection, pair: str) -> sqlite3.Row | None:
    return db.execute('SELECT * FROM headroom_pairs WHERE pair = ?', (pair,)).fetchone()


def insert_pair(db: sqlite3.Connection, pair: str, limit: int, stations: dict) -> None:
    db.execute('''
        INSERT INTO headroom_pairs(pair, limit_value, a_url, a_edition, b_url, b_edition)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (
        pair, limit,
        stations['a']['url'], stations['a']['edition'],
        stations['b']['url'], stations['b']['edition'],
    ))


def find_request(db: sqlite3.Connection, request_id: str) -> sqlite3.Row | None:
    return db.execute(
        'SELECT * FROM headroom_requests WHERE request_id = ?', (request_id,)
    ).fetchone()


def insert_request(
    db: sqlite3.Connection, request_id: str, pair: str, kind: str,
    station: str | None, offset: int | None, params: dict,
) -> None:
    db.execute('''
        INSERT INTO headroom_requests(
            request_id, pair, kind, station, offset, params, state, status, response
        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', NULL, NULL)
    ''', (request_id, pair, kind, station,
          None if offset is None else str(offset), json.dumps(params, sort_keys=True)))


def decide_request(
    db: sqlite3.Connection, request_id: str, status: int, response: dict
) -> None:
    db.execute('''
        UPDATE headroom_requests
        SET state = 'decided', status = ?, response = ?
        WHERE request_id = ?
    ''', (status, json.dumps(response, ensure_ascii=False), request_id))


def list_permits(db: sqlite3.Connection, pair: str, station: str) -> tuple[sqlite3.Row, ...]:
    return tuple(db.execute('''
        SELECT pair, station, offset, permit, value
        FROM headroom_permits WHERE pair = ? AND station = ? ORDER BY rowid
    ''', (pair, station)).fetchall())


def find_permit(
    db: sqlite3.Connection, pair: str, station: str, offset: int
) -> sqlite3.Row | None:
    return db.execute('''
        SELECT pair, station, offset, permit, value
        FROM headroom_permits WHERE pair = ? AND station = ? AND offset = ?
    ''', (pair, station, str(offset))).fetchone()


def insert_permit(
    db: sqlite3.Connection, pair: str, station: str, offset: int,
    permit: str, value: int,
) -> None:
    db.execute('''
        INSERT INTO headroom_permits(pair, station, offset, permit, value)
        VALUES (?, ?, ?, ?, ?)
    ''', (pair, station, str(offset), permit, value))


def find_observation(
    db: sqlite3.Connection, pair: str, station: str
) -> sqlite3.Row | None:
    return db.execute('''
        SELECT pair, station, receipt, value
        FROM headroom_observations WHERE pair = ? AND station = ?
    ''', (pair, station)).fetchone()


def upsert_observation(
    db: sqlite3.Connection, pair: str, station: str, receipt: dict, value: int
) -> None:
    db.execute('''
        INSERT INTO headroom_observations(pair, station, receipt, value)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(pair, station) DO UPDATE SET receipt = excluded.receipt, value = excluded.value
    ''', (pair, station, json.dumps(receipt, ensure_ascii=False), value))


def find_book_for_pair(db: sqlite3.Connection, pair: str) -> sqlite3.Row | None:
    return db.execute(
        'SELECT book, pair, content FROM headroom_books WHERE pair = ?', (pair,)
    ).fetchone()


def find_book_by_id(db: sqlite3.Connection, book_id: int) -> sqlite3.Row | None:
    return db.execute(
        'SELECT book, pair, content FROM headroom_books WHERE book = ?', (book_id,)
    ).fetchone()


def store_book(db: sqlite3.Connection, pair: str, content: dict) -> int:
    cursor = db.execute(
        'INSERT INTO headroom_books(pair, content) VALUES (?, ?)',
        (pair, json.dumps(content, ensure_ascii=False)),
    )
    book_id = cursor.lastrowid
    db.execute(
        'UPDATE headroom_books SET content = ? WHERE book = ?',
        (json.dumps({**content, 'book': book_id}, ensure_ascii=False), book_id),
    )
    return book_id
