"""Offline tests of deterministic journey dispatch with fake DB/AWS dependencies."""
from __future__ import annotations
import contextlib
from datetime import date
import importlib
import sys
import types
import unittest
from pathlib import Path

ROOT = str(Path(__file__).resolve().parents[1])
sys.path.insert(0, ROOT)

from journey_intents import classify_geographic_request, format_cluster_answer


class ClassificationTest(unittest.TestCase):
    def test_common_requests_are_caught(self):
        cases = [
            'What was the most taken trip?',
            'Which trip was most taken?',
            'Show top 10 most popular journeys',
            'Find 5 most used routes from 2026-11-01 to 2026-11-30',
            'Cluster stops within 250 meters and show the most popular journey',
            'Show origin to destination clusters on the map',
        ]
        for q in cases:
            with self.subTest(q=q):
                req = classify_geographic_request(q)
                self.assertIsNotNone(req)
                self.assertEqual(req.mode, 'journeys')

    def test_shuttle_requests_are_caught(self):
        req = classify_geographic_request('Where should I order a 20-seat shuttle?')
        self.assertEqual(req.mode, 'shuttles')
        self.assertEqual(req.capacity, 20)

    def test_ambiguous_queries_stay_with_model(self):
        self.assertIsNone(classify_geographic_request('Show last 10 rides'))
        self.assertIsNone(classify_geographic_request('Which trip has highest id?'))
        self.assertIsNone(classify_geographic_request('What was most popular in the morning?'))

    def test_radius_and_dates(self):
        req = classify_geographic_request('Show top 5 trips from 2026-11-01 to 2026-11-30 within 150 meters')
        self.assertEqual(req.radius_m, 150)
        self.assertEqual(req.top_n, 5)
        self.assertEqual(req.date_from, '2026-11-01')
        self.assertEqual(req.date_to, '2026-11-30')


def fixture_report():
    return {'radius_m': 250,
            'source_sql': 'SELECT COUNT(*) FROM "Ride" GROUP BY origin_cell, destination_cell',
            'source_params': [],
            'summary': {'total_rides': 190, 'first_date': '2026-11-01', 'last_date': '2026-11-14'},
            'routes': [
                {'rank': 1, 'origin_cluster': 'C1', 'destination_cluster': 'C2',
                 'origin_name': 'Tel Aviv Central', 'destination_name': 'Ramat Gan Central',
                 'rides': 120, 'share_of_all_rides_percent': 63.16,
                 'origin_latitude': 32.08, 'origin_longitude': 34.78,
                 'destination_latitude': 32.07, 'destination_longitude': 34.82,
                 'busiest_hour': 8,
                 'peak_window': '08:00-09:00',
                 'average_weekday_peak_riders_per_hour': 8,
                 'suggested_departures_per_peak_hour': 1,
                 'shuttle_capacity': 20},
            ]}


class GeographicBypassTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.calls = []
        cls.agent_calls = []
        db = types.ModuleType('db')
        class Error(Exception): pass
        db.DatabaseConfigurationError = Error
        class Conn:
            def execute(self, *_):
                class Cursor:
                    def fetchall(self): return []
                return Cursor()
        @contextlib.contextmanager
        def connect_readonly(): yield Conn()
        db.connect_readonly = connect_readonly
        db.healthcheck = lambda: None
        sys.modules['db'] = db
        geo = types.ModuleType('geo_insights')
        def calculate(**kwargs):
            cls.calls.append(('journeys', kwargs))
            return fixture_report()
        def shuttles(**kwargs):
            cls.calls.append(('shuttles', kwargs))
            return fixture_report()
        geo.analyze_cluster_trips = calculate
        geo.recommend_shuttle_routes = shuttles
        sys.modules['geo_insights'] = geo
        pg = types.ModuleType('psycopg')
        pg.Error = Exception
        sys.modules['psycopg'] = pg
        strands = types.ModuleType('strands')
        strands.tool = lambda fn: fn
        class FakeAgent:
            def __init__(self, **kwargs): pass
            def __call__(self, prompt):
                cls.agent_calls.append(prompt)
        strands.Agent = FakeAgent
        sys.modules['strands'] = strands
        models = types.ModuleType('strands.models')
        models.BedrockModel = lambda **kwargs: object()
        sys.modules['strands.models'] = models
        bedrock = types.ModuleType('strands.models.bedrock')
        bedrock.CacheConfig = lambda **kwargs: object()
        sys.modules['strands.models.bedrock'] = bedrock
        cls.agent_module = importlib.import_module('agent')

    def setUp(self):
        self.calls.clear()
        self.agent_calls.clear()

    def test_most_taken_trip_bypasses_language_model_and_renders_map(self):
        events = list(self.agent_module.ask_stream('Which trip was most taken?'))
        text = ''.join(v for kind, v in events if kind == 'text')
        self.assertEqual(self.agent_calls, [])
        self.assertEqual(self.calls[0][0], 'journeys')
        self.assertIn('120 ride records', text)
        self.assertIn('Tel Aviv Central', text)
        self.assertIn('Ramat Gan Central', text)
        self.assertNotIn('highest ID', text)
        self.assertEqual(len(self.agent_module.CHART_LOG), 1)
        self.assertEqual(self.agent_module.CHART_LOG[0]['chart_type'], 'od_map')
        self.assertEqual(len(self.agent_module.QUERY_LOG), 1)
        self.assertIn('COUNT(*)', self.agent_module.QUERY_LOG[0]['sql'])

    def test_agent_presents_only_selected_relevant_columns(self):
        from unittest.mock import patch
        fake_result = {
            'sql': 'SELECT ...',
            'columns': ['ride_id', 'pickup_stop_name', 'dropoff_stop_name',
                        'ride_records', 'passengerId', 'routeId'],
            'rows': [(1, 'A', 'B', 100, 12345, 3),
                     (2, 'C', 'D', 80, 23456, 4)],
            'error': None, 'truncated': False,
        }
        self.agent_module.CHART_LOG.clear()
        with patch.object(self.agent_module, 'execute_query', return_value=fake_result):
            result = self.agent_module.show_user_table(
                sql='SELECT ...', title='Popular journeys',
                select_columns='pickup_stop_name,dropoff_stop_name,ride_records,passengerId',
                friendly_labels='pickup_stop_name:Boarding stop;dropoff_stop_name:Destination',
                max_display_rows=5,
            )
        spec = self.agent_module.CHART_LOG[-1]
        self.assertEqual(spec['chart_type'], 'curated_table')
        self.assertEqual(spec['columns'], ['Boarding stop', 'Destination', 'Passenger rides'])
        self.assertEqual(spec['rows'], [('A', 'B', 100), ('C', 'D', 80)])
        self.assertNotIn('12345', result)

    def test_shuttle_bypasses_language_model(self):
        events = list(self.agent_module.ask_stream('Where should I order a 20-seat shuttle?'))
        text = ''.join(v for kind, v in events if kind == 'text')
        self.assertIn('Shuttle demand screening', text)
        self.assertEqual(self.calls[0][0], 'shuttles')
        self.assertEqual(self.agent_calls, [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
