#!/usr/bin/env python3
"""Accuracy and display tests without network, git fixtures, commits or services."""
import unittest
import game_accuracy


class GameGate(unittest.TestCase):
    def test_the_games_own_release_check_decides(self):
        """The website never keeps its own softer copy of the game's check."""
        self.assertEqual(game_accuracy.GATE, 'scripts/accuracy_gate.py')
        self.assertFalse(hasattr(game_accuracy, 'SOURCE_GATE'))

    def test_isolated_gate_can_import_its_own_pipeline_packages(self):
        """The pinned UN reader imports sources._tools from its extracted tree."""
        import io
        import pathlib
        import tarfile
        from unittest.mock import patch

        for success in (True, False):
            archive = io.BytesIO()
            files = {
                'scripts/accuracy_gate.py': (
                    'from sources._tools.rule import accepted\n'
                    'raise SystemExit(0 if accepted else 7)\n'
                ),
                'pipeline/sources/_tools/rule.py': f'accepted = {success!r}\n',
            }
            with tarfile.open(fileobj=archive, mode='w') as tar:
                for name, source in files.items():
                    raw = source.encode()
                    info = tarfile.TarInfo(name)
                    info.size = len(raw)
                    tar.addfile(info, io.BytesIO(raw))

            def git(game, *args):
                return archive.getvalue() if args[0] == 'archive' else b''

            with self.subTest(success=success), patch.object(game_accuracy, '_git', git):
                why = game_accuracy._refusal(pathlib.Path('unused-import-fixture'), f'import-{success}')
                if success:
                    self.assertIsNone(why)
                else:
                    self.assertIn('code 7', why)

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
