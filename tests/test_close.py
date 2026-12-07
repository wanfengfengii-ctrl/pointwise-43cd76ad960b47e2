from tests import BED, MIC, StudioTestCase, report_scenario


class TestClose(StudioTestCase):
    def _program_beat(self, edition, beat, mic_sample, bed_sample):
        self.take(edition, MIC, beat, mic_sample, f'mic-{beat}')
        self.take(edition, BED, beat, bed_sample, f'bed-{beat}')
        return self.play(edition, 'program', beat)

    def test_missing_middle(self):
        self.start()
        edition = self.issue()['edition']
        beat_one = self._program_beat(edition, 1, 1, 2)
        beat_three = self._program_beat(edition, 3, -2, 4)
        pending = self.seal(edition, 3, expected=202)
        self.assertEqual(pending, {'state': 'pending', 'edition': edition, 'end_beat': 3, 'missing_beat': 2})
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 0)
        with self.subTest(case='n7.monitor_only'):
            self.take(edition, BED, 2, 5, 'bed-2')
            monitor = self.play(edition, 'monitor', 2)
            self.assertEqual((monitor['value'], monitor['take_ids']), (5, ['bed-2']))
            self.assertEqual(self.seal(edition, 3, expected=202), pending)
            self.assertEqual(self.seal(edition, 2**63, expected=202)['missing_beat'], 2)
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 0)
        with self.subTest(case='n7.invalid_end'):
            for value in (0, True, 3.0, None):
                self.assertEqual(self.seal(edition, value, expected=400)['error'], 'invalid_request')
            self.assertEqual(self.seal(2**70, 3, expected=404)['error'], 'edition_not_found')
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 0)

        self.take(edition, MIC, 2, 0, 'mic-2')
        beat_two = self.play(edition, 'program', 2)
        signed = self.seal(edition, 3)
        self.assertEqual(signed['coverage'], [1, 2, 3])
        self.assertEqual(signed['receipts'], [beat_one, beat_two, beat_three])
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 1)
        self.restart()
        self.assertEqual(self.seal(edition, 3), signed)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 1)

    def test_reopen_book(self):
        self.start()
        sources = self.get('/rooms/room-a/sources')['sources']
        self.assertEqual([row['input'] for row in sources if row['available']], [BED, MIC])
        edition = self.issue()['edition']
        self.take(edition, BED, 2, 5, 'bed-2')
        self.take(edition, MIC, 1, 8, 'mic-1')
        missing_input = self.play(edition, 'program', 1, expected=202)['missing_inputs']
        self.assertEqual(missing_input, [BED])
        self.take(edition, BED, 1, 6, 'bed-1')
        first = self.play(edition, 'program', 1)
        monitor = self.play(edition, 'monitor', 1)
        third = self._program_beat(edition, 3, -4, 1)
        self.assertEqual(self.play(edition, 'monitor', 2)['value'], 5)
        missing_beat = self.seal(edition, 3, expected=202)['missing_beat']
        self.assertEqual(missing_beat, 2)
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 0)
        self.take(edition, MIC, 2, 0, 'mic-2')
        second = self.play(edition, 'program', 2)
        signed = self.seal(edition, 3)
        self.assertEqual(signed['receipts'], [first, second, third])

        with self.subTest(case='n8.changed_end'):
            conflict = self.seal(edition, 4, expected=409)
            self.assertEqual(conflict['error'], 'end_beat_conflict')
        with self.subTest(case='n8.frozen_range'):
            later = self._program_beat(edition, 4, 1, 1)
            self.assertEqual((later['beat'], later['value']), (4, 2))
            self.restart()
            retrieved = self.get(f"/books/{signed['book']}")
            self.assertEqual(retrieved, signed)
            self.assertEqual(self.seal(edition, 3), signed)
            self.assertEqual(self.play(edition, 'program', 4), later)
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM books'), 1)
        with self.subTest(case='n8.unknown_book'):
            self.assertEqual(self.get('/books/9999', expected=404)['error'], 'book_not_found')

        expected = {'missing_inputs': [BED], 'monitor': 6, 'missing_beat': 2, 'program_values': [10, 5, -3]}
        actual = {
            'missing_inputs': missing_input,
            'monitor': monitor['value'],
            'missing_beat': missing_beat,
            'program_values': [row['value'] for row in (first, second, third)],
        }
        downstream_expected = {
            'coverage': [1, 2, 3], 'values': [10, 5, -3],
            'take_ids': [['bed-1', 'mic-1'], ['bed-2', 'mic-2'], ['bed-3', 'mic-3']],
            'same_book': True,
        }
        downstream_actual = {
            'coverage': retrieved['coverage'],
            'values': [row['value'] for row in retrieved['receipts']],
            'take_ids': [row['take_ids'] for row in retrieved['receipts']],
            'same_book': retrieved['book'] == signed['book'],
        }
        self.assertEqual(actual, expected)
        self.assertEqual(downstream_actual, downstream_expected)
        report_scenario(
            'n8', {'end_beat': 3, 'mic_samples': [8, 0, -4], 'bed_samples': [6, 5, 1],
                   'gains': [1, 1], 'bed_2_arrives_first': True},
            expected, actual, downstream_expected, downstream_actual,
            ['studio/capture/evidence.py', 'studio/output/mixing.py', 'studio/output/receipts.py',
             'studio/close/coverage.py', 'studio/close/seal.py', 'studio/close/book.py',
             'studio/close/readback.py'],
            'Hand sums 14, 5 and -3 become 10, 5 and -3. Program beat 2 first lacks its mic. '
            'The monitor at beat 1 uses bed-1 alone. The book keeps the three program receipts in beat order.',
        )
