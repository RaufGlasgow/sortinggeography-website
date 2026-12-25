#!/usr/bin/env python3
"""One-source policy tests without network, git fixtures, commits or services."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import game_accuracy

STUB = '''
import json
from pathlib import Path
DATASET = 'content/dataset.json'
class Report:
    checked = 1
    def __init__(self):
        self.problems = json.loads(Path('problems.json').read_text())
    @property
    def passed(self): return self.checked > 0 and not self.problems
    def add(self,q,text): self.problems.setdefault(q,[]).append(text)
    def lines(self,limit=None): return [str(self.problems)]
def check_tree(root): return Report()
def shipped_from_dataset(path): return {'population': {}}
def _citation_problems(root,questions):
    return {'population':'citation is stale'} if Path('bad-citation').exists() and 'population' in questions else {}
'''

class SourcePolicy(unittest.TestCase):
    def run_gate(self, problems, bad_citation=False):
        with tempfile.TemporaryDirectory(prefix='sg-policy-') as tmp:
            root=Path(tmp)
            module=root/'pipeline/src/sorting_geography_content'
            module.mkdir(parents=True)
            (module/'accuracy.py').write_text(STUB)
            (root/'problems.json').write_text(json.dumps(problems))
            if bad_citation: (root/'bad-citation').touch()
            return subprocess.run([sys.executable,'-I','-c',game_accuracy.SOURCE_GATE],
                                  cwd=root,capture_output=True,text=True)
    def test_one_confirmed_source_suffices(self):
        self.assertEqual(self.run_gate({}).returncode,0)
    def test_optional_disagreement_and_missing_second_do_not_block(self):
        result=self.run_gate({'population':['second look [second_source_differs] XX',
                                              'second look [not_compared] YY'],
                              'second look':['optional record missing']})
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
    def test_source_failures_still_block(self):
        for reason in ['never compared with its source (no accuracy record)',
                       'its accuracy record is out of date',
                       'not confirmed','publisher value differs','source file is missing']:
            with self.subTest(reason=reason):
                result=self.run_gate({'population':[reason,'second look [source_jump] XX']})
                self.assertNotEqual(result.returncode,0)
                self.assertIn(reason,result.stdout)
    def test_optional_diagnostic_does_not_hide_bad_citation(self):
        result=self.run_gate({'population':['second look [source_jump] XX']},True)
        self.assertNotEqual(result.returncode,0)
        self.assertIn('citation is stale',result.stdout)
    def test_legacy_success_message_cannot_replace_source_records(self):
        with tempfile.TemporaryDirectory(prefix='sg-policy-') as tmp:
            root=Path(tmp)
            (root/'scripts').mkdir()
            (root/'scripts/accuracy_gate.py').write_text('raise SystemExit(0)\n')
            result=subprocess.run([sys.executable,'-I','-c',game_accuracy.SOURCE_GATE],
                                  cwd=root,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('audit module is missing',result.stderr)
    def test_unavailable_audit_fails_closed(self):
        with tempfile.TemporaryDirectory(prefix='sg-policy-') as tmp:
            result=subprocess.run([sys.executable,'-I','-c',game_accuracy.SOURCE_GATE],
                                  cwd=tmp,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)

class DisplayPolicy(unittest.TestCase):
    def test_timezone_header_counts_clocks_instead_of_database_identifiers(self):
        import build_sheets
        bundle={"dataset":{"axes":{"time_zone_count":{"US":{"sort_value":6}}},
                           "field_sets":{"time_zones":{"US":[str(i) for i in range(29)]}}}}
        self.assertEqual(build_sheets.verified_time_zone_count(bundle,"US"),6)
        for invalid in [None,0,1.5,{"no_data":True}]:
            bundle["dataset"]["axes"]["time_zone_count"]["US"]["sort_value"]=invalid
            with self.assertRaises(build_sheets.SheetError):
                build_sheets.verified_time_zone_count(bundle,"US")
    def test_no_data_uses_its_own_citation_year(self):
        import build_sheets
        bundle={"dataset":{"axes":{"avg_household_size":{
            "AF":{"sort_value":3,"verification":{"declared_source":"UN DESA Household Size","source_url":"https://example.test/af","vintage":"2015"}},
            "AD":{"sort_value":{"no_data":True},"verification":{"declared_source":"UN DESA Household Size","source_url":"https://example.test/ad","vintage":"2022"}}}}},
            "policy":{"avg_household_size":"allowed"},"deny_list":{},
            "arb":{"household":"Household size (people)"},"axis_keys":{"avg_household_size":"household"},"published_axes":["avg_household_size"]}
        fact=build_sheets.compute_axis_facts(bundle,"AD")["avg_household_size"]
        self.assertTrue(fact["nodata"])
        self.assertEqual(fact["year"],"2022")
        self.assertEqual(fact["url"],"https://example.test/ad")
    def test_round_before_localization_and_preserve_fractional_minus(self):
        import build_sheets
        formatter=build_sheets.CldrSheetFormatter('de')
        for value,unit,expected in [(100.5,'people','100'),(.25,'%','0,2\u00a0%'),(-.01,'people','-0,01')]:
            with self.subTest(value=value):
                self.assertEqual(build_sheets.fmt_plain(value,unit,lang='de',cldr_fmt=formatter),expected)
    def test_fraction_digits_are_not_rounded_again_in_percent_localization(self):
        import build_sheets
        formatter=build_sheets.CldrSheetFormatter('de')
        self.assertEqual(formatter.localize(['8.299999999999997%']),['8,299999999999997\u00a0%'])
    def test_compact_power_changes_preserve_the_quantity(self):
        import build_sheets
        formatter=build_sheets.CldrSheetFormatter('ja')
        self.assertEqual(formatter.localize(['10.0 billion','1.23 trillion']),['100億','1.23兆'])

if __name__=='__main__': unittest.main()
