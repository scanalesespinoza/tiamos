import json
import os
import tempfile
import unittest
from pathlib import Path

import factory_metrics
from factory_metrics import MetricsFile, gate, parse, parse_day, summarize

DAY16 = {"day": "2026-12-16", "host": {"cpus": 16, "load1": 1.49, "load15": 1.61, "mem_available_gib": 8.1},
         "repos": {"ai-sdlc": {"factory": {"lead_h_median": 1.6, "lead_h_p90": 2.9, "merged": 21},
                               "issues": {"closed": 43, "opened": 51}},
                   "context-peer": {"issues": {"closed": 2, "opened": 8}}}, "taken": "2026-12-18T15:04:16+00:00"}
DAY17 = {"day": "2026-12-17", "host": {"cpus": 16, "load1": 1.37, "load15": 1.6, "mem_available_gib": 8.2},
         "repos": {"ai-sdlc": {"contributor": {"lead_h_median": 59.9, "lead_h_p90": 59.9, "merged": 1},
                               "factory": {"lead_h_median": 1.6, "lead_h_p90": 5.6, "merged": 18},
                               "issues": {"closed": 29, "opened": 29}},
                   "context-peer": {"factory": {"lead_h_median": 1.1, "lead_h_p90": 1.1, "merged": 5},
                                    "issues": {"closed": 6, "opened": 16}}}, "taken": "2026-12-18T15:04:20+00:00"}
WIP = ('Gate to the next stage: one day of metrics with throughput up and first-pass audit/CI rates not lower '
       'than the baseline, host load below 75% of CPUs and at least 6 GiB RAM available.')


def lines(*records):
    return '\n'.join(json.dumps(r) for r in records).encode()


class ParseTests(unittest.TestCase):
    def test_real_format_summarizes_across_repositories(self):
        days = parse(lines(DAY16, DAY17))
        self.assertEqual([d['day'] for d in days], ['2026-12-16', '2026-12-17'])
        row = summarize(days[-1])
        self.assertEqual((row['merged'], row['contributor'], row['opened'], row['closed']), (23, 1, 45, 35))
        self.assertAlmostEqual(row['lead_median'], (1.6 * 18 + 1.1 * 5) / 23)
        self.assertEqual(row['lead_p90'], 5.6)
        self.assertAlmostEqual(row['load_pct'], 10.0)
        self.assertEqual(row['repos'], {'ai-sdlc': 18, 'context-peer': 5})

    def test_hostile_or_broken_lines_are_dropped(self):
        bad = [{"day": "<script>", "repos": {}}, {"day": "2026-12-15", "repos": {"../x": {"factory": {"merged": 3}}}},
               {"day": "2026-12-14", "host": {"cpus": True, "load15": float('nan')},
                "repos": {"r": {"factory": {"merged": -4}, "issues": {"opened": "9"}}}}]
        data = lines(*bad) + b'\nnot json\n{"day": 3}\n\xff\xfe'
        days = parse(data)
        self.assertEqual([d['day'] for d in days], ['2026-12-14', '2026-12-15'])
        self.assertEqual(days[1]['repos'], {}, 'Unsafe repository names are dropped')
        hostile = summarize(days[0])
        self.assertIsNone(hostile['load_pct'])
        self.assertEqual((hostile['merged'], hostile['opened']), (0, 0))

    def test_duplicate_days_keep_the_last_line_and_history_is_bounded(self):
        records = [dict(DAY16, day=f'2026-11-{n:02d}') for n in range(1, 30)] + [DAY17, dict(DAY17, host={"cpus": 8})]
        days = parse(lines(*records))
        self.assertEqual(len(days), factory_metrics.MAX_DAYS)
        self.assertEqual(days[-1]['host']['cpus'], 8)
        self.assertIsNone(parse_day([]))


class GateTests(unittest.TestCase):
    def test_gate_reads_thresholds_from_the_wip_decision(self):
        result = gate(parse(lines(DAY16, DAY17)), WIP)
        self.assertEqual((result['load_limit'], result['memory_floor']), (75.0, 6.0))
        self.assertTrue(result['load'])
        self.assertTrue(result['memory'])
        self.assertTrue(result['throughput'], '23 merged > 21 merged')
        self.assertIsNone(result['first_pass']['audit']['rate'], 'Absent fields are no data, never zero')
        self.assertIsNone(result['first_pass']['ci']['ok'])

    def test_without_thresholds_or_history_checks_are_unknown(self):
        result = gate(parse(lines(DAY17)), 'Limits only.')
        self.assertIsNone(result['load'])
        self.assertIsNone(result['memory'])
        self.assertIsNone(result['throughput'])
        self.assertIsNone(gate([], WIP)['day'])


class MetricsFileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'daily.jsonl'
        self.now = [0.0]

    def reader(self):
        return MetricsFile(self.path, clock=lambda: self.now[0])

    def test_missing_then_appears_only_after_the_check_interval(self):
        reader = self.reader()
        self.assertEqual(reader.read(), [])
        self.assertEqual(reader.state, 'missing')
        self.path.write_bytes(lines(DAY16))
        self.assertEqual(reader.read(), [], 'No stat() before the interval')
        self.now[0] += factory_metrics.CHECK_SECONDS
        self.assertEqual([d['day'] for d in reader.read()], ['2026-12-16'])
        self.assertEqual(reader.state, 'ok')

    def test_unchanged_file_is_not_reparsed(self):
        self.path.write_bytes(lines(DAY16))
        reader = self.reader()
        reader.read()
        calls = []
        original = factory_metrics.parse
        factory_metrics.parse = lambda data: calls.append(1) or original(data)
        self.addCleanup(setattr, factory_metrics, 'parse', original)
        self.now[0] += 60
        reader.read()
        self.assertEqual(calls, [])
        self.path.write_bytes(lines(DAY16, DAY17))
        self.now[0] += 60
        self.assertEqual(len(reader.read()), 2)
        self.assertEqual(calls, [1])

    def test_large_file_reads_only_the_tail(self):
        filler = (json.dumps(dict(DAY16, day='2026-01-01')) + '\n').encode() * 4000
        self.path.write_bytes(filler + lines(DAY17))
        self.assertGreater(self.path.stat().st_size, factory_metrics.MAX_BYTES)
        days = self.reader().read()
        self.assertEqual([d['day'] for d in days], ['2026-01-01', '2026-12-17'])

    def test_environment_override(self):
        old = os.environ.get('TIAMOS_FACTORY_METRICS')
        os.environ['TIAMOS_FACTORY_METRICS'] = str(self.path)
        self.addCleanup(lambda: os.environ.pop('TIAMOS_FACTORY_METRICS') if old is None
                        else os.environ.__setitem__('TIAMOS_FACTORY_METRICS', old))
        self.assertEqual(MetricsFile().path, self.path)


class AuditRegressionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_huge_integers_are_dropped_not_raised(self):
        data = (b'{"day":"2026-12-17","host":{"cpus":4,"load15":1' + b'0' * 400 + b'}, '
                b'"repos":{"r":{"factory":{"merged":1' + b'0' * 400 + b'}}}}\n' + lines(DAY16))
        days = parse(data)
        self.assertEqual([d['day'] for d in days], ['2026-12-16', '2026-12-17'])
        self.assertIsNone(days[1]['host']['load15'])
        self.assertEqual(days[1]['repos']['r'], {})
        self.assertEqual(parse(b'NaN\nInfinity\n[-Infinity]'), [])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX only')
    def test_a_fifo_is_never_opened_for_blocking_reads(self):
        path = self.folder / 'daily.jsonl'
        os.mkfifo(path)
        reader = MetricsFile(path)
        self.assertEqual(reader.read(), [])
        self.assertEqual(reader.state, 'unreadable')

    def test_a_directory_is_unreadable(self):
        reader = MetricsFile(self.folder)
        reader.read()
        self.assertEqual(reader.state, 'unreadable')

    def test_impossible_and_future_dates_are_dropped(self):
        import datetime
        today = datetime.date(2026, 12, 18)
        records = [dict(DAY16, day='2026-99-99'), dict(DAY16, day='9999-12-31'), dict(DAY16, day='2026-12-19'), DAY17]
        self.assertEqual([d['day'] for d in parse(lines(*records), today)], ['2026-12-17', '2026-12-19'])

    def test_a_gap_disables_the_throughput_comparison(self):
        self.assertIsNone(gate(parse(lines(dict(DAY16, day='2026-12-10'), DAY17)), WIP)['throughput'])

    def test_p90_ignores_repositories_without_merges(self):
        day = dict(DAY17, repos={'a': {'factory': {'merged': 0, 'lead_h_p90': 99.0}},
                                 'b': {'factory': {'merged': 2, 'lead_h_median': 1.0, 'lead_h_p90': 3.0}}})
        self.assertEqual(summarize(parse(lines(day))[0])['lead_p90'], 3.0)

    def test_repository_limit_counts_only_valid_entries(self):
        repos = {f'../bad{i}': {} for i in range(20)}
        repos.update({f'r{i}': {'factory': {'merged': 1}} for i in range(20)})
        day = parse(lines(dict(DAY17, repos=repos)))[0]
        self.assertEqual(len(day['repos']), factory_metrics.MAX_REPOS)

    def test_a_line_starting_at_the_cut_is_kept(self):
        path = self.folder / 'daily.jsonl'
        body = lines(DAY17)
        tail = body + b' ' * (factory_metrics.MAX_BYTES - len(body) - 1) + b'\n'  # exactly MAX_BYTES
        path.write_bytes(b'junk\n' + tail)
        self.assertEqual(path.stat().st_size - factory_metrics.MAX_BYTES, 5, 'The cut falls on the DAY17 line')
        self.assertIn('2026-12-17', [d['day'] for d in MetricsFile(path).read()])


