from collections.abc import Iterable
import sqlite3

from studio.sources.catalog import find_source
from studio.sources.devices import Source


class IssueSourceConflict(Exception):
    pass


def require_issuable_sources(
    db: sqlite3.Connection, room: str, host: str, inputs: Iterable[str]
) -> dict[str, Source]:
    usable = {}
    for input_id in sorted(set(inputs) | {host}):
        source = find_source(db, input_id)
        if source is None or source.room != room or not source.available:
            raise IssueSourceConflict(f'input {input_id} is unavailable for room {room}')
        usable[input_id] = source
    if usable[host].kind != 'mic':
        raise IssueSourceConflict(f'host input {host} must be a microphone')
    return usable
