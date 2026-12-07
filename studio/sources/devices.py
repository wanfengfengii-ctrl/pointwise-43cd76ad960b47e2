from dataclasses import dataclass
import re


SOURCE_KINDS = frozenset({'mic', 'backing'})
_IDENTIFIER = re.compile(r'[\w][\w.-]{0,127}')


@dataclass(frozen=True, slots=True)
class Source:
    room: str
    input: str
    kind: str
    available: bool


def parse_identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or _IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f'{field} must be a local identifier')
    return value


def build_source(room: str, input_id: str, kind: str, available: bool = True) -> Source:
    room = parse_identifier(room, 'room')
    input_id = parse_identifier(input_id, 'input')
    if not isinstance(kind, str) or kind not in SOURCE_KINDS:
        raise ValueError('kind must be mic or backing')
    if type(available) is not bool:
        raise ValueError('available must be a boolean')
    return Source(room, input_id, kind, available)
