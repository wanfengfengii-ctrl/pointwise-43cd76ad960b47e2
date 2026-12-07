"""HTTP client used by the headroom grant service to reach the two stations."""
from contextlib import closing
from http.client import HTTPConnection
import json
from urllib.parse import urlsplit

from studio.headroom.trial import STATIONS


class StationUnavailable(Exception):
    """Raised when a station cannot currently confirm the requested evidence."""


class StationRejected(Exception):
    def __init__(self, status: int, body: dict):
        super().__init__(body.get('message', f'station returned {status}'))
        self.status = status
        self.body = body


def parse_loopback_url(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError('station url must be a string')
    parts = urlsplit(value)
    if parts.scheme != 'http' or parts.hostname != '127.0.0.1' or parts.port is None:
        raise ValueError('station url must be http://127.0.0.1:port')
    if parts.path not in ('', '/') or parts.query or parts.fragment:
        raise ValueError('station url must not contain a path, query or fragment')
    if not 1 <= parts.port <= 65535:
        raise ValueError('station url port out of range')
    return f'http://127.0.0.1:{parts.port}'


def _request(url: str, method: str, path: str, payload: dict | None) -> tuple[int, dict]:
    target = urlsplit(url)
    body = None if payload is None else json.dumps(payload).encode('utf-8')
    headers = {} if body is None else {'Content-Type': 'application/json'}
    try:
        with closing(HTTPConnection(target.hostname, target.port, timeout=5)) as client:
            client.request(method, path, body, headers)
            with client.getresponse() as reply:
                raw = reply.read()
                status = reply.status
    except OSError as error:
        raise StationUnavailable(f'station {url} is unreachable: {error}') from error
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as error:
        raise StationUnavailable(f'station {url} returned an unreadable response') from error
    if type(data) is not dict:
        raise StationUnavailable(f'station {url} returned a malformed response')
    return status, data


def fetch_status(url: str, edition: int) -> dict:
    status, body = _request(url, 'GET', f'/headroom/editions/{edition}', None)
    if status == 200:
        return body
    if status in (404, 409):
        raise StationRejected(status, body)
    raise StationUnavailable(f'station status lookup returned {status}')


def install(url: str, pair: str, station: str, edition: int, offset: int, permit: str) -> dict:
    payload = {
        'pair': pair, 'station': station, 'edition': edition,
        'offset': offset, 'permit': permit,
    }
    status, body = _request(url, 'POST', '/headroom/install', payload)
    if status == 200:
        return body
    if status in (400, 404, 409):
        raise StationRejected(status, body)
    raise StationUnavailable(f'station install returned {status}')


def validate_station_key(value: object) -> str:
    if value not in STATIONS:
        raise ValueError('stations must contain exactly a and b')
    return value