def with_first_pass(record, **repos):
    """A copy of record whose repos carry first-pass counts: name=(audit or None, ci or None)."""
    record = json.loads(json.dumps(record))
    for name, (audit, ci) in repos.items():
        repo = record['repos'].setdefault(name, {})
        if audit:
            repo['audit_first_pass'] = {'reviewed': audit[1], 'first_pass': audit[0]}
        if ci:
            repo['ci_first_pass'] = {'heads': ci[1], 'green_first': ci[0]}
    return record


class FirstPassTests(unittest.TestCase):
    def test_counts_sum_across_repositories_and_missing_is_no_data(self):
        day = with_first_pass(DAY17, **{'ai-sdlc': (None, (42, 61)), 'context-peer': ((1, 2), (19, 25))})
        row = summarize(parse(lines(day))[0])
        self.assertEqual(row['ci'], (61, 86))
        self.assertEqual(row['audit'], (1, 2), 'Only repositories with the field count')
        self.assertIsNone(summarize(parse(lines(DAY16))[0])['audit'])

    def test_invalid_counts_are_dropped(self):
        day = json.loads(json.dumps(DAY17))
        day['repos']['ai-sdlc']['ci_first_pass'] = {'heads': 3, 'green_first': 5}  # passed > total
        day['repos']['context-peer']['audit_first_pass'] = {'reviewed': '2', 'first_pass': 1}
        row = summarize(parse(lines(day))[0])
        self.assertIsNone(row['ci'])
        self.assertIsNone(row['audit'])

    def test_a_backfill_with_a_newer_taken_time_wins(self):
        old = dict(DAY16, taken='2026-12-18T15:04:16+00:00')
        backfill = with_first_pass(dict(DAY16, taken='2026-12-18T18:02:37+00:00'), **{'ai-sdlc': (None, (36, 69))})
        self.assertEqual(summarize(parse(lines(backfill, old))[0])['ci'], (36, 69), 'Newest taken, not file order')
        self.assertEqual(summarize(parse(lines(old, backfill))[0])['ci'], (36, 69))
        future = dict(DAY16, taken='2099-01-01T00:00:00+00:00')
        self.assertEqual(summarize(parse(lines(backfill, future))[0])['ci'], (36, 69),
                         'A future taken time does not win')

    def baseline_days(self, *extra):
        return parse(lines(with_first_pass(DAY16, **{'ai-sdlc': (None, (36, 69))}),
                           with_first_pass(DAY17, **{'ai-sdlc': ((1, 5), (42, 61)), 'context-peer': (None, (19, 25))}),
                           *extra))

    def test_a_day_inside_the_baseline_window_is_never_judged_against_itself(self):
        result = gate(self.baseline_days(), WIP.replace('the baseline', 'the 2026-12-16..18 baseline'))
        first = result['first_pass']
        self.assertEqual(first['window'], ['2026-12-16', '2026-12-18'])
        self.assertEqual(first['status'], 'forming')
        self.assertAlmostEqual(first['ci']['rate'], 61 / 86 * 100)
        self.assertIsNone(first['ci']['ok'], 'No vacuous pass while the baseline is forming')
        self.assertIsNone(first['audit']['ok'])

    def test_a_day_after_the_window_is_compared_with_the_pooled_baseline(self):
        day19 = with_first_pass(dict(DAY17, day='2026-12-19'), **{'ai-sdlc': ((3, 4), (30, 60))})
        result = gate(self.baseline_days(day19), WIP.replace('the baseline', 'the 2026-12-16..17 baseline'))
        ci, audit = result['first_pass']['ci'], result['first_pass']['audit']
        self.assertIsNone(result['first_pass']['status'])
        self.assertAlmostEqual(ci['baseline'], 97 / 155 * 100)
        self.assertFalse(ci['ok'], '50 % is below the 62.6 % baseline')
        self.assertEqual((audit['rate'], audit['baseline'], audit['ok']), (75.0, 20.0, True))
        self.assertIsNone(gate(self.baseline_days(day19), WIP)['first_pass']['ci']['ok'], 'No window published')

    def test_a_window_older_than_the_data_read_is_incomplete(self):
        day19 = with_first_pass(dict(DAY17, day='2026-12-19'), **{'ai-sdlc': (None, (30, 60))})
        result = gate(self.baseline_days(day19), 'rates not lower than the 2026-12-10..17 baseline')
        self.assertEqual(result['first_pass']['status'], 'incomplete')
        self.assertIsNone(result['first_pass']['ci']['ok'])

    def test_zero_items_are_reported_not_hidden(self):
        day = with_first_pass(DAY17, **{'ai-sdlc': (None, (0, 0))})
        result = gate(parse(lines(day)), WIP)
        self.assertEqual(result['first_pass']['ci']['items'], 0)
        self.assertIsNone(result['first_pass']['ci']['rate'])

    def test_taken_must_be_strict_aware_and_not_ahead_of_now(self):
        from factory_metrics import parse_day
        now = 1797000000.0  # 2026-12-12
        stamp = lambda value: parse_day(dict(DAY16, taken=value), now=now)['taken']
        self.assertIsNotNone(stamp('2026-12-11T10:00:00+00:00'))
        self.assertIsNotNone(stamp('2026-12-11T10:00:00.123456Z'))
        self.assertIsNone(stamp('2026-12-11T10:00:00'), 'Naive times cannot be ordered')
        self.assertIsNone(stamp('2026-12-11'), 'Date only')
        self.assertIsNone(stamp('2026-W50-5'), 'Week date')
        self.assertIsNone(stamp('2026-12-13T10:00:00+00:00'), 'Ahead of now')

    def test_equal_or_missing_taken_falls_back_to_file_order(self):
        first = with_first_pass(dict(DAY16, taken='2026-12-18T18:00:00+00:00'), **{'ai-sdlc': (None, (1, 2))})
        second = with_first_pass(dict(DAY16, taken='2026-12-18T18:00:00+00:00'), **{'ai-sdlc': (None, (2, 2))})
        undated = with_first_pass(DAY16, **{'ai-sdlc': (None, (0, 2))})
        undated.pop('taken')
        self.assertEqual(summarize(parse(lines(first, second))[0])['ci'], (2, 2), 'Tie: the later line wins')
        self.assertEqual(summarize(parse(lines(first, undated))[0])['ci'], (1, 2), 'A valid taken outranks none')

    def test_baseline_window_forms(self):
        from factory_metrics import baseline_window
        import datetime
        self.assertEqual(baseline_window('the 2026-12-16..2026-12-18 Baseline'),
                         (datetime.date(2026, 12, 16), datetime.date(2026, 12, 18)))
        self.assertIsNone(baseline_window('2026-12-18..16 baseline'), 'Reversed')
        self.assertIsNone(baseline_window('2026-02-30..31 baseline'), 'Impossible date')
        self.assertEqual(baseline_window('freeze 2026-12-01..05; the 2026-12-16..18 baseline'),
                         (datetime.date(2026, 12, 16), datetime.date(2026, 12, 18)), 'Only the range named baseline')
        self.assertIsNone(baseline_window('freeze 2026-12-01..05 only'))


if __name__ == '__main__':
    unittest.main()
