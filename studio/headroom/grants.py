"""Headroom grant decisions: pair registration, offset additions and joint books."""
import json

from studio.headroom import grant_db
from studio.headroom.client import (
    StationRejected,
    StationUnavailable,
    fetch_status,
    install,
    parse_loopback_url,
)
from studio.headroom.trial import STATIONS
from studio.output.mixing import clamp_sample
from studio.sources.devices import parse_identifier


class GrantNotFound(Exception):
    pass


class GrantConflict(Exception):
    pass


def _is_int(value: object) -> bool:
    return type(value) is int


def _canonical(body: dict) -> str:
    return json.dumps(body, sort_keys=True, ensure_ascii=False)


def _pending(body: dict, request_id: str, pair: str, reason: str) -> tuple[int, dict]:
    return 202, {'state': 'pending', 'request_id': request_id, 'pair': pair, 'reason': reason}


def _parse_station_entry(entry: object) -> dict:
    if type(entry) is not dict or entry.keys() != {'url', 'edition', 'offsets'}:
        raise ValueError('each station requires url, edition and offsets')
    url = parse_loopback_url(entry['url'])
    if not _is_int(entry['edition']) or entry['edition'] < 1:
        raise ValueError('edition must be a positive integer')
    offsets = entry['offsets']
    if type(offsets) is not list or not offsets:
        raise ValueError('offsets must be a non-empty array')
    if any(not _is_int(offset) for offset in offsets):
        raise ValueError('each offset must be an integer')
    if len(set(offsets)) != len(offsets):
        raise ValueError('offsets must be distinct integers')
    return {'url': url, 'edition': entry['edition'], 'offsets': list(offsets)}


def _parse_register(body: dict) -> tuple[str, int, dict]:
    if body.keys() != {'request_id', 'limit', 'stations'}:
        raise ValueError('registration requires request_id, limit and stations')
    request_id = parse_identifier(body['request_id'], 'request_id')
    if not _is_int(body['limit']) or body['limit'] < 0:
        raise ValueError('limit must be a non-negative integer')
    stations_body = body['stations']
    if type(stations_body) is not dict or set(stations_body) != set(STATIONS):
        raise ValueError('stations must contain exactly a and b')
    stations = {
        station: _parse_station_entry(stations_body[station]) for station in STATIONS
    }
    if stations['a']['url'] == stations['b']['url']:
        raise ValueError('the two stations must use different loopback addresses')
    return request_id, body['limit'], stations


def _parse_add(body: dict) -> tuple[str, str, str, int, str]:
    if body.keys() != {'request_id', 'pair', 'station', 'offset'}:
        raise ValueError('offset addition requires request_id, pair, station and offset')
    request_id = parse_identifier(body['request_id'], 'request_id')
    pair = parse_identifier(body['pair'], 'pair')
    station = body['station']
    if station not in STATIONS:
        raise ValueError('station must be a or b')
    if not _is_int(body['offset']):
        raise ValueError('offset must be an integer')
    return request_id, pair, station, body['offset'], _canonical(body)


def _replay_or_none(db, request_id: str, params: str):
    existing = grant_db.find_request(db, request_id)
    if existing is None:
        return None
    if existing['params'] != params:
        raise GrantConflict(
            f'request {request_id} was already accepted with different parameters'
        )
    if existing['state'] == 'pending':
        return None
    return existing['status'], json.loads(existing['response'])


def _record(db, request_id: str, state: str, status: int, response: dict) -> None:
    db.execute('''
        UPDATE headroom_requests
        SET state = ?, status = ?, response = ?
        WHERE request_id = ?
    ''', (state, status, json.dumps(response, ensure_ascii=False), request_id))


def _station_status(pair_row, station: str) -> dict:
    url = pair_row[f'{station}_url']
    edition = pair_row[f'{station}_edition']
    try:
        return fetch_status(url, edition)
    except StationRejected as rejected:
        if rejected.status == 404:
            raise GrantNotFound(rejected.body.get('message', 'unknown edition')) from rejected
        raise GrantConflict(rejected.body.get('message', 'station rejected the request')) from rejected


def _menu_values(db, pair: str, station: str) -> list[int]:
    return [row['value'] for row in grant_db.list_permits(db, pair, station)]


def _pairwise_safe(limit: int, values_a: list[int], values_b: list[int]) -> bool:
    return all(abs(a + b) <= limit for a in values_a for b in values_b)


