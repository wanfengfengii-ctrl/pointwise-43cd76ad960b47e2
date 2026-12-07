from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from studio.output.receipts import find_receipt
from tests import BED, MIC, StudioTestCase, report_scenario


class TestRehearsal(StudioTestCase):
    def test_program_and_monitor(self):
        self.start()
        edition = self.issue()['edition']
        self.take(edition, MIC, 1, 8, 'mic-1')
        self.take(edition, BED, 1, 6, 'bed-1')
        program = self.play(edition, 'program', 1)
        monitor = self.play(edition, 'monitor', 1)
        actual = {'program': program['value'], 'monitor': monitor['value']}
        expected = {'program': 10, 'monitor': 6}
        sources = {'program': program['take_ids'], 'monitor': monitor['take_ids']}
        expected_sources = {'program': ['bed-1', 'mic-1'], 'monitor': ['bed-1']}
        self.assertEqual(actual, expected)
        self.assertEqual(sources, expected_sources)
        self.assertNotEqual(program['receipt'], monitor['receipt'])
        self.assertEqual(self.play(edition, 'program', 1), program)
        self.assertEqual(self.play(edition, 'monitor', 1), monitor)
        report_scenario(
            'n4', {'beat': 1, 'samples': {MIC: 8, BED: 6}, 'gains': {MIC: 1, BED: 1}},
            expected, actual, expected_sources, sources,
            ['studio/plans/routing.py', 'studio/capture/evidence.py', 'studio/output/mixing.py',
             'studio/output/play.py', 'studio/output/receipts.py'],
            '8 plus 6 gives 14, limited to 10. The monitor consumes only the bed at 6.',
        )

        with self.subTest(case='n4.monitor_first'):
            self.take(edition, MIC, 2, 8, 'mic-2')
            self.take(edition, BED, 2, 6, 'bed-2')
            first_monitor = self.play(edition, 'monitor', 2)
            first_program = self.play(edition, 'program', 2)
            self.assertEqual((first_monitor['value'], first_monitor['take_ids']), (6, ['bed-2']))
            self.assertEqual((first_program['value'], first_program['take_ids']), (10, ['bed-2', 'mic-2']))
            self.assertEqual(self.play(edition, 'monitor', 2), first_monitor)
            self.assertEqual(self.play(edition, 'program', 2), first_program)

        with self.subTest(case='n4.empty_monitor'):
            empty = self.issue(monitor={MIC: -5})['edition']
            empty_monitor = self.play(empty, 'monitor', 1)
            self.assertEqual((empty_monitor['value'], empty_monitor['take_ids']), (0, []))
            self.take(empty, MIC, 1, 2, 'empty-mic')
            self.take(empty, BED, 1, 3, 'empty-bed')
            self.assertEqual(self.play(empty, 'program', 1)['value'], 5)

        with self.subTest(case='n4.offsetting_gains'):
            offset = self.issue(program={MIC: 2, BED: 1})['edition']
            self.take(offset, MIC, 1, 9, 'offset-mic')
            self.take(offset, BED, 1, -9, 'offset-bed')
            value = self.play(offset, 'program', 1)
            self.assertEqual((value['value'], value['take_ids']), (9, ['offset-bed', 'offset-mic']))

        with self.subTest(case='n4.integer_precision'):
            large = 9223372036854775808
            self.take(edition, MIC, large, large, 'wide-mic')
            self.take(edition, BED, large, -9223372036854775807, 'wide-bed')
            value = self.play(edition, 'program', large)
            self.assertEqual((value['beat'], value['value'], value['take_ids']),
                             (large, 1, ['wide-bed', 'wide-mic']))
            wide_gain = self.issue(program={MIC: large, BED: large - 1})['edition']
            self.take(wide_gain, MIC, 1, 1, 'wide-gain-mic')
            self.take(wide_gain, BED, 1, -1, 'wide-gain-bed')
            self.assertEqual(self.play(wide_gain, 'program', 1)['value'], 1)

        with self.subTest(case='n4.zero_gain'):
            zero_gain = self.issue(program={MIC: 1, BED: 0})['edition']
            self.take(zero_gain, MIC, 1, 4, 'zero-gain-mic')
            pending = self.play(zero_gain, 'program', 1, expected=202)
            self.assertEqual(pending['missing_inputs'], [BED])
            self.take(zero_gain, BED, 1, 0, 'zero-gain-bed')
            value = self.play(zero_gain, 'program', 1)
            self.assertEqual((value['value'], value['take_ids']), (4, ['zero-gain-bed', 'zero-gain-mic']))

        with self.subTest(case='n4.receipt_retry'):
            concurrent = self.issue()['edition']
            self.take(concurrent, MIC, 1, 2, 'concurrent-mic')
            self.take(concurrent, BED, 1, 3, 'concurrent-bed')
            barrier = Barrier(4, timeout=10)

            def submit_program(_):
                barrier.wait()
                return self.play(concurrent, 'program', 1)

            with ThreadPoolExecutor(max_workers=4) as pool:
                receipts = list(pool.map(submit_program, range(4)))
            self.assertEqual(receipts, [receipts[0]] * 4)
            self.assertEqual((receipts[0]['value'], receipts[0]['take_ids']),
                             (5, ['concurrent-bed', 'concurrent-mic']))
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM output_receipts WHERE edition = ?',
                                         (concurrent,)), 1)
            self.restart()
            self.assertEqual(self.play(concurrent, 'program', 1), receipts[0])

        with self.subTest(case='n4.bad_play'):
            count = self.scalar('SELECT COUNT(*) FROM output_receipts')
            self.assertEqual(self.play(2**70, 'program', 1, expected=404)['error'], 'edition_not_found')
            self.assertEqual(self.play(edition, 'preview', 1, expected=400)['error'], 'invalid_output_type')
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM output_receipts'), count)

    def test_changed_take(self):
        self.start()
        edition = self.issue()['edition']
        other = self.issue()['edition']
        self.take(edition, BED, 2, 6, 'early-bed-2')
        original = self.take(edition, MIC, 1, 0, 'first-mic')
        self.assertEqual(self.take(edition, MIC, 1, 2, 'first-mic', expected=409)['error'], 'take_conflict')
        with self.subTest(case='n5.idempotent_zero'):
            self.assertEqual(self.take(edition, MIC, 1, 0, 'first-mic'), original)
            self.assertEqual(original['sample'], 0)
        with self.subTest(case='n5.slot_conflict'):
            self.assertEqual(self.take(edition, MIC, 1, 0, 'another-mic', expected=409)['error'],
                             'take_conflict')
        with self.subTest(case='n5.cross_edition'):
            self.run_command('register', 'room-a', 'a-unrouted', 'backing')
            for request in (
                (other, MIC, 1, 0, 'first-mic'),
                (other, 'a-unrouted', 1, 0, 'unrouted'),
                (2**70, MIC, 1, 0, 'unknown-edition'),
            ):
                self.assertEqual(self.take(*request, expected=409)['error'], 'take_conflict')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM takes'), 2)
        self.assertEqual(self.play(edition, 'program', 1, expected=202)['missing_inputs'], [BED])
        self.take(edition, BED, 1, 2, 'first-bed')
        receipt = self.play(edition, 'program', 1)
        self.assertEqual((receipt['value'], receipt['take_ids']), (2, ['first-bed', 'first-mic']))

        for index, wrong in enumerate(({'beat': 0}, {'sample': True}, {'sample': 2.5}, {'sample': None})):
            with self.subTest(case='n5.malformed', fields=wrong):
                valid = self.take_body(edition, MIC, 10 + index, 7, f'valid-{index}')
                before = self.scalar('SELECT COUNT(*) FROM takes')
                error = self.post('/takes', {**valid, **wrong}, expected=400)
                self.assertEqual(error['error'], 'invalid_request')
                self.assertEqual(self.scalar('SELECT COUNT(*) FROM takes'), before)
                self.assertEqual(self.post('/takes', valid), valid)

    def test_late_source(self):
        self.start()
        edition = self.issue()['edition']
        other = self.issue()['edition']
        self.take(edition, BED, 2, 9, 'early-bed')
        self.take(edition, MIC, 1, 3, 'beat-1-mic')
        first = self.play(edition, 'program', 1, expected=202)
        self.assertEqual(first, {
            'state': 'pending', 'edition': edition, 'output': 'program', 'beat': 1,
            'missing_inputs': [BED],
        })
        with self.subTest(case='n6.edition_isolation'):
            self.take(other, BED, 1, 10, 'other-edition-bed')
            self.assertEqual(self.play(edition, 'program', 1, expected=202), first)
            with self.database() as db:
                self.assertIsNone(find_receipt(db, edition, 'program', 1))
        self.take(edition, BED, 1, 2, 'beat-1-bed')
        result = self.play(edition, 'program', 1)
        self.assertEqual((result['beat'], result['value'], result['take_ids']),
                         (1, 5, ['beat-1-bed', 'beat-1-mic']))

        with self.subTest(case='n6.per_output_readiness'):
            monitor = self.play(edition, 'monitor', 2)
            self.assertEqual((monitor['value'], monitor['take_ids']), (9, ['early-bed']))
            self.assertEqual(self.play(edition, 'program', 2, expected=202)['missing_inputs'], [MIC])
            with self.database() as db:
                self.assertIsNone(find_receipt(db, edition, 'program', 2))
            self.take(edition, MIC, 2, -4, 'beat-2-mic')
            program = self.play(edition, 'program', 2)
            self.assertEqual((program['value'], program['take_ids']), (5, ['early-bed', 'beat-2-mic']))
            self.assertEqual(self.play(edition, 'monitor', 2), monitor)
