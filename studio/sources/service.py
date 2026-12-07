import argparse
from contextlib import closing, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from urllib.parse import unquote, urlsplit

from studio.capture.ingest import TakeConflict, ingest_take
from studio.capture.identity import parse_beat
from studio.capture.takes import create_take_schema
from studio.close.book import create_book_schema
from studio.close.readback import BookNotFound, read_book
from studio.close.seal import EndBeatConflict, SealPending, seal_book
from studio.headroom.trial import (
    HeadroomConflict,
    create_headroom_schema,
    edition_status,
    find_enrollment,
    install_permit,
    parse_install,
    play_trial,
)
from studio.output.mixing import MissingInputs
from studio.output.play import InvalidOutputType, OUTPUT_TYPES, play_output
from studio.output.receipts import create_receipt_schema
from studio.plans.editions import EditionNotFound, create_edition_schema, parse_edition_id
from studio.plans.issue import issue_edition
from studio.sources.catalog import RoomNotFound, create_source_schema, list_room_sources
from studio.sources.devices import SOURCE_KINDS, parse_identifier
from studio.sources.eligibility import IssueSourceConflict
from studio.sources.maintenance import SourceRoomConflict, record_input, set_input_availability
from studio.sources.seeds import seed_sources


_BUSINESS_ERRORS = {
    RoomNotFound: (404, 'room_not_found'),
    EditionNotFound: (404, 'edition_not_found'),
    BookNotFound: (404, 'book_not_found'),
    IssueSourceConflict: (409, 'issue_source_conflict'),
    TakeConflict: (409, 'take_conflict'),
    EndBeatConflict: (409, 'end_beat_conflict'),
    HeadroomConflict: (409, 'headroom_conflict'),
    InvalidOutputType: (400, 'invalid_output_type'),
}


def open_database(path) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA foreign_keys = ON')
    except sqlite3.Error:
        db.close()
        raise
    return db


@contextmanager
def _write_transaction(db: sqlite3.Connection):
    db.execute('BEGIN IMMEDIATE')
    with db:
        yield


def initialize_database(db: sqlite3.Connection) -> None:
    with _write_transaction(db):
        create_source_schema(db)
        create_edition_schema(db)
        create_take_schema(db)
        create_receipt_schema(db)
        create_book_schema(db)
        create_headroom_schema(db)
        seed_sources(db)


def _error(status: int, code: str, message: str) -> tuple[int, dict]:
    return status, {'error': code, 'message': message}


def _fields(body: object, *names: str) -> tuple:
    if type(body) is not dict or body.keys() != set(names):
        raise ValueError('request requires exactly these fields: ' + ', '.join(names))
    return tuple(body[name] for name in names)


