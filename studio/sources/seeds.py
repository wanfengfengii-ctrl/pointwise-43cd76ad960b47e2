import sqlite3

from studio.sources.catalog import ensure_room, insert_seed_source
from studio.sources.devices import build_source


SAMPLE_ROOM = 'room-a'
SAMPLE_SOURCES = (
    build_source(SAMPLE_ROOM, 'a-mic', 'mic'),
    build_source(SAMPLE_ROOM, 'a-bed', 'backing'),
)


def seed_sources(db: sqlite3.Connection) -> None:
    ensure_room(db, SAMPLE_ROOM)
    for source in SAMPLE_SOURCES:
        insert_seed_source(db, source)
