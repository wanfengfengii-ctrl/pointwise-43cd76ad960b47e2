"""Reusable loopback fixture for the rehearsal workflow regressions."""

from contextlib import closing, contextmanager
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from studio.sources.seeds import SAMPLE_ROOM
from studio.sources.service import main, open_database, serve_local


MIC = 'a-mic'
BED = 'a-bed'


class StudioTestCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(prefix='studio-test-')
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / 'studio.sqlite3'
        self.server = None
        self.thread = None
        self.addCleanup(self.stop)

    def start(self):
        self.server = serve_local(self.db_path, port=0)
        self.thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.02})
        self.thread.start()

    def stop(self):
        if self.server is None:
            return
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive())
        self.server = None
        self.thread = None

    def restart(self):
        self.stop()
        self.start()

    @contextmanager
    def database(self):
        with closing(open_database(self.db_path)) as db:
            yield db

    def run_command(self, *args):
        self.assertEqual(main(['--db', str(self.db_path), *args]), 0)

    def request(self, method, path, body=None, *, expected=200):
        host, port = self.server.server_address
        with closing(HTTPConnection(host, port, timeout=10)) as client:
            if body is None:
                client.request(method, path)
            else:
                client.request(
                    method, path, json.dumps(body).encode('utf-8'),
                    {'Content-Type': 'application/json'},
                )
            with client.getresponse() as response:
                status = response.status
                self.assertEqual(response.getheader('Content-Type'), 'application/json; charset=utf-8')
                data = json.loads(response.read())
        self.assertEqual(status, expected, data)
        return data

    def get(self, path, *, expected=200):
        return self.request('GET', path, expected=expected)

    def post(self, path, body, *, expected=200):
        return self.request('POST', path, body, expected=expected)

    @staticmethod
    def draft(*, program=None, monitor=None):
        return {
            'room': SAMPLE_ROOM,
            'host': MIC,
            'program': {MIC: 1, BED: 1} if program is None else program,
            'monitor': {MIC: 1, BED: 1} if monitor is None else monitor,
        }

    def issue(self, *, program=None, monitor=None):
        return self.post('/editions', self.draft(program=program, monitor=monitor), expected=201)

    @staticmethod
    def take_body(edition, input_id, beat, sample, take_id):
        return {'edition': edition, 'input': input_id, 'beat': beat, 'sample': sample, 'take_id': take_id}

    def take(self, edition, input_id, beat, sample, take_id, *, expected=200):
        body = self.take_body(edition, input_id, beat, sample, take_id)
        return self.post('/takes', body, expected=expected)

    def play(self, edition, output, beat, *, expected=200):
        return self.post('/outputs', {'edition': edition, 'output': output, 'beat': beat}, expected=expected)

    def seal(self, edition, end_beat, *, expected=200):
        return self.post('/books', {'edition': edition, 'end_beat': end_beat}, expected=expected)

    def scalar(self, sql, parameters=()):
        with self.database() as db:
            return db.execute(sql, parameters).fetchone()[0]


def report_scenario(case_id, inputs, expected, actual, downstream_expected, downstream_actual,
                    code_paths, oracle):
    observed = {
        'case_id': case_id,
        'input': inputs,
        'expected': expected,
        'actual': actual,
        'downstream_expected': downstream_expected,
        'downstream_actual': downstream_actual,
        'code_paths': code_paths,
        'oracle': oracle,
    }
    print('POINTWISE_SCENARIO ' + json.dumps(observed, ensure_ascii=False, sort_keys=True), flush=True)