def _issue(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    return 201, issue_edition(db, body).to_payload()


def _ingest(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    return 200, ingest_take(db, body).to_payload()


def _play(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    if type(body) is not dict:
        raise ValueError('request requires a JSON object')
    keys = set(body)
    if not keys >= {'edition', 'output', 'beat'} or keys - {'edition', 'output', 'beat', 'offset'}:
        raise ValueError('outputs require edition, output and beat, with an optional offset')
    edition, output, beat = body['edition'], body['output'], body['beat']
    offset = body.get('offset')
    if offset is not None:
        if type(offset) is not int:
            raise ValueError('offset must be an integer')
        if output != 'program' or beat != 1:
            raise ValueError('offset is only allowed for the program output on beat 1')
    if not isinstance(output, str) or output not in OUTPUT_TYPES:
        raise InvalidOutputType('output must be program or monitor')
    edition_id = parse_edition_id(edition)
    beat_id = parse_beat(beat)
    enrollment = find_enrollment(db, edition_id)
    if enrollment is not None and output == 'program' and beat_id == 1:
        if offset is None:
            raise HeadroomConflict(
                'the beat-1 program output of this edition requires a permitted offset'
            )
        result = play_trial(db, edition_id, offset)
        if isinstance(result, MissingInputs):
            return 202, {
                'state': 'pending', 'edition': edition_id, 'output': output,
                'beat': beat_id, 'missing_inputs': list(result.inputs),
            }
        return 200, result
    if offset is not None:
        raise HeadroomConflict('offset is only valid for an enrolled beat-1 program output')
    result = play_output(db, edition_id, output, beat_id)
    if isinstance(result, MissingInputs):
        return 202, {
            'state': 'pending', 'edition': edition_id, 'output': output,
            'beat': beat_id, 'missing_inputs': list(result.inputs),
        }
    return 200, result.to_payload()


def _seal(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    edition, end_beat = _fields(body, 'edition', 'end_beat')
    edition_id = parse_edition_id(edition)
    if find_enrollment(db, edition_id) is not None:
        raise HeadroomConflict(
            'a headroom controlled edition cannot be closed through the station book entrance'
        )
    result = seal_book(db, edition_id, end_beat)
    if isinstance(result, SealPending):
        return 202, {
            'state': 'pending', 'edition': edition_id, 'end_beat': end_beat,
            'missing_beat': result.missing_beat,
        }
    return 200, result.to_payload()


def _install(db: sqlite3.Connection, body: object) -> tuple[int, dict]:
    pair, station, edition, offset, permit = parse_install(body)
    status = install_permit(db, pair, station, edition, offset, permit)
    return 200, status


_POST_ROUTES = {
    '/editions': _issue,
    '/takes': _ingest,
    '/outputs': _play,
    '/books': _seal,
    '/headroom/install': _install,
}


def _get(db: sqlite3.Connection, path: str) -> tuple[int, dict]:
    parts = path.split('/')
    match parts:
        case ['', 'rooms', segment, 'sources']:
            room = parse_identifier(unquote(segment, errors='strict'), 'room')
            sources = list_room_sources(db, room)
            return 200, {
                'room': room,
                'sources': [
                    {'input': source.input, 'kind': source.kind, 'available': source.available}
                    for source in sources
                ],
            }
        case ['', 'books', segment]:
            if not segment.isascii() or not segment.isdecimal() or int(segment) < 1:
                raise ValueError('book must be a positive integer')
            return 200, read_book(db, int(segment)).to_payload()
        case ['', 'headroom', 'editions', segment]:
            if not segment.isascii() or not segment.isdecimal() or int(segment) < 1:
                raise ValueError('edition must be a positive integer')
            return 200, edition_status(db, int(segment))
        case _:
            return _error(404, 'route_not_found', 'unknown route')


def dispatch_request(
    db: sqlite3.Connection, method: str, path: str, payload: object = None
) -> tuple[int, dict]:
    try:
        if method == 'GET':
            return _get(db, path)
        if method == 'POST' and path in _POST_ROUTES:
            with _write_transaction(db):
                return _POST_ROUTES[path](db, payload)
        return _error(404, 'route_not_found', 'unknown route')
    except ValueError as error:
        return _error(400, 'invalid_request', str(error))
    except tuple(_BUSINESS_ERRORS) as error:
        status, code = _BUSINESS_ERRORS[type(error)]
        return _error(status, code, str(error))


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    body = {}
    for key, value in pairs:
        if key in body:
            raise ValueError(f'repeated JSON field {key}')
        body[key] = value
    return body


def _invalid_json_number(value: str):
    raise ValueError(f'{value} is not a JSON number')


class StudioRequestHandler(BaseHTTPRequestHandler):
    def __init__(self, *args, database_path, **kwargs):
        self.database_path = database_path
        super().__init__(*args, **kwargs)

    def _send_json(self, status: int, body: dict) -> None:
        encoded = json.dumps(body, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def _read_json(self) -> object:
        length = self.headers.get('Content-Length', '')
        if not length.isascii() or not length.isdecimal() or int(length) < 1:
            raise ValueError('a JSON request body is required')
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            raise ValueError('incomplete JSON request body')
        return json.loads(
            data.decode('utf-8'), object_pairs_hook=_unique_json_object,
            parse_constant=_invalid_json_number,
        )

    def _serve(self, method: str) -> None:
        try:
            path = urlsplit(self.path).path
            payload = self._read_json() if method == 'POST' else None
            with closing(open_database(self.database_path)) as db:
                status, body = dispatch_request(db, method, path, payload)
        except (ValueError, OverflowError) as error:
            status, body = _error(400, 'invalid_request', str(error))
        except sqlite3.Error as error:
            self.log_error('database operation failed: %s', error)
            status, body = _error(500, 'storage_error', 'database operation failed')
        self._send_json(status, body)

    def do_GET(self) -> None:
        self._serve('GET')

    def do_POST(self) -> None:
        self._serve('POST')


def serve_local(database_path, port: int = 8000) -> ThreadingHTTPServer:
    with closing(open_database(database_path)) as db:
        initialize_database(db)
    handler = partial(StudioRequestHandler, database_path=database_path)
    return ThreadingHTTPServer(('127.0.0.1', port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Community radio rehearsal service')
    parser.add_argument('--db', default='studio.sqlite3', help='SQLite database path')
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init', help='initialize the room and its sample inputs')
    serve = commands.add_parser('serve', help='serve the local rehearsal API')
    serve.add_argument('--port', type=int, default=8000)
    register = commands.add_parser('register', help='register or update a local input')
    register.add_argument('room')
    register.add_argument('input')
    register.add_argument('kind', choices=sorted(SOURCE_KINDS))
    register.add_argument('--disabled', action='store_true')
    availability = commands.add_parser('availability', help='set availability for a local input')
    availability.add_argument('room')
    availability.add_argument('input')
    availability.add_argument('state', choices=('enabled', 'disabled'))
    args = parser.parse_args(argv)
    try:
        if args.command == 'serve':
            with serve_local(args.db, args.port) as server:
                address, port = server.server_address
                print(f'Listening on http://{address}:{port}', flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            return 0
        with closing(open_database(args.db)) as db:
            initialize_database(db)
            if args.command == 'register':
                with _write_transaction(db):
                    record_input(db, args.room, args.input, args.kind, not args.disabled)
            elif args.command == 'availability':
                with _write_transaction(db):
                    set_input_availability(db, args.room, args.input, args.state == 'enabled')
    except (SourceRoomConflict, ValueError, OverflowError) as error:
        parser.error(str(error))
    except (OSError, sqlite3.Error) as error:
        parser.exit(1, f'{error}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
