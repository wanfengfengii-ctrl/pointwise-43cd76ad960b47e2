import sqlite3

from studio.capture.identity import Take, parse_take, replay_matches
from studio.capture.takes import find_take_by_id, find_take_by_slot, insert_take
from studio.plans.editions import find_edition


class TakeConflict(Exception):
    pass


def ingest_take(db: sqlite3.Connection, body: object) -> Take:
    incoming = parse_take(body)
    original = find_take_by_id(db, incoming.take_id)
    if original is not None:
        if replay_matches(original, incoming):
            return original
        raise TakeConflict(f'take {incoming.take_id} is already confirmed with different fields')

    edition = find_edition(db, incoming.edition)
    if edition is None or incoming.input not in edition.admitted:
        raise TakeConflict('input is not admitted under this edition')
    if find_take_by_slot(db, *incoming.slot) is not None:
        raise TakeConflict('another take already occupies this edition, input and beat')
    insert_take(db, incoming)
    return incoming
