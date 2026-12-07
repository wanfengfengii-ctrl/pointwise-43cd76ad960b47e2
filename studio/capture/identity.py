from dataclasses import asdict, dataclass

from studio.plans.editions import parse_edition_id
from studio.sources.devices import parse_identifier


@dataclass(frozen=True, slots=True)
class Take:
    edition: int
    take_id: str
    input: str
    beat: int
    sample: int

    @property
    def slot(self) -> tuple[int, str, int]:
        return self.edition, self.input, self.beat

    def to_payload(self) -> dict:
        return asdict(self)


def parse_beat(value: object, field: str = 'beat') -> int:
    if type(value) is not int or value < 1:
        raise ValueError(f'{field} must be a positive integer')
    return value


def parse_take(body: object) -> Take:
    if type(body) is not dict or body.keys() != {'edition', 'take_id', 'input', 'beat', 'sample'}:
        raise ValueError('take requires edition, take_id, input, beat and sample')
    sample = body['sample']
    if type(sample) is not int:
        raise ValueError('sample must be an integer')
    return Take(
        edition=parse_edition_id(body['edition']),
        take_id=parse_identifier(body['take_id'], 'take_id'),
        input=parse_identifier(body['input'], 'input'),
        beat=parse_beat(body['beat']),
        sample=sample,
    )


def replay_matches(original: Take, incoming: Take) -> bool:
    return original == incoming