def _safety_ok(
    db, pair_row: str, statuses: dict, candidate: tuple[str, int] | None,
    fixed: dict | None = None,
) -> bool:
    pair = pair_row['pair']
    limit = pair_row['limit_value']
    menus = {
        station: _menu_values(db, pair, station)
        + ([candidate[1]] if candidate is not None and candidate[0] == station else [])
        for station in STATIONS
    }
    if fixed is None:
        fixed = {}
        for station in STATIONS:
            receipt = statuses[station].get('receipt') if statuses.get(station) else None
            if receipt is not None:
                fixed[station] = receipt['value']
            else:
                observation = grant_db.find_observation(db, pair, station)
                if observation is not None:
                    fixed[station] = observation['value']
    if not fixed:
        return _pairwise_safe(limit, menus['a'], menus['b'])
    for station, actual in fixed.items():
        other = 'b' if station == 'a' else 'a'
        if not all(abs(actual + value) <= limit for value in menus[other]):
            return False
    return True


def _same_registration(pair_row, limit: int, stations: dict) -> bool:
    if pair_row['limit_value'] != limit:
        return False
    for station in STATIONS:
        entry = stations[station]
        if pair_row[f'{station}_url'] != entry['url']:
            return False
        if pair_row[f'{station}_edition'] != entry['edition']:
            return False
    return True


def process_register(db, body: dict) -> tuple[int, dict]:
    request_id, limit, stations = _parse_register(body)
    pair = request_id
    pair_row = grant_db.find_pair(db, pair)
    existing_request = grant_db.find_request(db, request_id)
    if existing_request is not None:
        if pair_row is None or not _same_registration(pair_row, limit, stations):
            raise GrantConflict(
                f'request {request_id} was already accepted with different parameters'
            )
        if existing_request['state'] == 'decided':
            return existing_request['status'], json.loads(existing_request['response'])

    if pair_row is None:
        grant_db.insert_pair(db, pair, limit, stations)
        grant_db.insert_request(db, request_id, pair, 'register', None, None, body)
        pair_row = grant_db.find_pair(db, pair)
    elif existing_request is None:
        grant_db.insert_request(db, request_id, pair, 'register', None, None, body)

    statuses = {}
    for station in STATIONS:
        try:
            status = _station_status(pair_row, station)
        except StationUnavailable as unavailable:
            response = _pending(body, request_id, pair, str(unavailable))[1]
            _record(db, request_id, 'pending', 202, response)
            return 202, response
        statuses[station] = status
        if status['enrolled'] and (
            status['pair'] != pair or status['station'] != station
        ):
            raise GrantConflict('the edition is already enrolled in a headroom pair')
        if status['receipt'] is not None:
            raise GrantConflict('the beat-1 program receipt already exists')
        if not status['materials_ready']:
            response = _pending(body, request_id, pair, 'beat-1 program materials are not ready')[1]
            _record(db, request_id, 'pending', 202, response)
            return 202, response

    candidate_menus = {}
    for station in STATIONS:
        base = statuses[station]['base_value']
        candidate_menus[station] = [
            clamp_sample(base + offset) for offset in stations[station]['offsets']
        ]
    if not _pairwise_safe(limit, candidate_menus['a'], candidate_menus['b']):
        raise GrantConflict('the registered menus exceed the combined headroom limit')

    for station in STATIONS:
        entry = stations[station]
        for offset, value in zip(entry['offsets'], candidate_menus[station]):
            try:
                install(entry['url'], pair, station, entry['edition'], offset, request_id)
            except StationRejected as rejected:
                if rejected.status == 404:
                    raise GrantNotFound(
                        rejected.body.get('message', 'unknown edition')
                    ) from rejected
                raise GrantConflict(
                    rejected.body.get('message', 'station rejected the permit')
                ) from rejected
            except StationUnavailable as unavailable:
                response = _pending(body, request_id, pair, str(unavailable))[1]
                _record(db, request_id, 'pending', 202, response)
                return 202, response
            if grant_db.find_permit(db, pair, station, offset) is None:
                grant_db.insert_permit(db, pair, station, offset, request_id, value)
    response = {'pair': pair, 'request_id': request_id}
    _record(db, request_id, 'decided', 200, response)
    return 200, response


