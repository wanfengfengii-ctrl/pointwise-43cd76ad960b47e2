import sqlite3

from studio.plans.drafts import parse_edition_draft
from studio.plans.editions import Edition, store_edition
from studio.plans.routing import build_routes
from studio.sources.eligibility import require_issuable_sources


def issue_edition(db: sqlite3.Connection, body: object) -> Edition:
    draft = parse_edition_draft(body)
    references = draft.program.keys() | draft.monitor.keys()
    require_issuable_sources(db, draft.room, draft.host, references)
    route = build_routes(draft)
    return store_edition(db, draft.room, draft.host, route)
