"""End-to-end regressions for the two-station headroom trial workflow."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import RemoteDisconnected
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
import unittest
from urllib.parse import urlsplit

from headroom_lab import exchange, reply_relay
from studio.headroom.service import serve_grant


def post(origin, path, payload):
    return exchange(origin, 'POST', path, payload)


def seed_station(origin, take_id, sample):
    edition = post(origin, '/editions', {
        'room': 'room-a', 'host': 'a-mic', 'program': {'a-mic': 1}, 'monitor': {},
    })[1]['edition']
    post(origin, '/takes', {
        'edition': edition, 'input': 'a-mic', 'beat': 1,
        'sample': sample, 'take_id': take_id,
    })
    return edition


class HeadroomTestCase(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory(prefix='headroom-test-')
        self.addCleanup(self.directory.cleanup)
        base = Path(self.directory.name)
        self.a_db = base / 'a.sqlite3'
        self.b_db = base / 'b.sqlite3'
        self.grant_db_path = base / 'grant.sqlite3'
        self.threads = []
        self.servers = []
        self.grant_server = None

    def start_station(self, path, port=0):
        from studio.sources.service import serve_local
        httpd = serve_local(str(path), port)
        thread = Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        self.servers.append(httpd)
        self.threads.append(thread)
        return f'http://127.0.0.1:{httpd.server_port}'

    def stop_station(self, origin):
        port = urlsplit(origin).port
        for httpd in list(self.servers):
            if httpd.server_port == port:
                httpd.shutdown()
                httpd.server_close()
                self.servers.remove(httpd)
                break

    def start_grant(self, port=0):
        httpd = serve_grant(str(self.grant_db_path), port)
        thread = Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        self.grant_server = httpd
        self.grant_port = httpd.server_port
        return f'http://127.0.0.1:{self.grant_port}'

    def stop_grant(self):
        if self.grant_server is not None:
            self.grant_server.shutdown()
            self.grant_server.server_close()
            self.grant_server = None

    def restart_grant(self):
        self.stop_grant()
        return self.start_grant(self.grant_port)

    def tearDown(self):
        for httpd in self.servers:
            httpd.shutdown()
            httpd.server_close()
        self.stop_grant()


def register_body(request_id, a_url, a_edition, b_url, b_edition,
                  a_offsets, b_offsets, limit=4):
    return {
        'request_id': request_id,
        'limit': limit,
        'stations': {
            'a': {'url': a_url, 'edition': a_edition, 'offsets': a_offsets},
            'b': {'url': b_url, 'edition': b_edition, 'offsets': b_offsets},
        },
    }


class TestScenarioOne(HeadroomTestCase):
    def test_full_trial_with_lost_replies_and_joint_book(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-a', 2)
        b_edition = seed_station(b, 'mic-b', 5)
        grant = self.start_grant()

        body = register_body('pair-1', a, a_edition, b, b_edition, [-6, 0], [-4])
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual((status, reply), (200, {'pair': 'pair-1', 'request_id': 'pair-1'}))

        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertEqual(status, 200)
        self.assertEqual([(row['offset'], row['value']) for row in a_status['permits']],
                         [(-6, -4), (0, 2)])
        status, b_status = exchange(b, 'GET', f'/headroom/editions/{b_edition}')
        self.assertEqual([(row['offset'], row['value']) for row in b_status['permits']],
                         [(-4, 1)])

        # Adding offset 0 to b is unsafe while a can still pick either menu value.
        status, rejected = post(grant, '/headroom-grants',
                                {'request_id': 'add-1', 'pair': 'pair-1',
                                 'station': 'b', 'offset': 0})
        self.assertEqual(status, 409)
        self.assertEqual(rejected['error'], 'headroom_conflict')
        status, b_status = exchange(b, 'GET', f'/headroom/editions/{b_edition}')
        self.assertEqual([row['offset'] for row in b_status['permits']], [-4])
        status, pending_add = post(grant, '/headroom-grants',
                                   {'request_id': 'add-1', 'pair': 'pair-1',
                                    'station': 'b', 'offset': 0})
        self.assertEqual(status, 409)

        # The plain program entrance cannot bypass the permit on beat 1.
        status, blocked = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'program', 'beat': 1})
        self.assertEqual(status, 409)
        self.assertEqual(blocked['error'], 'headroom_conflict')
        # An unpermitted offset is refused as well.
        status, blocked = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'program',
                                'beat': 1, 'offset': 5})
        self.assertEqual(status, 409)

        # Station a plays while isolated from the grant service and loses the reply.
        self.stop_grant()
        with reply_relay(a, drop_once=('POST', '/outputs')) as relay:
            try:
                exchange(relay, 'POST', '/outputs',
                         {'edition': a_edition, 'output': 'program',
                          'beat': 1, 'offset': -6})
            except RemoteDisconnected:
                pass
            else:
                self.fail('the relay was expected to drop the first output reply')
        grant = self.start_grant(self.grant_port)

        # While station a is down the grant service cannot confirm its first execution.
        add_body = {'request_id': 'add-2', 'pair': 'pair-1', 'station': 'b', 'offset': 0}
        self.stop_station(a)
        status, pending = post(grant, '/headroom-grants', add_body)
        self.assertEqual(status, 202)
        self.assertEqual(pending['state'], 'pending')

        # After contact resumes, the same request id with identical params completes.
        self.start_station(self.a_db, urlsplit(a).port)
        status, added = post(grant, '/headroom-grants', add_body)
        self.assertEqual((status, added), (200, {'pair': 'pair-1', 'request_id': 'add-2'}))
        # No further addition is accepted once the station has played.
        status, late = post(grant, '/headroom-grants',
                            {'request_id': 'add-3', 'pair': 'pair-1',
                             'station': 'a', 'offset': 1})
        self.assertEqual(status, 409)

        # Replay of a's lost output returns the same receipt.
        status, a_first = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'program',
                                'beat': 1, 'offset': -6})
        self.assertEqual(status, 200)
        self.assertEqual((a_first['value'], a_first['take_ids'], a_first['offset'],
                          a_first['permit'], a_first['pair'], a_first['station']),
                         (-4, ['mic-a'], -6, 'pair-1', 'pair-1', 'a'))

        # With only one station played, the joint book is still pending.
        status, pending_book = post(grant, '/books', {'pair': 'pair-1'})
        self.assertEqual((status, pending_book),
                         (202, {'state': 'pending', 'pair': 'pair-1'}))

        # Station b plays while the grant service is offline.
        self.stop_grant()
        status, b_first = post(b, '/outputs',
                               {'edition': b_edition, 'output': 'program',
                                'beat': 1, 'offset': 0})
        self.assertEqual(status, 200)
        self.assertEqual((b_first['value'], b_first['offset'], b_first['permit'],
                          b_first['pair'], b_first['station']),
                         (5, 0, 'add-2', 'pair-1', 'b'))
        grant = self.start_grant(self.grant_port)

        # Choosing another offset on an already played station conflicts.
        status, switched = post(a, '/outputs',
                                {'edition': a_edition, 'output': 'program',
                                 'beat': 1, 'offset': 0})
        self.assertEqual(status, 409)
        status, replayed = post(a, '/outputs',
                                {'edition': a_edition, 'output': 'program',
                                 'beat': 1, 'offset': -6})
        self.assertEqual(replayed, a_first)

        # Both stations complete the joint book.
        status, book = post(grant, '/books', {'pair': 'pair-1'})
        self.assertEqual(status, 200)
        self.assertEqual(book['pair'], 'pair-1')
        self.assertEqual(book['combined'], 1)
        self.assertEqual([row['station'] for row in book['receipts']], ['a', 'b'])
        self.assertEqual([row['receipt'] for row in book['receipts']],
                         [a_first['receipt'], b_first['receipt']])
        self.assertEqual([row['take_ids'] for row in book['receipts']],
                         [['mic-a'], ['mic-b']])
        self.assertEqual([(row['offset'], row['permit']) for row in book['receipts']],
                         [(-6, 'pair-1'), (0, 'add-2')])

        # Replay and readback keep the identical content, even with stations offline.
        book_id = book['book']
        status, replayed_book = post(grant, '/books', {'pair': 'pair-1'})
        self.assertEqual((status, replayed_book), (200, book))
        self.stop_station(a)
        self.stop_station(b)
        status, read_back = exchange(grant, 'GET', f'/books/{book_id}')
        self.assertEqual((status, read_back), (200, book))

        # The station book entrance refuses a controlled edition.
        self.start_station(self.a_db, urlsplit(a).port)
        status, station_book = post(a, '/books', {'edition': a_edition, 'end_beat': 1})
        self.assertEqual(status, 409)

        # Reopening the grant service still serves the signed book.
        self.restart_grant()
        status, reopened = exchange(grant, 'GET', f'/books/{book_id}')
        self.assertEqual((status, reopened), (200, book))


class TestScenarioTwo(HeadroomTestCase):
    def test_concurrent_addition_allows_at_most_one_station(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-a2', 1)
        b_edition = seed_station(b, 'mic-b2', 1)
        grant = self.start_grant()
        body = register_body('pair-2', a, a_edition, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 200)

        barrier = Barrier(2, timeout=15)

        def request_addition(station_name, request_id):
            barrier.wait()
            return post(grant, '/headroom-grants',
                        {'request_id': request_id, 'pair': 'pair-2',
                         'station': station_name, 'offset': 2})

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(
                request_addition, ('a', 'b'), ('add-a-2', 'add-b-2')
            ))
        self.assertEqual(sorted(status for status, _ in outcomes), [200, 409])
        winner = next(body for status, body in outcomes if status == 200)['request_id']
        loser = next(body for status, body in outcomes if status == 409)['error']
        self.assertEqual(loser, 'headroom_conflict')

        # The losing request can be retried under the same id and still fails.
        losing_station = 'b' if winner == 'add-a-2' else 'a'
        status, again = post(grant, '/headroom-grants',
                             {'request_id': 'add-a-2' if winner == 'add-b-2' else 'add-b-2',
                              'pair': 'pair-2', 'station': losing_station, 'offset': 2})
        self.assertEqual(status, 409)

        # Reopening the grant service keeps the stored decision retrievable.
        self.restart_grant()
        status, replay = post(grant, '/headroom-grants',
                              {'request_id': winner, 'pair': 'pair-2',
                               'station': 'a' if winner == 'add-a-2' else 'b',
                               'offset': 2})
        self.assertEqual((status, replay), (200, {'pair': 'pair-2', 'request_id': winner}))

        # The losing station cannot play offset 2, but offset 0 remains playable.
        winner_station = a if winner == 'add-a-2' else b
        winner_edition = a_edition if winner == 'add-a-2' else b_edition
        loser_origin = b if winner == 'add-a-2' else a
        loser_edition = b_edition if winner == 'add-a-2' else a_edition
        status, denied = post(loser_origin, '/outputs',
                              {'edition': loser_edition, 'output': 'program',
                               'beat': 1, 'offset': 2})
        self.assertEqual(status, 409)
        status, safe_receipt = post(loser_origin, '/outputs',
                                    {'edition': loser_edition, 'output': 'program',
                                     'beat': 1, 'offset': 0})
        self.assertEqual(status, 200)
        self.assertEqual(safe_receipt['value'], 1)

        # The winning station can still play its installed offset 2.
        status, win_receipt = post(winner_station, '/outputs',
                                   {'edition': winner_edition, 'output': 'program',
                                    'beat': 1, 'offset': 2})
        self.assertEqual(status, 200)
        self.assertEqual(win_receipt['value'], 3)


class TestScenarioThree(HeadroomTestCase):
    def test_book_waits_for_both_stations_and_tolerates_reopen(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        # Both stations allocate the same edition number in their own databases.
        a_edition = seed_station(a, 'mic-a3', 2)
        b_edition = seed_station(b, 'mic-b3', 2)
        self.assertEqual((a_edition, b_edition), (1, 1))
        grant = self.start_grant()
        post(grant, '/headroom-grants',
             register_body('pair-3', a, a_edition, b, b_edition, [0], [0]))

        status, a_receipt = post(a, '/outputs',
                                 {'edition': a_edition, 'output': 'program',
                                  'beat': 1, 'offset': 0})
        self.assertEqual(status, 200)
        status, pending = post(grant, '/books', {'pair': 'pair-3'})
        self.assertEqual(status, 202)
        status, b_receipt = post(b, '/outputs',
                                 {'edition': b_edition, 'output': 'program',
                                  'beat': 1, 'offset': 0})
        self.assertEqual(status, 200)
        status, book = post(grant, '/books', {'pair': 'pair-3'})
        self.assertEqual(status, 200)
        self.assertEqual(book['combined'], 4)
        self.assertEqual([row['take_ids'] for row in book['receipts']],
                         [['mic-a3'], ['mic-b3']])
        self.assertEqual([row['permit'] for row in book['receipts']],
                         ['pair-3', 'pair-3'])
        snapshot = book
        book_id = book['book']

        self.restart_grant()
        self.stop_station(a)
        self.stop_station(b)
        status, read_back = exchange(grant, 'GET', f'/books/{book_id}')
        self.assertEqual((status, read_back), (200, snapshot))
        status, replay = post(grant, '/books', {'pair': 'pair-3'})
        self.assertEqual((status, replay), (200, snapshot))


class TestValidationAndErrors(HeadroomTestCase):
    def test_field_errors_and_unknown_references(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-ax', 2)
        b_edition = seed_station(b, 'mic-bx', 5)
        grant = self.start_grant()
        good = register_body('pair-x', a, a_edition, b, b_edition, [-6], [-4])

        bad_bodies = [
            {**good, 'limit': -1},
            {**good, 'limit': 4.0},
            {**good, 'limit': True},
            {**good, 'stations': {'a': good['stations']['a']}},
            {**good, 'stations': {
                'a': {**good['stations']['a'], 'url': 'http://localhost:1'},
                'b': good['stations']['b'],
            }},
            {**good, 'stations': {
                'a': {**good['stations']['a'], 'offsets': []},
                'b': good['stations']['b'],
            }},
            {**good, 'stations': {
                'a': {**good['stations']['a'], 'offsets': [1, 1]},
                'b': good['stations']['b'],
            }},
            {**good, 'stations': {
                'a': {**good['stations']['a'], 'offsets': [True]},
                'b': good['stations']['b'],
            }},
            {**good, 'stations': {
                'a': good['stations']['a'],
                'b': {**good['stations']['b'], 'url': a},
            }},
            {'request_id': 'bad-shape'},
            {'request_id': 'add-x', 'pair': 'pair-x', 'station': 'c', 'offset': 0},
            {'request_id': 'add-x', 'pair': 'pair-x', 'station': 'a', 'offset': 1.5},
        ]
        for bad in bad_bodies:
            with self.subTest(bad=bad):
                status, reply = post(grant, '/headroom-grants', bad)
                self.assertEqual(status, 400, bad)
                self.assertEqual(reply['error'], 'invalid_request')

        # Unknown pair and unknown book are 404.
        status, reply = post(grant, '/headroom-grants',
                             {'request_id': 'add-missing', 'pair': 'nope',
                              'station': 'a', 'offset': 0})
        self.assertEqual(status, 404)
        status, reply = exchange(grant, 'GET', '/books/999')
        self.assertEqual(status, 404)
        status, reply = post(grant, '/books', {'pair': 'nope'})
        self.assertEqual(status, 404)

        # An unknown edition reported by a station surfaces as 404.
        body = register_body('pair-missing', a, 999, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 404)

        # Unsafe initial menu is a definite 409 and installs nothing.
        unsafe = register_body('pair-unsafe', a, a_edition, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', unsafe)
        self.assertEqual(status, 409)
        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertFalse(a_status['enrolled'])

        # Same request id with different parameters conflicts.
        status, reply = post(grant, '/headroom-grants', good)
        self.assertEqual(status, 200)
        changed = {**good, 'limit': 3}
        status, reply = post(grant, '/headroom-grants', changed)
        self.assertEqual(status, 409)

        # The same edition cannot be enrolled into a second pair.
        other = register_body('pair-other', a, a_edition, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', other)
        self.assertEqual(status, 409)


class TestPendingRegistrationAndReplay(HeadroomTestCase):
    def test_registration_pending_until_station_returns(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-ap', 1)
        b_edition = seed_station(b, 'mic-bp', 1)
        grant = self.start_grant()
        self.stop_station(b)
        body = register_body('pair-p', a, a_edition, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 202)
        self.assertEqual(reply['state'], 'pending')
        # Nothing was installed on the reachable station.
        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertFalse(a_status['enrolled'])

        self.start_station(self.b_db, urlsplit(b).port)
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 200)
        self.assertEqual(reply, {'pair': 'pair-p', 'request_id': 'pair-p'})

        # Stored decisions survive a grant-service restart without station contact.
        self.stop_station(a)
        self.stop_station(b)
        self.restart_grant()
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 200)
        self.assertEqual(reply, {'pair': 'pair-p', 'request_id': 'pair-p'})

    def test_addition_after_play_uses_only_the_actual_value(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-alv', 2)
        b_edition = seed_station(b, 'mic-blv', 5)
        grant = self.start_grant()
        # a menu {-4, 2}, b menu {1}; offset 0 on b is unsafe while a is unplayed.
        body = register_body('pair-lv', a, a_edition, b, b_edition, [-6, 0], [-4])
        self.assertEqual(post(grant, '/headroom-grants', body)[0], 200)
        unsafe = {'request_id': 'add-lv-1', 'pair': 'pair-lv', 'station': 'b', 'offset': 0}
        self.assertEqual(post(grant, '/headroom-grants', unsafe)[0], 409)

        # a fixes its actual value at -4; now b + 0 gives combined 1, within the limit.
        status, a_first = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'program',
                                'beat': 1, 'offset': -6})
        self.assertEqual(status, 200)
        status, added = post(grant, '/headroom-grants', unsafe)
        self.assertEqual(status, 200)

        # Restart the grant service; the cached observation must not block a further
        # safe addition judged against a's live receipt.
        self.restart_grant()
        add_two = {'request_id': 'add-lv-2', 'pair': 'pair-lv', 'station': 'b', 'offset': -1}
        # b value with offset -1 is clamp(5-1)=4; |-4+4|=0 <= 4.
        status, reply = post(grant, '/headroom-grants', add_two)
        self.assertEqual(status, 200, reply)
        # An unsafe addition against the actual value is still refused:
        # b offset 3 -> 8; |-4+8|=4 is safe, try 4 -> 9, |-4+9|=5 > 4.
        add_bad = {'request_id': 'add-lv-3', 'pair': 'pair-lv', 'station': 'b', 'offset': 4}
        status, reply = post(grant, '/headroom-grants', add_bad)
        self.assertEqual(status, 409)

        # Additions to the station that already played are always refused.
        add_a = {'request_id': 'add-lv-4', 'pair': 'pair-lv', 'station': 'a', 'offset': 1}
        status, reply = post(grant, '/headroom-grants', add_a)
        self.assertEqual(status, 409)

    def test_partial_install_replays_with_the_same_request_id(self):
        from http.client import HTTPException
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Lock
        from urllib.parse import urlsplit as split

        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-aa', 1)
        b_edition = seed_station(b, 'mic-bb', 1)
        grant = self.start_grant()

        # A flaky relay in front of station b drops one install reply after the
        # station has already stored the permit.
        target = split(b)
        guard = Lock()
        armed = ['once']

        class FlakyHandler(BaseHTTPRequestHandler):
            def forward(self):
                length = int(self.headers.get('Content-Length', '0'))
                request_body = self.rfile.read(length) if length else None
                headers = {key: value for key, value in self.headers.items()
                           if key.lower() not in {'host', 'content-length', 'connection'}}
                try:
                    from contextlib import closing
                    from http.client import HTTPConnection
                    with closing(HTTPConnection(target.hostname, target.port, timeout=5)) as peer:
                        peer.request(self.command, self.path, request_body, headers)
                        with peer.getresponse() as reply:
                            status = reply.status
                            data = reply.read()
                except (OSError, HTTPException):
                    self.send_error(502)
                    return
                with guard:
                    drop = armed == ['once'] and self.command == 'POST' \
                        and split(self.path).path == '/headroom/install'
                    if drop:
                        armed[0] = None
                if drop:
                    self.close_connection = True
                    return
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = forward
            do_POST = forward

        relay = ThreadingHTTPServer(('127.0.0.1', 0), FlakyHandler)
        thread = Thread(target=relay.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
        thread.start()
        self.addCleanup(relay.shutdown)
        relay_url = f'http://127.0.0.1:{relay.server_port}'
        flaky_body = register_body('pair-i', a, a_edition, relay_url, b_edition, [0], [0])

        status, reply = post(grant, '/headroom-grants', flaky_body)
        self.assertEqual(status, 202)
        self.assertEqual(reply['state'], 'pending')
        # The permit reached station b even though the reply was lost.
        status, b_status = exchange(b, 'GET', f'/headroom/editions/{b_edition}')
        self.assertTrue(b_status['enrolled'])
        self.assertEqual([row['offset'] for row in b_status['permits']], [0])

        # Replaying with the same id and identical parameters finishes successfully
        # (the one-shot relay now forwards everything).
        status, reply = post(grant, '/headroom-grants', flaky_body)
        self.assertEqual((status, reply), (200, {'pair': 'pair-i', 'request_id': 'pair-i'}))
        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertEqual(a_status['pair'], 'pair-i')

        # Replaying once more returns the stored success without station contact.
        self.stop_station(a)
        self.stop_station(b)
        status, reply = post(grant, '/headroom-grants', flaky_body)
        self.assertEqual((status, reply), (200, {'pair': 'pair-i', 'request_id': 'pair-i'}))

    def test_pending_registration_when_materials_incomplete(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        grant = self.start_grant()
        a_edition = post(a, '/editions', {
            'room': 'room-a', 'host': 'a-mic',
            'program': {'a-mic': 1, 'a-bed': 1}, 'monitor': {},
        })[1]['edition']
        post(a, '/takes', {'edition': a_edition, 'input': 'a-mic', 'beat': 1,
                           'sample': 2, 'take_id': 'mic-only'})
        b_edition = seed_station(b, 'mic-bm', 1)
        body = register_body('pair-m', a, a_edition, b, b_edition, [0], [0], limit=10)
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 202)
        self.assertEqual(reply['state'], 'pending')

        post(a, '/takes', {'edition': a_edition, 'input': 'a-bed', 'beat': 1,
                           'sample': 3, 'take_id': 'bed-1'})
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 200)
        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertEqual(a_status['base_value'], 5)
        self.assertEqual(a_status['permits'][0]['value'], 5)


class TestStationLocalRules(HeadroomTestCase):
    def test_monitor_other_beats_and_clamping_keep_original_behavior(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-al', 8)
        b_edition = seed_station(b, 'mic-bl', 0)
        grant = self.start_grant()
        # Clamping: 8 + 6 -> 10, 0 - 20 -> -10.
        body = register_body('pair-l', a, a_edition, b, b_edition, [6, 2], [-20], limit=20)
        status, _ = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 200)
        status, a_status = exchange(a, 'GET', f'/headroom/editions/{a_edition}')
        self.assertEqual([row['value'] for row in a_status['permits']], [10, 10])
        status, b_status = exchange(b, 'GET', f'/headroom/editions/{b_edition}')
        self.assertEqual(b_status['permits'][0]['value'], -10)

        # Even though both offsets clamp to the same value, the actual choice is retained.
        status, receipt = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'program',
                                'beat': 1, 'offset': 2})
        self.assertEqual(status, 200)
        self.assertEqual((receipt['value'], receipt['offset'], receipt['permit']),
                         (10, 2, 'pair-l'))
        status, other = post(a, '/outputs',
                             {'edition': a_edition, 'output': 'program',
                              'beat': 1, 'offset': 6})
        self.assertEqual(status, 409)
        status, replay = post(a, '/outputs',
                              {'edition': a_edition, 'output': 'program',
                               'beat': 1, 'offset': 2})
        self.assertEqual(replay, receipt)

        # Monitor output and beat 2 program output on an enrolled edition still work.
        post(a, '/takes', {'edition': a_edition, 'input': 'a-mic', 'beat': 2,
                           'sample': -3, 'take_id': 'mic-2'})
        status, monitor = post(a, '/outputs',
                               {'edition': a_edition, 'output': 'monitor', 'beat': 1})
        self.assertEqual((status, monitor['value'], monitor['take_ids']), (200, 0, []))
        status, beat_two = post(a, '/outputs',
                                {'edition': a_edition, 'output': 'program', 'beat': 2})
        self.assertEqual((status, beat_two['value']), (200, -3))
        # Offset is rejected outside beat-1 program output.
        status, bad = post(a, '/outputs',
                           {'edition': a_edition, 'output': 'program',
                            'beat': 2, 'offset': 0})
        self.assertEqual(status, 400)

    def test_enrollment_refused_when_receipt_or_other_pair_exists(self):
        a = self.start_station(self.a_db)
        b = self.start_station(self.b_db)
        a_edition = seed_station(a, 'mic-ar', 1)
        b_edition = seed_station(b, 'mic-br', 1)
        # A pre-existing ordinary beat-1 program receipt cannot become a trial receipt.
        status, ordinary = post(a, '/outputs',
                                {'edition': a_edition, 'output': 'program', 'beat': 1})
        self.assertEqual(status, 200)
        grant = self.start_grant()
        body = register_body('pair-r', a, a_edition, b, b_edition, [0], [0])
        status, reply = post(grant, '/headroom-grants', body)
        self.assertEqual(status, 409)

        status, unknown = exchange(a, 'GET', '/headroom/editions/777')
        self.assertEqual(status, 404)

    def test_station_rejects_install_fields(self):
        a = self.start_station(self.a_db)
        edition = seed_station(a, 'mic-ai', 1)
        for bad in (
            {'pair': 'p', 'station': 'c', 'edition': edition, 'offset': 0, 'permit': 'p'},
            {'pair': 'p', 'station': 'a', 'edition': 0, 'offset': 0, 'permit': 'p'},
            {'pair': 'p', 'station': 'a', 'edition': edition, 'offset': 'x', 'permit': 'p'},
            {'pair': 'p', 'station': 'a', 'edition': edition, 'offset': 0},
        ):
            with self.subTest(bad=bad):
                status, reply = post(a, '/headroom/install', bad)
                self.assertEqual(status, 400)
        status, reply = post(a, '/headroom/install',
                             {'pair': 'p', 'station': 'a', 'edition': 999,
                              'offset': 0, 'permit': 'p'})
        self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main(verbosity=2)