def process_add(db, body: dict) -> tuple[int, dict]:
    request_id, pair, station, offset, params = _parse_add(body)
    replay = _replay_or_none(db, request_id, params)
    if replay is not None:
        return replay
    pair_row = grant_db.find_pair(db, pair)
    if pair_row is None:
        raise GrantNotFound(f'unknown pair {pair}')

    existing_permit = grant_db.find_permit(db, pair, station, offset)
    if existing_permit is not None:
        if existing_permit['permit'] != request_id:
            raise GrantConflict(
                f'offset {offset} was already granted under request {existing_permit["permit"]}'
            )
        response = {'pair': pair, 'request_id': request_id}
        grant_db.insert_request(db, request_id, pair, 'add', station, offset, body)
        _record(db, request_id, 'decided', 200, response)
        return 200, response

    if grant_db.find_request(db, request_id) is None:
        grant_db.insert_request(db, request_id, pair, 'add', station, offset, body)

    try:
        target_status = _station_status(pair_row, station)
    except StationUnavailable as unavailable:
        response = _pending(body, request_id, pair, str(unavailable))[1]
        _record(db, request_id, 'pending', 202, response)
        return 202, response

    if target_status['receipt'] is not None:
        raise GrantConflict('this station has already played its beat-1 trial')
    if not target_status['materials_ready']:
        response = _pending(body, request_id, pair, 'beat-1 program materials are not ready')[1]
        _record(db, request_id, 'pending', 202, response)
        return 202, response

    other = 'b' if station == 'a' else 'a'
    try:
        other_status = _station_status(pair_row, other)
    except StationUnavailable as unavailable:
        response = _pending(body, request_id, pair, str(unavailable))[1]
        _record(db, request_id, 'pending', 202, response)
        return 202, response
    statuses = {station: target_status, other: other_status}
    # Only live, freshly fetched receipts fix a value here.  Cached observations
    # belong to already signed books and must not constrain new additions.
    fixed = {
        name: status['receipt']['value']
        for name, status in statuses.items()
        if status['receipt'] is not None
    }

    value = clamp_sample(target_status['base_value'] + offset)
    if not _safety_ok(db, pair_row, statuses, (station, value), fixed):
        raise GrantConflict('the added offset leaves no safe combination for the pair')

    url = pair_row[f'{station}_url']
    edition = pair_row[f'{station}_edition']
    try:
        install(url, pair, station, edition, offset, request_id)
    except StationRejected as rejected:
        if rejected.status == 404:
            raise GrantNotFound(rejected.body.get('message', 'unknown edition')) from rejected
        raise GrantConflict(
            rejected.body.get('message', 'station rejected the permit')
        ) from rejected
    except StationUnavailable as unavailable:
        response = _pending(body, request_id, pair, str(unavailable))[1]
        _record(db, request_id, 'pending', 202, response)
        return 202, response

    grant_db.insert_permit(db, pair, station, offset, request_id, value)
    response = {'pair': pair, 'request_id': request_id}
    _record(db, request_id, 'decided', 200, response)
    return 200, response


def submit_request(db, body: object) -> tuple[int, dict]:
    if type(body) is not dict:
        raise ValueError('request body must be a JSON object')
    keys = set(body)
    if keys == {'request_id', 'limit', 'stations'}:
        return process_register(db, body)
    if keys == {'request_id', 'pair', 'station', 'offset'}:
        return process_add(db, body)
    raise ValueError('unknown headroom grant request shape')


def _cache_receipts(db, pair: str, statuses: dict) -> None:
    for station in STATIONS:
        receipt = statuses[station]['receipt']
        if receipt is not None:
            grant_db.upsert_observation(db, pair, station, receipt, receipt['value'])


def seal_joint_book(db, body: object) -> tuple[int, dict]:
    if type(body) is not dict or body.keys() != {'pair'}:
        raise ValueError('joint book request requires pair')
    pair = parse_identifier(body['pair'], 'pair')
    pair_row = grant_db.find_pair(db, pair)
    if pair_row is None:
        raise GrantNotFound(f'unknown pair {pair}')
    existing = grant_db.find_book_for_pair(db, pair)
    if existing is not None:
        return 200, json.loads(existing['content'])

    statuses = {}
    for station in STATIONS:
        try:
            statuses[station] = _station_status(pair_row, station)
        except StationUnavailable:
            return 202, {'state': 'pending', 'pair': pair}

    receipts = []
    for station in STATIONS:
        receipt = statuses[station]['receipt']
        if receipt is None:
            return 202, {'state': 'pending', 'pair': pair}
        receipts.append(receipt)
    _cache_receipts(db, pair, statuses)

    combined = receipts[0]['value'] + receipts[1]['value']
    content = {'pair': pair, 'receipts': receipts, 'combined': combined}
    book_id = grant_db.store_book(db, pair, content)
    return 200, {**content, 'book': book_id}


def read_joint_book(db, book_id: int) -> dict:
    row = grant_db.find_book_by_id(db, book_id)
    if row is None:
        raise GrantNotFound(f'unknown book {book_id}')
    return json.loads(row['content'])
