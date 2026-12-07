from collections.abc import Mapping
import json

from studio.sources.devices import parse_identifier


FrozenGains = tuple[tuple[str, int], ...]


def parse_gains(value: object, field: str) -> dict[str, int]:
    if type(value) is not dict:
        raise ValueError(f'{field} must be an object mapping inputs to integer gains')
    gains = {}
    for input_id, gain in value.items():
        input_id = parse_identifier(input_id, f'{field} input')
        if type(gain) is not int:
            raise ValueError(f'gain for {input_id} in {field} must be an integer')
        gains[input_id] = gain
    return gains


def freeze_gains(gains: Mapping[str, int]) -> FrozenGains:
    return tuple(sorted(gains.items()))


def encode_gains(gains: FrozenGains) -> str:
    return json.dumps([(input_id, str(gain)) for input_id, gain in gains])


def decode_gains(encoded: str) -> FrozenGains:
    return tuple((input_id, int(gain)) for input_id, gain in json.loads(encoded))
