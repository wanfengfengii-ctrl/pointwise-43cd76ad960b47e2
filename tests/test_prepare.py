from studio.plans.editions import find_edition
from studio.sources.catalog import create_source_schema, ensure_room
from studio.sources.maintenance import SourceRoomConflict, record_input, set_input_availability
from studio.sources.seeds import SAMPLE_ROOM
from tests import BED, MIC, StudioTestCase


class TestPrepare(StudioTestCase):
    def test_seed_preserves_local_change(self):
        with self.database() as db:
            db.execute('BEGIN IMMEDIATE')
            with db:
                create_source_schema(db)
                record_input(db, SAMPLE_ROOM, BED, 'mic')
                set_input_availability(db, SAMPLE_ROOM, BED, False)
                ensure_room(db, 'empty-room')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM sources'), 1)
        self.start()
        self.run_command('init')
        self.restart()
        expected_sources = [
            {'input': BED, 'kind': 'mic', 'available': False},
            {'input': MIC, 'kind': 'mic', 'available': True},
        ]
        with self.subTest(case='n1.missing_source'):
            self.assertEqual(self.get('/rooms/room-a/sources')['sources'], expected_sources)
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM sources'), 2)
        with self.subTest(case='n1.room_lookup'):
            self.assertEqual(self.get('/rooms/empty-room/sources'), {'room': 'empty-room', 'sources': []})
            self.assertEqual(self.get('/rooms/room-z/sources', expected=404)['error'], 'room_not_found')

    def test_disabled_input(self):
        self.start()
        self.run_command('availability', SAMPLE_ROOM, BED, 'disabled')
        self.restart()
        sources = {row['input']: row for row in self.get('/rooms/room-a/sources')['sources']}
        self.assertFalse(sources[BED]['available'])
        draft = self.draft()
        self.assertEqual(self.post('/editions', draft, expected=409)['error'], 'issue_source_conflict')
        self.assertEqual(self.scalar('SELECT COUNT(*) FROM editions'), 0)

        with self.subTest(case='n2.foreign_source'):
            self.run_command('register', 'room-b', 'b-bed', 'backing')
            foreign = self.draft(program={MIC: 1}, monitor={'b-bed': 1})
            self.assertEqual(self.post('/editions', foreign, expected=409)['error'], 'issue_source_conflict')
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM editions'), 0)
            with self.database() as db:
                with self.assertRaises(SourceRoomConflict):
                    record_input(db, 'room-b', BED, 'backing')
                with self.assertRaises(SourceRoomConflict):
                    set_input_availability(db, 'room-b', BED, True)

        with self.subTest(case='n2.reenable'):
            self.run_command('availability', SAMPLE_ROOM, BED, 'enabled')
            self.assertEqual(self.post('/editions', {**draft, 'host': BED}, expected=409)['error'],
                             'issue_source_conflict')
            self.assertEqual(self.post('/editions', self.draft(program={'missing': 1}), expected=409)['error'],
                             'issue_source_conflict')
            self.assertEqual(self.post('/editions', self.draft(program={MIC: True}), expected=400)['error'],
                             'invalid_request')
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM editions'), 0)
            edition = self.post('/editions', draft, expected=201)
            self.assertEqual(edition['admitted'], [BED, MIC])
            self.assertEqual(self.scalar('SELECT COUNT(*) FROM editions'), 1)

    def test_frozen_gain(self):
        self.start()
        original = self.issue(program={MIC: 2, BED: 1}, monitor={MIC: 4, BED: -1})
        replacement = self.issue(program={MIC: 1, BED: 1}, monitor={BED: 3})
        self.assertNotEqual(original['edition'], replacement['edition'])
        with self.subTest(case='n3.monitor_route'):
            self.assertEqual(original['monitor'], {BED: -1})
            self.assertEqual(original['program'], {MIC: 2, BED: 1})
            self.assertEqual(original['admitted'], [BED, MIC])

        self.run_command('availability', SAMPLE_ROOM, BED, 'disabled')
        self.restart()
        with self.subTest(case='n3.snapshot_reload'):
            with self.database() as db:
                old = find_edition(db, original['edition'])
                new = find_edition(db, replacement['edition'])
                self.assertEqual(old.to_payload(), original)
                self.assertEqual(new.to_payload(), replacement)
                self.assertEqual(dict(old.route.program)[MIC], 2)
                self.assertEqual(dict(new.route.program)[MIC], 1)
            for edition, prefix, expected in ((original, 'old', 9), (replacement, 'new', 0)):
                edition_id = edition['edition']
                self.take(edition_id, MIC, 1, 9, f'{prefix}-mic')
                self.take(edition_id, BED, 1, -9, f'{prefix}-bed')
                receipt = self.play(edition_id, 'program', 1)
                self.assertEqual(receipt['value'], expected)
                self.assertEqual(receipt['take_ids'], [f'{prefix}-bed', f'{prefix}-mic'])
