"""HTTP entry point for the headroom grant service.

The grant service has its own SQLite database and talks to the two station
services over loopback HTTP.  It is independent of the station databases so a
reopened grant service can replay stored decisions even when both stations are
offline.
"""
import argparse
from contextlib import closing, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
from urllib.parse import urlsplit

from studio.headroom import grant_db
from studio.headroom.grants import (
    GrantConflict,
    GrantNotFound,
    read_joint_book,
    seal_joint_book,
    submit_request,
)
from studio.sources.service import _unique_json_object, _invalid_json_number, open_database


_BUSINESS_ERRORS = {
    GrantNotFound: (404, 'headroom_not_found'),
    GrantConflict: (409, 'headroom_conflict'),
}


@contextmanager
def _write_transaction(db: sqlite3.Connection):
    db.execute('BEGIN IMMEDIATE')
    with db:
        yield


def initialize_grant_database(db: sqlite3.Connection) -> None:
    with _write_transaction(db):
        grant_db.create_grant_schema(db)


def _error(status: int, code: str, message: str) -> tuple[int, dict]:
    return status, {'error': code, 'message': message}


def _get(db: sqlite3.Connection, path: str) -> tuple[int, dict]:
    parts = path.split('/')
    match parts:
        case ['', 'books', segment]:
            if not segment.isascii() or not segment.isdecimal() or int(segment) < 1:
                raise ValueError('book must be a positive integer')
            return 200, read_joint_book(db, int(segment))
        case _:
            return _error(404, 'route_not_found', 'unknown route')


def dispatch_grant(
    db: sqlite3.Connection, method: str, path: str, payload: object = None
) -> tuple[int, dict]:
    try:
        if method == 'GET':
            return _get(db, path)
        if method == 'POST':
            if path == '/headroom-grants':
                with _write_transaction(db):
                    return submit_request(db, payload)
            if path == '/books':
                with _write_transaction(db):
                    return seal_joint_book(db, payload)
        return _error(404, 'route_not_found', 'unknown route')
    except ValueError as error:
        return _error(400, 'invalid_request', str(error))
    except tuple(_BUSINESS_ERRORS) as error:
        status, code = _BUSINESS_ERRORS[type(error)]
        return _error(status, code, str(error))


class GrantRequestHandler(BaseHTTPRequestHandler):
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
                status, body = dispatch_grant(db, method, path, payload)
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


def serve_grant(database_path: str, port: int = 8000) -> ThreadingHTTPServer:
    with closing(open_database(database_path)) as db:
        initialize_grant_database(db)
    handler = partial(GrantRequestHandler, database_path=database_path)
    return ThreadingHTTPServer(('127.0.0.1', port), handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Community radio headroom grant service')
    parser.add_argument('--db', default='headroom.sqlite3', help='SQLite database path')
    parser.add_argument('--port', type=int, default=8100)
    args = parser.parse_args(argv)
    with serve_grant(args.db, args.port) as server:
        address, port = server.server_address
        print(f'Listening on http://{address}:{port}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
