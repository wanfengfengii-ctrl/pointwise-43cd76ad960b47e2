import sqlite3

from studio.capture.evidence import collect_beat_evidence
from studio.output.mixing import MissingInputs, MixResult, mix_beat
from studio.plans.editions import Edition


def render_monitor(db: sqlite3.Connection, edition: Edition, beat: int) -> MixResult | MissingInputs:
    gains = edition.route.monitor
    evidence = collect_beat_evidence(db, edition.edition, beat, (input_id for input_id, _ in gains))
    return mix_beat(gains, evidence)
