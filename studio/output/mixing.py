from dataclasses import dataclass

from studio.capture.evidence import BeatEvidence
from studio.plans.gain import FrozenGains


@dataclass(frozen=True, slots=True)
class MissingInputs:
    inputs: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MixResult:
    value: int
    take_ids: tuple[str, ...]


def clamp_sample(value: int) -> int:
    return max(-10, min(10, value))


def mix_beat(gains: FrozenGains, evidence: BeatEvidence) -> MixResult | MissingInputs:
    if evidence.missing:
        return MissingInputs(evidence.missing)
    takes = {take.input: take for take in evidence.takes}
    total = 0
    take_ids = []
    for input_id, gain in gains:
        take = takes[input_id]
        total += take.sample * gain
        take_ids.append(take.take_id)
    return MixResult(clamp_sample(total), tuple(take_ids))
