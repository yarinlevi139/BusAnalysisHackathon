"""Regression tests for passenger-friendly, minimal table output (no database needed)."""
import unittest

from table_presenter import curate_table
from journey_intents import classify_geographic_request, format_cluster_answer


class PresentationTest(unittest.TestCase):
    def test_prefers_origin_destination_demand_and_hides_technical_fields(self):
        columns = ["id", "tripId", "passengerId", "origin_name", "destination_name",
                   "ride_records", "origin_latitude", "destination_longitude", "routeId"]
        rows = [(999, "vehicle-trip-123", 45123, "Tel Aviv", "Ramat Gan", 400,
                 32.081, 34.824, 4)]
        result = curate_table(columns, rows, question="Which journeys are most popular?")
        self.assertEqual(result['columns'], ['Boarding area', 'Destination', 'Passenger rides'])
        self.assertEqual(result['rows'], [('Tel Aviv', 'Ramat Gan', 400)])
        self.assertNotIn('passengerId', result['source_columns'])

    def test_explicit_model_choices_and_friendly_labels(self):
        columns = ['city', 'boardings', 'alightings', 'routeId', 'passengerId']
        rows = [('Haifa', 1000, 850, 14, 7)]
        result = curate_table(
            columns, rows, selected='city,boardings,passengerId',
            labels='city:Where people travel;boardings:People boarding', row_limit=10)
        self.assertEqual(result['columns'], ['Where people travel', 'People boarding'])
        self.assertEqual(result['rows'], [('Haifa', 1000)])

    def test_default_limit_is_small_even_with_many_rows_and_columns(self):
        columns = ['city', 'boardings', 'alightings', 'time', 'date', 'route', 'line', 'extra']
        rows = [(f'City {i}', i, 2*i, '08:00', '2026-11-01', 'A', 'Line 4', 'e') for i in range(50)]
        result = curate_table(columns, rows)
        self.assertLessEqual(len(result['columns']), 5)
        self.assertEqual(len(result['rows']), 5)
        self.assertTrue(result['truncated'])

    def test_no_pii_only_table(self):
        with self.assertRaises(ValueError):
            curate_table(['passengerId', 'globalAccountId'], [(1, 'A')])

    def test_unknown_llm_column_names_fall_back_to_readable_data(self):
        result = curate_table(['stopName', 'boardings'], [('Rothschild', 9)],
                              selected='some_nonexistent_column')
        self.assertEqual(result['columns'], ['Stop', 'Boardings'])

    def test_exactly_one_od_result_for_single_question(self):
        q = 'Which trip was most taken?'
        req = classify_geographic_request(q)
        self.assertEqual(req.display_n, 1)
        report = {'radius_m': 250, 'summary': {
            'total_rides': 400, 'first_date': '2026-11-01', 'last_date': '2026-11-30'},
            'routes': [
                {'pickup_stop_name': 'Tel Aviv', 'dropoff_stop_name': 'Petah Tikva',
                 'rides': 350, 'share_of_all_rides_percent': 87.5},
                {'pickup_stop_name': 'Haifa', 'dropoff_stop_name': 'Nazareth',
                 'rides': 50, 'share_of_all_rides_percent': 12.5},
            ]}
        answer = format_cluster_answer(report, display_n=req.display_n)
        self.assertIn('Tel Aviv', answer)
        self.assertIn('350 ride records', answer)
        self.assertNotIn('Haifa', answer)
        self.assertNotIn('| Boarding area', answer)

    def test_explicit_top_n_is_honored(self):
        self.assertEqual(classify_geographic_request('Show top 7 most popular journeys').display_n, 7)


if __name__ == '__main__':
    unittest.main(verbosity=2)
