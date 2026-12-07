from dataclasses import replace
import sqlite3

from studio.sources.catalog import ensure_room, find_source, save_source
from studio.sources.devices import Source, build_source, parse_identifier


class SourceRoomConflict(Exception):
    pass


def record_input(
    db: sqlite3.Connection, room: str, input_id: str, kind: str, available: bool = True
) -> Source:
    source = build_source(room, input_id, kind, available)
    existing = find_source(db, source.input)
    if existing is not None and existing.room != source.room:
        raise SourceRoomConflict(f'input {source.input} belongs to room {existing.room}')
    ensure_room(db, source.room)
    save_source(db, source)
    return source


def set_input_availability(
    db: sqlite3.Connection, room: str, input_id: str, available: bool
) -> Source:
    room = parse_identifier(room, 'room')
    input_id = parse_identifier(input_id, 'input')
    if type(available) is not bool:
        raise ValueError('available must be a boolean')
    existing = find_source(db, input_id)
    if existing is None or existing.room != room:
        raise SourceRoomConflict(f'input {input_id} is not registered in room {room}')
    source = replace(existing, available=available)
    save_source(db, source)
    return source
