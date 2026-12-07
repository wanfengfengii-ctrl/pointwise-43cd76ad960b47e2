from dataclasses import dataclass

from studio.plans.gain import parse_gains
from studio.sources.devices import parse_identifier


@dataclass(frozen=True, slots=True)
class EditionDraft:
    room: str
    host: str
    program: dict[str, int]
    monitor: dict[str, int]


def parse_edition_draft(body: object) -> EditionDraft:
    if type(body) is not dict or body.keys() != {'room', 'host', 'program', 'monitor'}:
        raise ValueError('edition requires room, host, program and monitor')
    return EditionDraft(
        room=parse_identifier(body['room'], 'room'),
        host=parse_identifier(body['host'], 'host'),
        program=parse_gains(body['program'], 'program'),
        monitor=parse_gains(body['monitor'], 'monitor'),
    )
