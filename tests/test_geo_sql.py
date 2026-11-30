"""Offline contract tests for the real Ride/Stops clustering tools (no AWS calls)."""
import contextlib
from datetime import date
import importlib
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

state = {'queries': []}

class Cursor:
    def __init__(self, rows): self.rows=rows
    def fetchall(self): return self.rows

class Connection:
    def execute(self, sql, params=None):
        state['queries'].append((sql, params))
        if 'FROM "Stops"' in sql and 'SELECT "stopId"' in sql:
            return Cursor([
                (1,'Arlozorov Terminal','Tel Aviv','32.0821','34.7798'),
                (2,'Rabin Square','Tel Aviv','32.0812','34.7811'),
                (3,'Train Station','Tel Aviv','32.0703','34.7864'),
            ])
        return Cursor([
            (2200, 180, 2100, 188, 120, 42, {'7':42,'8':20,'17':34},
             32.0821,34.7798,32.0703,34.7864,200,190,
             date(2026,11,1),date(2026,11,14)),
            (2100,188,2200,180,70,16,{'17':16,'18':10},
             32.0703,34.7864,32.0821,34.7798,200,190,
             date(2026,11,1),date(2026,11,14)),
        ])

@contextlib.contextmanager
def db_context():
    yield Connection()

fake_db = types.ModuleType('db')
fake_db.connect_readonly = db_context
sys.modules['db'] = fake_db
geo = importlib.import_module('geo_insights')

class TestLiveSchema(unittest.TestCase):
    def test_source_uses_exact_columns(self):
        sql = geo._source_sql('', '')
        for col in ('r."bordingPointLat"','r."bordingPointLon"',
                    'r."destinationLat"','r."destinationLon"',
                    'so."stopLat"', 'sd."stopLon"'):
            self.assertIn(col, sql)
        self.assertIn('FROM "Ride" AS r', sql)
        self.assertNotIn('FROM boardings', sql)
        self.assertNotIn('trip_id', sql.lower())
        self.assertIn('jsonb_object_agg', sql)
        self.assertEqual(sql.count('%s'), 6)  # grid x4 + include_local + limit

    def test_no_fake_trip_id_and_shuttle(self):
        state['queries'].clear()
        report=geo.analyze_cluster_trips(radius_m=250, top_n=2)
        self.assertEqual(report['summary']['total_rides'], 200)
        self.assertEqual(report['routes'][0]['rides'], 120)
        self.assertIsNotNone(report['routes'][0]['pickup_stop_name'])
        self.assertIn('origin_latitude', report['routes'][0])
        self.assertNotIn('trip_id', report['routes'][0])
        self.assertIn('stop_names', report['clusters'][0])
        shuttles=geo.recommend_shuttle_routes(radius_m=250, top_n=2, shuttle_capacity=5)
        self.assertEqual(shuttles['type'], 'shuttle_plan')
        self.assertGreaterEqual(shuttles['routes'][0]['suggested_departures_per_peak_hour'], 1)
        self.assertEqual(shuttles['routes'][0]['peak_window'], '07:00-08:00')
        self.assertIn('peak_workday_rides DESC', state['queries'][-2][0])

    def test_sql_params_with_dates(self):
        report=geo.analyze_cluster_trips(250, 2, date_from='2026-11-01', date_to='2026-11-14')
        self.assertEqual(report['source_sql'].count('%s'), len(report['source_params']))
        self.assertEqual(report['source_params'][0], date(2026,11,1))
        self.assertEqual(report['source_params'][1], date(2026,11,14))

if __name__ == '__main__':
    unittest.main(verbosity=2)
