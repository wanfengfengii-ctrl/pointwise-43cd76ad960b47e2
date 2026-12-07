from dataclasses import dataclass

from studio.plans.drafts import EditionDraft
from studio.plans.gain import FrozenGains, freeze_gains


@dataclass(frozen=True, slots=True)
class EditionRoute:
    program: FrozenGains
    monitor: FrozenGains


def build_routes(draft: EditionDraft) -> EditionRoute:
    monitor = dict(draft.monitor)
    monitor.pop(draft.host, None)
    return EditionRoute(freeze_gains(draft.program), freeze_gains(monitor))


def admitted_inputs(host: str, route: EditionRoute) -> tuple[str, ...]:
    inputs = {host}
    inputs.update(input_id for input_id, _ in route.program)
    inputs.update(input_id for input_id, _ in route.monitor)
    return tuple(sorted(inputs))
