"""Verify historical source coverage and conservative market matching."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

from openpyxl import Workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build_data as build
sys.path.insert(0, str(ROOT / "snapshot_app"))
import nfl_snapshot_app as collector


class SourceHistoryTests(unittest.TestCase):
    def test_all_historical_observations_preserved(self):
        data = json.loads((ROOT / 'docs/data/data.json').read_text())
        by_id = {m['id']: m for m in data['markets']}
        for i, (_, sid, path) in enumerate(build.snapshot_files()):
            self.assertEqual(data['snapshots'][i]['id'], sid)
            poly = build.read_snapshot(path)
            for mid, row in poly.items():
                self.assertEqual(by_id[mid]['prices']['polymarket'][i], row['price'])
            raw = build.read_sheet(path, 'Kalshi series')
            expected = sorted(round(r['midpoint'] * 100, 1) for r in raw
                              if r['data_status'] == 'ok' and r['midpoint'] is not None)
            actual = sorted(m['prices']['kalshi'][i] for m in data['markets']
                            if m['prices']['kalshi'][i] is not None)
            self.assertEqual(actual, expected, sid)

    def test_matching_and_missing_midpoint(self):
        series = build.SERIES_ORDER[0]
        meta = {'series': series, 'name': 'Los Angeles Chargers', 'question': 'Win?', 'price': 0}
        row = {'event_ticker': 'KXSB-27', 'outcome': 'Los Angeles C', 'ticker': 'KXSB-27-LAC',
               'market_title': 'Win?', 'data_status': 'ok', 'midpoint': 0}
        lookup = {(series, build.name_key(meta['name'])): ('123', meta)}
        with patch.object(build, 'read_sheet', return_value=[row]):
            merged = build.merge_kalshi('', {'123': meta}, lookup, {'Los Angeles Chargers', 'Los Angeles Rams'})
            self.assertEqual(merged['123']['kalshi'], 0)
            row['midpoint'] = None
            self.assertIsNone(build.merge_kalshi('', {}, lookup, {'Los Angeles Chargers'})['123']['kalshi'])
            row['event_ticker'] = 'KXSB-28'
            with self.assertRaises(ValueError):
                build.merge_kalshi('', {}, lookup, set())

    def test_missing_kalshi_is_rejected(self):
        with patch.object(build, 'read_sheet', return_value=[]):
            with self.assertRaisesRegex(ValueError, 'Missing or empty Kalshi'):
                build.merge_kalshi('snapshot.xlsx', {}, {}, set())

    def test_collector_includes_every_mapped_category(self):
        self.assertEqual({event.rsplit('-', 1)[0] for event in build.KALSHI_EVENTS},
                         set(collector.KALSHI_SERIES))

    def test_all_categories_have_both_sources_in_every_snapshot(self):
        data = json.loads((ROOT / 'docs/data/data.json').read_text())
        self.assertEqual(set(build.KALSHI_EVENTS.values()), set(build.SERIES_ORDER))
        for i, snapshot in enumerate(data['snapshots']):
            rows = {m['id']: {'series': m['series'], **{source: m['prices'][source][i]
                    for source in ('kalshi', 'polymarket')}} for m in data['markets']}
            build.validate_coverage(rows, snapshot['id'])

    def test_coverage_rejects_partial_division_and_missing_award(self):
        rows = {}
        for i, series in enumerate(build.SERIES_ORDER):
            count = 4 if 4 <= i < 12 else 16 if i in (1, 2) else 32 if i < 4 else 1
            for j in range(count):
                rows[f'{i}:{j}'] = {'series': series, 'kalshi': 0, 'polymarket': 0}
        build.validate_coverage(rows, 'test')
        rows['4:0']['kalshi'] = None
        with self.assertRaisesRegex(ValueError, 'kalshi.*AFC East'):
            build.validate_coverage(rows, 'test')
        rows['4:0']['kalshi'] = 0
        rows['12:0']['polymarket'] = None
        with self.assertRaisesRegex(ValueError, 'polymarket.*MVP'):
            build.validate_coverage(rows, 'test')

    def test_team_other_does_not_count_as_a_team(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = build.SHEET
        sheet.append(['Title'])
        sheet.append(['Created'])
        sheet.append(['market_id', 'event_title', 'outcome', 'market_question', 'price', 'data_status'])
        division = 'Pro Football: NFC West Champion'
        sheet.append(['1', division, 'Other', 'Another team?', 0, 'ok'])
        sheet.append(['2', division, 'Seattle Seahawks', 'Seattle?', 0, 'ok'])
        sheet.append(['3', 'Pro Football: 2026 MVP Winner', 'Other', 'Another player?', 0.01, 'ok'])

        with patch.object(build, 'load_workbook', return_value=workbook):
            self.assertEqual(set(build.read_snapshot('snapshot.xlsx')), {'2', '3'})

    def test_aliases(self):
        for a, b in [('Pat Surtain', 'Patrick Surtain II'), ('Kenneth Walker', 'Kenneth Walker III'),
                     ('C.J. Stroud', 'CJ Stroud'), ('Jaxson Smith-Njigba', 'Jaxon Smith-Njigba')]:
            self.assertEqual(build.name_key(a), build.name_key(b))
        self.assertNotEqual(build.name_key('Josh Allen'), build.name_key('Josh Hines-Allen'))

    def test_completed_weeks_reject_obsolete_partials(self):
        partial = {'id': '2026-11-09_1239', 'label': 'Mid Week 9', 'partial': True}
        for week in (9, 10):
            final = {'id': 'final', 'label': f'Post Week {week}', 'partial': False}
            with self.subTest(completed_week=week):
                with self.assertRaisesRegex(ValueError, 'Mid Week 9 is obsolete'):
                    build.validate_partial_snapshots([partial, final])

    def test_current_week_partial_is_allowed(self):
        build.validate_partial_snapshots([
            {'id': 'final', 'label': 'Post Week 9', 'partial': False},
            {'id': 'partial', 'label': 'Mid Week 10', 'partial': True},
        ])
        build.validate_partial_snapshots([])

    def test_settled_polymarket_price_requires_historical_metadata(self):
        market = {'closed': True, 'umaResolutionStatus': 'resolved',
                  'closedTime': '2026-11-22T23:00:00Z', 'updatedAt': '2026-11-23T00:00:00Z',
                  'outcomes': '["No", "Yes"]', 'outcomePrices': '["1", "0"]'}
        target = int(collector.parse_snapshot_time('2026-11-30T11:00').timestamp())
        self.assertEqual(collector.resolved_polymarket_point(market, target),
                         {'t': 1795392000, 'p': 0})
        before_resolution = int(collector.parse_snapshot_time('2026-11-22T17:00').timestamp())
        self.assertIsNone(collector.resolved_polymarket_point(market, before_resolution))
        for override in ({'updatedAt': '2026-12-01T00:00:00Z'}, {'updatedAt': None},
                         {'umaResolutionStatus': 'proposed'}, {'closed': False},
                         {'outcomePrices': '["0.5", "0.5"]'}):
            with self.subTest(override=override):
                self.assertIsNone(collector.resolved_polymarket_point({**market, **override}, target))

    def test_polymarket_history_uses_latest_observation_at_snapshot_time(self):
        target = 1797314400
        points = [
            {'timestamp': target - 17, 'price': 0.975},
            {'timestamp': target + 1, 'price': 0.98},
        ]
        with patch.object(collector, 'request_json', return_value={'data': points}) as request:
            self.assertEqual(collector.fetch_polymarket_history('123', target),
                             ('123', {'t': target - 17, 'p': 0.975}, None))
            request.assert_called_once_with('https://data-api.polymarket.com/v2/prices-history',
                                            {'token_id': '123', 'as_of': target}, attempts=4)
            request.return_value = {'data': [{'timestamp': target - 7 * 86400 - 1, 'price': 0.5}]}
            self.assertEqual(collector.fetch_polymarket_history('123', target), ('123', None, None))

    def test_collector_uses_settlement_after_history_stops(self):
        market = {'id': 'settled-market', '_yes_token': 'settled-token',
                  '_event_slug': 'pro-football-afc-east-champion',
                  '_event_title': 'Pro Football: AFC East Champion',
                  'groupItemTitle': 'Miami Dolphins', 'closed': True,
                  'umaResolutionStatus': 'resolved', 'closedTime': '2026-11-22T23:00:00Z',
                  'updatedAt': '2026-11-23T00:00:00Z',
                  'outcomes': '["Yes", "No"]', 'outcomePrices': '["0", "1"]'}
        with patch.object(collector, 'POLYMARKET_EVENTS', ['pro-football-afc-east-champion']), \
                patch.object(collector, 'fetch_polymarket_event', return_value=[market]), \
                patch.object(collector, 'fetch_polymarket_history', return_value=('settled-token', None, None)):
            rows = collector.collect_polymarket(collector.parse_snapshot_time('2026-11-30T11:00'))
        self.assertEqual(len(rows), 1)
        row = dict(zip(collector.POLYMARKET_COLUMNS, rows[0]))
        self.assertEqual(row['data_status'], 'ok')
        self.assertEqual(row['price'], 0)
        self.assertEqual(row['observed_at_utc'], '2026-11-23T00:00:00Z')

    def test_kalshi_settlement_requires_final_result_and_historical_metadata(self):
        market = {'status': 'finalized', 'result': 'no', 'settlement_value_dollars': '0.0000',
                  'settlement_ts': '2026-12-07T21:21:44Z', 'updated_time': '2026-12-07T21:21:45Z'}
        target = int(collector.parse_snapshot_time('2026-12-08T01:00').timestamp())
        point = collector.resolved_kalshi_point(market, target)
        self.assertEqual(point['p'], 0)
        self.assertLess(point['t'], target)
        for override in ({'status': 'closed'}, {'result': ''}, {'settlement_value_dollars': '1'},
                         {'settlement_ts': None}, {'updated_time': None},
                         {'updated_time': '2026-12-09T00:00:00Z'}):
            with self.subTest(override=override):
                self.assertIsNone(collector.resolved_kalshi_point({**market, **override}, target))
        self.assertIsNone(collector.resolved_kalshi_point(
            market, int(collector.parse_snapshot_time('2026-12-03T20:00').timestamp())))
        self.assertEqual(collector.resolved_kalshi_point(
            {**market, 'result': 'yes', 'settlement_value_dollars': '1.0000'}, target)['p'], 1)

    def test_kalshi_collector_retains_settled_current_season_only(self):
        market = {'ticker': 'KXSB-27-MIA', 'event_ticker': 'KXSB-27', 'status': 'finalized',
                  'result': 'no', 'settlement_value_dollars': '0.0000', 'yes_sub_title': 'Miami',
                  'open_time': '2026-07-01T00:00:00Z', 'close_time': '2026-12-07T21:13:00Z',
                  'settlement_ts': '2026-12-07T21:21:44Z', 'updated_time': '2026-12-07T21:21:45Z'}
        previous_season = {**market, 'ticker': 'KXSB-26-MIA', 'event_ticker': 'KXSB-26'}
        def response(url, query=None):
            if '/series/' in url:
                return {'series': {'title': 'Super Bowl'}}
            self.assertTrue(url.endswith('/markets'))
            return {'markets': [market, previous_season]}
        with patch.object(collector, 'KALSHI_SERIES', ['KXSB']), \
                patch.object(collector, 'request_json', side_effect=response):
            rows = collector.collect_kalshi(collector.parse_snapshot_time('2026-12-08T01:00'))
        self.assertEqual(len(rows), 1)
        row = dict(zip(collector.KALSHI_COLUMNS, rows[0]))
        self.assertEqual(row['ticker'], 'KXSB-27-MIA')
        self.assertEqual(row['data_status'], 'ok')
        self.assertEqual(row['midpoint'], 0)
        self.assertIsNone(row['yes_bid'])
        self.assertIsNone(row['yes_ask'])


if __name__ == '__main__':
    unittest.main()
