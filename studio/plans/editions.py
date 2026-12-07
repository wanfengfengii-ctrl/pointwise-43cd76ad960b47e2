from dataclasses import dataclass
import json
import sqlite3

from studio.plans.gain import decode_gains, encode_gains
from studio.plans.routing import EditionRoute, admitted_inputs


class EditionNotFound(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Edition:
    edition: int
    room: str
    host: str
    route: EditionRoute
    admitted: tuple[str, ...]

    def to_payload(self) -> dict:
        return {
            'edition': self.edition,
            'room': self.room,
            'host': self.host,
            'program': dict(self.route.program),
            'monitor': dict(self.route.monitor),
            'admitted': list(self.admitted),
        }


def parse_edition_id(value: object) -> int:
    if type(value) is not int or value < 1:
        raise ValueError('edition must be a positive integer')
    return value


def create_edition_schema(db: sqlite3.Connection) -> None:
    db.execute('''
        CREATE TABLE IF NOT EXISTS editions (
            edition INTEGER PRIMARY KEY,
            room TEXT NOT NULL REFERENCES rooms(room),
            host TEXT NOT NULL,
            program TEXT NOT NULL,
            monitor TEXT NOT NULL,
            admitted TEXT NOT NULL
        )
    ''')


def store_edition(
    db: sqlite3.Connection, room: str, host: str, route: EditionRoute
) -> Edition:
    admitted = admitted_inputs(host, route)
    cursor = db.execute('''
        INSERT INTO editions(room, host, program, monitor, admitted)
        VALUES (?, ?, ?, ?, ?)
    ''', (room, host, encode_gains(route.program), encode_gains(route.monitor), json.dumps(admitted)))
    return Edition(cursor.lastrowid, room, host, route, admitted)


def find_edition(db: sqlite3.Connection, edition_id: int) -> Edition | None:
    if edition_id > (1 << 63) - 1:
        return None
    row = db.execute('''
        SELECT edition, room, host, program, monitor, admitted
        FROM editions WHERE edition = ?
    ''', (edition_id,)).fetchone()
    if row is None:
        return None
    route = EditionRoute(decode_gains(row['program']), decode_gains(row['monitor']))
    return Edition(row['edition'], row['room'], row['host'], route, tuple(json.loads(row['admitted'])))


def require_edition(db: sqlite3.Connection, edition_id: int) -> Edition:
    edition = find_edition(db, edition_id)
    if edition is None:
        raise EditionNotFound(f'unknown edition {edition_id}')
    return edition
