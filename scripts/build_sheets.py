#!/usr/bin/env python3
"""Generate and verify the English country sheets (Stories 18.6 & 18.6b).

Reads the game repo via `git show <ref>:<path>` (nothing checked out) and
generates BOTH static HTML sheets for every country in the game's roster (195)
in one run, styled with the site's existing `style.css` and self-hosted fonts
(no Google Fonts, no third-party scripts):
  - `countries/<iso>/index.html`      — short summary page (the URL the game opens)
  - `countries/<iso>/all/index.html`  — full page with every published fact

Usage:
    python3 scripts/build_sheets.py --game ../Sorting-Geography [--ref origin/main] [--countries-ref REF] [--out DIR]
    python3 scripts/build_sheets.py --check [--out DIR]
    python3 scripts/build_sheets.py --check --game ../Sorting-Geography [--ref origin/main] [--countries-ref REF] [--out DIR]

Modes:
  - Build (`--game PATH`): derives the full country roster from the game repo at
    `--ref` (`pipeline/roster/countries.json`) and reads dataset.json, axes.yaml,
    fields.yaml, fact_consistency_allowlist.yaml, capital_name.csv,
    ne_50m_admin_0_countries.geojson, puzzle.dart, app_en.arb, version-log.json,
    and flag SVGs; writes `countries/<iso>/index.html` (short),
    `countries/<iso>/all/index.html` (full), `images/flags/<iso>.svg`, and
    `src/sheets_manifest.json`. Refuses (exit 1) if any axis to be published is
    not `web_republish: allowed` or is in `src/sheet_deny_axes.json`, or if the
    game's accuracy check refuses that version (`scripts/game_accuracy.py`).
  - Offline check (`--check`, used in CI): verifies both pages for every
    roster country against `src/sheets_manifest.json`, `src/facts.json`,
    `src/sheet_deny_axes.json`, and `sitemap.xml` (complete roster, allowed-only
    axes, exact dataset values, FR-55 notes, no empty sections, no null/NaN/
    undefined, noindex,follow, self-canonical, short<->full links, no third-party
    scripts/fonts, no Daily).
  - Live game check (`--check --game PATH`): runs all offline checks plus
    re-checks every roster country directly against the game repo at `--ref`
    and compares the website country set against `kCountrySheetCountries` in
    `app/lib/play/country_sheet_url.dart` (fail closed on any difference).
"""
from __future__ import annotations

from collections.abc import Collection
import csv
import datetime
import functools
import hashlib
import html
from html.parser import HTMLParser
import io
import json
import math
import pathlib
import pickle
import re
import shutil
import subprocess
import sys
from urllib.parse import urlparse

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import build_launch  # noqa: E402
import build_seo  # noqa: E402
import game_accuracy  # noqa: E402
import site_i18n  # noqa: E402

SITE = "https://sortinggeography.com"
DENY_FILE = "src/sheet_deny_axes.json"
MANIFEST_FILE = "src/sheets_manifest.json"
FACTS_FILE = "src/facts.json"
SHEET_URL_DART = "app/lib/play/country_sheet_url.dart"

# Country sheets cover every country in the game's roster (195, Story 18.6b).
# The country list is derived directly from `pipeline/roster/countries.json` at
# `--ref` (never hand-typed here) and recorded in `src/sheets_manifest.json`.
# `--check --game` compares the website set against both the game's roster and
# `kCountrySheetCountries` in `app/lib/play/country_sheet_url.dart` (fail closed).

# ONE table of country ISO2 codes whose English name in `pipeline/roster/countries.json`
# takes "the" in running prose. Standalone titles/labels (<h1>, short-page <title>,
# mini-board rows, Borders list) stay the bare name; running sentences use
# country_in_prose(iso, cname, start=...).
# Note: the roster names CD "Congo (DRC)", CG "Congo", CZ "Czechia",
# FM "Micronesia", and VA "Vatican City", so those do not take "the" in running prose.
COUNTRIES_WITH_THE: frozenset[str] = frozenset({
    "AE",  # the United Arab Emirates
    "BS",  # the Bahamas
    "CF",  # the Central African Republic
    "DO",  # the Dominican Republic
    "GB",  # the United Kingdom
    "GM",  # the Gambia
    "KM",  # the Comoros
    "MH",  # the Marshall Islands
    "MV",  # the Maldives
    "NL",  # the Netherlands
    "PH",  # the Philippines
    "PS",  # the State of Palestine
    "SB",  # the Solomon Islands
    "SC",  # the Seychelles
    "US",  # the United States
})

# Sheet-only display label overrides (do not touch the game's app_en.arb).
SHEET_NAME_OVERRIDES: dict[str, str] = {
    "foreign_born_share_pct": "Share of people born abroad",
}



_ASCII_WS = re.compile(r"[ \t\n\r\f\v]+")


def _fold(s: str) -> str:
    """Collapse runs of ordinary whitespace in parsed page text, keeping no-break spaces (U+00A0, U+202F).
    They are part of the translated text itself (French space before ':', '1 000' in pt-PT/ru), and the
    strings the checks compare against keep them; str.split() would turn them into plain spaces."""
    return _ASCII_WS.sub(" ", s).strip()

def country_in_prose(iso: str, cname: str, *, start: bool = False, lang: str = "en") -> str:
    """Return country name for running prose ('the United States' / 'The United States' in English; bare name otherwise)."""
    if lang == "en" and iso.upper() in COUNTRIES_WITH_THE:
        return f"{'The' if start else 'the'} {cname}"
    return cname


# Map section keys, consistency note rules, map captions, continents, and
# non-English abbreviation terms to their ARB keys.
SECTION_ARB_KEYS: dict[str, str] = {
    "size": "sheetSectionSize",
    "height-water": "sheetSectionHeightWater",
    "land": "sheetSectionLand",
    "people": "sheetSectionPeopleCities",
    "economy": "sheetSectionEconomy",
    "government": "sheetSectionGovernment",
    "farming": "sheetSectionFarming",
    "food": "sheetSectionFood",
    "energy": "sheetSectionEnergy",
    "transport": "sheetSectionTransport",
    "play": "sheetSectionPlay",
    "other": "sheetSectionOther",
}
SHORT_SECTION_ARB_KEYS: dict[str, str] = {
    "size": "sheetSectionSize",
    "land": "sheetSectionShortLand",
    "people": "sheetSectionShortPeople",
    "work": "sheetSectionShortWork",
    "government": "sheetSectionGovernment",
    "play": "sheetSectionPlay",
    "other": "sheetSectionOther",
}
CONSISTENCY_NOTE_ARB_KEYS: dict[str, tuple[str, str]] = {
    "forest_plus_agri_plus_barren_gt_102": ("sheetNoteLabelDifferentDefinitions", "sheetNoteForestAgriBarren"),
    "agri_plus_barren_gt_102": ("sheetNoteLabelDifferentDefinitions", "sheetNoteAgriBarren"),
    "pasture_plus_barren_gt_102": ("sheetNoteLabelDifferentDefinitions", "sheetNotePastureBarren"),
    "share_gt_100:water_stress_pct": ("sheetNoteLabelWhyExceed100Pct", "sheetNoteWaterStressGt100"),
    "share_gt_100:energy_self_sufficiency_pct": ("sheetNoteLabelWhyExceeds100", "sheetNoteEnergySelfSufficiencyGt100"),
    "foreign_born_share_vs_stock_over_pop": ("sheetNoteLabelDifferentYears", "sheetNoteForeignBornShareVsPop"),
    "emigrants_pct_vs_total_over_pop": ("sheetNoteLabelDifferentYears", "sheetNoteEmigrantsPctVsPop"),
    "pop_growth_vs_components": ("sheetNoteLabelDifferentSourcesYears", "sheetNotePopGrowthVsComponents"),
    "largest_city_gt_urban_pop": ("sheetNoteLabelDifferentDefinitions", "sheetNoteLargestCityGtUrban"),
    "capital_gt_urban_pop": ("sheetNoteLabelDifferentDefinitions", "sheetNoteCapitalGtUrban"),
    "land_neighbours_0_but_boundary_gt_0": ("sheetNoteLabelDifferentDefinitions", "sheetNoteLandNeighboursZeroBoundary"),
    "forest_pct_vs_area_over_land": ("sheetNoteLabelDifferentYears", "sheetNoteForestPctVsArea"),
    "maize_plus_wheat_gt_cereal": ("sheetNoteLabelDifferentYears", "sheetNoteMaizeWheatGtCereal"),
    "wheat_gt_cereal": ("sheetNoteLabelDifferentYears", "sheetNoteWheatGtCereal"),
    "female_share_outside_40_60": ("sheetNoteLabelWhyBelow40Pct", "sheetNoteFemaleShareBelow40"),
}
MAP_CAPTION_ARB_KEYS: dict[str, str] = {
    "AU": "sheetMapCaptionAu",
    "FR": "sheetMapCaptionFr",
    "NL": "sheetMapCaptionNl",
    "US": "sheetMapCaptionUs",
    "ZA": "sheetMapCaptionZa",
}
REGION_ARB_KEYS: dict[str, str] = {
    "Africa": "countryCardRegionAfrica",
    "Asia": "countryCardRegionAsia",
    "Europe": "countryCardRegionEurope",
    "North America": "countryCardRegionNorthAmerica",
    "South America": "countryCardRegionSouthAmerica",
    "Oceania": "countryCardRegionOceania",
    "Americas": "countryCardRegionAmericas",
}
OPEN_OCEAN_CONTINENT = "Seven seas (open ocean)"
ABBREV_TERM_BY_AXIS_KEY: dict[str, str] = {
    "sortAxisGdpTotalUnits": "gdp",
    "sortAxisGdpPerCapitaUnits": "gdp",
    "sortAxisMilitaryUnits": "gdp",
    "sortAxisGdpGrowthUnits": "gdp",
    "sortAxisResourceRentsUnits": "gdp",
    "sortAxisForestRentsUnits": "gdp",
    "sortAxisMerchandiseTradeUnits": "gdp",
    "sortAxisResearchSpendUnits": "gdp",
    "sortAxisCo2PerCapitaUnits": "co2",
    "sortAxisCo2TotalUnits": "co2",
    "sortAxisObesityUnits": "bmi",
    "sortAxisContainerPortUnits": "teu",
}
ABBREV_SHORT_TOKENS: frozenset[str] = frozenset({
    "GDP", "BIP", "PIB", "PIL", "ВВП", "CO₂", "BMI", "IMC", "TEU",
})
COUNTRY_NAMES_DART = "app/lib/play/country_names.gen.dart"
CAPITALS_I18N_JSON = "pipeline/capitals/capitals_i18n.json"

# Section layout for all 141 allowed, non-denied axes (Direction A).
SECTIONS: list[tuple[str, str, list[str]]] = [
    ("size", "Size, sea and borders", [
        "land_area_km2", "eez_area", "coastline_km", "coastline_per_land_area",
        "land_boundary_km", "land_neighbour_count", "time_zone_count",
    ]),
    ("height-water", "Height and water", [
        "highest_point_m", "mean_elevation_m", "mountain_share_pct", "mountain_area_km2",
        "max_distance_from_the_sea_km", "capital_distance_to_sea_km", "longest_river_km",
        "annual_precipitation", "renewable_water_internal", "freshwater_per_capita",
        "water_withdrawal_km3", "water_stress_pct", "water_used_for_farming_pct",
        "water_for_industry_pct",
    ]),
    ("land", "Land, forest and farming", [
        "forest_pct", "forest_area_km2", "primary_forest_area", "planted_forest_area_km2",
        "protected_forest_area_km2", "mangrove_area_km2", "grassland_share_pct",
        "herbaceous_wetland_area_km2", "barren_land_share", "built_up_area_share",
        "agricultural_land_pct", "arable_land_pct", "arable_land_per_person_ha",
        "permanent_cropland_pct", "pasture_share_of_land",
    ]),
    ("people", "People and cities", [
        "population", "population_density", "population_growth_rate", "pop_multiple_since_1950",
        "median_age", "life_expectancy", "life_expectancy_gap_fm", "fertility_rate",
        "birth_rate", "death_rate", "adolescent_fertility_rate", "mean_age_at_childbearing",
        "under5_mortality", "age_dependency_ratio", "female_share_of_population",
        "avg_household_size", "mean_years_schooling", "urban_population_pct",
        "urban_growth_rate", "capital_population_proper", "largest_city_population",
        "largest_city_share_of_population", "migrant_stock_total", "foreign_born_share_pct",
        "emigrants_abroad_total", "emigrants_abroad_pct_of_pop", "net_migration",
    ]),
    ("economy", "Economy and work", [
        "gdp_total_usd", "gdp_per_capita_usd", "gdp_growth_pct", "price_level_gdp_icp",
        "healthy_diet_cost_ppp", "bank_account_ownership_pct", "natural_resource_rents_pct",
        "forest_rents_pct", "labour_force_participation_pct", "female_share_of_workforce",
        "unemployment_pct", "youth_unemployment_pct", "self_employed_pct",
        "employment_in_agriculture", "employment_in_industry",
    ]),
    ("government", "Government", [
        "corruption_cpi", "press_freedom",
    ]),
    ("farming", "Farming and fishing", [
        "cereal_production_t", "cereal_yield_kg_ha", "fertiliser_use_kg_ha",
        "wheat_production_t", "maize_production_t", "potato_production_t",
        "tomato_production_t", "milk_production_t", "chicken_meat_t",
        "fish_capture_t", "fish_farmed_t", "cattle_count", "cattle_per_person",
        "pig_count", "goat_count", "duck_count", "sheep_per_person", "horses_per_person",
    ]),
    ("food", "Food supply", [
        "daily_calorie_supply", "meat_supply_kg", "pork_supply_kg", "poultry_supply_kg",
        "fish_seafood_kg", "milk_supply_kg", "eggs_supply_kg", "wheat_supply_kg",
        "rice_supply_kg", "maize_supply_kg", "potato_supply_kg", "vegetable_supply_kg",
        "fruit_supply_kg", "peanut_supply_kg", "sugar_supply_kg",
    ]),
    ("energy", "Energy and emissions", [
        "electricity_access_pct", "electricity_generated_kwh_per_person", "electricity_lost_pct",
        "energy_self_sufficiency_pct", "coal_share_of_electricity", "gas_share_of_electricity",
        "nuclear_share_of_electricity", "hydro_share_of_electricity", "wind_share_of_electricity",
        "solar_watts_per_person", "crude_oil_production_kbd", "gas_production_bcm",
        "petrol_litres_per_person_year", "co2_per_capita",
    ]),
    ("transport", "Transport", [
        "airports_count", "highest_airport_m", "roadways_km", "road_density_km_per_100km2",
        "railways_km", "rail_density_km_per_1000km2", "waterways_km", "merchant_marine_ships",
    ]),
    ("play", "Football and chess", [
        "football_matches_all_time", "football_home_win_pct", "football_goal_difference",
        "football_opponents_faced", "football_years_playing", "chess_grandmasters",
    ]),
]

# Short-layout selection rule (ONE place, deterministic, never hand-picked per country):
# Start with 12 core staples from Sally's themed sections (filtered to web_republish: allowed
# and non-denied), then fill up to SHORT_TARGET_FACTS (20) with each country's strongest-ranked
# remaining allowed facts with data (lowest rank/n ratio, untied first, then ties <= 2, then
# remaining ties, tie-breaking on rank and axis id), grouped into Sally's themed sections.
SHORT_TARGET_FACTS = 20
SHORT_MAX_FACTS = 25
SHORT_CORE_AXES: tuple[str, ...] = (
    "land_area_km2", "coastline_km", "land_neighbour_count",
    "highest_point_m", "mean_elevation_m", "forest_pct",
    "population", "population_density", "median_age", "life_expectancy",
    "airports_count",
    "football_matches_all_time",
)
SHORT_SECTIONS: list[tuple[str, str, tuple[str, ...]]] = [
    ("size", "Size, sea and borders", ("size",)),
    ("land", "Land and height", ("height-water", "land")),
    ("people", "People", ("people",)),
    ("work", "Food, power and travel", ("economy", "farming", "food", "energy", "transport")),
    ("government", "Government", ("government",)),
    ("play", "Football and chess", ("play",)),
]

# Rule ID -> axes involved, mirroring pipeline/src/sorting_geography_content/fact_consistency.py.
# Prefix rules `share_gt_100:<axis>` and `area_gt_land:<axis>` are resolved dynamically.
RULE_AXES: dict[str, tuple[str, ...]] = {
    "forest_plus_agri_gt_100": ("forest_pct", "agricultural_land_pct"),
    "forest_plus_agri_plus_barren_gt_102": ("forest_pct", "agricultural_land_pct", "barren_land_share"),
    "agri_plus_barren_gt_102": ("agricultural_land_pct", "barren_land_share"),
    "pasture_plus_barren_gt_102": ("pasture_share_of_land", "barren_land_share"),
    "land_cover_sum_gt_102": ("barren_land_share", "grassland_share_pct", "built_up_area_share"),
    "forest_plus_barren_gt_102": ("forest_pct", "barren_land_share"),
    "forest_plus_grassland_plus_barren_gt_102": ("forest_pct", "grassland_share_pct", "barren_land_share"),
    "agri_parts_vs_total": ("arable_land_pct", "permanent_cropland_pct", "pasture_share_of_land", "agricultural_land_pct"),
    "arable_gt_agri": ("arable_land_pct", "agricultural_land_pct"),
    "pasture_gt_agri": ("pasture_share_of_land", "agricultural_land_pct"),
    "arable_plus_permcrop_gt_agri": ("arable_land_pct", "permanent_cropland_pct", "agricultural_land_pct"),
    "planted_forest_gt_forest": ("planted_forest_area_km2", "forest_area_km2"),
    "primary_forest_gt_forest": ("primary_forest_area", "forest_area_km2"),
    "primary_plus_planted_gt_forest": ("primary_forest_area", "planted_forest_area_km2", "forest_area_km2"),
    "protected_forest_gt_forest": ("protected_forest_area_km2", "forest_area_km2"),
    "forest_pct_vs_area_over_land": ("forest_pct", "forest_area_km2", "land_area_km2"),
    "mountain_share_vs_area_over_land": ("mountain_share_pct", "mountain_area_km2", "land_area_km2"),
    "mangrove_gt_forest": ("mangrove_area_km2", "forest_area_km2"),
    "largest_city_gt_population": ("largest_city_population", "population"),
    "largest_city_gt_urban_pop": ("largest_city_population", "population", "urban_population_pct"),
    "capital_gt_population": ("capital_population_proper", "population"),
    "capital_gt_largest_city": ("capital_population_proper", "largest_city_population"),
    "capital_gt_urban_pop": ("capital_population_proper", "population", "urban_population_pct"),
    "migrant_stock_gt_population": ("migrant_stock_total", "population"),
    "foreign_born_share_vs_stock_over_pop": ("foreign_born_share_pct", "migrant_stock_total", "population"),
    "emigrants_pct_vs_total_over_pop": ("emigrants_abroad_pct_of_pop", "emigrants_abroad_total", "population"),
    "refugees_gt_migrant_stock": ("refugees_hosted", "migrant_stock_total"),
    "refugees_gt_10pct_pop": ("refugees_hosted", "population"),
    "cyclone_exposed_gt_population": ("cyclone_wind_exposed_people", "population"),
    "largest_city_share_vs_city_over_pop": ("largest_city_share_of_population", "largest_city_population", "population"),
    "density_vs_pop_over_land": ("population_density", "population", "land_area_km2"),
    "gdp_pc_vs_total_over_pop": ("gdp_per_capita_usd", "gdp_total_usd", "population"),
    "co2_pc_vs_total_over_pop": ("co2_per_capita", "co2_total_mt", "population"),
    "cattle_pp_vs_count_over_pop": ("cattle_per_person", "cattle_count", "population"),
    "arable_pp_vs_arable_pct_land_over_pop": ("arable_land_per_person_ha", "arable_land_pct", "land_area_km2", "population"),
    "freshwater_pc_vs_internal_over_pop": ("freshwater_per_capita", "renewable_water_internal", "population"),
    "road_density_vs_roads_over_land": ("road_density_km_per_100km2", "roadways_km", "land_area_km2"),
    "rail_density_vs_rail_over_land": ("rail_density_km_per_1000km2", "railways_km", "land_area_km2"),
    "coast_per_land_vs_coast_over_land": ("coastline_per_land_area", "coastline_km", "land_area_km2"),
    "pop_growth_vs_components": ("population_growth_rate", "birth_rate", "death_rate", "net_migration", "population"),
    "urban_99_growth_vs_pop_growth": ("urban_population_pct", "urban_growth_rate", "population_growth_rate"),
    "female_share_outside_40_60": ("female_share_of_population",),
    "eia_electricity_shares_gt_101": (
        "coal_share_of_electricity", "gas_share_of_electricity", "hydro_share_of_electricity",
        "nuclear_share_of_electricity", "wind_share_of_electricity",
    ),
    "hydro_plus_wind_gt_renewable_plus_10": ("hydro_share_of_electricity", "wind_share_of_electricity", "renewable_electricity_pct"),
    "fossil_nuclear_plus_renewable_gt_110": (
        "coal_share_of_electricity", "gas_share_of_electricity", "nuclear_share_of_electricity",
        "renewable_electricity_pct",
    ),
    "water_industry_plus_farming_gt_100_5": ("water_for_industry_pct", "water_used_for_farming_pct"),
    "employment_agri_plus_industry_gt_100": ("employment_in_agriculture", "employment_in_industry"),
    "land_neighbours_0_but_boundary_gt_0": ("land_neighbour_count", "land_boundary_km"),
    "land_neighbours_gt_0_but_boundary_0": ("land_neighbour_count", "land_boundary_km"),
    "maize_plus_wheat_gt_cereal": ("maize_production_t", "wheat_production_t", "cereal_production_t"),
    "maize_gt_cereal": ("maize_production_t", "cereal_production_t"),
    "wheat_gt_cereal": ("wheat_production_t", "cereal_production_t"),
    "pork_plus_poultry_gt_meat": ("pork_supply_kg", "poultry_supply_kg", "meat_supply_kg"),
    "football_opponents_gt_matches": ("football_opponents_faced", "football_matches_all_time"),
    "youth_unemployment_lt_0_8x_unemployment": ("youth_unemployment_pct", "unemployment_pct"),
}

# Plain-English FR-55 notes shown alongside clashing DEFINITION / YEAR measures
# (no internal axis ids shown to players). Falls back to the allowlist's `reason`
# if a future rule is added.
PLAIN_CONSISTENCY_NOTES: dict[str, tuple[str, str]] = {
    "forest_plus_agri_plus_barren_gt_102": (
        "Different definitions",
        "Forest cover and agricultural land (FAO land use, where agricultural land includes arid grazing land as permanent pasture) overlap with desert and bare rock (ESA WorldCover 2021 satellite land cover), so their shares can add to more than 100%.",
    ),
    "agri_plus_barren_gt_102": (
        "Different definitions",
        "Agricultural land (FAO land use, which includes arid grazing land as permanent pasture) overlaps with desert and bare rock (ESA WorldCover 2021 satellite land cover), so the same arid land is counted in both.",
    ),
    "pasture_plus_barren_gt_102": (
        "Different definitions",
        "Land used for grazing (FAOSTAT land use, which includes arid grazing land) overlaps with desert and bare rock (ESA WorldCover 2021 satellite land cover).",
    ),
    "share_gt_100:water_stress_pct": (
        "Why this can exceed 100%",
        "Fresh water already used up compares withdrawals with internal renewable water; it exceeds 100% where desalination, groundwater or water reuse supply demand.",
    ),
    "share_gt_100:energy_self_sufficiency_pct": (
        "Why this exceeds 100",
        "Energy made at home per 100 used divides total primary energy production by total consumption, so net energy exporters score above 100.",
    ),
    "foreign_born_share_vs_stock_over_pop": (
        "Different years",
        "Share of people born abroad (%) divides UN DESA mid-2020 migrant stock by UN mid-2020 resident population, whereas Population is World Bank, WDI 2023.",
    ),
    "emigrants_pct_vs_total_over_pop": (
        "Different years",
        "Share of its people living abroad (%) divides UN DESA mid-2020 emigrants by UN mid-2020 resident population, whereas Population is World Bank, WDI 2023.",
    ),
    "pop_growth_vs_components": (
        "Different sources and years",
        "Births and deaths come from CIA World Factbook 2024 (2023 estimates), while population growth and net migration come from UN World Population Prospects 2024 via World Bank, WDI (2023).",
    ),
    "largest_city_gt_urban_pop": (
        "Different definitions",
        "Biggest city uses UN DESA 2025 Degree of Urbanisation city boundaries, whereas urban population (%) uses the country's own national administrative definition (World Bank, WDI 2023).",
    ),
    "capital_gt_urban_pop": (
        "Different definitions",
        "Capital population uses UN DESA 2025 Degree of Urbanisation city boundaries (mid-2025), whereas urban population (%) uses national statistical definitions (World Bank, WDI 2023).",
    ),
    "land_neighbours_0_but_boundary_gt_0": (
        "Different definitions",
        "Land borders (km) from CIA World Factbook 2024 counts boundaries with non-sovereign territories, whereas Number of land borders from GeoNames counts sovereign neighbours only.",
    ),
    "forest_pct_vs_area_over_land": (
        "Different years",
        "Forest cover (%) and forest area are FAO 2020 figures using 2020 land area, whereas Land area is World Bank, WDI 2023.",
    ),
    "maize_plus_wheat_gt_cereal": (
        "Different years",
        "Wheat grown is from 2022 while corn grown and cereal production are from 2023, so their sum can exceed 2023 total cereals.",
    ),
    "wheat_gt_cereal": (
        "Different years",
        "Wheat grown is from 2022 while cereal production is from 2023.",
    ),
    "female_share_outside_40_60": (
        "Why this is below 40%",
        "A large, mostly male expatriate and migrant workforce pushes the female share of the total resident population below 40%.",
    ),
}

SOURCE_RULES: list[tuple[str, str]] = [
    (r"^CIA World Factbook 2024", "CIA World Factbook, 2024 edition"),
    (r"^Derived: CIA World Factbook 2024", "CIA World Factbook and World Bank (derived)"),
    (r"^Derived: GeoNames capital", "GeoNames and Natural Earth (derived)"),
    (r"^Derived: Natural Earth", "Natural Earth (derived)"),
    (r"^Derived: UN WUP 2025", "UN DESA World Urbanization Prospects 2025 and World Bank (derived)"),
    (r"^ESA WorldCover 2021", "ESA WorldCover 2021, via FAOSTAT"),
    (r"^FAO 20\d\d \(via World Bank WDI", "FAO, via World Bank, WDI"),
    (r"^FAO AQUASTAT", "AQUASTAT, via World Bank, WDI"),
    (r"^FAO Food Balance Sheets.*via Our World in Data", "FAO Food Balance Sheets, via Our World in Data"),
    (r"^FAO Food Balance Sheets", "FAO Food Balance Sheets"),
    (r"^FAO Global Forest Resources Assessment 2025", "FAO Global Forest Resources Assessment 2025"),
    (r"^FAO Global Forest Resources Assessment 2020", "FAO Global Forest Resources Assessment 2020"),
    (r"^FAOSTAT Environment/Land Cover.*ESA WorldCover", "ESA WorldCover 2021, via FAOSTAT"),
    (r"^FAOSTAT QCL.*via Our World in Data", "FAOSTAT, via Our World in Data"),
    (r"^FAOSTAT", "FAOSTAT"),
    (r"^GeoNames", "GeoNames"),
    (r"^Holy See official \(Annuario Pontificio\)", "Holy See (Annuario Pontificio), via UN"),
    (r"^IANA Time Zone Database", "IANA Time Zone Database 2026a"),
    (r"^ILO\b.*via World Bank WDI", "ILO, via World Bank, WDI"),
    (r"^JRC Global Human Settlement Layer", "EU JRC Global Human Settlement Layer"),
    (r"^Marine Regions World EEZ v12", "Marine Regions, World EEZ version 12"),
    (r"^Men's international football results", "International football results (martj42)"),
    (r"^Natural Earth 1:50m", "Natural Earth 1:50 million"),
    (r"^Our World in Data \(Global Carbon Project\)", "Global Carbon Project, via Our World in Data"),
    (r"^OurAirports", "OurAirports"),
    (r"^UN DESA International Migrant Stock 2024", "UN DESA International Migrant Stock 2024"),
    (r"^UN DESA Population Division, Database on Household Size", "UN DESA Household Size and Composition"),
    (r"^UN DESA World Urbanization Prospects 2025", "UN DESA World Urbanization Prospects 2025"),
    (r"^UN IGME", "UN IGME, via World Bank, WDI"),
    (r"^UN Statistics Division Demographic Yearbook", "UN Statistics Division, Demographic Yearbook"),
    (r"^UN WPP 2024 via Our World in Data", "UN World Population Prospects 2024, via Our World in Data"),
    (r"^UN World Population Prospects 2024.*via World Bank WDI", "UN World Population Prospects 2024, via World Bank, WDI"),
    (r"^UN World Population Prospects 2024", "UN World Population Prospects 2024"),
    (r"^UN World Urbanization Prospects 2025.*via World Bank WDI", "UN DESA World Urbanization Prospects 2025, via World Bank, WDI"),
    (r"^UN World Urbanization Prospects 2024", "UN World Urbanization Prospects 2024"),
    (r"^UNDP Human Development Report 2025", "UNDP Human Development Report 2025"),
    (r"^US Energy Information Administration", "United States Energy Information Administration"),
    (r"^Wikidata", "Wikidata"),
    (r"^World Bank / ESMAP", "World Bank / ESMAP, via World Bank, WDI"),
    (r"^World Bank Food Prices for Nutrition", "World Bank Food Prices for Nutrition"),
    (r"^World Bank Global Findex 2024", "World Bank Global Findex 2024"),
    (r"^World Bank International Comparison Program 2021", "World Bank, ICP 2021"),
    (r"^World Bank Worldwide Governance Indicators", "World Bank, WGI"),
    (r"^World Bank\b", "World Bank, WDI"),
]

# ONE table of abbreviation expansions for plain-English country sheets (Finding 8).
# Each entry is (short_form, full_form, mode):
#   "always" -> always replace short_form with full_form (short form never shown).
#   "first"  -> expand first appearance on each page to "<full_form> (<short_form>)";
#               later appearances on the same page may use <short_form>.
# Ordered longest/most-specific first so compound forms match before shorter prefixes.
ABBREVIATIONS: list[tuple[str, str, str]] = [
    ("UN DESA", "United Nations Department of Economic and Social Affairs", "first"),
    ("UN IGME", "United Nations Inter-agency Group for Child Mortality Estimation", "first"),
    ("EU JRC", "European Union Joint Research Centre", "first"),
    ("FAOSTAT", "Food and Agriculture Organization statistical database", "first"),
    ("AQUASTAT", "Food and Agriculture Organization water database", "first"),
    ("ESMAP", "Energy Sector Management Assistance Program", "first"),
    ("UNDP", "United Nations Development Programme", "first"),
    ("IANA", "Internet Assigned Numbers Authority", "first"),
    ("FAO", "Food and Agriculture Organization", "first"),
    ("ESA", "European Space Agency", "first"),
    ("ILO", "International Labour Organization", "first"),
    ("CIA", "Central Intelligence Agency", "first"),
    ("WDI", "World Development Indicators", "first"),
    ("WGI", "Worldwide Governance Indicators", "first"),
    ("WUP", "World Urbanization Prospects", "first"),
    ("ICP", "International Comparison Program", "first"),
    ("EEZ", "Exclusive Economic Zone", "first"),
    ("GDP", "gross domestic product", "first"),
    ("DRC", "Democratic Republic of the Congo", "first"),
    ("CO₂", "carbon dioxide", "first"),
    ("US$", "United States dollars", "first"),
    ("kWh", "kilowatt-hours", "always"),
    ("kcal", "kilocalories", "always"),
    ("km²", "square kilometres", "first"),
    ("km³", "cubic kilometres", "first"),
    ("km", "kilometres", "first"),
    ("m³", "cubic metres", "first"),
    ("mm", "millimetres", "first"),
    ("kg", "kilograms", "first"),
    ("ha", "hectares", "always"),
    ("yr", "year", "always"),
    ("UN", "United Nations", "first"),
    ("US", "United States", "first"),
    ("m", "metres", "first"),
]


def _abbr_token_re(short: str) -> re.Pattern[str]:
    lb = r"(?<![A-Za-z0-9_'\u2019])"
    la = r"(?![A-Za-z0-9_²³₂$])" if short == "US" else r"(?![A-Za-z0-9_²³₂])"
    return re.compile(lb + re.escape(short) + la)


_ABBR_BY_SHORT: dict[str, tuple[str, str]] = {short: (full, mode) for short, full, mode in ABBREVIATIONS}
_ABBR_COMBINED_RE = re.compile("|".join(_abbr_token_re(short).pattern for short, _, _ in ABBREVIATIONS))
_CONGO_DRC_PAT = r"(?<![A-Za-z0-9_'\u2019])Congo\s+\(DRC\)"
_EXPAND_COMBINED_RE = re.compile(_CONGO_DRC_PAT + "|" + _ABBR_COMBINED_RE.pattern)
_ABBR_INTRO_RE: dict[str, re.Pattern[str]] = {
    short: re.compile(r"(?<![A-Za-z0-9_])(?i:" + re.escape(full) + r")\s+\(" + re.escape(short) + r"\)")
    for short, full, mode in ABBREVIATIONS
    if mode == "first"
}


class AbbrevExpander:
    """Expand abbreviations in page reading order so every short form is defined at first use."""

    def __init__(self) -> None:
        self.seen: set[str] = set()

    def expand(self, text: str, *, capitalize_start: bool = True) -> str:
        if not text:
            return text

        def _repl(m: re.Match[str]) -> str:
            matched = m.group(0)
            if matched != "DRC" and matched.startswith("Congo") and matched.endswith("(DRC)"):
                if "DRC" in self.seen:
                    return matched
                self.seen.add("DRC")
                return "Democratic Republic of the Congo (DRC)"
            short = matched
            full, mode = _ABBR_BY_SHORT[short]
            use_full = full
            if capitalize_start and full[0].islower():
                prefix = text[:m.start()]
                if not prefix or re.search(r"(?:^|[.:?!]\s+)$", prefix):
                    use_full = full[0].upper() + full[1:]
            if mode == "always":
                return use_full
            if short in self.seen:
                return short
            self.seen.add(short)
            return f"{use_full} ({short})"

        return _EXPAND_COMBINED_RE.sub(_repl, text)


# Custom locator map frames for countries with distant overseas territories or
# antimeridian crossings so every map is well-framed and honest in its caption.
# Format: ISO -> (lon0, lon1, lat0, lat1, shift_mode, caption_note)
# shift_mode: None | "east" (lon < -30 -> +360, for RU) | "west" (lon > 100 -> -360, for US)
MAP_FRAMES: dict[str, tuple[float, float, float, float, str | None, str]] = {
    "AU": (108.0, 159.0, -45.5, -8.5, None, "Mainland Australia and Tasmania shown."),
    "CA": (-146.0, -48.0, 40.0, 84.0, None, "Canada as the game counts it."),
    "FJ": (175.0, 184.0, -21.0, -12.0, "east", "Fiji as the game counts it."),
    "FR": (-8.5, 13.0, 40.5, 52.2, None, "Metropolitan France and Corsica shown; figures count the whole country."),
    "KI": (168.0, 212.0, -14.0, 8.0, "east", "Kiribati as the game counts it."),
    "NL": (1.5, 9.0, 49.8, 54.5, None, "The European Netherlands shown."),
    "RU": (14.0, 196.0, 38.0, 80.5, "east", "Russia as the game counts it."),
    "US": (-172.0, -62.0, 17.0, 73.0, "west", "The 50 states of the United States shown."),
    "ZA": (12.0, 37.5, -36.5, -20.5, None, "Mainland South Africa shown."),
}

COUNTRY_CONST = re.compile(
    r"^\s*const\s+Set<String>\s+kCountrySheetCountries\s*=\s*<String>\{([^}]*)\}\s*;",
    re.M,
)
ISO_RE = re.compile(r"[a-z]{2}")
ISO_UPPER_RE = re.compile(r"[A-Z]{2}")
BAD_LITERAL_RE = re.compile(r"\b(?:null|NULL|NaN|undefined)\b")
STRAY_NONE_RE = re.compile(r"\bNone\b(?!\s*\(island\))")
MAP_HINT_LOCAL = "Tap the map to see where it is in the world"
MAP_HINT_WORLD = "Tap the map to zoom back in"
THIRD_PARTY_FONT_RE = re.compile(
    r"fonts\.googleapis\.com|fonts\.gstatic\.com|use\.typekit\.net|fonts\.bunny\.net",
    re.I,
)
DAILY_LEAK_RE = re.compile(
    r"\btoday'?s\s+daily\b|\bdaily\s+(?:answer|question|puzzle|challenge)\b",
    re.I,
)


def _is_valid_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


class SheetError(Exception):
    pass


# ---------------------------------------------------------------------------
# Git helpers (read game repo without checking anything out)
# ---------------------------------------------------------------------------

def require_ref(game: pathlib.Path, ref: str) -> None:
    r = subprocess.run(
        ["git", "-C", str(game), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise SheetError(f"{game}: not a git repo with a commit at {ref!r}")


def game_show(game: pathlib.Path, ref: str, path: str) -> str | None:
    r = subprocess.run(["git", "-C", str(game), "show", f"{ref}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None


def game_show_bytes(game: pathlib.Path, ref: str, path: str) -> bytes | None:
    r = subprocess.run(["git", "-C", str(game), "show", f"{ref}:{path}"], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def parse_game_countries(dart: str) -> list[str] | None:
    """Parse `const Set<String> kCountrySheetCountries = <String>{'au', ...};`."""
    found = COUNTRY_CONST.findall(dart)
    if len(found) != 1:
        return None
    body = found[0].strip()
    if not body:
        return []
    parts = [p.strip() for p in body.rstrip(",").split(",")]
    isos: list[str] = []
    for p in parts:
        m = re.fullmatch(r"'([^']*)'", p)
        if not m or not ISO_RE.fullmatch(m.group(1)) or m.group(1) in isos:
            return None
        isos.append(m.group(1))
    return isos


# ---------------------------------------------------------------------------
# Stdlib YAML parsers for axes.yaml, fields.yaml and fact_consistency_allowlist.yaml
# (no PyYAML required in CI)
# ---------------------------------------------------------------------------

def _strip_yaml_scalar(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith('"'):
        m = re.match(r'^"((?:[^"\\]|\\.)*)"', raw)
        return m.group(1) if m else raw
    if raw.startswith("'"):
        m = re.match(r"^'([^']*)'", raw)
        return m.group(1) if m else raw
    return raw.split("#", 1)[0].strip()


def parse_yaml_top_entries(text: str, section: str) -> dict[str, dict[str, str]]:
    """Parse top-level entries under `section:` in axes.yaml or fields.yaml."""
    out: dict[str, dict[str, str]] = {}
    in_sec = False
    cur: str | None = None
    for line in text.splitlines():
        if not in_sec:
            if re.match(rf"^{re.escape(section)}:\s*(#.*)?$", line):
                in_sec = True
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*:\s*", line):
            break
        m = re.match(r"^  ([A-Za-z0-9_]+):\s*(#.*)?$", line)
        if m:
            name = m.group(1)
            if name.startswith("_"):
                cur = None
            else:
                cur = name
                out[cur] = {}
            continue
        if cur is not None:
            kv = re.match(r"^    ([a-z_]+):\s*(.*)$", line)
            if kv:
                out[cur][kv.group(1)] = _strip_yaml_scalar(kv.group(2))
    return out


def parse_web_republish(axes_yaml: str, fields_yaml: str) -> dict[str, str]:
    """Return axis_id -> web_republish ('allowed' | 'flag' | 'forbidden'). Fail closed.

    Axes marked `parked: true` are excluded so they are treated like axes not in the
    dataset: never expected, never rendered, and refused if injected onto a sheet.
    """
    axes = parse_yaml_top_entries(axes_yaml, "axes")
    fields = {
        k: v for k, v in parse_yaml_top_entries(fields_yaml, "fields").items()
        if v.get("role") == "sort_axis"
    }
    overlap = set(axes) & set(fields)
    if overlap:
        raise SheetError(f"duplicate sort axes across axes.yaml and fields.yaml: {sorted(overlap)}")
    combined = {**axes, **fields}
    if not combined:
        raise SheetError("no sort axes found in axes.yaml / fields.yaml")
    policy: dict[str, str] = {}
    for ax, cfg in sorted(combined.items()):
        raw_parked = cfg.get("parked", "").strip().lower()
        if raw_parked == "true":
            continue
        if raw_parked not in ("", "false"):
            raise SheetError(f"{ax}: invalid parked={cfg.get('parked')!r} (must be true or false)")
        wr = cfg.get("web_republish", "")
        if wr not in {"allowed", "flag", "forbidden"}:
            raise SheetError(f"{ax}: missing or invalid web_republish={wr!r} (Story 18.7)")
        policy[ax] = wr
    return policy


def parse_allowlist_yaml(text: str) -> list[dict]:
    """Parse pipeline/fact_consistency_allowlist.yaml entries using stdlib only."""
    entries: list[dict] = []
    in_entries = False
    cur: dict | None = None
    block_key: str | None = None
    block_lines: list[str] = []

    def finish_block() -> None:
        nonlocal block_key, block_lines
        if cur is not None and block_key is not None:
            cur[block_key] = " ".join(ln.strip() for ln in block_lines if ln.strip())
        block_key = None
        block_lines = []

    for line in text.splitlines():
        if not in_entries:
            if re.match(r"^entries:\s*(#.*)?$", line):
                in_entries = True
            continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*:\s*", line):
            finish_block()
            break
        if block_key is not None:
            if line.startswith("      ") or not line.strip():
                block_lines.append(line)
                continue
            finish_block()
        m_item = re.match(r"^  -\s+([a-z_]+):\s*(.*)$", line)
        if m_item:
            if cur is not None:
                entries.append(cur)
            cur = {}
            k, v = m_item.group(1), m_item.group(2)
            cur[k] = _strip_yaml_scalar(v)
            continue
        if cur is not None:
            m_kv = re.match(r"^    ([a-z_]+):\s*(.*)$", line)
            if m_kv:
                k, raw_v = m_kv.group(1), m_kv.group(2).strip()
                if raw_v in (">-", ">", "|-", "|"):
                    block_key = k
                    block_lines = []
                elif raw_v.startswith("[") and raw_v.endswith("]"):
                    inner = raw_v[1:-1].strip()
                    cur[k] = [p.strip().strip("'\"") for p in inner.split(",") if p.strip()] if inner else []
                else:
                    cur[k] = _strip_yaml_scalar(raw_v)
    finish_block()
    if cur is not None:
        entries.append(cur)

    for e in entries:
        verdict = e.get("verdict")
        if verdict not in {"DEFINITION", "YEAR"}:
            raise SheetError(f"fact_consistency_allowlist.yaml: invalid verdict {verdict!r} on rule {e.get('rule')!r}")
        if not e.get("reason"):
            raise SheetError(f"fact_consistency_allowlist.yaml: missing reason on rule {e.get('rule')!r}")
    return entries


def axes_for_rule(rule_id: str) -> tuple[str, ...]:
    if rule_id in RULE_AXES:
        return RULE_AXES[rule_id]
    if rule_id.startswith("share_gt_100:"):
        return (rule_id.split(":", 1)[1],)
    if rule_id.startswith("area_gt_land:"):
        return (rule_id.split(":", 1)[1], "land_area_km2")
    raise SheetError(f"fact_consistency_allowlist.yaml: unknown rule_id {rule_id!r}; add it to RULE_AXES")


def load_deny_list(root: pathlib.Path = ROOT) -> dict[str, str]:
    p = root / DENY_FILE
    if not p.is_file():
        raise SheetError(f"{DENY_FILE} is missing")
    data = json.loads(p.read_text(encoding="utf-8"))
    denied = data.get("denied")
    if not isinstance(denied, list):
        raise SheetError(f"{DENY_FILE}: 'denied' must be a list")
    out: dict[str, str] = {}
    for item in denied:
        if not isinstance(item, dict) or not item.get("axis") or not item.get("reason"):
            raise SheetError(f"{DENY_FILE}: each entry needs 'axis' and 'reason'")
        out[str(item["axis"])] = str(item["reason"])
    return out


# ---------------------------------------------------------------------------
# Formatting & metadata helpers (matching Sally's Direction A)
# ---------------------------------------------------------------------------

def ordinal(n: int, lang: str = "en") -> str:
    """Format a 1-based rank as an ordinal in the page's language (one function everywhere a rank is shown)."""
    if lang == "en":
        s = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
        return f"{n}{s}"
    if lang == "de":
        return f"{n}."
    if lang == "pt-PT":
        return f"{n}.\u00ba"
    if lang == "nl":
        return f"{n}e"
    if lang == "es-419":
        return f"{n}.\u00ba"
    if lang == "fr":
        return f"{n}er" if n == 1 else f"{n}e"
    if lang == "ja":
        return f"{n}\u4f4d"
    if lang == "it":
        return f"{n}\u00ba"
    if lang == "ru":
        return f"\u2116 {n}"
    raise SheetError(f"unsupported ordinal language: {lang!r}")


def split_name(label: str) -> tuple[str, str]:
    m = re.match(r"^(.*?)\s*(?:\(([^()]*)\)|（([^（）]*)）)\s*$", label)
    if not m:
        return (label, "")
    return (m.group(1), m.group(2) if m.group(2) is not None else m.group(3))


def _strip_pct_from_unit(disp_unit: str, canon_unit: str, lang: str = "en") -> str:
    """Strip the % sign from a display unit when the formatted value already includes %."""
    if not canon_unit.startswith("%"):
        return disp_unit
    if disp_unit.startswith("%"):
        return disp_unit[1:].strip()
    if lang != "en" and disp_unit.endswith("%"):
        return disp_unit[:-1].strip()
    return disp_unit


def _decimal_sep_for(lang: str) -> str:
    return "." if lang in {"en", "es-419", "ja"} else ","


def _group_sep_for(lang: str) -> str:
    if lang in {"en", "es-419", "ja"}:
        return ","
    if lang in {"de", "it", "nl"}:
        return "."
    return "\u00a0"


class CldrSheetFormatter:
    """CLDR number, date, territory and list formatting for one non-English language via scripts/cldr.mjs."""

    def __init__(
        self,
        lang: str,
        *,
        date_iso: str | None = None,
        territories: tuple[str, ...] = (),
        prewarm_specs: list[dict] | None = None,
    ) -> None:
        self.lang = lang
        payload: dict = {"lang": lang}
        if date_iso:
            payload["date_iso"] = date_iso
        if territories:
            payload["territories"] = list(territories)
        specs = prewarm_specs or []
        if specs:
            payload["numbers"] = specs
        res = site_i18n.cldr_batch(payload)
        self.date: str | None = res.get("date")
        self.decimal_sep: str = res.get("decimal_sep", _decimal_sep_for(lang))
        self.group_sep: str = res.get("group_sep", _group_sep_for(lang))
        self.list_sep: str = res.get("list_sep", "、" if lang.split("-")[0] == "ja" else ", ")
        self.territories: dict[str, str] = res.get("territories") or {}
        self._cache: dict[tuple[float, str, int | None, bool], str] = {}
        for spec, formatted in zip(specs, res.get("numbers") or []):
            key = (float(spec["v"]), str(spec.get("unit", "")), spec.get("d"), bool(spec.get("compact", False)))
            self._cache[key] = formatted

    def fmt_one(self, v: float | int, canon_unit: str, *, d: int | None = None, compact: bool = False) -> str:
        key = (float(v), canon_unit, d, compact)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        spec: dict = {"v": v, "unit": canon_unit}
        if d is not None:
            spec["d"] = d
        if compact:
            spec["compact"] = True
        res = site_i18n.cldr_batch({"lang": self.lang, "numbers": [spec]})
        val = res["numbers"][0]
        self._cache[key] = val
        return val

    def fmt_many(self, specs: list[tuple[float | int, str, int | None, bool]]) -> list[str]:
        missing_idx: list[int] = []
        missing_payload: list[dict] = []
        out: list[str] = [""] * len(specs)
        for i, (v, cu, d, compact) in enumerate(specs):
            key = (float(v), cu, d, compact)
            hit = self._cache.get(key)
            if hit is not None:
                out[i] = hit
            else:
                missing_idx.append(i)
                sp: dict = {"v": v, "unit": cu}
                if d is not None:
                    sp["d"] = d
                if compact:
                    sp["compact"] = True
                missing_payload.append(sp)
        if missing_payload:
            res = site_i18n.cldr_batch({"lang": self.lang, "numbers": missing_payload})
            for i, formatted in zip(missing_idx, res["numbers"]):
                v, cu, d, compact = specs[i]
                self._cache[(float(v), cu, d, compact)] = formatted
                out[i] = formatted
        return out

    def territory_name(self, code: str) -> str | None:
        if code not in self.territories:
            res = site_i18n.cldr_batch({"lang": self.lang, "territories": [code]})
            self.territories.update(res.get("territories") or {})
        return self.territories.get(code)


def normalize_unit(unit: str) -> str:
    """Normalize awkward raw ARB unit strings into clean plain-English units (Finding 7)."""
    u = unit.strip()
    if u == "annual %":
        return "% a year"
    if u == "$ a person":
        return "dollars a person"
    if u == "kg per person/yr":
        return "kg per person a year"
    if u == "litres/yr":
        return "litres a year"
    if u == "m/1,000 km²":
        return "m per 1,000 km²"
    if u == "people/km²":
        return "people per km²"
    return u


def fmt_plain(v: float | int, unit: str, *, lang: str = "en", cldr_fmt: CldrSheetFormatter | None = None) -> str:
    """Plain-text formatted value (uses ASCII '-' before HTML conversion to &minus;). Keyed off canonical English unit."""
    if lang != "en":
        if cldr_fmt is None:
            cldr_fmt = CldrSheetFormatter(lang)
        return cldr_fmt.fmt_one(v, unit)
    if unit.startswith("%"):
        if v == 0:
            return "0%"
        if abs(v) < 0.001:
            return "< 0.001%" if v > 0 else "> -0.001%"
        if abs(v) < 0.01:
            return f"{v:.3f}%"
        if abs(v) < 0.1:
            return f"{v:.2f}%"
        return f"{v:.1f}%"
    if abs(v) >= 1_000_000_000_000:
        return f"{v / 1e12:,.2f} trillion"
    if abs(v) >= 10_000_000_000 and unit == "US$":
        return f"{v / 1e9:,.1f} billion"
    if isinstance(v, int) or float(v).is_integer():
        return f"{int(round(v)):,}"
    if abs(v) >= 100:
        return f"{round(v):,}"
    if unit in {"$ a person", "dollars a person"}:
        return f"{v:.2f}"
    if 0 < abs(v) < 0.0001:
        return "< 0.0001" if v > 0 else "> -0.0001"
    if 0 < abs(v) < 0.01:
        return f"{v:.4f}".rstrip("0").rstrip(".")
    if 0 < abs(v) < 0.1:
        return f"{v:.3f}".rstrip("0").rstrip(".")
    if 0 < abs(v) < 1:
        return f"{v:.2f}"
    return f"{v:.1f}"


def fmt_html(v: float | int, unit: str, *, lang: str = "en", cldr_fmt: CldrSheetFormatter | None = None) -> str:
    return html.escape(fmt_plain(v, unit, lang=lang, cldr_fmt=cldr_fmt)).replace("-", "&minus;")


def fmt_plain_to_html(s: str) -> str:
    return html.escape(s).replace("-", "&minus;")


def _formatted_decimals(s: str, lang: str = "en") -> int:
    dsep = _decimal_sep_for(lang)
    m = re.search(re.escape(dsep) + r"(\d+)", s)
    return len(m.group(1)) if m else 0


def _format_at_decimals(
    vals: list[float | int],
    unit: str,
    d: int,
    *,
    lang: str = "en",
    cldr_fmt: CldrSheetFormatter | None = None,
) -> list[str]:
    use_pct = unit.startswith("%")
    use_tril = not use_pct and any(abs(v) >= 1_000_000_000_000 for v in vals)
    use_bil = not use_pct and not use_tril and unit == "US$" and any(abs(v) >= 10_000_000_000 for v in vals)
    if lang != "en":
        if cldr_fmt is None:
            cldr_fmt = CldrSheetFormatter(lang)
        compact = use_tril or use_bil
        return cldr_fmt.fmt_many([(v, unit, d, compact) for v in vals])
    if use_pct:
        return [f"{v:.{d}f}%" for v in vals]
    if use_tril:
        return [f"{v / 1e12:,.{d}f} trillion" for v in vals]
    if use_bil:
        return [f"{v / 1e9:,.{d}f} billion" for v in vals]
    return [f"{v:,.{d}f}" for v in vals]


def _rank_key(v: float | int, unit: str) -> float:
    """Canonical tie-resolution value shared by fact cards and mini-boards (host-independent).

    Rounds at the maximum display precision allowed on mini-boards so that float noise
    (e.g. 8.300000 vs 8.299999) and sub-hundredth jitter (e.g. 98.164 vs 98.159)
    produce the exact same rank and tie count on every fact card and every mini-board.
    """
    if unit.startswith("%"):
        d = 4 if abs(v) < 0.001 else (3 if abs(v) < 0.01 else 2)
        return float(f"{float(v):.{d}f}")
    if abs(v) >= 1_000_000_000_000:
        return float(f"{float(v) / 1e12:.4f}") * 1e12
    if abs(v) >= 10_000_000_000 and unit == "US$":
        return float(f"{float(v) / 1e9:.3f}") * 1e9
    d = 4 if abs(v) < 0.01 else (3 if abs(v) < 0.1 else 2)
    return float(f"{float(v):.{d}f}")


def _board_max_decimals(vals: list[float | int], unit: str) -> int:
    """Maximum decimal places allowed on a mini-board for these values (independent of host page)."""
    if unit.startswith("%"):
        if any(0 < abs(v) < 0.001 for v in vals):
            return 4
        if any(0 < abs(v) < 0.01 for v in vals):
            return 3
        return 2
    if any(abs(v) >= 1_000_000_000_000 for v in vals):
        return 4
    if unit == "US$" and any(abs(v) >= 10_000_000_000 for v in vals):
        return 3
    if any(0 < abs(v) < 0.01 for v in vals):
        return 4
    if any(0 < abs(v) < 0.1 for v in vals):
        return 3
    return 2


def format_board_values(
    rows: list[tuple[int, str, float | int]],
    unit: str,
    card_val: str | None = None,
    *,
    lang: str = "en",
    cldr_fmt: CldrSheetFormatter | None = None,
) -> tuple[list[str], list[int]]:
    """Format mini-board values using one host-independent precision rule.

    Returns (formatted_values, display_ranks). Values with the same `_rank_key(v, unit)`
    are treated as ties and share the same display rank; distinct ranks that collide at
    default display precision step up to at most `_board_max_decimals(vals, unit)`.
    """
    del card_val  # host-independent: never depends on the host page's card decimals
    vals = [v for _, _, v in rows]
    orig_ranks = [r for r, _, _ in rows]
    rkeys = [_rank_key(v, unit) for v in vals]
    disp_ranks = list(orig_ranks)
    for i in range(1, len(rkeys)):
        if rkeys[i] == rkeys[i - 1]:
            disp_ranks[i] = disp_ranks[i - 1]
    default = [fmt_plain(v, unit, lang=lang, cldr_fmt=cldr_fmt) for v in vals]

    def has_distinct_collision(strs: list[str]) -> bool:
        for i in range(len(vals)):
            for j in range(i + 1, len(vals)):
                if rkeys[i] != rkeys[j] and strs[i] == strs[j]:
                    return True
        return False

    if not has_distinct_collision(default):
        return default, disp_ranks

    max_dec = _board_max_decimals(vals, unit)
    chosen = _format_at_decimals(vals, unit, max_dec, lang=lang, cldr_fmt=cldr_fmt)
    for d in range(1, max_dec + 1):
        cand = _format_at_decimals(vals, unit, d, lang=lang, cldr_fmt=cldr_fmt)
        if not has_distinct_collision(cand):
            chosen = cand
            break
    return chosen, disp_ranks


def short_source(decl: str) -> str:
    for pat, name in SOURCE_RULES:
        if re.search(pat, decl):
            return name
    raise SheetError(f"no short source mapping for declared_source: {decl!r}")


def host_label(url: str) -> str:
    h = urlparse(url).netloc.replace("www.", "")
    if h == "web.archive.org":
        return "web.archive.org (cia.gov)"
    return h


def format_version_date(iso_date: str) -> str:
    d = datetime.date.fromisoformat(iso_date)
    return f"{d.day} {d.strftime('%B')} {d.year}"


def ic_globe(cls: str = "ic") -> str:
    return (
        f'<svg class="{cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9.5"></circle>'
        '<path d="M2.5 12h19M12 2.5c2.6 2.8 3.9 6 3.9 9.5s-1.3 6.7-3.9 9.5c-2.6-2.8-3.9-6-3.9-9.5s1.3-6.7 3.9-9.5z"></path>'
        '</svg>'
    )


def ic_back() -> str:
    return (
        '<svg viewBox="0 0 24 24" class="ic" aria-hidden="true">'
        '<path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round"></path></svg>'
    )


def flag_img(iso: str, cls: str = "", w: int = 32, h: int = 24, lazy: bool = True, prefix: str = "../../") -> str:
    extra = f" {cls}" if cls else ""
    ld = ' loading="lazy"' if lazy else ""
    return f'<img class="flag{extra}" src="{prefix}images/flags/{iso.lower()}.svg" alt="" width="{w}" height="{h}"{ld}>'


# ---------------------------------------------------------------------------
# Locator map SVG from Natural Earth 1:50m (public domain)
# ---------------------------------------------------------------------------

def _shift_lon(lon: float, mode: str | None) -> float:
    if mode == "east" and lon < -30.0:
        return lon + 360.0
    if mode == "west" and lon > 100.0:
        return lon - 360.0
    return lon


def _feature_polys(feat: dict) -> list:
    g = feat["geometry"]
    return g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]


def _auto_frame(feats: list[dict], iso: str) -> tuple[float, float, float, float, str | None, str]:
    if iso in MAP_FRAMES:
        return MAP_FRAMES[iso]
    # Pick non-dependency features when available, and frame around the main
    # landmass + nearby islands within 15 deg.
    primary = [f for f in feats if f["properties"].get("TYPE") != "Dependency"] or feats
    all_polys = [poly for f in primary for poly in _feature_polys(f)]
    bboxes = []
    for poly in all_polys:
        ring = poly[0]
        lons = [pt[0] for pt in ring]
        lats = [pt[1] for pt in ring]
        span = (max(lons) - min(lons)) * (max(lats) - min(lats))
        bboxes.append((span, min(lons), max(lons), min(lats), max(lats)))
    bboxes.sort(reverse=True)
    _, m_lon0, m_lon1, m_lat0, m_lat1 = bboxes[0]
    keep = [b for b in bboxes if b[1] <= m_lon1 + 12 and b[2] >= m_lon0 - 12 and b[3] <= m_lat1 + 12 and b[4] >= m_lat0 - 12]
    lon0 = min(b[1] for b in keep)
    lon1 = max(b[2] for b in keep)
    lat0 = min(b[3] for b in keep)
    lat1 = max(b[4] for b in keep)
    mid_lat = (lat0 + lat1) / 2.0
    cos_lat = max(0.25, math.cos(math.radians(mid_lat)))
    w_deg = max(lon1 - lon0, 3.0)
    h_deg = max(lat1 - lat0, 2.0)
    pad_lon = max(w_deg * 0.35, 2.0)
    pad_lat = max(h_deg * 0.35, 1.5)
    lon0 -= pad_lon
    lon1 += pad_lon
    lat0 = max(-85.0, lat0 - pad_lat)
    lat1 = min(85.0, lat1 + pad_lat)
    # Adjust aspect ratio to ~1.85:1 (560x300) matching Sally's locator map.
    target = 560.0 / 300.0
    cur_w = (lon1 - lon0) * cos_lat
    cur_h = lat1 - lat0
    if cur_w / cur_h < target:
        need = target * cur_h / cos_lat
        delta = (need - (lon1 - lon0)) / 2.0
        lon0 -= delta
        lon1 += delta
    else:
        need = cur_w / target
        delta = (need - (lat1 - lat0)) / 2.0
        lat0 = max(-85.0, lat0 - delta)
        lat1 = min(85.0, lat1 + delta)
    return (lon0, lon1, lat0, lat1, None, "")


WORLD_W = 560.0
WORLD_H = 280.0
WORLD_PAD = 12.0
WORLD_LON0 = -180.0
WORLD_LON1 = 180.0
WORLD_LAT0 = -60.0
WORLD_LAT1 = 85.0


def _world_proj(lon: float, lat: float) -> tuple[float, float]:
    clamped_lat = max(WORLD_LAT0, min(WORLD_LAT1, lat))
    x = WORLD_PAD + (lon - WORLD_LON0) / (WORLD_LON1 - WORLD_LON0) * (WORLD_W - 2.0 * WORLD_PAD)
    y = WORLD_PAD + (WORLD_LAT1 - clamped_lat) / (WORLD_LAT1 - WORLD_LAT0) * (WORLD_H - 2.0 * WORLD_PAD)
    return (x, y)


def _world_graticule_d() -> str:
    parts: list[str] = []
    for lon in (-120.0, -60.0, 0.0, 60.0, 120.0):
        x, _ = _world_proj(lon, 0.0)
        parts.append(f"M{x:.0f} 0V{WORLD_H:.0f}")
    for lat in (-30.0, 0.0, 30.0, 60.0):
        _, y = _world_proj(0.0, lat)
        parts.append(f"M0 {y:.0f}H{WORLD_W:.0f}")
    return "".join(parts)


_WORLD_GRAT_D = _world_graticule_d()


def _encode_int_ring(pts: list[tuple[int, int]]) -> str:
    """Encode an integer-coordinate closed ring compactly using relative lineto deltas."""
    x0, y0 = pts[0]
    deltas = []
    px, py = x0, y0
    for ix, iy in pts[1:]:
        deltas.append(f"{ix - px} {iy - py}")
        px, py = ix, iy
    return f"M{x0} {y0}l{' '.join(deltas)}z"


def _build_world_land_d(geo: dict) -> str:
    """Build one shared simplified world land layer from Natural Earth GeoJSON."""
    out: list[str] = []
    for feat in geo["features"]:
        if feat["properties"].get("ISO_A2_EH") == "AQ":
            continue
        for poly in _feature_polys(feat):
            ring = poly[0]
            lons = [pt[0] for pt in ring]
            lats = [pt[1] for pt in ring]
            if max(lons) - min(lons) > 180.0 or max(lats) < WORLD_LAT0:
                continue
            x0, y1 = _world_proj(min(lons), min(lats))
            x1, y0 = _world_proj(max(lons), max(lats))
            if (x1 - x0) < 4.0 and (y1 - y0) < 4.0:
                continue
            pts: list[tuple[int, int]] = []
            last: tuple[float, float] | None = None
            for lon, lat in ring:
                x, y = _world_proj(lon, lat)
                if last is not None and abs(x - last[0]) < 4.8 and abs(y - last[1]) < 4.8:
                    continue
                ix, iy = round(x), round(y)
                if not pts or pts[-1] != (ix, iy):
                    pts.append((ix, iy))
                last = (x, y)
            if len(pts) > 1 and pts[-1] == pts[0]:
                pts.pop()
            if len(set(pts)) >= 3:
                out.append(_encode_int_ring(pts))
    return "".join(out)


def _world_target_and_marker(iso_feats: list[dict], iso: str) -> tuple[str, str]:
    """Return (target_path_d, marker_svg) for the world-context view."""
    primary = [f for f in iso_feats if f["properties"].get("TYPE") != "Dependency"] or iso_feats
    target_feats = [f for f in iso_feats if f["properties"].get("TYPE") != "Dependency" or iso not in {"AU"}]
    target_parts: list[str] = []

    def _wring_int(ring: list, tol: float) -> str:
        pts: list[tuple[int, int]] = []
        last: tuple[float, float] | None = None
        for lon, lat in ring:
            x, y = _world_proj(lon, lat)
            if last is not None and abs(x - last[0]) < tol and abs(y - last[1]) < tol:
                continue
            ix, iy = round(x), round(y)
            if not pts or pts[-1] != (ix, iy):
                pts.append((ix, iy))
            last = (x, y)
        if len(pts) > 1 and pts[-1] == pts[0]:
            pts.pop()
        if len(set(pts)) < 3:
            return ""
        return _encode_int_ring(pts)

    valid_rings: list[list] = []
    for feat in target_feats:
        for poly in _feature_polys(feat):
            ring = poly[0]
            lons = [pt[0] for pt in ring]
            lats = [pt[1] for pt in ring]
            if max(lons) - min(lons) > 180.0 or max(lats) < WORLD_LAT0:
                continue
            valid_rings.append(ring)
            x0, y1 = _world_proj(min(lons), min(lats))
            x1, y0 = _world_proj(max(lons), max(lats))
            if (x1 - x0) < 2.0 and (y1 - y0) < 2.0:
                continue
            d = _wring_int(ring, 2.8)
            if d:
                target_parts.append(d)

    # For microstates/atolls smaller than 2px on the world map, keep one fallback ring
    # alongside the locator ring+dot so the target path is never empty when representable.
    if not target_parts and valid_rings:
        pts_f: list[tuple[str, str]] = []
        for lon, lat in valid_rings[0]:
            x, y = _world_proj(lon, lat)
            pt = (f"{x:.1f}", f"{y:.1f}")
            if not pts_f or pts_f[-1] != pt:
                pts_f.append(pt)
        if len(pts_f) > 1 and pts_f[-1] == pts_f[0]:
            pts_f.pop()
        if len(set(pts_f)) >= 3:
            target_parts.append("M" + "L".join(f"{sx} {sy}" for sx, sy in pts_f) + "Z")

    bboxes: list[tuple[float, float, float, float, float]] = []
    for feat in primary:
        for poly in _feature_polys(feat):
            ring = poly[0]
            lons = [pt[0] for pt in ring]
            lats = [pt[1] for pt in ring]
            if max(lons) - min(lons) > 180.0 or max(lats) < WORLD_LAT0:
                continue
            span = (max(lons) - min(lons)) * (max(lats) - min(lats))
            bboxes.append((span, min(lons), max(lons), min(lats), max(lats)))
    marker_svg = ""
    if bboxes:
        bboxes.sort(reverse=True)
        _, m_lon0, m_lon1, m_lat0, m_lat1 = bboxes[0]
        wx, wy = _world_proj((m_lon0 + m_lon1) / 2.0, (m_lat0 + m_lat1) / 2.0)
        marker_svg = (
            f'<circle cx="{wx:.1f}" cy="{wy:.1f}" r="9" '
            'style="fill:var(--map-pt);fill-opacity:.22;stroke:var(--map-pt);stroke-width:1.8"></circle>'
            f'<circle cx="{wx:.1f}" cy="{wy:.1f}" r="3" '
            'style="fill:var(--map-pt);stroke:var(--map-sea);stroke-width:1.2"></circle>'
        )
    return "".join(target_parts), marker_svg


def render_locator_map(
    iso: str,
    cname: str,
    capital: str | None,
    cap_lat: float | None,
    cap_lon: float | None,
    geo: dict,
    *,
    world_land_d: str | None = None,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> str:
    iso_feats = [f for f in geo["features"] if f["properties"].get("ISO_A2_EH") == iso]
    if not iso_feats:
        raise SheetError(f"{iso}: no feature in Natural Earth GeoJSON")
    lon0, lon1, lat0, lat1, shift_mode, _frame_note = _auto_frame(iso_feats, iso)
    mid_lat = (lat0 + lat1) / 2.0
    cos_lat = max(0.25, math.cos(math.radians(mid_lat)))
    raw_w = (lon1 - lon0) * cos_lat
    raw_h = lat1 - lat0
    W = 560.0
    H = max(220.0, min(360.0, round(W * raw_h / raw_w)))
    sx = W / (lon1 - lon0)
    sy = H / (lat1 - lat0)

    def proj(lon: float, lat: float) -> tuple[float, float]:
        slon = _shift_lon(lon, shift_mode)
        return ((slon - lon0) * sx, (lat1 - lat) * sy)

    def ring_d(ring: list, *, tol_in: float = 1.4) -> str:
        pts: list[tuple[float, float]] = []
        last: tuple[float, float] | None = None
        for lon, lat in ring:
            x, y = proj(lon, lat)
            in_view = -20.0 <= x <= W + 20.0 and -20.0 <= y <= H + 20.0
            tol = tol_in if in_view else 18.0
            if last is not None and abs(x - last[0]) < tol and abs(y - last[1]) < tol:
                continue
            pts.append((x, y))
            last = (x, y)
        if len(pts) < 3:
            return ""
        return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in pts) + "Z"

    def feat_d(feat: dict, *, is_target: bool = False) -> str:
        out = []
        for poly in _feature_polys(feat):
            ring = poly[0]
            slons = [_shift_lon(pt[0], shift_mode) for pt in ring]
            lats = [pt[1] for pt in ring]
            # Skip rings that wrap across the frame edges due to antimeridian jump.
            if max(slons) - min(slons) > 180.0:
                continue
            if max(slons) < lon0 - 2 or min(slons) > lon1 + 2 or max(lats) < lat0 - 2 or min(lats) > lat1 + 2:
                continue
            d = ring_d(ring)
            if not d and is_target:
                d = ring_d(ring, tol_in=0.0)
            if d:
                out.append(d)
        return "".join(out)

    others: list[str] = []
    target_paths: list[str] = []
    target_xs: list[float] = []
    target_ys: list[float] = []
    for feat in geo["features"]:
        code = feat["properties"].get("ISO_A2_EH")
        is_tgt = code == iso and (feat["properties"].get("TYPE") != "Dependency" or iso not in {"AU"})
        d = feat_d(feat, is_target=is_tgt)
        if is_tgt:
            for poly in _feature_polys(feat):
                ring = poly[0]
                slons = [_shift_lon(pt[0], shift_mode) for pt in ring]
                lats = [pt[1] for pt in ring]
                if max(slons) - min(slons) > 180.0:
                    continue
                if max(slons) < lon0 or min(slons) > lon1 or max(lats) < lat0 or min(lats) > lat1:
                    continue
                for lon, lat in ring:
                    px, py = proj(lon, lat)
                    if 0 <= px <= W and 0 <= py <= H:
                        target_xs.append(px)
                        target_ys.append(py)
        if not d:
            continue
        if is_tgt:
            target_paths.append(d)
        else:
            others.append(d)

    # For tiny microstates / atolls whose projected outline is < 8px across, add a subtle locator ring.
    micro_svg = ""
    if target_xs and target_ys:
        span_x = max(target_xs) - min(target_xs)
        span_y = max(target_ys) - min(target_ys)
        if span_x < 8.0 and span_y < 8.0:
            mx = (min(target_xs) + max(target_xs)) / 2.0
            my = (min(target_ys) + max(target_ys)) / 2.0
            micro_svg = (
                f'<circle cx="{mx:.1f}" cy="{my:.1f}" r="7" '
                'style="fill:var(--map-pt);fill-opacity:.25;stroke:var(--map-pt);stroke-width:1.6"></circle>'
            )

    # Graticule lines spaced cleanly for the frame size.
    step = 20 if (lon1 - lon0) > 70 else 10 if (lon1 - lon0) > 25 else 5 if (lon1 - lon0) > 10 else 2
    grat: list[str] = []
    g_lon = int(math.floor(lon0 / step) * step)
    while g_lon <= lon1:
        x = (g_lon - lon0) * sx
        if 0 < x < W:
            grat.append(f"M{x:.1f} 0V{H:.0f}")
        g_lon += step
    g_lat = int(math.floor(lat0 / step) * step)
    while g_lat <= lat1:
        y = (lat1 - g_lat) * sy
        if 0 < y < H:
            grat.append(f"M0 {y:.1f}H{W:.0f}")
        g_lat += step

    cap_svg = ""
    if capital and _is_valid_number(cap_lat) and _is_valid_number(cap_lon):
        cx, cy = proj(cap_lon, cap_lat)
        if 8 <= cx <= W - 8 and 8 <= cy <= H - 8:
            anchor = "end" if cx > W * 0.65 else "start"
            dx = -8 if anchor == "end" else 8
            cap_svg = (
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4" '
                'style="fill:var(--map-sea);stroke:var(--map-pt);stroke-width:2"></circle>'
                f'<text x="{cx + dx:.1f}" y="{cy + 4:.1f}" text-anchor="{anchor}" '
                f'class="m-lab m-small">{html.escape(capital)}</text>'
            )

    w_land = world_land_d if world_land_d is not None else _build_world_land_d(geo)
    w_target, w_marker = _world_target_and_marker(iso_feats, iso)

    s = site_strings if site_strings is not None else site_i18n.strings("en")
    cname_prose = country_in_prose(iso, cname, lang=lang)
    cname_start = country_in_prose(iso, cname, start=True, lang=lang)
    if iso in MAP_CAPTION_ARB_KEYS:
        cap_lead = s[MAP_CAPTION_ARB_KEYS[iso]]
    else:
        cap_lead = site_i18n.fill(s["sheetMapCaptionDefault"], country=cname_start)
    cap_text = f"{cap_lead} "
    if capital:
        aria = site_i18n.fill(s["sheetMapLocalAriaWithCapital"], country=cname_prose, capital=capital)
    else:
        aria = site_i18n.fill(s["sheetMapLocalAria"], country=cname_prose)
    world_aria = site_i18n.fill(s["sheetMapWorldAria"], country=cname_prose)
    toggle_aria = site_i18n.fill(s["sheetMapToggleAria"], country=cname_prose)
    hint_local = html.escape(s["sheetMapHintLocal"])
    hint_world = html.escape(s["sheetMapHintWorld"])
    map_attr = html.escape(s["sheetMapAttribution"])
    return (
        f'<figure class="map a-map">'
        f'<input type="checkbox" class="map-in" id="map-view" aria-label="{html.escape(toggle_aria, quote=True)}">'
        f'<label class="map-btn" for="map-view">'
        f'<span class="map-frame map-local">'
        f'<svg viewBox="0 0 {W:.0f} {H:.0f}" role="img" aria-label="{html.escape(aria, quote=True)}">'
        f'<rect width="{W:.0f}" height="{H:.0f}" style="fill:var(--map-sea)"></rect>'
        f'<path d="{"".join(grat)}" style="fill:none;stroke:var(--map-grid);stroke-width:.8"></path>'
        f'<path d="{"".join(others)}" style="fill:var(--map-land);stroke:var(--map-edge);stroke-width:.8;stroke-linejoin:round"></path>'
        f'<path d="{"".join(target_paths)}" style="fill:var(--map-pt);stroke:var(--map-pt);stroke-width:1.2;stroke-linejoin:round"></path>'
        f'{micro_svg}{cap_svg}'
        '</svg>'
        '</span>'
        f'<span class="map-frame map-world">'
        f'<svg viewBox="0 0 {WORLD_W:.0f} {WORLD_H:.0f}" role="img" aria-label="{html.escape(world_aria, quote=True)}">'
        f'<rect width="{WORLD_W:.0f}" height="{WORLD_H:.0f}" style="fill:var(--map-sea)"></rect>'
        f'<path d="{_WORLD_GRAT_D}" style="fill:none;stroke:var(--map-grid);stroke-width:.8"></path>'
        f'<path d="{w_land}" style="fill:var(--map-land);stroke:var(--map-edge);stroke-width:.6;stroke-linejoin:round"></path>'
        f'<path d="{w_target}" style="fill:var(--map-pt);stroke:var(--map-pt);stroke-width:1;stroke-linejoin:round"></path>'
        f'{w_marker}'
        '</svg>'
        '</span>'
        f'<span class="map-hint map-hint-local">{hint_local}</span>'
        f'<span class="map-hint map-hint-world">{hint_world}</span>'
        '</label>'
        f'<figcaption class="mapcap">{html.escape(cap_text)}{map_attr}</figcaption>'
        '</figure>'
    )


# ---------------------------------------------------------------------------
# Game bundle loader + fact / ranking computation
# ---------------------------------------------------------------------------

def parse_country_names_dart(text: str) -> dict[str, dict[str, str]]:
    """Parse `const Map<String, Map<String, String>> kCountryNames = { ... };` from country_names.gen.dart."""
    out: dict[str, dict[str, str]] = {}
    for m in re.finditer(r"'([a-z]{2,3}(?:-[A-Za-z0-9]{2,4})?)':\s*\{([^}]*)\}", text, re.S):
        locale = m.group(1)
        body = m.group(2)
        entries: dict[str, str] = {}
        for em in re.finditer(r"'([A-Z]{2})':\s*'((?:[^'\\]|\\.)*)'", body):
            entries[em.group(1)] = em.group(2).replace("\\'", "'").replace("\\\\", "\\")
        if entries:
            out[locale] = entries
    return out


def load_game_bundle(game: pathlib.Path, ref: str, deny_list: dict[str, str]) -> dict:
    try:
        ref = game_accuracy.proven(game, ref)  # from here on the checked commit, also in the bundle
    except game_accuracy.NotProven as e:
        raise SheetError(str(e)) from e
    required_paths = [
        "pipeline/content/dataset.json",
        "pipeline/content/version-log.json",
        "pipeline/roster/countries.json",
        "pipeline/axes.yaml",
        "pipeline/fields.yaml",
        "pipeline/fact_consistency_allowlist.yaml",
        "pipeline/sources/geometry/ne_50m_admin_0_countries.geojson",
        "pipeline/sources/geonames/capital_name.csv",
        "app/lib/play/puzzle.dart",
        "packages/sort_platform/l10n/app_en.arb",
    ]
    raw: dict[str, str] = {}
    for p in required_paths:
        txt = game_show(game, ref, p)
        if txt is None:
            raise SheetError(f"{game}: cannot read {p} at {ref}")
        raw[p] = txt

    dataset = json.loads(raw["pipeline/content/dataset.json"])
    version_log = json.loads(raw["pipeline/content/version-log.json"])
    roster = json.loads(raw["pipeline/roster/countries.json"])["countries"]
    policy = parse_web_republish(raw["pipeline/axes.yaml"], raw["pipeline/fields.yaml"])
    allowlist = parse_allowlist_yaml(raw["pipeline/fact_consistency_allowlist.yaml"])
    geo = json.loads(raw["pipeline/sources/geometry/ne_50m_admin_0_countries.geojson"])
    capitals = {row["iso_alpha2"]: row["value"] for row in csv.DictReader(io.StringIO(raw["pipeline/sources/geonames/capital_name.csv"]))}
    arb = json.loads(raw["packages/sort_platform/l10n/app_en.arb"])
    axis_keys = dict(re.findall(
        r"'([a-z0-9_]+)':\s*PuzzleAxis\(\s*nameUnitsKey:\s*'([A-Za-z0-9]+)'",
        raw["app/lib/play/puzzle.dart"],
    ))
    axis_top_keys = dict(re.findall(
        r"'([a-z0-9_]+)':\s*PuzzleAxis\([^)]*?topKey:\s*'([A-Za-z0-9]+)'",
        raw["app/lib/play/puzzle.dart"],
        re.S,
    ))

    # Optional localized assets (required when building non-English sheets).
    cn_dart = game_show(game, ref, COUNTRY_NAMES_DART)
    country_names_by_lang = parse_country_names_dart(cn_dart) if cn_dart is not None else {}
    cap_i18n_raw = game_show(game, ref, CAPITALS_I18N_JSON)
    capitals_i18n = (json.loads(cap_i18n_raw).get("capitals") or {}) if cap_i18n_raw is not None else {}

    # Every dataset axis must have a policy entry (fail closed).
    ds_axes = set(dataset["axes"])
    missing_policy = sorted(ds_axes - set(policy))
    if missing_policy:
        raise SheetError(f"dataset axes missing web_republish policy at {ref}: {missing_policy}")

    # Resolve dataset version number and date from version-log.json.
    version = dataset["version"]
    vm = re.search(r"v(\d+)", version)
    if not vm:
        raise SheetError(f"unreadable dataset version: {version!r}")
    vnum = int(vm.group(1))
    vlog_match = [e for e in version_log if e.get("version") == version]
    if not vlog_match:
        raise SheetError(f"version-log.json has no entry for {version!r}")
    vdate_iso = vlog_match[-1]["at"]
    vdate = format_version_date(vdate_iso)

    # Validate allowlist rule IDs up front (fail closed).
    for entry in allowlist:
        axes_for_rule(entry["rule"])

    # Fail closed if any axis declared in SECTIONS is no longer 'allowed' or is denied (Story 18.6 / Finding 6).
    section_axes = {ax for _, _, axs in SECTIONS for ax in axs}
    for ax in sorted(section_axes):
        if ax in policy and policy[ax] != "allowed":
            raise SheetError(
                f"refusing to publish axis {ax!r}: listed in SECTIONS with web_republish={policy[ax]!r} (must be 'allowed')"
            )
        if ax in deny_list:
            raise SheetError(
                f"refusing to publish axis {ax!r}: listed in SECTIONS and on {DENY_FILE} ({deny_list[ax]})"
            )

    # Determine published axes: strictly web_republish == "allowed" and not denied.
    published_axes = sorted(
        ax for ax in ds_axes
        if policy[ax] == "allowed" and ax not in deny_list
    )

    # Check every published axis has a display title in app_en.arb.
    for ax in published_axes:
        key = axis_keys.get(ax)
        if not key or key not in arb:
            raise SheetError(f"{ax}: missing display label in puzzle.dart / app_en.arb")

    return {
        "game": game,
        "ref": ref,
        "dataset": dataset,
        "version": version,
        "vnum": vnum,
        "vdate": vdate,
        "vdate_iso": vdate_iso,
        "roster": roster,
        "policy": policy,
        "allowlist": allowlist,
        "geo": geo,
        "world_land_d": _build_world_land_d(geo),
        "capitals": capitals,
        "capitals_i18n": capitals_i18n,
        "country_names_by_lang": country_names_by_lang,
        "arb": arb,
        "axis_keys": axis_keys,
        "axis_top_keys": axis_top_keys,
        "published_axes": published_axes,
        "deny_list": deny_list,
    }


def _prewarm_cldr_formatter(bundle: dict, lang: str) -> CldrSheetFormatter:
    """Build one batched CldrSheetFormatter pre-warmed with every numeric value, date, and territory for `lang`."""
    ds = bundle["dataset"]
    ds_axes = ds["axes"]
    en_arb = bundle["arb"]
    axis_keys = bundle["axis_keys"]
    seen_specs: set[tuple[float, str]] = set()
    specs: list[dict] = []
    for ax in bundle["published_axes"]:
        _en_name, en_raw_unit = split_name(en_arb[axis_keys[ax]])
        canon_unit = normalize_unit(en_raw_unit)
        for rec in ds_axes[ax].values():
            if isinstance(rec, dict) and _is_valid_number(rec.get("sort_value")):
                v = rec["sort_value"]
                key = (float(v), canon_unit)
                if key not in seen_specs:
                    seen_specs.add(key)
                    specs.append({"v": v, "unit": canon_unit})
    roster = bundle["roster"]
    territories: set[str] = set(TERRITORY_NAMES)
    for nb_list in (ds.get("field_sets", {}).get("land_neighbours") or {}).values():
        for code in nb_list or []:
            if code not in roster:
                territories.add(code)
    return CldrSheetFormatter(
        lang,
        date_iso=bundle.get("vdate_iso"),
        territories=tuple(sorted(territories)),
        prewarm_specs=specs,
    )


def build_lang_context(
    bundle: dict,
    lang: str,
    root: pathlib.Path = ROOT,
    *,
    site_strings: dict[str, str] | None = None,
    app_arb: dict[str, str] | None = None,
) -> dict:
    """Resolve all per-language strings, names, capitals, app ARB, and CLDR formatter for `lang`."""
    if site_strings is None:
        site_strings = site_i18n.strings(lang, root)
    if not site_i18n.has_sheets(site_strings):
        raise SheetError(f"{lang}: site ARB is missing one or more required sheet* keys")
    if lang == "en":
        return {
            "lang": "en",
            "site_strings": site_strings,
            "app_arb": bundle["arb"],
            "country_names": {iso: rec["name"] for iso, rec in bundle["roster"].items()},
            "capitals": bundle["capitals"],
            "vdate": bundle["vdate"],
            "list_sep": ", ",
            "cldr_fmt": None,
        }

    if app_arb is None:
        preloaded = (bundle.get("lang_app_arbs") or {}).get(lang)
        if preloaded is not None:
            app_arb = preloaded
        else:
            game = bundle.get("game")
            ref = bundle.get("ref", "origin/main")
            if game is None:
                raise SheetError(f"{lang}: cannot load app ARB without game repo")
            found = site_i18n.game_app_arb(game, ref, lang)
            if found is None:
                raise SheetError(f"{lang}: missing {site_i18n.app_arb_name(lang)} in game repo at {ref}")
            app_arb = json.loads(found[1])

    for ax in bundle["published_axes"]:
        akey = bundle["axis_keys"][ax]
        if akey not in app_arb:
            raise SheetError(f"{lang}: missing axis label {akey!r} for {ax!r} in app ARB")
    for req_app_key in ("appTitle", "countryCardCapital", "sortAxisTimeZonesUnits"):
        if not isinstance(app_arb.get(req_app_key), str) or not app_arb[req_app_key].strip():
            raise SheetError(f"{lang}: missing {req_app_key!r} in app ARB")

    cn_map = (bundle.get("country_names_by_lang") or {}).get(lang)
    if not cn_map:
        raise SheetError(f"{lang}: missing country names in {COUNTRY_NAMES_DART}")
    missing_cn = sorted(iso for iso in bundle["roster"] if not cn_map.get(iso))
    if missing_cn:
        raise SheetError(f"{lang}: {COUNTRY_NAMES_DART} missing roster country names: {missing_cn[:10]}")

    cap_table = bundle.get("capitals_i18n")
    if not isinstance(cap_table, dict) or not cap_table:
        raise SheetError(f"{lang}: missing localized capitals in {CAPITALS_I18N_JSON}")
    capitals: dict[str, str] = {}
    for iso, by_lang in cap_table.items():
        if isinstance(by_lang, dict):
            val = (by_lang.get(lang) or "").strip()
            if val:
                capitals[iso] = val

    cldr_fmt = _prewarm_cldr_formatter(bundle, lang)
    vdate = cldr_fmt.date or bundle["vdate"]
    return {
        "lang": lang,
        "site_strings": site_strings,
        "app_arb": app_arb,
        "country_names": cn_map,
        "capitals": capitals,
        "vdate": vdate,
        "list_sep": cldr_fmt.list_sep,
        "cldr_fmt": cldr_fmt,
    }


def roster_countries(bundle: dict) -> tuple[str, ...]:
    """Derive the sorted lowercase ISO2 country roster from the game bundle (fail closed)."""
    roster = bundle.get("roster")
    if not isinstance(roster, dict) or not roster:
        raise SheetError("pipeline/roster/countries.json has no countries")
    bad_codes = sorted(k for k in roster if not isinstance(k, str) or not ISO_UPPER_RE.fullmatch(k))
    if bad_codes:
        raise SheetError(f"pipeline/roster/countries.json has invalid ISO2 code(s): {bad_codes}")
    continents = (bundle.get("dataset") or {}).get("facets", {}).get("continent") or {}
    missing_continent = sorted(k for k in roster if k not in continents or not isinstance(continents[k], str) or not continents[k].strip())
    if missing_continent:
        raise SheetError(f"dataset.json facets.continent is missing roster country/countries: {missing_continent}")
    return tuple(sorted(k.lower() for k in roster))


def _validate_iso_list(raw: object, field: str, label: str) -> tuple[list[str] | None, list[str]]:
    if not isinstance(raw, list) or not raw:
        return None, [f"{label}: missing or empty {field!r}"]
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not ISO_RE.fullmatch(item) or item in seen:
            return None, [f"{label}: invalid or duplicate ISO2 entry {item!r} in {field!r}"]
        seen.add(item)
        out.append(item)
    return sorted(out), []


def manifest_countries_lists(manifest: dict, label: str = MANIFEST_FILE) -> tuple[list[str], list[str], list[str]]:
    """Return (roster_list, site_list, errors) from a sheets manifest (fail closed)."""
    bad: list[str] = []
    roster_list, err_r = _validate_iso_list(manifest.get("roster_countries"), "roster_countries", label)
    site_list, err_s = _validate_iso_list(manifest.get("countries_list"), "countries_list", label)
    bad += err_r + err_s
    if roster_list is None or site_list is None:
        return roster_list or [], site_list or [], bad
    missing_from_site = sorted(set(roster_list) - set(site_list))
    extra_in_site = sorted(set(site_list) - set(roster_list))
    if missing_from_site:
        bad.append(f"{label}: roster country/countries missing from website set: {missing_from_site}")
    if extra_in_site:
        bad.append(f"{label}: unexpected country/countries outside roster: {extra_in_site}")
    return roster_list, site_list, bad


def _axis_default_ver(axis_recs: dict) -> dict:
    for rec in axis_recs.values():
        if isinstance(rec, dict) and rec.get("verification"):
            return rec["verification"]
    raise SheetError("axis has no verification receipt")


def compute_axis_facts(
    bundle: dict,
    iso_upper: str,
    *,
    lang: str = "en",
    lang_ctx: dict | None = None,
) -> dict[str, dict]:
    """Compute value, rank, ties, source, year and URL for every published axis."""
    ds_axes = bundle["dataset"]["axes"]
    policy = bundle["policy"]
    deny_list = bundle["deny_list"]
    en_arb = bundle["arb"]
    axis_keys = bundle["axis_keys"]
    if lang_ctx is not None:
        s = lang_ctx["site_strings"]
        app_arb = lang_ctx["app_arb"]
        cldr_fmt = lang_ctx.get("cldr_fmt")
    else:
        s = site_i18n.strings("en")
        app_arb = en_arb
        cldr_fmt = None

    facts: dict[str, dict] = {}
    for ax in bundle["published_axes"]:
        # Hard refusal guard: never render an unallowed or denied axis.
        if policy.get(ax) != "allowed":
            raise SheetError(f"refusing to publish axis {ax!r}: web_republish={policy.get(ax)!r} (must be 'allowed')")
        if ax in deny_list:
            raise SheetError(f"refusing to publish denied axis {ax!r}: {deny_list[ax]}")

        cs = ds_axes[ax]
        akey = axis_keys[ax]
        _en_name, en_raw_unit = split_name(en_arb[akey])
        canon_unit = normalize_unit(en_raw_unit)

        loc_label = app_arb[akey]
        name, raw_unit = split_name(loc_label)
        if ax == "foreign_born_share_pct":
            name = s["sheetAxisOverrideForeignBornShare"]
        unit = normalize_unit(raw_unit) if lang == "en" else raw_unit.strip()
        unit_txt = _strip_pct_from_unit(unit, canon_unit, lang)

        rkeys = sorted(
            (_rank_key(c["sort_value"], canon_unit) for c in cs.values() if isinstance(c, dict) and _is_valid_number(c.get("sort_value"))),
            reverse=True,
        )
        rec = cs.get(iso_upper)
        default_ver = _axis_default_ver(cs)
        if rec is None or not isinstance(rec, dict) or not _is_valid_number(rec.get("sort_value")):
            ver = default_ver
            nodata_val = s["sheetNoData"]
            nodata_rank = s["sheetNotRanked"]
            facts[ax] = {
                "ax": ax,
                "axis_key": akey,
                "name": name,
                "unit": unit,
                "canon_unit": canon_unit,
                "unit_txt": unit_txt,
                "n": len(rkeys),
                "nodata": True,
                "val_plain": nodata_val,
                "val_html": html.escape(nodata_val),
                "rank": None,
                "tied": 0,
                "rank_txt": nodata_rank,
                "src": short_source(ver["declared_source"]),
                "year": str(ver.get("vintage") or ""),
                "url": str(ver.get("source_url") or ""),
            }
            continue

        v = rec["sort_value"]
        ver = rec["verification"]
        rk = _rank_key(v, canon_unit)
        rank = 1 + sum(1 for x in rkeys if x > rk)
        tied = sum(1 for x in rkeys if x == rk) - 1
        ord_rank = ordinal(rank, lang)
        if tied:
            rank_txt = site_i18n.fill(
                s["sheetRankOfTotalTied"], rank=ord_rank, total=str(len(rkeys)), tied=str(tied)
            )
        else:
            rank_txt = site_i18n.fill(
                s["sheetRankOfTotal"], rank=ord_rank, total=str(len(rkeys))
            )
        val_plain = fmt_plain(v, canon_unit, lang=lang, cldr_fmt=cldr_fmt)
        facts[ax] = {
            "ax": ax,
            "axis_key": akey,
            "name": name,
            "unit": unit,
            "canon_unit": canon_unit,
            "unit_txt": unit_txt,
            "n": len(rkeys),
            "nodata": False,
            "v": v,
            "val_plain": val_plain,
            "val_html": fmt_plain_to_html(val_plain),
            "rank": rank,
            "tied": tied,
            "rank_txt": rank_txt,
            "src": short_source(ver["declared_source"]),
            "year": str(ver.get("vintage") or ""),
            "url": str(ver.get("source_url") or ""),
        }
    return facts


def active_consistency_rules(
    bundle: dict,
    iso_upper: str,
    facts: dict[str, dict],
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[dict]:
    """FR-55: every DEFINITION / YEAR allowlist rule whose axes are all shown with data on this sheet."""
    s = site_strings if site_strings is not None else site_i18n.strings("en")
    out: list[dict] = []
    for entry in bundle["allowlist"]:
        rule_id = entry["rule"]
        verdict = entry["verdict"]
        applies = False
        if entry.get("group") == "*":
            applies = True
        elif entry.get("country") == iso_upper:
            applies = True
        elif iso_upper in (entry.get("countries") or []):
            applies = True
        if not applies:
            continue

        rule_axes = axes_for_rule(rule_id)
        if not all(ax in facts and not facts[ax]["nodata"] for ax in rule_axes):
            continue
        # For rule-wide `share_gt_100:<axis>` entries, only emit the note on countries where value > 100.
        if rule_id.startswith("share_gt_100:") and facts[rule_axes[0]]["v"] <= 100.0:
            continue

        if rule_id in CONSISTENCY_NOTE_ARB_KEYS:
            lbl_key, body_key = CONSISTENCY_NOTE_ARB_KEYS[rule_id]
            note_label, note_text = s[lbl_key], s[body_key]
        else:
            note_label = s["sheetNoteLabelDifferentYears"] if verdict == "YEAR" else s["sheetNoteLabelDifferentDefinitions"]
            note_text = entry["reason"]

        out.append({
            "rule": rule_id,
            "verdict": verdict,
            "axes": list(rule_axes),
            "label": note_label,
            "note": note_text,
        })
    return out


def sorted_neighbours(bundle: dict, ax: str, iso_upper: str, unit: str | None = None) -> list[tuple[int, str, float | int]]:
    cs = bundle["dataset"]["axes"][ax]
    if unit is None:
        _name, raw_unit = split_name(bundle["arb"][bundle["axis_keys"][ax]])
        unit = normalize_unit(raw_unit)
    rows = sorted(
        ((_rank_key(c["sort_value"], unit), c["sort_value"], i) for i, c in cs.items() if isinstance(c, dict) and _is_valid_number(c.get("sort_value"))),
        key=lambda t: (-t[0], t[2]),
    )
    idx = [i for _, _, i in rows].index(iso_upper)
    if idx == 0:
        picks = [0, 1, 2]
    elif idx == len(rows) - 1:
        picks = [len(rows) - 3, len(rows) - 2, len(rows) - 1]
    else:
        picks = [idx - 1, idx, idx + 1]
    out = []
    for j in picks:
        if 0 <= j < len(rows):
            rk, v, i = rows[j]
            rank = 1 + sum(1 for x, _, _ in rows if x > rk)
            out.append((rank, i, v))
    return out


def standout_facts(facts: dict[str, dict]) -> list[dict]:
    """Top 4 axes where the country stands out (best rank/n ratio, preferring untied)."""
    clean = [f for f in facts.values() if not f["nodata"] and f["tied"] == 0]
    if len(clean) < 4:
        clean = [f for f in facts.values() if not f["nodata"] and f["tied"] <= 2]
    if len(clean) < 4:
        clean = [f for f in facts.values() if not f["nodata"]]
    clean.sort(key=lambda f: (f["rank"] / f["n"], f["rank"], f["ax"]))
    return clean[:4]


def sections_for(published_axes: list[str]) -> list[tuple[str, str, list[str]]]:
    pub = set(published_axes)
    used: set[str] = set()
    out: list[tuple[str, str, list[str]]] = []
    for key, title, axs in SECTIONS:
        kept = [a for a in axs if a in pub]
        if kept:
            out.append((key, title, kept))
            used.update(kept)
    leftover = sorted(pub - used)
    if leftover:
        out.append(("other", "Other measures", leftover))
    return out


def select_short_axes(facts: dict[str, dict]) -> list[str]:
    """Deterministic short-layout selection: core Sally staples (with data) + country's strongest ranks up to 20."""
    selected: list[str] = [ax for ax in SHORT_CORE_AXES if ax in facts and not facts[ax]["nodata"]]
    chosen = set(selected)
    remaining = [f for ax, f in facts.items() if ax not in chosen and not f["nodata"]]
    remaining.sort(
        key=lambda f: (
            0 if f["tied"] == 0 else (1 if f["tied"] <= 2 else 2),
            f["rank"] / f["n"],
            f["rank"],
            f["ax"],
        )
    )
    for f in remaining:
        if len(selected) >= SHORT_TARGET_FACTS:
            break
        selected.append(f["ax"])
    return selected


def short_sections_for(selected_axes: list[str]) -> list[tuple[str, str, list[str]]]:
    """Group selected short-layout axes into Sally's themed sections."""
    sel = set(selected_axes)
    full_by_key = {key: axs for key, _title, axs in SECTIONS}
    used: set[str] = set()
    out: list[tuple[str, str, list[str]]] = []
    for key, title, full_keys in SHORT_SECTIONS:
        ordered = [a for fk in full_keys for a in full_by_key.get(fk, []) if a in sel]
        if ordered:
            out.append((key, title, ordered))
            used.update(ordered)
    leftover = sorted(sel - used)
    if leftover:
        out.append(("other", "Other measures", leftover))
    return out


# ---------------------------------------------------------------------------
# Page rendering
# ---------------------------------------------------------------------------

# Non-sovereign territory codes that appear in GeoNames `land_neighbours`
# outside the 195-country roster (e.g. Brazil borders French Guiana, China
# borders Hong Kong and Macao).
TERRITORY_NAMES: dict[str, str] = {
    "EH": "Western Sahara",
    "GF": "French Guiana",
    "GI": "Gibraltar",
    "HK": "Hong Kong",
    "MF": "Saint Martin",
    "MO": "Macao",
    "SX": "Sint Maarten",
    "XK": "Kosovo",
}


def neighbour_name(
    code: str,
    roster: dict,
    geo: dict,
    *,
    lang: str = "en",
    country_names: dict[str, str] | None = None,
    cldr_fmt: CldrSheetFormatter | None = None,
) -> str:
    if lang != "en":
        if country_names and code in country_names:
            return country_names[code]
        if cldr_fmt is not None:
            tname = cldr_fmt.territory_name(code)
            if tname:
                return tname
        raise SheetError(f"{lang}: unknown land_neighbours territory code {code!r}")
    if code in roster:
        return roster[code]["name"]
    if code in TERRITORY_NAMES:
        return TERRITORY_NAMES[code]
    for feat in geo["features"]:
        if feat["properties"].get("ISO_A2_EH") == code:
            return str(feat["properties"]["NAME"])
    raise SheetError(f"unknown land_neighbours territory code {code!r}")


def _localized_continent(ds: dict, iso: str, lang: str, app_arb: dict[str, str]) -> str:
    continent = ds["facets"]["continent"][iso]
    region_en = continent
    if region_en == OPEN_OCEAN_CONTINENT:  # the game checks the UN's region for these, in every language
        region_en = (ds["facets"].get("un_region") or {}).get(iso)
        if not region_en:
            raise SheetError(f"{iso}: no UN region for a country with continent {continent!r}")
    if lang == "en":
        return region_en
    arb_key = REGION_ARB_KEYS.get(region_en)
    if not arb_key or arb_key not in app_arb:
        raise SheetError(f"{lang}: missing region translation for {region_en!r} (key {arb_key!r})")
    return app_arb[arb_key]


def _expand_axis_name_non_en(
    f: dict,
    app_arb: dict[str, str],
    seen_terms: set[str],
) -> str:
    """First-use abbreviation expansion on non-English pages using the game's *UnitsFull keys."""
    akey = f.get("axis_key", "")
    term = ABBREV_TERM_BY_AXIS_KEY.get(akey)
    if term and term not in seen_terms:
        full_raw = app_arb.get(f"{akey}Full")
        if full_raw:
            seen_terms.add(term)
            cand_name, cand_unit = split_name(full_raw)
            if cand_unit and cand_unit.strip() not in ABBREV_SHORT_TOKENS:
                return cand_name
            return full_raw
    return f["name"]


def compute_sheet_expectation(
    bundle: dict,
    iso_lower: str,
    layout: str = "full",
    *,
    lang: str = "en",
    lang_ctx: dict | None = None,
) -> dict:
    """Compute exact rendered text for hero, map caption, mini-boards, notes, and fact cards in reading order."""
    if layout not in {"full", "short"}:
        raise SheetError(f"unsupported layout {layout!r} (must be 'full' or 'short')")
    iso = iso_lower.upper()
    roster = bundle["roster"]
    if iso not in roster:
        raise SheetError(f"{iso}: not in pipeline/roster/countries.json")
    if lang_ctx is None:
        s = site_i18n.strings("en")
        app_arb = bundle["arb"]
        country_names = {k: v["name"] for k, v in roster.items()}
        capitals_map = bundle["capitals"]
        list_sep = ", "
        cldr_fmt = None
    else:
        s = lang_ctx["site_strings"]
        app_arb = lang_ctx["app_arb"]
        country_names = lang_ctx["country_names"]
        capitals_map = lang_ctx["capitals"]
        list_sep = lang_ctx["list_sep"]
        cldr_fmt = lang_ctx.get("cldr_fmt")

    cname = country_names[iso]
    ds = bundle["dataset"]
    all_facts = compute_axis_facts(bundle, iso, lang=lang, lang_ctx=lang_ctx)
    if layout == "short":
        selected_axes = select_short_axes(all_facts)
        shown_facts = {ax: all_facts[ax] for ax in selected_axes}
        secs = short_sections_for(selected_axes)
        sec_key_map = SHORT_SECTION_ARB_KEYS
    else:
        shown_facts = all_facts
        secs = sections_for(bundle["published_axes"])
        sec_key_map = SECTION_ARB_KEYS
    standout = standout_facts(shown_facts) if layout == "short" else []
    rules = active_consistency_rules(bundle, iso, shown_facts, lang=lang, site_strings=s)

    # Expand abbreviations strictly in page reading order (Finding 8):
    # English uses AbbrevExpander; other languages use the game's *UnitsFull keys on first use.
    exp = AbbrevExpander() if lang == "en" else None
    seen_terms: set[str] = set()

    def _exp_en(text: str, *, capitalize_start: bool = True) -> str:
        return exp.expand(text, capitalize_start=capitalize_start) if exp is not None else text

    h1_name = _exp_en(cname)
    continent = _localized_continent(ds, iso, lang, app_arb)
    capital = (capitals_map.get(iso) or "").strip() or None
    cap_lat = ds["attributes"].get("capital_lat", {}).get(iso)
    cap_lon = ds["attributes"].get("capital_lon", {}).get(iso)
    neighbours = ds["field_sets"].get("land_neighbours", {}).get(iso) or []
    border_names = (
        list_sep.join(
            neighbour_name(n, roster, bundle["geo"], lang=lang, country_names=country_names, cldr_fmt=cldr_fmt)
            for n in neighbours
        )
        if neighbours
        else s["sheetBordersNoneIsland"]
    )
    border_names_exp = _exp_en(border_names)
    tz_count = len((ds["field_sets"].get("time_zones") or {}).get(iso) or [])
    if not tz_count:  # no country has none: the data is missing, and a 0 would be a false fact
        raise SheetError(f"{iso}: no time zones in the game's data")

    capital_label = app_arb.get("countryCardCapital", "Capital")
    region_label = s["sheetMetaRegion"]
    tz_label = app_arb.get("sortAxisTimeZonesUnits", "Time-zone regions")
    borders_label = s["sheetMetaBorders"]

    meta_items: list[tuple[str, str, bool]] = []
    if capital:
        meta_items.append((capital_label, _exp_en(capital), False))
    meta_items.append((region_label, _exp_en(continent), False))
    meta_items.append((tz_label, str(tz_count), False))
    meta_items.append((borders_label, border_names_exp, len(neighbours) > 3 or len(border_names_exp) > 25))

    # Standout mini-boards (capped decimal precision without float noise — Finding 2)
    boards: list[dict] = []
    needed_flags: set[str] = {iso_lower}
    axis_top_keys = bundle.get("axis_top_keys") or {}
    for f in standout:
        nb = sorted_neighbours(bundle, f["ax"], iso, unit=f["canon_unit"])
        fmt_vals, disp_ranks = format_board_values(nb, f["canon_unit"], lang=lang, cldr_fmt=cldr_fmt)
        if lang == "en":
            b_title = _exp_en(f["name"], capitalize_start=True)
            b_unit = _exp_en(f["unit"], capitalize_start=False) if f["unit"] else ""
            b_cap_html = "&#9650; MOST"
        else:
            b_title = _expand_axis_name_non_en(f, app_arb, seen_terms)
            b_unit = f["unit"]
            top_key = axis_top_keys.get(f["ax"])
            top_word = (app_arb.get(top_key) if top_key else None) or app_arb.get("axisTopPopulation")
            cap_tpl = app_arb.get("boardCapTop")
            if not top_word or not cap_tpl:
                raise SheetError(f"{lang}: missing boardCapTop or axisTop* in app ARB for {f['ax']!r}")
            b_cap_html = html.escape(site_i18n.fill(cap_tpl, word=top_word))
        b_rows: list[dict] = []
        for (_r, other_iso, _raw_v), val_plain, dr in zip(nb, fmt_vals, disp_ranks):
            needed_flags.add(other_iso.lower())
            b_rows.append({
                "iso": other_iso,
                "is_me": other_iso == iso,
                "rank": site_i18n.fill(s["sheetRankBadge"], rank=ordinal(dr, lang)),
                "name": _exp_en(country_names[other_iso]),
                "val": val_plain,
            })
        b_rank_txt = f["rank_txt"]
        b_src = _exp_en(f["src"], capitalize_start=True)
        b_src_yr = f'{b_src}, {f["year"]}' if f["year"] else b_src
        b_bsrc = f'{b_rank_txt} \u00b7 {b_src_yr}'
        boards.append({
            "ax": f["ax"],
            "title": b_title,
            "unit": b_unit,
            "cap_html": b_cap_html,
            "src": b_src,
            "year": f["year"],
            "rank_txt": b_rank_txt,
            "bsrc": b_bsrc,
            "rows": b_rows,
        })

    # Map each active FR-55 consistency rule to the first section containing any of its axes
    sec_rules: dict[str, list[dict]] = {}
    for r in rules:
        placed = False
        for key, _title, axs in secs:
            if set(r["axes"]) & set(axs):
                sec_rules.setdefault(key, []).append(r)
                placed = True
                break
        if not placed:
            raise SheetError(f"{iso}: active consistency rule {r['rule']!r} could not be placed in any section")

    # Fact sections (notes before cards, matching rendered DOM reading order)
    rendered_sections: list[dict] = []
    cards_by_ax: dict[str, dict] = {}
    for key, title, axs in secs:
        if not axs:
            continue
        sec_title = s[sec_key_map[key]] if key in sec_key_map else title
        sec_notes: list[dict] = []
        for r in sec_rules.get(key, []):
            sec_notes.append({
                "rule": r["rule"],
                "axes": r["axes"],
                "label": _exp_en(r["label"], capitalize_start=True),
                "note": _exp_en(r["note"], capitalize_start=True),
            })
        sec_cards: list[dict] = []
        for ax in axs:
            f = shown_facts[ax]
            if lang == "en":
                c_name = _exp_en(f["name"], capitalize_start=True)
            else:
                c_name = _expand_axis_name_non_en(f, app_arb, seen_terms)
            c_src = _exp_en(f["src"], capitalize_start=True)
            src_host = host_label(f["url"]) if f["url"] else ""
            src_head = f'{c_src}, {f["year"]}' if f["year"] else c_src
            src_text = src_head + (f" \u00b7 {src_host}" if src_host else "")
            if f["nodata"]:
                c_unit = ""
            else:
                c_unit = _exp_en(f["unit_txt"], capitalize_start=False) if f["unit_txt"] else ""
            card = {
                "ax": ax,
                "name": c_name,
                "val": f["val_plain"],
                "unit": c_unit,
                "rank": f["rank_txt"],
                "src": c_src,
                "year": f["year"],
                "url": f["url"],
                "src_text": src_text,
                "nodata": f["nodata"],
            }
            sec_cards.append(card)
            cards_by_ax[ax] = card
        rendered_sections.append({
            "key": key,
            "title": sec_title,
            "notes": sec_notes,
            "cards": sec_cards,
        })

    return {
        "iso": iso,
        "cname": cname,
        "h1_name": h1_name,
        "continent": continent,
        "capital": capital,
        "cap_lat": cap_lat,
        "cap_lon": cap_lon,
        "tz_label": tz_label,
        "meta_items": meta_items,
        "boards": boards,
        "sections": rendered_sections,
        "cards": cards_by_ax,
        "shown_axes": sorted(shown_facts),
        "rules": rules,
        "needed_flags": needed_flags,
    }


def sheet_page_url(lang: str, iso_lower: str, layout: str) -> str:
    prefix = site_i18n.folder(lang)
    suffix = "all/" if layout == "full" else ""
    return f"{SITE}/{prefix}countries/{iso_lower}/{suffix}"


def sheet_alternates_html(lang: str, iso_lower: str, layout: str, served_langs: list[str]) -> str:
    """Reciprocal hreflang alternates across en + sheets_served only; held pages carry none."""
    if not served_langs:
        return ""
    if lang != "en" and lang not in served_langs:
        return ""
    links = [
        f'<link rel="alternate" hreflang="{lg}" href="{sheet_page_url(lg, iso_lower, layout)}">'
        for lg in ["en", *served_langs]
    ]
    links.append(f'<link rel="alternate" hreflang="x-default" href="{sheet_page_url("en", iso_lower, layout)}">')
    return "\n" + "\n".join(links)


def render_sheet(
    bundle: dict,
    iso_lower: str,
    root: pathlib.Path,
    layout: str = "short",
    asset_prefix: str = "../../",
    full_fact_count: int | None = None,
    *,
    lang: str = "en",
    site_root: str | None = None,
    lang_root: str | None = None,
    served_langs: list[str] | None = None,
    lang_ctx: dict | None = None,
) -> tuple[str, dict, set[str], str]:
    """Render one country sheet HTML (short or full), its manifest record, needed flag ISOs, and country name."""
    if lang_ctx is None:
        lang_ctx = build_lang_context(bundle, lang, root)
    s = lang_ctx["site_strings"]
    app_arb = lang_ctx["app_arb"]
    vdate = lang_ctx["vdate"]
    sr = site_root if site_root is not None else asset_prefix
    lr = lang_root if lang_root is not None else asset_prefix
    spec = compute_sheet_expectation(bundle, iso_lower, layout=layout, lang=lang, lang_ctx=lang_ctx)
    iso = spec["iso"]
    cname = spec["cname"]
    h1_name = spec["h1_name"]
    cname_prose = country_in_prose(iso, cname, lang=lang)
    continent = spec["continent"]
    ds = bundle["dataset"]
    e = html.escape
    f_fill = site_i18n.fill

    meta_html = "".join(
        f'<div class="a-m{" a-m-wide" if wide else ""}"><span>{e(k)}</span><b>{e(v)}</b></div>'
        for k, v, wide in spec["meta_items"]
    )

    hero_html = (
        f'<div class="card a-sh">'
        f'<div class="a-sh-top">{flag_img(iso, "flag-xl", 88, 66, lazy=False, prefix=sr)}'
        f'<div><p class="a-crumb">{e(s["sheetBreadcrumbCountries"])} &rsaquo; {e(continent)}</p><h1 class="left">{e(h1_name)}</h1></div></div>'
        f'<div class="a-meta">{meta_html}</div>'
        f'</div>'
    )

    map_html = render_locator_map(
        iso, cname, spec["capital"], spec["cap_lat"], spec["cap_lon"], bundle["geo"],
        world_land_d=bundle.get("world_land_d"),
        lang=lang,
        site_strings=s,
    )

    # Standout mini-boards (summary page only)
    boards_parts: list[str] = []
    manifest_boards: list[dict] = []
    for b in spec["boards"]:
        rows_html = []
        manifest_rows = []
        for row in b["rows"]:
            me_cls = " a-me" if row["is_me"] else ""
            rows_html.append(
                f'<div class="band a-mb{me_cls}">'
                f'<span class="a-mb-n">{e(row["rank"])}</span>'
                f'{flag_img(row["iso"], "", 28, 21, prefix=sr)}'
                f'<span class="bname">{e(row["name"])}</span>'
                f'<b class="a-mb-v">{fmt_plain_to_html(row["val"])}</b>'
                f'</div>'
            )
            manifest_rows.append({"rank": row["rank"], "name": row["name"], "val": row["val"]})
        unit_disp = e(b["unit"]) if b["unit"] else "&nbsp;"
        b_src_yr = f'{e(b["src"])}, {e(b["year"])}' if b["year"] else e(b["src"])
        boards_parts.append(
            f'<figure class="a-board" data-axis="{e(b["ax"])}">'
            f'<figcaption><span class="a-bq">{e(b["title"])}</span><span class="a-bu">{unit_disp}</span></figcaption>'
            f'<div class="cap">{b["cap_html"]}</div>'
            f'{"".join(rows_html)}'
            f'<p class="a-bsrc">{e(b["rank_txt"])} &middot; {b_src_yr}</p>'
            f'</figure>'
        )
        manifest_boards.append({
            "ax": b["ax"],
            "title": b["title"],
            "unit": b["unit"],
            "bsrc": b["bsrc"],
            "rows": manifest_rows,
        })
    if layout == "short" and boards_parts:
        standout_heading = f_fill(s["sheetStandoutHeading"], country=cname_prose)
        standout_block = (
            f'      <section class="a-fs">'
            f'<h2 class="left">{e(standout_heading)}</h2>'
            f'<div class="a-boards">{"".join(boards_parts)}</div>'
            f'</section>\n'
        )
    else:
        standout_block = ""

    # Fact sections
    sec_parts: list[str] = []
    nodata_val = e(s["sheetNoData"])
    nodata_rank = e(s["sheetNotRanked"])
    for sec in spec["sections"]:
        if not sec["cards"]:
            continue
        notes_html = "".join(
            f'<p class="a-cnote" data-consistency-rule="{e(r["rule"])}" '
            f'data-consistency-axes="{e(",".join(r["axes"]))}">'
            f'<strong>{e(r["label"])}:</strong> {e(r["note"])}</p>'
            for r in sec["notes"]
        )
        row_parts: list[str] = []
        for card in sec["cards"]:
            src_host = host_label(card["url"]) if card["url"] else ""
            src_head = f'{e(card["src"])}, {e(card["year"])}' if card["year"] else e(card["src"])
            src_label = src_head + (f" &middot; {e(src_host)}" if src_host else "")
            src_el = (
                f'<a class="a-f-s" href="{e(card["url"], quote=True)}" rel="noopener noreferrer">{src_label}</a>'
                if card["url"] else f'<span class="a-f-s">{src_label}</span>'
            )
            if card["nodata"]:
                val_el = f'<b class="a-nd">{nodata_val}</b><span class="a-rk a-rk-nd">{nodata_rank}</span>'
            else:
                usp = f'<small> {e(card["unit"])}</small>' if card["unit"] else ""
                val_el = f'<b>{fmt_plain_to_html(card["val"])}{usp}</b><span class="a-rk">{e(card["rank"])}</span>'
            row_parts.append(
                f'<div class="band a-f" data-axis="{e(card["ax"])}">'
                f'<div class="a-f-l"><span class="a-f-n">{e(card["name"])}</span>{src_el}</div>'
                f'<div class="a-f-r">{val_el}</div>'
                f'</div>'
            )
        sec_parts.append(
            f'<section class="a-fs" id="sec-{e(sec["key"])}">'
            f'<h2 class="left">{e(sec["title"])}</h2>'
            f'{notes_html}'
            f'{"".join(row_parts)}'
            f'</section>'
        )

    n_all_axes = len(ds["axes"])
    n_have_all = sum(
        1 for a in ds["axes"]
        if iso in ds["axes"][a] and isinstance(ds["axes"][a][iso], dict)
        and _is_valid_number(ds["axes"][a][iso].get("sort_value"))
    )
    head_prose = f"the {h1_name}" if (lang == "en" and h1_name != cname and iso == "CD") else cname_prose
    lang_folder = site_i18n.folder(lang)
    how_footnote = f_fill(s["sheetHowRankFootnote"], version=str(bundle["vnum"]), date=vdate)
    if layout == "short":
        if full_fact_count is None:
            raise SheetError(f"{iso_lower}: short sheet requires full_fact_count")
        rel = f"{lang_folder}countries/{iso_lower}/index.html"
        title_str = f_fill(s["sheetTitleShort"], country=h1_name)
        subnav_html = ""
        see_all_txt = f_fill(s["sheetSeeAllFacts"], count=str(full_fact_count), country=cname_prose)
        showing_txt = f_fill(s["sheetShowingHighlights"], shown=str(len(spec["shown_axes"])), country=cname_prose)
        closing_html = (
            '<div class="a-closing">'
            f'<p class="a-more"><a class="a-more-link" href="./all/">{e(see_all_txt)}</a></p>'
            f'<p class="a-how">{e(showing_txt)} {e(how_footnote)}</p>'
            '</div>'
        )
    else:
        rel = f"{lang_folder}countries/{iso_lower}/all/index.html"
        title_str = f_fill(s["sheetTitleFull"], country=head_prose)
        subnav_html = (
            f'\n<nav class="a-subnav" aria-label="{e(s["sheetSubnavAria"], quote=True)}">\n'
            '  <div class="a-subnav-in">\n'
            f'    <a class="a-back-summary" href="../">{ic_back()}{e(s["sheetBackToSummary"])}</a>\n'
            '  </div>\n'
            '</nav>'
        )
        closing_html = f'<p class="a-how">{e(how_footnote)}</p>'

    if n_have_all == n_all_axes:
        play_count_line = f_fill(s["sheetPlayCardCountAll"], country=cname_prose, total=str(n_all_axes))
    else:
        play_count_line = f_fill(s["sheetPlayCardCountPartial"], country=cname_prose, have=str(n_have_all), total=str(n_all_axes))
    play_heading = f_fill(s["sheetPlayCardHeading"], country=cname_prose)
    play_html = (
        f'<div class="card a-play">'
        f'<h3>{e(play_heading)}</h3>'
        f'<p>{e(play_count_line)}</p>'
        f'<!-- launch:sheet-play --><!-- /launch:sheet-play -->'
        f'</div>'
    )

    desc = f_fill(s["sheetMetaDescription"], country=head_prose)
    app_title_html = e(app_arb.get("appTitle", "Sorting Geography")).replace(" ", "&nbsp;")
    alts_html = sheet_alternates_html(lang, iso_lower, layout, served_langs if served_langs is not None else [])
    raw_html = f"""<!doctype html>
<html lang="{e(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title_str)}</title>
<meta name="description" content="{e(desc, quote=True)}">
<!-- seo:head --><!-- /seo:head -->
<meta name="robots" content="noindex,follow">
<link rel="stylesheet" href="{sr}style.css">{alts_html}
</head>
<body>
<header class="hd">
  <div class="hd-in">
    <a class="wm" href="{lr}">{ic_globe("ic wm-ic")}<span>{app_title_html}</span></a>
    <nav class="hd-links">
      <a href="{lr}#how-to-play">{e(s["navHowToPlay"])}</a>
      <a href="{lr}#daily">{e(s["siteNavDaily"])}</a>
      <a href="{lr}#faq">{e(s["navFaq"])}</a>
    </nav>
    <div class="hd-end">
      <a class="btn btn-sm only-pre" href="{lr}#notify">{e(s["navGetNotified"])}</a>
      <a class="btn btn-sm only-post" href="{lr}#launch">{e(s["navGetTheApp"])}</a>
    </div>
  </div>
</header>

<div class="fromgame">
  <div class="fromgame-in">
    <a href="{lr}">{ic_back()}{e(s["sheetFromGameBack"])}</a>
    <span>{e(s["sheetFromGameStatus"])}</span>
  </div>
</div>{subnav_html}

<main class="da">
  <div class="a-shw">
    <div class="a-side-top">
      {hero_html}
      {map_html}
    </div>
    <div class="a-main">
{standout_block}      <div class="a-fcols">
        {"".join(sec_parts)}
      </div>
      {closing_html}
    </div>
    <div class="a-side-play">
      {play_html}
    </div>
  </div>
</main>

<footer class="ft">
  <div class="ft-in">
    <div class="ft-brand">
      <a class="wm" href="{lr}">{ic_globe("ic wm-ic")}<span>{app_title_html}</span></a>
    </div>
    <nav class="ft-links">
      <a href="{lr}#faq">{e(s["navFaq"])}</a>
      <a href="{sr}credits.html">{e(s["navDataSources"])}</a>
      <a href="{sr}press/">{e(s["navPress"])}</a>
      <a href="{lr}support/">{e(s["navSupport"])}</a>
      <a href="{lr}privacy/">{e(s["navPrivacy"])}</a>
      <a href="{sr}terms/">{e(s["navTerms"])}</a>
    </nav>
    <p class="ft-fam">{e(s["footerFamily"])}</p>
  </div>
</footer>
</body>
</html>
"""
    # Fill seo:head and launch:sheet-play regions cleanly using the site's builders.
    ms = build_launch.release_ms(root)
    gen_launch = build_launch.regions(ms, lang=lang, root=root, root_prefix=sr, lang_prefix=lr)
    rendered = build_launch.render(raw_html, gen_launch, rel)
    rendered = build_seo.render(rel, rendered, root=root)

    manifest_entry = {
        "shown_axes": spec["shown_axes"],
        "boards": manifest_boards,
        "values": {
            ax: {
                "name": card["name"],
                "val": card["val"],
                "unit": card["unit"],
                "rank": card["rank"],
                "src": card["src"],
                "year": card["year"],
                "url": card["url"],
                "src_text": card["src_text"],
                "nodata": card["nodata"],
            }
            for ax, card in spec["cards"].items()
        },
        "consistency_rules": [r["rule"] for r in spec["rules"]],
    }
    return rendered, manifest_entry, spec["needed_flags"], cname


# ---------------------------------------------------------------------------
# Offline and live-game verification guards (HTMLParser-based, Finding 5)
# ---------------------------------------------------------------------------

VOID_TAGS: frozenset[str] = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})
EXTERNAL_OR_DATA_URL_RE = re.compile(r"^(?:https?:|//|data:|javascript:)", re.I)
REQUIRED_ASSETSIGNORE: tuple[str, ...] = (".gitignore", ".neon-test.sh")


def _is_external_or_data_url(url: str) -> bool:
    return bool(EXTERNAL_OR_DATA_URL_RE.match(url.strip()))


class _SheetHTMLParser(HTMLParser):
    """Single-pass HTMLParser extracting security/SEO/overflow signals, data-axis, fact cards, mini-boards, notes, navigation links, and visible text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._stack: list[tuple[str, set[str], dict[str, str]]] = []
        self._order = 0
        self.all_data_axes: list[str] = []

        # Security / SEO / Overflow
        self.html_lang = ""
        self.has_noindex_follow = False
        self.canonical_hrefs: list[str] = []
        self.hreflangs: list[tuple[str, str]] = []
        self.has_viewport = False
        self.disallowed_scripts: list[str] = []
        self.external_resources: list[str] = []
        self.inline_handlers: list[str] = []
        self.third_party_fonts: list[str] = []
        self.overflow_styles: list[str] = []
        self.overflow_svgs: list[str] = []

        # Content extraction
        self.facts: list[dict] = []
        self.boards: list[dict] = []
        self.consistency_notes: dict[str, str] = {}
        self.fromgame_present = False
        self.fromgame_links: list[tuple[str, str]] = []
        self.closing_present = False
        self.closing_links: list[tuple[str, str]] = []
        self.how_present = False
        self.how_links: list[tuple[str, str]] = []
        self.subnav_present = False
        self.subnav_links: list[tuple[str, str]] = []
        self.h1_text = ""
        self.meta_labels: list[str] = []
        self.has_standout_boards = False
        self.standout_headings: list[str] = []
        self.play_h3_text = ""
        self.play_p_texts: list[str] = []
        self.map_caption_text = ""
        self.map_toggle_inputs: list[tuple[str, str]] = []
        self.map_toggle_labels: list[str] = []
        self.has_map_local_svg = False
        self.has_map_world_svg = False
        self.map_hint_local_text = ""
        self.map_hint_world_text = ""
        self.sections_summary: list[tuple[str, int]] = []

        # DOM placement tracking
        self.fromgame_order: int | None = None
        self.subnav_order: int | None = None
        self.main_order: int | None = None
        self.last_fact_section_order: int | None = None
        self.closing_order: int | None = None
        self.play_card_order: int | None = None

        self._all_visible_parts: list[str] = []
        self._main_visible_parts: list[str] = []
        self._how_parts: list[str] = []

        self._cur_section: list | None = None  # [depth, heading_parts, item_count]
        self._cur_fact: dict | None = None
        self._cur_board: dict | None = None
        self._cur_mb_row: dict | None = None
        self._cur_cnote: tuple[int, str, list[str]] | None = None
        self._cur_nav_anchor: tuple[int, set[str], str, list[str]] | None = None
        self._in_fromgame_depth: int | None = None
        self._in_closing_depth: int | None = None
        self._in_how_depth: int | None = None
        self._in_subnav_depth: int | None = None
        self._in_main_depth: int | None = None
        self._in_svg_depth: int | None = None
        self._in_play_depth: int | None = None
        self._in_play_ls_depth: int | None = None
        self._in_play_h3: tuple[int, list[str]] | None = None
        self._in_play_p: tuple[int, list[str]] | None = None
        self._in_h1: tuple[int, list[str]] | None = None
        self._in_h2: tuple[int, list[str]] | None = None
        self._in_meta_label: tuple[int, list[str]] | None = None
        self._in_mapcap: tuple[int, list[str]] | None = None
        self._in_map_local_depth: int | None = None
        self._in_map_world_depth: int | None = None
        self._in_map_hint_local: tuple[int, list[str]] | None = None
        self._in_map_hint_world: tuple[int, list[str]] | None = None
        self._in_script_depth: int | None = None
        self._in_style_depth: int | None = None
        # Fast depth flags for fact-card and mini-board inner elements
        self._f_name_d: int | None = None
        self._f_src_d: int | None = None
        self._f_r_d: int | None = None
        self._f_b_d: int | None = None
        self._f_small_d: int | None = None
        self._f_rk_d: int | None = None
        self._b_title_d: int | None = None
        self._b_unit_d: int | None = None
        self._b_bsrc_d: int | None = None
        self._mb_n_d: int | None = None
        self._mb_name_d: int | None = None
        self._mb_v_d: int | None = None

    def _check_srcset(self, srcset: str) -> None:
        for cand in srcset.split(","):
            tok = cand.strip().split()
            if tok and _is_external_or_data_url(tok[0]):
                self.external_resources.append(tok[0])

    def _on_open(self, tag: str, attrs: list[tuple[str, str | None]], is_void: bool) -> None:
        tag = tag.lower()
        self._order += 1
        attr_map = {k.lower(): (v if v is not None else "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())

        # Separator so adjacent elements don't glue tokens in visible text
        self._all_visible_parts.append(" ")
        if (
            self._in_main_depth is not None
            and self._in_svg_depth is None
            and self._in_play_ls_depth is None
            and self._in_script_depth is None
            and self._in_style_depth is None
        ):
            self._main_visible_parts.append(" ")

        # Collect every data-axis attribute anywhere in the document
        if "data-axis" in attr_map and attr_map["data-axis"]:
            self.all_data_axes.append(attr_map["data-axis"])

        # Security / SEO / Overflow attribute checks
        for k, v in attrs:
            kl = k.lower()
            val = v if v is not None else ""
            if kl.startswith("on"):
                self.inline_handlers.append(f"<{tag} {kl}=...>")
            if val and THIRD_PARTY_FONT_RE.search(val):
                self.third_party_fonts.append(val)

        if tag == "html" and not self.html_lang:
            self.html_lang = attr_map.get("lang", "").strip()

        if tag == "meta":
            mname = attr_map.get("name", "").strip().lower()
            mcontent = attr_map.get("content", "").strip()
            if mname == "robots" and mcontent.lower() == "noindex,follow":
                self.has_noindex_follow = True
            if mname == "viewport" and re.fullmatch(r"width=device-width,\s*initial-scale=1", mcontent, re.I):
                self.has_viewport = True

        elif tag == "link":
            rels = set(attr_map.get("rel", "").lower().split())
            href = attr_map.get("href", "").strip()
            hreflang = attr_map.get("hreflang", "").strip()
            if rels == {"canonical"}:
                if href:
                    self.canonical_hrefs.append(href)
            elif rels == {"alternate"} and hreflang and href:
                self.hreflangs.append((hreflang, href))
                if not href.startswith(SITE + "/"):
                    self.external_resources.append(href)
            elif href and _is_external_or_data_url(href):
                self.external_resources.append(href)

        elif tag == "script":
            stype = attr_map.get("type", "").strip().lower()
            ssrc = attr_map.get("src", "").strip()
            if stype != "application/ld+json" or ssrc:
                attr_desc = " ".join(f'{k}="{v}"' if v is not None else k for k, v in attrs)
                self.disallowed_scripts.append(f"<script{' ' + attr_desc if attr_desc else ''}>")
            if ssrc and _is_external_or_data_url(ssrc):
                self.external_resources.append(ssrc)

        elif tag in {"img", "iframe", "embed", "source", "audio", "video", "track"}:
            src = attr_map.get("src", "").strip()
            if src and _is_external_or_data_url(src):
                self.external_resources.append(src)
            srcset = attr_map.get("srcset", "").strip()
            if srcset:
                self._check_srcset(srcset)

        elif tag == "object":
            data_url = attr_map.get("data", "").strip()
            if data_url and _is_external_or_data_url(data_url):
                self.external_resources.append(data_url)

        elif tag == "form":
            action = attr_map.get("action", "").strip()
            if action and _is_external_or_data_url(action):
                self.external_resources.append(action)

        elif tag == "a":
            href = attr_map.get("href", "").strip()
            if href and re.match(r"^javascript:", href, re.I):
                self.external_resources.append(href)

        style_val = attr_map.get("style", "")
        if style_val:
            if THIRD_PARTY_FONT_RE.search(style_val):
                self.third_party_fonts.append(style_val)
            for prop_m in re.finditer(r"(?<![a-z-])((?:min-)?width)\s*:\s*(\d+(?:\.\d+)?)px\b", style_val, re.I):
                if float(prop_m.group(2)) > MAX_FIXED_WIDTH_PX:
                    self.overflow_styles.append(prop_m.group(0))

        if tag == "input" and attr_map.get("type", "").strip().lower() == "checkbox" and "map-in" in classes:
            self.map_toggle_inputs.append((attr_map.get("id", "").strip(), attr_map.get("aria-label", "").strip()))

        if tag == "svg":
            w_attr = attr_map.get("width", "").strip()
            if re.fullmatch(r"\d+(?:\.\d+)?", w_attr) and float(w_attr) > MAX_FIXED_WIDTH_PX:
                self.overflow_svgs.append(w_attr)
            if self._in_map_local_depth is not None:
                self.has_map_local_svg = True
            if self._in_map_world_depth is not None:
                self.has_map_world_svg = True

        if not is_void:
            parent_entry = self._stack[-1] if self._stack else None
            self._stack.append((tag, classes, attr_map))
            depth = len(self._stack)

            if tag == "div" and "fromgame" in classes:
                self.fromgame_present = True
                if self.fromgame_order is None:
                    self.fromgame_order = self._order
                if self._in_fromgame_depth is None:
                    self._in_fromgame_depth = depth
            if tag == "main" and self._in_main_depth is None:
                self._in_main_depth = depth
                self.main_order = self._order
            if tag == "section" and "a-fs" in classes:
                has_sec_id = attr_map.get("id", "").startswith("sec-")
                if has_sec_id:
                    self.last_fact_section_order = self._order
                if self._cur_section is None:
                    self._cur_section = [depth, [], 0, has_sec_id]
            if tag == "div" and ("a-side-play" in classes or "a-play" in classes) and self.play_card_order is None:
                self.play_card_order = self._order
            if tag == "div" and "a-play" in classes and self._in_play_depth is None:
                self._in_play_depth = depth
            if tag == "div" and "a-boards" in classes:
                self.has_standout_boards = True
            if tag == "svg" and self._in_svg_depth is None:
                self._in_svg_depth = depth
            if "a-play-ls" in classes and self._in_play_ls_depth is None:
                self._in_play_ls_depth = depth
            if tag == "script" and self._in_script_depth is None:
                self._in_script_depth = depth
            if tag == "style" and self._in_style_depth is None:
                self._in_style_depth = depth

            if tag == "h1" and not self.h1_text and self._in_h1 is None:
                self._in_h1 = (depth, [])
            if tag == "h2" and self._in_h2 is None:
                self._in_h2 = (depth, [])
            if tag == "span" and parent_entry is not None and parent_entry[0] == "div" and "a-m" in parent_entry[1]:
                self._in_meta_label = (depth, [])
            if tag == "figcaption" and "mapcap" in classes and self._in_mapcap is None:
                self._in_mapcap = (depth, [])
            if tag == "label" and "map-btn" in classes:
                self.map_toggle_labels.append(attr_map.get("for", "").strip())
            if tag == "span" and "map-local" in classes and self._in_map_local_depth is None:
                self._in_map_local_depth = depth
            if tag == "span" and "map-world" in classes and self._in_map_world_depth is None:
                self._in_map_world_depth = depth
            if tag == "span" and "map-hint-local" in classes and self._in_map_hint_local is None:
                self._in_map_hint_local = (depth, [])
            if tag == "span" and "map-hint-world" in classes and self._in_map_hint_world is None:
                self._in_map_hint_world = (depth, [])
            if self._in_play_depth is not None and self._in_play_ls_depth is None:
                if tag == "h3" and self._in_play_h3 is None:
                    self._in_play_h3 = (depth, [])
                elif tag == "p" and self._in_play_p is None:
                    self._in_play_p = (depth, [])

            if tag == "div" and "a-closing" in classes:
                self.closing_present = True
                self.closing_order = self._order
                self._in_closing_depth = depth
            if tag == "p" and "a-how" in classes:
                self.how_present = True
                self._in_how_depth = depth
            if tag == "nav" and "a-subnav" in classes:
                self.subnav_present = True
                self.subnav_order = self._order
                self._in_subnav_depth = depth

            if tag == "a":
                scopes: set[str] = set()
                if self._in_fromgame_depth is not None:
                    scopes.add("fromgame")
                if self._in_closing_depth is not None:
                    scopes.add("closing")
                if self._in_how_depth is not None:
                    scopes.add("how")
                if self._in_subnav_depth is not None:
                    scopes.add("subnav")
                if scopes:
                    self._cur_nav_anchor = (depth, scopes, attr_map.get("href", "").strip(), [])

            if tag == "p" and "a-cnote" in classes and "data-consistency-rule" in attr_map:
                self._cur_cnote = (depth, attr_map["data-consistency-rule"], [])

            if tag == "div" and "a-f" in classes and "data-axis" in attr_map:
                if self._cur_section is not None:
                    self._cur_section[2] += 1
                self._cur_fact = {
                    "depth": depth,
                    "ax": attr_map["data-axis"],
                    "name": [],
                    "src_text": [],
                    "src_href": "",
                    "val": [],
                    "unit": [],
                    "rank": [],
                    "has_nd_class": False,
                }
            elif self._cur_fact is not None:
                if tag == "span" and "a-f-n" in classes and self._f_name_d is None:
                    self._f_name_d = depth
                elif tag in {"a", "span"} and "a-f-s" in classes:
                    if self._f_src_d is None:
                        self._f_src_d = depth
                    if tag == "a":
                        self._cur_fact["src_href"] = attr_map.get("href", "")
                elif tag == "div" and "a-f-r" in classes and self._f_r_d is None:
                    self._f_r_d = depth
                elif self._f_r_d is not None:
                    if tag == "b":
                        if self._f_b_d is None:
                            self._f_b_d = depth
                        if "a-nd" in classes:
                            self._cur_fact["has_nd_class"] = True
                    elif tag == "small" and self._f_b_d is not None and self._f_small_d is None:
                        self._f_small_d = depth
                    elif tag == "span" and "a-rk" in classes:
                        if self._f_rk_d is None:
                            self._f_rk_d = depth
                        if "a-rk-nd" in classes:
                            self._cur_fact["has_nd_class"] = True

            if tag == "figure" and "a-board" in classes and "data-axis" in attr_map:
                if self._cur_section is not None:
                    self._cur_section[2] += 1
                self._cur_board = {
                    "depth": depth,
                    "ax": attr_map["data-axis"],
                    "title": [],
                    "unit": [],
                    "bsrc": [],
                    "rows": [],
                }
            elif self._cur_board is not None:
                if tag == "div" and "a-mb" in classes:
                    self._cur_mb_row = {
                        "depth": depth,
                        "rank": [],
                        "name": [],
                        "val": [],
                    }
                elif self._cur_mb_row is not None:
                    if tag == "span" and "a-mb-n" in classes and self._mb_n_d is None:
                        self._mb_n_d = depth
                    elif tag == "span" and "bname" in classes and self._mb_name_d is None:
                        self._mb_name_d = depth
                    elif tag == "b" and "a-mb-v" in classes and self._mb_v_d is None:
                        self._mb_v_d = depth
                else:
                    if tag == "span" and "a-bq" in classes and self._b_title_d is None:
                        self._b_title_d = depth
                    elif tag == "span" and "a-bu" in classes and self._b_unit_d is None:
                        self._b_unit_d = depth
                    elif tag == "p" and "a-bsrc" in classes and self._b_bsrc_d is None:
                        self._b_bsrc_d = depth

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._on_open(tag, attrs, is_void=(tag.lower() in VOID_TAGS))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._on_open(tag, attrs, is_void=True)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            return
        self._all_visible_parts.append(" ")
        if (
            self._in_main_depth is not None
            and self._in_svg_depth is None
            and self._in_play_ls_depth is None
            and self._in_script_depth is None
            and self._in_style_depth is None
        ):
            self._main_visible_parts.append(" ")

        # Pop back to matching tag if present
        match_idx: int | None = None
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                match_idx = idx
                break
        if match_idx is None:
            return
        while len(self._stack) > match_idx:
            depth = len(self._stack)
            self._stack.pop()
            if self._in_main_depth == depth:
                self._in_main_depth = None
            if self._in_svg_depth == depth:
                self._in_svg_depth = None
            if self._in_play_depth == depth:
                self._in_play_depth = None
            if self._in_play_ls_depth == depth:
                self._in_play_ls_depth = None
            if self._in_script_depth == depth:
                self._in_script_depth = None
            if self._in_style_depth == depth:
                self._in_style_depth = None
            if self._in_fromgame_depth == depth:
                self._in_fromgame_depth = None
            if self._in_closing_depth == depth:
                self._in_closing_depth = None
            if self._in_how_depth == depth:
                self._in_how_depth = None
            if self._in_subnav_depth == depth:
                self._in_subnav_depth = None
            if self._in_h1 is not None and self._in_h1[0] == depth:
                self.h1_text = _fold("".join(self._in_h1[1]))
                self._in_h1 = None
            if self._in_h2 is not None and self._in_h2[0] == depth:
                h2_txt = _fold("".join(self._in_h2[1]))
                if self._cur_section is not None and not self._cur_section[1]:
                    self._cur_section[1].append(h2_txt)
                    if not self._cur_section[3]:
                        self.standout_headings.append(h2_txt)
                elif h2_txt.startswith("Where ") and h2_txt.endswith(" stands out"):
                    self.standout_headings.append(h2_txt)
                self._in_h2 = None
            if self._cur_section is not None and self._cur_section[0] == depth:
                sec_h = " ".join(self._cur_section[1]).strip()
                self.sections_summary.append((sec_h, self._cur_section[2]))
                self._cur_section = None
            if self._f_name_d == depth:
                self._f_name_d = None
            if self._f_src_d == depth:
                self._f_src_d = None
            if self._f_r_d == depth:
                self._f_r_d = None
            if self._f_b_d == depth:
                self._f_b_d = None
            if self._f_small_d == depth:
                self._f_small_d = None
            if self._f_rk_d == depth:
                self._f_rk_d = None
            if self._b_title_d == depth:
                self._b_title_d = None
            if self._b_unit_d == depth:
                self._b_unit_d = None
            if self._b_bsrc_d == depth:
                self._b_bsrc_d = None
            if self._mb_n_d == depth:
                self._mb_n_d = None
            if self._mb_name_d == depth:
                self._mb_name_d = None
            if self._mb_v_d == depth:
                self._mb_v_d = None
            if self._in_meta_label is not None and self._in_meta_label[0] == depth:
                self.meta_labels.append(_fold("".join(self._in_meta_label[1])))
                self._in_meta_label = None
            if self._in_mapcap is not None and self._in_mapcap[0] == depth:
                self.map_caption_text = _fold("".join(self._in_mapcap[1]))
                self._in_mapcap = None
            if self._in_map_local_depth == depth:
                self._in_map_local_depth = None
            if self._in_map_world_depth == depth:
                self._in_map_world_depth = None
            if self._in_map_hint_local is not None and self._in_map_hint_local[0] == depth:
                self.map_hint_local_text = _fold("".join(self._in_map_hint_local[1]))
                self._in_map_hint_local = None
            if self._in_map_hint_world is not None and self._in_map_hint_world[0] == depth:
                self.map_hint_world_text = _fold("".join(self._in_map_hint_world[1]))
                self._in_map_hint_world = None
            if self._in_play_h3 is not None and self._in_play_h3[0] == depth:
                self.play_h3_text = _fold("".join(self._in_play_h3[1]))
                self._in_play_h3 = None
            if self._in_play_p is not None and self._in_play_p[0] == depth:
                self.play_p_texts.append(_fold("".join(self._in_play_p[1])))
                self._in_play_p = None
            if self._cur_nav_anchor is not None and self._cur_nav_anchor[0] == depth:
                _, scopes, href, parts = self._cur_nav_anchor
                txt = _fold("".join(parts))
                if "fromgame" in scopes:
                    self.fromgame_links.append((href, txt))
                if "closing" in scopes:
                    self.closing_links.append((href, txt))
                if "how" in scopes:
                    self.how_links.append((href, txt))
                if "subnav" in scopes:
                    self.subnav_links.append((href, txt))
                self._cur_nav_anchor = None
            if self._cur_cnote is not None and self._cur_cnote[0] == depth:
                _, rule_id, parts = self._cur_cnote
                self.consistency_notes[rule_id] = _fold("".join(parts))
                self._cur_cnote = None
            if self._cur_fact is not None and self._cur_fact["depth"] == depth:
                f = self._cur_fact
                unit_raw = "".join(f["unit"])
                val_clean = "".join(f["val"]).strip().replace("\u2212", "-")
                rank_clean = _fold("".join(f["rank"]))
                self.facts.append({
                    "ax": f["ax"],
                    "name": _fold("".join(f["name"])),
                    "src_text": _fold("".join(f["src_text"])),
                    "src_href": f["src_href"],
                    "val": val_clean,
                    "unit": unit_raw.strip(),
                    "unit_has_nbsp": unit_raw.startswith("\xa0"),
                    "rank": rank_clean,
                    "is_nodata": f["has_nd_class"] or val_clean == "No data" or rank_clean == "Not ranked",
                })
                self._cur_fact = None
            if self._cur_mb_row is not None and self._cur_mb_row["depth"] == depth:
                r = self._cur_mb_row
                if self._cur_board is not None:
                    self._cur_board["rows"].append({
                        "rank": _fold("".join(r["rank"])),
                        "name": _fold("".join(r["name"])),
                        "val": "".join(r["val"]).strip().replace("\u2212", "-"),
                    })
                self._cur_mb_row = None
            if self._cur_board is not None and self._cur_board["depth"] == depth:
                b = self._cur_board
                # An empty unit renders as "&nbsp;" (strip() removes it); inner no-break spaces ("1 000") are text.
                unit_clean = "".join(b["unit"]).strip()
                self.boards.append({
                    "ax": b["ax"],
                    "title": _fold("".join(b["title"])),
                    "unit": unit_clean,
                    "bsrc": _fold("".join(b["bsrc"])),
                    "rows": b["rows"],
                })
                self._cur_board = None

    def handle_data(self, data: str) -> None:
        if self._in_style_depth is not None and THIRD_PARTY_FONT_RE.search(data):
            self.third_party_fonts.append(data.strip())
        if self._in_script_depth is None and self._in_style_depth is None:
            self._all_visible_parts.append(data)
            if self._in_main_depth is not None and self._in_svg_depth is None and self._in_play_ls_depth is None:
                self._main_visible_parts.append(data)

        if self._cur_nav_anchor is not None and self._in_svg_depth is None:
            self._cur_nav_anchor[3].append(data)

        if self._in_how_depth is not None and self._in_svg_depth is None:
            self._how_parts.append(data)
        if self._in_h1 is not None and self._in_svg_depth is None:
            self._in_h1[1].append(data)
        if self._in_h2 is not None and self._in_svg_depth is None:
            self._in_h2[1].append(data)
        if self._in_meta_label is not None and self._in_svg_depth is None:
            self._in_meta_label[1].append(data)
        if self._in_mapcap is not None and self._in_svg_depth is None:
            self._in_mapcap[1].append(data)
        if self._in_map_hint_local is not None and self._in_svg_depth is None:
            self._in_map_hint_local[1].append(data)
        if self._in_map_hint_world is not None and self._in_svg_depth is None:
            self._in_map_hint_world[1].append(data)
        if self._in_play_h3 is not None and self._in_svg_depth is None:
            self._in_play_h3[1].append(data)
        if self._in_play_p is not None and self._in_svg_depth is None:
            self._in_play_p[1].append(data)

        if self._cur_cnote is not None:
            self._cur_cnote[2].append(data)

        if self._cur_fact is not None:
            if self._f_name_d is not None:
                self._cur_fact["name"].append(data)
            if self._f_src_d is not None:
                self._cur_fact["src_text"].append(data)
            if self._f_r_d is not None:
                if self._f_small_d is not None and self._f_b_d is not None:
                    self._cur_fact["unit"].append(data)
                elif self._f_b_d is not None:
                    self._cur_fact["val"].append(data)
                if self._f_rk_d is not None:
                    self._cur_fact["rank"].append(data)

        if self._cur_board is not None:
            if self._cur_mb_row is not None:
                if self._mb_n_d is not None:
                    self._cur_mb_row["rank"].append(data)
                if self._mb_name_d is not None:
                    self._cur_mb_row["name"].append(data)
                if self._mb_v_d is not None:
                    self._cur_mb_row["val"].append(data)
            else:
                if self._b_title_d is not None:
                    self._cur_board["title"].append(data)
                if self._b_unit_d is not None:
                    self._cur_board["unit"].append(data)
                if self._b_bsrc_d is not None:
                    self._cur_board["bsrc"].append(data)

    @property
    def all_visible_text(self) -> str:
        return _fold("".join(self._all_visible_parts))

    @property
    def main_visible_text(self) -> str:
        return _fold("".join(self._main_visible_parts))

    @property
    def how_text(self) -> str:
        return _fold("".join(self._how_parts))


def _module_names_read(*objs: object) -> tuple[str, ...]:
    """Every name of this module that the code of `objs` reads: their own code, nested
    functions and comprehensions, class methods and properties, and any function of this
    module they call, followed through. Worked out from the code itself, so a value added
    to the parser or the abbreviation scan later is in its cache key without anyone
    having to remember it."""
    names: set[str] = set()
    seen: set[int] = set()
    g = globals()

    def walk(obj: object) -> None:
        if id(obj) in seen:
            return
        seen.add(id(obj))
        if hasattr(obj, "__wrapped__"):
            walk(obj.__wrapped__)
            return
        if isinstance(obj, type):
            for v in vars(obj).values():
                walk(v)
            return
        if isinstance(obj, property):
            for f in (obj.fget, obj.fset, obj.fdel):
                if f is not None:
                    walk(f)
            return
        code = getattr(obj, "__code__", None) if not hasattr(obj, "co_names") else obj
        if code is None:
            return
        if getattr(obj, "__module__", __name__) not in (__name__, None) and code is not obj:
            return  # another module's function: not ours to follow
        for n in code.co_names:
            if n in g:
                names.add(n)
                if getattr(g[n], "__module__", None) == __name__ and callable(g[n]):
                    walk(g[n])
        for c in code.co_consts:
            if hasattr(c, "co_names"):
                walk(c)

    for o in objs:
        walk(o)
    return tuple(sorted(names))


def _frozen(v: object) -> object:
    """A hashable stand-in for a module value as it is right now (lists and dicts are
    copied, so changing one in place changes the key too)."""
    if isinstance(v, dict):
        return ("dict", tuple((_frozen(k), _frozen(x)) for k, x in v.items()))
    if isinstance(v, (list, tuple)):
        return (type(v).__name__, tuple(_frozen(x) for x in v))
    if isinstance(v, (set, frozenset)):
        return (type(v).__name__, frozenset(_frozen(x) for x in v))
    try:
        hash(v)
    except TypeError:
        return ("repr", repr(v))
    return v


def _module_values(names: tuple[str, ...]) -> tuple[object, ...]:
    g = globals()
    return tuple(_frozen(g.get(n)) for n in names)


# Parsed pages, keyed by a digest of the exact page text AND the current value of every
# module name the parser reads (SITE, VOID_TAGS, MAX_FIXED_WIDTH_PX, the regexes, the
# parser class and helpers themselves ...). The site has 3,120 country pages
# (195 x short/full x 8 languages) and parsing is most of what a check costs; the
# mutation tests (scripts/test_checks.py) check copies of the same unchanged pages again
# for every case. A page whose text changed in any way, or a parser rule that changed,
# gives a different key and the page is parsed afresh, so the check is unchanged.
_PARSE_CACHE: dict[tuple[bytes, tuple[object, ...]], bytes] = {}


@functools.cache
def _parser_names() -> tuple[str, ...]:
    # Worked out on first use, once the whole module is loaded (some values the parser
    # reads, such as MAX_FIXED_WIDTH_PX, are defined further down this file).
    return _module_names_read(_SheetHTMLParser)


def _parser_rules() -> tuple[object, ...]:
    # The module values the parser reads, plus its own methods (a method swapped on the
    # class changes the key too).
    return (_module_values(_parser_names()), _frozen(dict(vars(_SheetHTMLParser))))


def _parse_sheet_html(page: str) -> _SheetHTMLParser:
    key = (hashlib.blake2b(page.encode("utf-8"), digest_size=32).digest(), _parser_rules())
    state = _PARSE_CACHE.get(key)
    if state is None:
        parser = _SheetHTMLParser()
        parser.feed(page)
        parser.close()
        state = _PARSE_CACHE[key] = pickle.dumps(parser.__dict__, protocol=pickle.HIGHEST_PROTOCOL)
    # Every caller gets its own fresh copy, so no check can change what a later one sees.
    parser = _SheetHTMLParser.__new__(_SheetHTMLParser)
    parser.__dict__ = pickle.loads(state)
    return parser


def manifest_rel(lang: str) -> str:
    return MANIFEST_FILE if lang == "en" else f"src/sheets_manifest_{lang}.json"


def manifest_path(lang: str, root: pathlib.Path, out_dir: pathlib.Path | None) -> pathlib.Path:
    if out_dir is not None:
        fname = "sheets_manifest.json" if lang == "en" else f"sheets_manifest_{lang}.json"
        return out_dir / fname
    return root / manifest_rel(lang)


def _raw_arb_messages(lang: str, root: pathlib.Path) -> dict[str, str] | None:
    p = site_i18n.arb_path(lang, root)
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return {k: v for k, v in raw.items() if not k.startswith("@") and isinstance(v, str)}


def lang_has_all_sheet_keys(lang: str, root: pathlib.Path) -> bool:
    msgs = _raw_arb_messages(lang, root)
    return msgs is not None and site_i18n.has_sheets(msgs)


def sheet_languages_to_build(root: pathlib.Path = ROOT) -> list[str]:
    """Return ['en'] plus every language in sheets_published whose site ARB has all SHEET_KEYS."""
    langs = ["en"]
    for lg in site_i18n.sheets_published(root):
        if lang_has_all_sheet_keys(lg, root):
            langs.append(lg)
    return langs


def _sheets_assetsignore_text(root: pathlib.Path, built_langs: list[str]) -> str:
    """Return .assetsignore keeping every non-sheet-hold line and holding /<folder>countries/ for built-but-unserved languages."""
    p = root / ".assetsignore"
    managed_subpaths = {f"{site_i18n.folder(lg)}countries" for lg in site_i18n.GAME_LOCALES}
    lines = [
        ln for ln in (p.read_text(encoding="utf-8").splitlines() if p.exists() else [])
        if ln.strip().strip("/") not in managed_subpaths
    ]
    served_set = set(site_i18n.sheets_served(root))
    held_subpaths = [
        f"/{site_i18n.folder(lg)}countries/"
        for lg in built_langs
        if lg != "en" and lg not in served_set
    ]
    return "\n".join(lines + held_subpaths) + "\n"


def _check_assetsignore(root: pathlib.Path) -> list[str]:
    """Fail if .assetsignore does not exclude dotfiles or disagrees with held/served translated country sheets."""
    p = root / ".assetsignore"
    if not p.is_file():
        return [".assetsignore is missing"]
    entries = {
        ln.strip().strip("/")
        for ln in p.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }
    bad: list[str] = []
    has_dot_glob = ".*" in entries
    for req in REQUIRED_ASSETSIGNORE:
        if req not in entries and not (req.startswith(".") and has_dot_glob):
            bad.append(f".assetsignore: {req!r} is not ignored (would be publicly served on deploy)")
    for item in sorted(root.iterdir()):
        name = item.name
        if name.startswith(".") and name != ".well-known":
            if name not in entries and not has_dot_glob:
                bad.append(f".assetsignore: dotfile {name!r} at site root is not ignored")
    if (root / site_i18n.LANGS_FILE).is_file():
        try:
            served_set = set(site_i18n.sheets_served(root))
            built_langs = sheet_languages_to_build(root)
        except SystemExit as e:
            bad.append(str(e))
            return bad
        for lg in built_langs:
            if lg == "en":
                continue
            sub = f"{site_i18n.folder(lg)}countries/"
            ignored_flag = site_i18n.is_assetsignored(f"{sub}index.html", entries)
            if lg not in served_set and not ignored_flag:
                bad.append(
                    f".assetsignore: {lg} country sheets are held (not in sheets_served) "
                    f"but '/{sub}' is not ignored"
                )
            elif lg in served_set and ignored_flag:
                bad.append(
                    f".assetsignore: {lg} country sheets are in sheets_served "
                    f"but '/{sub}' is still ignored"
                )
    return bad


def _check_page_security_and_seo(
    rel: str,
    want_canon: str,
    parsed: _SheetHTMLParser,
    *,
    lang: str = "en",
    iso: str = "",
    layout: str = "short",
    served_langs: list[str] | None = None,
) -> list[str]:
    bad: list[str] = []

    if parsed.html_lang and parsed.html_lang != lang:
        bad.append(f'{rel}: <html lang="{parsed.html_lang}"> != expected {lang!r}')

    # 1. noindex,follow
    if not parsed.has_noindex_follow:
        bad.append(f'{rel}: missing <meta name="robots" content="noindex,follow">')

    # 2. self-canonical
    if parsed.canonical_hrefs != [want_canon]:
        bad.append(f"{rel}: missing or wrong self-canonical {want_canon} (got {parsed.canonical_hrefs!r})")

    # 2b. hreflang alternates (only en + sheets_served; held pages carry none)
    if served_langs is not None and iso:
        if served_langs and (lang == "en" or lang in served_langs):
            want_hl = [
                (lg, sheet_page_url(lg, iso, layout))
                for lg in ["en", *served_langs]
            ] + [("x-default", sheet_page_url("en", iso, layout))]
        else:
            want_hl = []
        if parsed.hreflangs != want_hl:
            bad.append(f"{rel}: hreflang alternates {parsed.hreflangs!r} != expected {want_hl!r}")

    # 3. No scripts of any kind (no third-party scripts, no inline scripts)
    for sc in parsed.disallowed_scripts:
        bad.append(f"{rel}: disallowed {sc} on country sheet (no third-party or inline scripts)")

    # 4. No inline event handlers
    for h in parsed.inline_handlers:
        bad.append(f"{rel}: disallowed inline event handler {h}")

    # 5. No Google Fonts or other third-party font services, no external/data resources
    if parsed.third_party_fonts:
        bad.append(f"{rel}: references a third-party font service ({parsed.third_party_fonts[0]!r})")
    for url in parsed.external_resources:
        bad.append(f"{rel}: loads external or data resource {url!r}")

    # 6. No Daily answer / today's Daily question
    m_daily = DAILY_LEAK_RE.search(parsed.all_visible_text)
    if m_daily:
        bad.append(f"{rel}: mentions {m_daily.group(0)!r} (no Daily question or answer on country sheets)")

    return bad


def _check_fromgame_bar(
    rel: str,
    parsed: _SheetHTMLParser,
    want_href: str,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    """Both short and full pages must have the .fromgame bar before <main> with one localized back link."""
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    want_text = s["sheetFromGameBack"]
    bad: list[str] = []
    if not parsed.fromgame_present:
        bad.append(f"{rel}: missing 'Back to the game' bar (.fromgame)")
        return bad
    if parsed.fromgame_order is None or parsed.main_order is None or not (parsed.fromgame_order < parsed.main_order):
        bad.append(f"{rel}: 'Back to the game' bar (.fromgame) must appear before <main>")
    if len(parsed.fromgame_links) == 0:
        bad.append(f"{rel}: 'Back to the game' bar (.fromgame) is missing link to {want_href!r}")
    elif len(parsed.fromgame_links) > 1:
        bad.append(
            f"{rel}: 'Back to the game' bar (.fromgame) must contain exactly one link "
            f"(found {len(parsed.fromgame_links)}: {parsed.fromgame_links!r})"
        )
    else:
        href, text = parsed.fromgame_links[0]
        if href != want_href:
            bad.append(f"{rel}: 'Back to the game' link href {href!r} must be {want_href!r}")
        if text != want_text:
            bad.append(f"{rel}: 'Back to the game' link text {text!r} != {want_text!r}")
    return bad


def _check_short_no_nodata(
    rel: str,
    parsed: _SheetHTMLParser,
    *,
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    """Short pages must never show a 'No data' / 'Not ranked' fact card."""
    nodata_val = site_strings["sheetNoData"] if site_strings else "No data"
    nodata_rank = site_strings["sheetNotRanked"] if site_strings else "Not ranked"
    bad: list[str] = []
    for card in parsed.facts:
        if card["is_nodata"] or card["val"] == nodata_val or card["rank"] == nodata_rank:
            bad.append(f"{rel}: short page must not show a 'No data' fact card ({card['ax']!r})")
    return bad


def _template_to_regex(template: str, fixed: dict[str, str], groups: tuple[str, ...]) -> re.Pattern[str]:
    """Compile an ARB template with fixed literal substitutions and numeric capture groups."""
    tokens = re.split(r"(\{[A-Za-z]+\})", template)
    parts: list[str] = []
    for tok in tokens:
        if len(tok) > 2 and tok[0] == "{" and tok[-1] == "}":
            name = tok[1:-1]
            if name in fixed:
                parts.append(re.escape(fixed[name]))
            elif name in groups:
                parts.append(rf"(?P<{name}>\d+)")
            else:
                parts.append(re.escape(tok))
        else:
            parts.append(re.escape(tok))
    return re.compile("^" + "".join(parts) + "$")


def _check_country_wording(
    rel: str,
    iso: str,
    cname: str,
    layout: str,
    parsed: _SheetHTMLParser,
    shown_count: int | None = None,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
    tz_label: str | None = None,
) -> list[str]:
    """Verify bare <h1>, localized prose/headings, hero time-zone label, standout placement, and play card wording."""
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    bad: list[str] = []
    cname_prose = country_in_prose(iso, cname, lang=lang)
    cname_start = country_in_prose(iso, cname, start=True, lang=lang)
    want_h1 = AbbrevExpander().expand(cname) if lang == "en" else cname

    if parsed.h1_text != want_h1:
        bad.append(f"{rel}: <h1> {parsed.h1_text!r} != bare country name {want_h1!r}")

    if lang == "en":
        if "Time zones" in parsed.meta_labels:
            bad.append(f"{rel}: hero card uses 'Time zones' instead of 'Time-zone regions'")
        if "Time-zone regions" not in parsed.meta_labels:
            bad.append(f"{rel}: hero card is missing 'Time-zone regions' label")
    elif tz_label:
        if tz_label not in parsed.meta_labels:
            bad.append(f"{rel}: hero card is missing localized time-zone label {tz_label!r} (got {parsed.meta_labels!r})")
        if "Time-zone regions" in parsed.meta_labels or "Time zones" in parsed.meta_labels:
            bad.append(f"{rel}: hero card leaked English time-zone label onto {lang} page")

    want_play_h3 = site_i18n.fill(s["sheetPlayCardHeading"], country=cname_prose)
    if parsed.play_h3_text != want_play_h3:
        bad.append(f"{rel}: play card heading {parsed.play_h3_text!r} != {want_play_h3!r}")

    re_all = _template_to_regex(s["sheetPlayCardCountAll"], {"country": cname_prose}, ("total",))
    re_partial = _template_to_regex(s["sheetPlayCardCountPartial"], {"country": cname_prose}, ("have", "total"))
    matched_any = False
    for p in parsed.play_p_texts:
        if re_all.fullmatch(p):
            matched_any = True
        else:
            mp = re_partial.fullmatch(p)
            if mp:
                matched_any = True
                if mp.group("have") == mp.group("total"):
                    if lang == "en":
                        bad.append(
                            f"{rel}: play card uses awkward 'on {mp.group('have')} of its {mp.group('total')} questions.' "
                            f"(use 'on all {mp.group('total')} questions.')"
                        )
                    else:
                        bad.append(
                            f"{rel}: play card uses awkward partial phrasing for all {mp.group('total')} questions ({p!r})"
                        )
    if not matched_any:
        if lang == "en":
            want_play_prefix = f"The game has figures for {cname_prose} on "
            bad.append(f"{rel}: play card missing sentence starting with {want_play_prefix!r} (got {parsed.play_p_texts!r})")
        else:
            bad.append(
                f"{rel}: play card missing expected question-count sentence for {cname_prose!r} "
                f"(got {parsed.play_p_texts!r})"
            )

    if layout == "short":
        want_standout = site_i18n.fill(s["sheetStandoutHeading"], country=cname_prose)
        if parsed.boards:
            if parsed.standout_headings != [want_standout]:
                bad.append(f"{rel}: short page standout heading {parsed.standout_headings!r} != [{want_standout!r}]")
        else:
            if parsed.standout_headings:
                bad.append(f"{rel}: short page has standout heading {parsed.standout_headings!r} with no mini-boards")
        if shown_count is not None:
            want_how_prefix = site_i18n.fill(s["sheetShowingHighlights"], shown=str(shown_count), country=cname_prose)
            if not parsed.how_text.startswith(want_how_prefix):
                bad.append(f"{rel}: short page .a-how text must start with {want_how_prefix!r} (got {parsed.how_text[:80]!r})")
    else:
        if parsed.standout_headings or parsed.has_standout_boards or parsed.boards:
            bad.append(f"{rel}: full page must not include 'Where ... stands out' section or mini-boards")

    if lang == "en" and iso.upper() in COUNTRIES_WITH_THE:
        if parsed.map_caption_text.startswith(f"{cname} "):
            bad.append(f"{rel}: map caption starts with bare {cname!r} instead of {cname_start!r}")
        if iso.upper() == "NL" and parsed.map_caption_text.startswith("European Netherlands "):
            bad.append(f"{rel}: map caption starts with 'European Netherlands' instead of 'The European Netherlands'")

    return bad


def _check_short_closing(
    rel: str,
    parsed: _SheetHTMLParser,
    iso: str,
    cname: str,
    full_fact_count: int,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    """Short page closing area must sit after the last fact section, before the play card, with exactly one link to ./all/."""
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    bad: list[str] = []
    if not parsed.closing_present:
        bad.append(f"{rel}: short page is missing closing area (.a-closing) with link to './all/'")
        return bad
    if not parsed.how_present:
        bad.append(f"{rel}: short page is missing closing .a-how line")
    if parsed.how_links:
        bad.append(f"{rel}: short page closing .a-how line must not contain a link (found {parsed.how_links!r})")
    if (
        parsed.last_fact_section_order is None
        or parsed.closing_order is None
        or parsed.play_card_order is None
        or not (parsed.last_fact_section_order < parsed.closing_order < parsed.play_card_order)
    ):
        bad.append(f"{rel}: short page closing area must appear after the last fact section and before the play card")
    if len(parsed.closing_links) == 0:
        bad.append(f"{rel}: short page closing area is missing link to './all/'")
    elif len(parsed.closing_links) > 1:
        bad.append(
            f"{rel}: short page closing area must contain exactly one link to './all/' "
            f"(found {len(parsed.closing_links)}: {parsed.closing_links!r})"
        )
    else:
        href, text = parsed.closing_links[0]
        if href != "./all/":
            bad.append(f"{rel}: short page closing link href {href!r} must be './all/'")
        want_text = site_i18n.fill(
            s["sheetSeeAllFacts"], count=str(full_fact_count), country=country_in_prose(iso, cname, lang=lang)
        )
        if text != want_text:
            bad.append(f"{rel}: short page closing link text {text!r} != {want_text!r}")
    return bad


def _check_full_back_link(
    rel: str,
    parsed: _SheetHTMLParser,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    """Full page must have a localized back-to-summary link to '../' at the top under the back-to-game bar."""
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    want_text = s["sheetBackToSummary"]
    bad: list[str] = []
    if not parsed.subnav_present:
        bad.append(f"{rel}: full page is missing 'Back to the summary' bar (.a-subnav)")
        return bad
    if (
        parsed.fromgame_order is None
        or parsed.subnav_order is None
        or parsed.main_order is None
        or not (parsed.fromgame_order < parsed.subnav_order < parsed.main_order)
    ):
        bad.append(f"{rel}: full page 'Back to the summary' bar must sit under the back-to-game bar before <main>")
    if len(parsed.subnav_links) == 0:
        bad.append(f"{rel}: full page is missing 'Back to the summary' link to '../'")
    elif len(parsed.subnav_links) > 1:
        bad.append(
            f"{rel}: full page subnav must contain exactly one link to '../' "
            f"(found {len(parsed.subnav_links)}: {parsed.subnav_links!r})"
        )
    else:
        href, text = parsed.subnav_links[0]
        if href != "../":
            bad.append(f"{rel}: full page back-to-summary link href {href!r} must be '../'")
        if text != want_text:
            bad.append(f"{rel}: full page back-to-summary link text {text!r} != {want_text!r}")
    if not parsed.how_present:
        bad.append(f"{rel}: full page is missing closing .a-how line")
    if parsed.how_links:
        bad.append(f"{rel}: full page closing .a-how line must not contain a link (found {parsed.how_links!r})")
    return bad


def _check_page_abbreviations(rel: str, parsed: _SheetHTMLParser, *, lang: str = "en") -> list[str]:
    """Fail if any known English abbreviation appears unexpanded or before its full (short) introduction (Finding 8).

    Applies to English pages only; non-English pages use the game's *UnitsFull keys on first use (verified via card/board titles).
    """
    if lang != "en":
        return []
    return [f"{rel}: {msg}" for msg in _abbreviation_problems(parsed.main_visible_text)]


# Pure in the page's visible text and the abbreviation rules (ABBREVIATIONS and the
# regexes built from it): the answer is kept per (text, rules as they are now) for the
# mutation tests, which check the same unchanged pages again. Change a rule and the
# key changes, so the next answer is a fresh one.
def _abbreviation_problems(text: str) -> tuple[str, ...]:
    return _abbreviation_problems_for(text, _module_values(_abbr_names()))


@functools.lru_cache(maxsize=None)
def _abbreviation_problems_for(text: str, _rules: tuple[object, ...]) -> tuple[str, ...]:
    bad: list[str] = []
    first_pos: dict[str, int] = {}
    for m in _ABBR_COMBINED_RE.finditer(text):
        short = m.group(0)
        if short not in first_pos:
            first_pos[short] = m.start()
    for short, full, mode in ABBREVIATIONS:
        pos = first_pos.get(short)
        if pos is None:
            continue
        if mode == "always":
            bad.append(f"unexpanded abbreviation {short!r} (spell out as {full!r})")
            continue
        m_intro = _ABBR_INTRO_RE[short].search(text)
        if m_intro is None or (m_intro.end() - len(short) - 1) > pos:
            bad.append(
                f"abbreviation {short!r} appears before its full form {full!r} (expected '{full} ({short})')"
            )
    return tuple(bad)


@functools.cache
def _abbr_names() -> tuple[str, ...]:
    return _module_names_read(_abbreviation_problems_for)


MAX_FIXED_WIDTH_PX = 360.0


def _iter_css_rules(css_text: str) -> list[tuple[str, str]]:
    """Parse top-level and @media-nested CSS rule blocks into (selector, declarations) pairs."""
    rules: list[tuple[str, str]] = []
    i = 0
    n = len(css_text)
    while i < n:
        brace = css_text.find("{", i)
        if brace == -1:
            break
        header = " ".join(css_text[i:brace].split())
        depth = 1
        j = brace + 1
        while j < n and depth > 0:
            ch = css_text[j]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            j += 1
        body = css_text[brace + 1:j - 1]
        if header.startswith("@"):
            rules.extend(_iter_css_rules(body))
        elif header:
            rules.append((header, body))
        i = j
    return rules


def _check_sheet_css_overflow(root: pathlib.Path) -> list[str]:
    """Static check on the COUNTRY SHEETS CSS section in style.css for sideways-overflow traps."""
    bad: list[str] = []
    css_path = root / "style.css"
    if not css_path.is_file():
        return ["style.css is missing"]
    css = css_path.read_text(encoding="utf-8")
    m = re.search(r"/\*[^*]*COUNTRY SHEETS\b.*?\*/", css, re.S)
    if not m:
        return ["style.css: missing COUNTRY SHEETS section marker"]
    sheet_css = re.sub(r"/\*.*?\*/", "", css[m.end():], flags=re.S)

    for selector, body in _iter_css_rules(sheet_css):
        decls: dict[str, str] = {}
        for part in body.split(";"):
            part = part.strip()
            if ":" not in part:
                continue
            prop, val = part.split(":", 1)
            prop = prop.strip().lower()
            val = val.strip()
            decls[prop] = val

            # 1. Fixed width / min-width > 360px or > 100vw
            if prop in {"width", "min-width"}:
                for px_s in re.findall(r"(?<![a-z0-9_.-])(\d+(?:\.\d+)?)px\b", val, re.I):
                    if float(px_s) > MAX_FIXED_WIDTH_PX:
                        bad.append(
                            f"style.css ({selector}): {prop}: {val} exceeds {int(MAX_FIXED_WIDTH_PX)}px "
                            f"(risks horizontal overflow on phones)"
                        )
                for vw_s in re.findall(r"(?<![a-z0-9_.-])(\d+(?:\.\d+)?)vw\b", val, re.I):
                    if float(vw_s) > 100.0:
                        bad.append(f"style.css ({selector}): {prop}: {val} exceeds 100vw")

            # 2. grid-template-columns must bound tracks with minmax(0, ...) and stay <= 360px
            if prop == "grid-template-columns":
                for px_s in re.findall(r"(?<![a-z0-9_.-])(\d+(?:\.\d+)?)px\b", val, re.I):
                    if float(px_s) > MAX_FIXED_WIDTH_PX:
                        bad.append(
                            f"style.css ({selector}): grid-template-columns ({val}) has fixed track > "
                            f"{int(MAX_FIXED_WIDTH_PX)}px"
                        )
                for min_arg, _max_arg in re.findall(r"minmax\s*\(([^,)]+),([^)]+)\)", val, re.I):
                    if not re.fullmatch(r"0(?:[a-z%]+)?", min_arg.strip(), re.I):
                        bad.append(
                            f"style.css ({selector}): grid-template-columns ({val}) uses minmax() "
                            f"without 0 minimum"
                        )
                outside_minmax = re.sub(r"minmax\s*\([^)]*\)", "", val, flags=re.I)
                if re.search(r"\b\d+(?:\.\d+)?fr\b|\bauto\b", outside_minmax, re.I):
                    bad.append(
                        f"style.css ({selector}): grid-template-columns ({val}) has unconstrained track "
                        f"without minmax(0, ...)"
                    )

            # 3. white-space: nowrap in country-sheet CSS prevents wrapping on narrow screens
            if prop == "white-space" and re.search(r"\bnowrap\b", val, re.I):
                bad.append(
                    f"style.css ({selector}): white-space: {val} risks horizontal overflow on phones"
                )

        # 4. Every display: grid container in sheet CSS must declare explicit grid-template-columns
        if decls.get("display", "").lower() in {"grid", "inline-grid"} and "grid-template-columns" not in decls:
            bad.append(
                f"style.css ({selector}): display: {decls['display']} without grid-template-columns "
                f"(implicit auto track can overflow phones)"
            )

    return bad


def _check_page_overflow(rel: str, parsed: _SheetHTMLParser) -> list[str]:
    """Static markup checks on a country sheet for sideways-overflow hazards."""
    bad: list[str] = []
    if not parsed.has_viewport:
        bad.append(f"{rel}: missing responsive viewport meta tag")
    for st in parsed.overflow_styles:
        bad.append(f"{rel}: inline style {st!r} exceeds {int(MAX_FIXED_WIDTH_PX)}px")
    for w in parsed.overflow_svgs:
        bad.append(f'{rel}: <svg width="{w}"> exceeds {int(MAX_FIXED_WIDTH_PX)}px (use viewBox + CSS)')
    if any(f["unit_has_nbsp"] for f in parsed.facts):
        bad.append(f"{rel}: fact value uses non-breaking &nbsp; before unit (prevents wrapping on narrow screens)")
    return bad


def _check_boards(
    rel: str,
    got_boards: list[dict],
    want_boards: list[dict] | None,
    label: str,
    card_vals: dict[str, str] | None = None,
    card_ranks: dict[str, str] | None = None,
    *,
    lang: str = "en",
) -> list[str]:
    """Verify mini-board distinct-rank values (Finding 2), capped decimals, card rank agreement, and exact rows/units/sources (Finding 5)."""
    bad: list[str] = []
    dsep = _decimal_sep_for(lang)
    for b in got_boards:
        rows = b["rows"]
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                if rows[i]["rank"] != rows[j]["rank"] and rows[i]["val"] == rows[j]["val"]:
                    bad.append(
                        f"{rel}: mini-board {b['ax']!r} shows identical value {rows[i]['val']!r} "
                        f"for distinct ranks {rows[i]['rank']!r} and {rows[j]['rank']!r}"
                    )
        for r in rows:
            rv = r["val"]
            if "trillion" in rv:
                row_max_dec = 4
            elif "billion" in rv:
                row_max_dec = 3
            elif lang != "en" and re.search(r"[^\d\s.,%<>+\-\u00a0\u202f]", rv):
                # Compact localized scale word (e.g. Milliarden, Billionen, milliards, 兆, 億, трлн)
                row_max_dec = 4
            else:
                cleaned = rv.replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
                if dsep == ",":
                    cleaned = cleaned.replace(".", "").replace(",", ".")
                else:
                    cleaned = cleaned.replace(",", "")
                m_num = re.search(r"-?\d+(?:\.\d+)?", cleaned)
                num_v = abs(float(m_num.group(0))) if m_num else 1.0
                if 0 < num_v < 0.01:
                    row_max_dec = 4
                elif 0 < num_v < 0.1:
                    row_max_dec = 3
                else:
                    row_max_dec = 2
            got_dec = _formatted_decimals(rv, lang)
            if got_dec > row_max_dec:
                bad.append(
                    f"{rel}: mini-board {b['ax']!r} value {rv!r} has {got_dec} decimals "
                    f"(max {row_max_dec})"
                )
        if card_ranks and b["ax"] in card_ranks:
            board_rank_txt = b["bsrc"].split(" \u00b7 ", 1)[0]
            if board_rank_txt != card_ranks[b["ax"]]:
                bad.append(
                    f"{rel}: mini-board {b['ax']!r} rank {board_rank_txt!r} != fact card rank {card_ranks[b['ax']]!r}"
                )

    if not isinstance(want_boards, list):
        bad.append(f"{rel}: {label} is missing mini-boards ('boards')")
        return bad
    for wb in want_boards:
        if not isinstance(wb, dict) or not all(k in wb for k in ("ax", "unit", "bsrc", "rows")):
            bad.append(f"{rel}: {label} mini-board entry is malformed or missing required fields")
            return bad
    got_axes = [b["ax"] for b in got_boards]
    want_axes = [b["ax"] for b in want_boards]
    if got_axes != want_axes:
        bad.append(f"{rel}: mini-board axes {got_axes} != {label} {want_axes}")
        return bad
    for gb, wb in zip(got_boards, want_boards):
        ax = gb["ax"]
        if gb["unit"] != wb["unit"]:
            bad.append(f"{rel}: mini-board {ax!r} unit {gb['unit']!r} != {label} unit {wb['unit']!r}")
        if gb["bsrc"] != wb["bsrc"]:
            bad.append(f"{rel}: mini-board {ax!r} source {gb['bsrc']!r} != {label} source {wb['bsrc']!r}")
        if len(gb["rows"]) != len(wb["rows"]):
            bad.append(f"{rel}: mini-board {ax!r} has {len(gb['rows'])} rows != {label} {len(wb['rows'])}")
            continue
        for idx, (gr, wr) in enumerate(zip(gb["rows"], wb["rows"])):
            if gr["rank"] != wr["rank"]:
                bad.append(f"{rel}: mini-board {ax!r} row {idx + 1} rank {gr['rank']!r} != {label} rank {wr['rank']!r}")
            if gr["name"] != wr["name"]:
                bad.append(f"{rel}: mini-board {ax!r} row {idx + 1} country {gr['name']!r} != {label} country {wr['name']!r}")
            if gr["val"] != wr["val"]:
                bad.append(f"{rel}: mini-board {ax!r} row {idx + 1} value {gr['val']!r} != {label} value {wr['val']!r}")
    return bad


def _check_card_fields(
    rel: str,
    ax: str,
    got: dict,
    exp: dict,
    label: str,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    nodata_val = s["sheetNoData"]
    nodata_rank = s["sheetNotRanked"]
    bad: list[str] = []
    if not isinstance(exp, dict):
        return [f"{rel}: {ax} {label} entry is missing or invalid"]
    for req_key in ("val", "rank", "unit", "src_text", "url"):
        if req_key not in exp or not isinstance(exp[req_key], str):
            bad.append(f"{rel}: {ax} {label} entry is missing required field {req_key!r}")
    if "name" in exp and isinstance(exp["name"], str) and got["name"] != exp["name"]:
        bad.append(f"{rel}: {ax} name {got['name']!r} != {label} name {exp['name']!r}")
    if "val" in exp and isinstance(exp["val"], str) and got["val"] != exp["val"]:
        bad.append(f"{rel}: {ax} value {got['val']!r} != {label} value {exp['val']!r}")
    if "rank" in exp and isinstance(exp["rank"], str) and got["rank"] != exp["rank"]:
        bad.append(f"{rel}: {ax} rank {got['rank']!r} != {label} rank {exp['rank']!r}")
    if exp.get("nodata") and (got["val"] != nodata_val or got["rank"] != nodata_rank):
        bad.append(
            f"{rel}: {ax} has no data and must read {nodata_val!r} / {nodata_rank!r}, not {got['val']!r} / {got['rank']!r}"
        )
    if "unit" in exp and isinstance(exp["unit"], str) and got["unit"] != exp["unit"]:
        bad.append(f"{rel}: {ax} unit {got['unit']!r} != {label} unit {exp['unit']!r}")
    if "src_text" in exp and isinstance(exp["src_text"], str) and got["src_text"] != exp["src_text"]:
        bad.append(f"{rel}: {ax} source/year {got['src_text']!r} != {label} {exp['src_text']!r}")
    if not got["src_href"]:
        bad.append(f"{rel}: {ax} source link has empty URL (every fact must link to its source)")
    if "url" in exp and isinstance(exp["url"], str):
        if not exp["url"].strip():
            bad.append(f"{rel}: {ax} {label} entry has empty 'url'")
        elif got["src_href"] != exp["url"]:
            bad.append(f"{rel}: {ax} source URL {got['src_href']!r} != {label} URL {exp['url']!r}")
    return bad


def _check_no_empty_sections_or_bad_literals(rel: str, parsed: _SheetHTMLParser) -> list[str]:
    bad: list[str] = []
    for heading, item_count in parsed.sections_summary:
        if item_count == 0:
            bad.append(f"{rel}: empty section heading {heading!r} (must never render an empty section)")
    m_lit = BAD_LITERAL_RE.search(parsed.all_visible_text)
    if m_lit:
        bad.append(f"{rel}: contains forbidden literal {m_lit.group(0)!r} in visible text")
    m_none = STRAY_NONE_RE.search(parsed.all_visible_text)
    if m_none:
        bad.append(f"{rel}: contains stray 'None' literal in visible text")
    return bad


def _check_map_toggle(
    rel: str,
    parsed: _SheetHTMLParser,
    *,
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
) -> list[str]:
    """Verify the script-free HTML/CSS close-up <-> world map toggle, aria-label, SVGs, and captions."""
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    want_local = s["sheetMapHintLocal"]
    want_world = s["sheetMapHintWorld"]
    bad: list[str] = []
    if len(parsed.map_toggle_inputs) != 1:
        bad.append(f"{rel}: expected 1 map view toggle checkbox (.map-in), found {len(parsed.map_toggle_inputs)}")
        return bad
    in_id, aria = parsed.map_toggle_inputs[0]
    if not in_id:
        bad.append(f"{rel}: map view toggle checkbox (.map-in) is missing id")
    if not aria:
        bad.append(f"{rel}: map view toggle checkbox (.map-in) is missing aria-label")
    if in_id and in_id not in parsed.map_toggle_labels:
        bad.append(f"{rel}: map view toggle label (.map-btn) missing for={in_id!r}")
    if not parsed.has_map_local_svg:
        bad.append(f"{rel}: map view is missing close-up SVG (.map-local)")
    if not parsed.has_map_world_svg:
        bad.append(f"{rel}: map view is missing world SVG (.map-world)")
    if parsed.map_hint_local_text != want_local:
        bad.append(f"{rel}: close-up map hint {parsed.map_hint_local_text!r} != {want_local!r}")
    if parsed.map_hint_world_text != want_world:
        bad.append(f"{rel}: world map hint {parsed.map_hint_world_text!r} != {want_world!r}")
    return bad


def _check_single_page(
    rel: str,
    want_canon: str,
    parsed: _SheetHTMLParser,
    layout: str,
    policy: dict[str, str],
    deny_list: dict[str, str],
    expected_axes: list[str],
    want_entry: dict,
    label: str,
    *,
    iso: str,
    cname: str,
    full_fact_count: int,
    fromgame_href: str,
    ref_note: str = "",
    lang: str = "en",
    site_strings: dict[str, str] | None = None,
    tz_label: str | None = None,
    served_langs: list[str] | None = None,
) -> list[str]:
    s = site_strings if site_strings is not None else site_i18n.strings(lang)
    bad: list[str] = []
    bad += _check_page_security_and_seo(
        rel, want_canon, parsed, lang=lang, iso=iso, layout=layout, served_langs=served_langs
    )
    bad += _check_page_overflow(rel, parsed)
    bad += _check_page_abbreviations(rel, parsed, lang=lang)
    bad += _check_fromgame_bar(rel, parsed, fromgame_href, lang=lang, site_strings=s)
    bad += _check_no_empty_sections_or_bad_literals(rel, parsed)
    bad += _check_map_toggle(rel, parsed, lang=lang, site_strings=s)

    # Check every data-axis attribute (both fact rows and standout mini-boards, any quote style)
    for ax in sorted(set(parsed.all_data_axes)):
        if policy.get(ax) != "allowed":
            if ref_note:
                bad.append(f"{rel}: axis {ax!r} is web_republish={policy.get(ax)!r} at {ref_note} (refusing non-allowed axis)")
            else:
                bad.append(f"{rel}: axis {ax!r} has web_republish={policy.get(ax)!r} (only 'allowed' may appear)")
        if ax in deny_list:
            bad.append(f"{rel}: axis {ax!r} is on {DENY_FILE} ({deny_list[ax]})")

    rendered = parsed.facts
    rendered_map = {f["ax"]: f for f in rendered}
    if len(rendered_map) != len(rendered):
        bad.append(f"{rel}: duplicate axis row rendered")

    if not isinstance(want_entry, dict):
        bad.append(f"{rel}: {label} is missing {layout!r} entry")
        return bad

    want_vals = want_entry.get("values")
    if not isinstance(want_vals, dict):
        bad.append(f"{rel}: {label} is missing 'values'")
        want_vals = {}
    want_boards = want_entry.get("boards")

    if layout == "short":
        card_vals = {ax: c["val"] for ax, c in rendered_map.items()}
        card_ranks = {ax: c["rank"] for ax, c in rendered_map.items()}
        bad += _check_boards(
            rel, parsed.boards, want_boards, label, card_vals=card_vals, card_ranks=card_ranks, lang=lang
        )
        bad += _check_short_no_nodata(rel, parsed, site_strings=s)
        if len(rendered) == 0:
            bad.append(f"{rel}: short page has 0 facts")
        if len(rendered) > SHORT_MAX_FACTS:
            bad.append(f"{rel}: short page has {len(rendered)} facts (max {SHORT_MAX_FACTS})")
        expected_short = want_entry.get("shown_axes")
        if not isinstance(expected_short, list):
            bad.append(f"{rel}: {label} is missing 'shown_axes'")
        else:
            missing_ax = sorted(set(expected_short) - set(rendered_map))
            extra_ax = sorted(set(rendered_map) - set(expected_short))
            if missing_ax:
                bad.append(f"{rel}: missing short-page axis/axes {missing_ax[:5]} ({len(missing_ax)} total)")
            if extra_ax:
                bad.append(f"{rel}: unexpected short-page axis/axes {extra_ax[:5]} ({len(extra_ax)} total)")
        bad += _check_short_closing(rel, parsed, iso, cname, full_fact_count, lang=lang, site_strings=s)
        bad += _check_country_wording(
            rel, iso, cname, layout, parsed,
            shown_count=len(expected_short) if isinstance(expected_short, list) else len(rendered),
            lang=lang,
            site_strings=s,
            tz_label=tz_label,
        )
    else:
        if want_boards:
            bad.append(f"{rel}: {label} full entry must not list mini-boards (got {len(want_boards)})")
        missing_ax = sorted(set(expected_axes) - set(rendered_map))
        extra_ax = sorted(set(rendered_map) - set(expected_axes))
        if missing_ax:
            bad.append(f"{rel}: missing allowed axis/axes {missing_ax[:5]} ({len(missing_ax)} total)")
        if extra_ax:
            bad.append(f"{rel}: unexpected axis/axes {extra_ax[:5]} ({len(extra_ax)} total)")
        bad += _check_full_back_link(rel, parsed, lang=lang, site_strings=s)
        bad += _check_country_wording(rel, iso, cname, layout, parsed, lang=lang, site_strings=s, tz_label=tz_label)

    override_foreign_born = s["sheetAxisOverrideForeignBornShare"]
    for ax, got_card in rendered_map.items():
        if ax == "foreign_born_share_pct" and got_card["name"] != override_foreign_born:
            bad.append(f"{rel}: {ax} label {got_card['name']!r} != {override_foreign_born!r}")
        if ax not in want_vals:
            bad.append(f"{rel}: {label} is missing values entry for rendered axis {ax!r}")
            continue
        if layout == "short" and isinstance(want_vals[ax], dict) and want_vals[ax].get("nodata"):
            bad.append(f"{rel}: short page axis {ax!r} has no data in {label}")
        bad += _check_card_fields(rel, ax, got_card, want_vals[ax], label, lang=lang, site_strings=s)

    notes = parsed.consistency_notes
    for rule_id in want_entry.get("consistency_rules") or []:
        note_txt = notes.get(rule_id, "")
        if len(note_txt) < 20:
            bad.append(f"{rel}: FR-55 consistency rule {rule_id!r} rendered without its required note")

    return bad


def _check_lang_offline(
    lang: str,
    root: pathlib.Path,
    target_dir: pathlib.Path,
    out_dir: pathlib.Path | None,
    deny_list: dict[str, str],
    served_langs: list[str],
) -> list[str]:
    bad: list[str] = []
    mp = manifest_path(lang, root, out_dir)
    m_label = manifest_rel(lang)
    if not mp.is_file():
        return [f"{mp} is missing; run scripts/build_sheets.py --game <path>"]
    manifest = json.loads(mp.read_text(encoding="utf-8"))

    roster_list, site_list, list_errs = manifest_countries_lists(manifest, label=m_label)
    bad += list_errs
    expected_countries = sorted(set(roster_list) | set(site_list))
    if not expected_countries:
        return bad

    is_custom_out = out_dir is not None and out_dir.resolve() != root.resolve()
    facts_path = root / FACTS_FILE
    if lang == "en" and not is_custom_out and facts_path.is_file():
        facts_countries = json.loads(facts_path.read_text(encoding="utf-8")).get("countries")
        if isinstance(facts_countries, int) and len(site_list) != facts_countries:
            bad.append(
                f"{m_label}: website set has {len(site_list)} countries != {FACTS_FILE} countries ({facts_countries})"
            )

    try:
        s = site_i18n.strings(lang, root)
    except SystemExit as e:
        return [str(e)]
    tz_label = manifest.get("tz_label")

    policy: dict[str, str] = manifest.get("axis_policy") or {}
    m_countries: dict[str, dict] = manifest.get("countries") or {}
    expected_axes = sorted(ax for ax, st in policy.items() if st == "allowed" and ax not in deny_list)

    lang_folder = site_i18n.folder(lang)
    cdir = target_dir / f"{lang_folder}countries"
    on_disk_short = sorted(
        p.parent.name for p in cdir.glob("*/index.html")
    ) if cdir.is_dir() else []
    missing_short = sorted(set(expected_countries) - set(on_disk_short))
    extra_short = sorted(set(on_disk_short) - set(expected_countries))
    if missing_short:
        bad.append(f"{lang_folder}countries/: missing sheet(s) for {missing_short}")
    if extra_short:
        bad.append(f"{lang_folder}countries/: unexpected sheet(s) outside roster: {extra_short}")

    on_disk_full = sorted(
        p.parent.parent.name for p in cdir.glob("*/all/index.html")
    ) if cdir.is_dir() else []
    missing_full = sorted(set(expected_countries) - set(on_disk_full))
    extra_full = sorted(set(on_disk_full) - set(expected_countries))
    if missing_full:
        bad.append(f"{lang_folder}countries/: missing full sheet(s) (all/) for {missing_full}")
    if extra_full:
        bad.append(f"{lang_folder}countries/: unexpected full sheet(s) (all/) outside roster: {extra_full}")

    if lang == "en":
        if is_custom_out:
            try:
                target_dir.resolve().relative_to(root.resolve())
                flags_dir = root / "images" / "flags"
            except ValueError:
                flags_dir = target_dir / "images" / "flags"
        else:
            flags_dir = root / "images" / "flags"
        missing_flags = [iso for iso in expected_countries if not (flags_dir / f"{iso}.svg").is_file()]
        if missing_flags:
            bad.append(f"images/flags/: missing flag SVG(s) for {missing_flags[:10]} ({len(missing_flags)} total)")

    # fromgame link points to language root: ../../ on short, ../../../ on full
    short_fromgame_href = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=2)
    full_fromgame_href = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=3)

    for iso in expected_countries:
        if iso not in m_countries:
            bad.append(f"{m_label}: missing entry for {iso}")
            continue
        centry = m_countries[iso]
        cname = centry.get("name")
        if not isinstance(cname, str) or not cname:
            bad.append(f"{m_label}: missing 'name' for {iso}")
            continue
        full_entry = centry.get("full")
        short_entry = centry.get("short")
        full_count = centry.get("full_fact_count")
        if not isinstance(full_count, int) or full_count <= 0:
            bad.append(f"{m_label}: missing or invalid 'full_fact_count' for {iso}")
            full_count = len(expected_axes)
        elif isinstance(full_entry, dict) and isinstance(full_entry.get("values"), dict):
            want_data_count = sum(
                1 for v in full_entry["values"].values()
                if isinstance(v, dict) and not v.get("nodata")
            )
            if full_count != want_data_count:
                bad.append(
                    f"{m_label}: {iso} full_fact_count={full_count} != full facts with data ({want_data_count})"
                )

        rel_full = f"{lang_folder}countries/{iso}/all/index.html"
        p_full = target_dir / rel_full
        actual_full_facts: int | None = None
        if p_full.is_file():
            parsed_full = _parse_sheet_html(p_full.read_text(encoding="utf-8"))
            actual_full_facts = sum(1 for f in parsed_full.facts if not f["is_nodata"])
            if actual_full_facts != full_count:
                bad.append(
                    f"{rel_full}: full page has {actual_full_facts} facts with data != manifest full_fact_count={full_count}"
                )
            bad += _check_single_page(
                rel_full,
                sheet_page_url(lang, iso, "full"),
                parsed_full,
                "full",
                policy,
                deny_list,
                expected_axes,
                full_entry,
                "dataset",
                iso=iso,
                cname=cname,
                full_fact_count=full_count,
                fromgame_href=full_fromgame_href,
                lang=lang,
                site_strings=s,
                tz_label=tz_label,
                served_langs=served_langs,
            )

        rel_short = f"{lang_folder}countries/{iso}/index.html"
        p_short = target_dir / rel_short
        if p_short.is_file():
            parsed_short = _parse_sheet_html(p_short.read_text(encoding="utf-8"))
            want_n = actual_full_facts if actual_full_facts is not None else full_count
            bad += _check_single_page(
                rel_short,
                sheet_page_url(lang, iso, "short"),
                parsed_short,
                "short",
                policy,
                deny_list,
                expected_axes,
                short_entry,
                "dataset",
                iso=iso,
                cname=cname,
                full_fact_count=want_n,
                fromgame_href=short_fromgame_href,
                lang=lang,
                site_strings=s,
                tz_label=tz_label,
                served_langs=served_langs,
            )

    return bad


def check(
    root: pathlib.Path = ROOT,
    out_dir: pathlib.Path | None = None,
    langs: Collection[str] | None = None,
) -> list[str]:
    """Offline CI check: verifies both short and full sheets for every roster country across English and built translated languages (or only `langs` when given)."""
    bad: list[str] = []
    bad += _check_assetsignore(root)
    bad += _check_sheet_css_overflow(root)
    try:
        deny_list = load_deny_list(root)
    except SheetError as e:
        return [str(e)]

    target_dir = out_dir if out_dir is not None else root

    # Country sheets (short or full, any language) must never appear in sitemap.xml
    sm = root / "sitemap.xml"
    if sm.is_file() and "/countries/" in sm.read_text(encoding="utf-8"):
        bad.append("sitemap.xml: lists /countries/ URL(s); country sheets are noindex and must stay out of sitemap.xml")

    try:
        sheets_pub = site_i18n.sheets_published(root)
        served_langs = site_i18n.sheets_served(root)
    except SystemExit as e:
        return bad + [str(e)]

    built_langs = ["en"]
    for lg in sheets_pub:
        if lang_has_all_sheet_keys(lg, root):
            built_langs.append(lg)
        else:
            if lg in served_langs:
                bad.append(f"{lg}: in sheets_served but site ARB is missing sheet* keys")
            cdir = target_dir / f"{site_i18n.folder(lg)}countries"
            if cdir.is_dir() and any(cdir.rglob("*.html")):
                bad.append(f"{site_i18n.folder(lg)}countries/: built on disk despite missing sheet* keys in site ARB")

    # Refuse stray <lang>/countries/ folders for languages not in sheets_published
    built_set = set(built_langs)
    for lg in site_i18n.GAME_LOCALES:
        if lg not in built_set:
            cdir = target_dir / f"{site_i18n.folder(lg)}countries"
            if cdir.is_dir() and any(cdir.rglob("*.html")):
                bad.append(f"{site_i18n.folder(lg)}countries/: country sheets exist for {lg}, which is not built/published")

    if langs is not None:
        if isinstance(langs, str):
            raise TypeError("langs must be a collection of language codes, not str")
        want = set(langs)
        check_langs = [lg for lg in built_langs if lg in want]
    else:
        check_langs = built_langs

    for lang in check_langs:
        bad += _check_lang_offline(lang, root, target_dir, out_dir, deny_list, served_langs)

    return bad


def _render_both(
    bundle: dict, iso: str, root: pathlib.Path, out_dir: pathlib.Path | None, lang: str,
    served_langs: list[str], lang_ctx: dict,
) -> tuple[tuple, tuple, int]:
    """The short and the full page as build() writes them; check_game() compares the files with the same text."""
    extra = 0 if lang == "en" else 1

    def page(layout: str, depth: int, count: int | None) -> tuple:
        return render_sheet(
            bundle, iso, root, layout=layout, full_fact_count=count,
            site_root=_asset_prefix_for(root, out_dir, base_depth=depth + extra),
            lang_root=_asset_prefix_for(root, out_dir, base_depth=depth),
            lang=lang, served_langs=served_langs, lang_ctx=lang_ctx,
        )

    full = page("full", 3, None)
    count = sum(1 for v in full[1]["values"].values() if not v["nodata"])
    return page("short", 2, count), full, count


def _not_as_built(rel: str, got: str, want: str, ref: str) -> list[str]:
    """Every fact on the page at once (top bar, breadcrumb, map, description): the file must be what a build gives."""
    if got == want:
        return []
    a, b = (re.split(r"(?=<)", t) for t in (got, want))
    i = next((n for n, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    x, y = ("".join(t[i:i + 1]).strip()[:120] for t in (a, b))
    return [f"{rel}: not what a build from {ref} gives; build the country pages again (page has {x!r}, the game gives {y!r})"]


def _spec_to_want_entry(spec: dict) -> dict:
    return {
        "shown_axes": spec["shown_axes"],
        "boards": [
            {
                "ax": b["ax"],
                "unit": b["unit"],
                "bsrc": b["bsrc"],
                "rows": [{"rank": r["rank"], "name": r["name"], "val": r["val"]} for r in b["rows"]],
            }
            for b in spec["boards"]
        ],
        "values": spec["cards"],
        "consistency_rules": [r["rule"] for r in spec["rules"]],
    }


def check_game(
    game: pathlib.Path,
    ref: str = "origin/main",
    root: pathlib.Path = ROOT,
    countries_ref: str | None = None,
    out_dir: pathlib.Path | None = None,
) -> list[str]:
    """Live check against the game repo: every roster country (short + full) across English and built languages."""
    bad: list[str] = []
    try:
        deny_list = load_deny_list(root)
        bundle = load_game_bundle(game, ref, deny_list)
        ref = bundle["ref"]
        roster = roster_countries(bundle)
    except SheetError as e:
        return [str(e)]

    target_dir = out_dir if out_dir is not None else root
    mp = manifest_path("en", root, out_dir)
    site_countries: list[str] = []
    if mp.is_file():
        manifest = json.loads(mp.read_text(encoding="utf-8"))
        _, site_list, _ = manifest_countries_lists(manifest, label=MANIFEST_FILE)
        site_countries = site_list
        missing_roster = sorted(set(roster) - set(site_countries))
        extra_site = sorted(set(site_countries) - set(roster))
        if missing_roster:
            bad.append(f"{MANIFEST_FILE}: website set is missing roster country/countries from {ref}: {missing_roster}")
        if extra_site:
            bad.append(f"{MANIFEST_FILE}: website set has country/countries not in {ref} roster: {extra_site}")
    else:
        cdir = target_dir / "countries"
        site_countries = sorted(p.parent.name for p in cdir.glob("*/index.html")) if cdir.is_dir() else []

    # Compare the website country set with kCountrySheetCountries on the game repo (fail closed)
    cref = countries_ref or ref
    try:
        require_ref(game, cref)
    except SheetError as e:
        return [str(e)]
    dart = game_show(game, cref, SHEET_URL_DART)
    if dart is None:
        bad.append(f"{game}: cannot read {SHEET_URL_DART} at {cref} to verify kCountrySheetCountries")
    else:
        game_countries = parse_game_countries(dart)
        compare_site = site_countries if site_countries else list(roster)
        if game_countries is None:
            bad.append(f"{SHEET_URL_DART} at {cref}: malformed or missing kCountrySheetCountries")
        elif sorted(game_countries) != sorted(compare_site):
            only_game = sorted(set(game_countries) - set(compare_site))
            only_site = sorted(set(compare_site) - set(game_countries))
            bad.append(
                f"COUNTRIES differs from {SHEET_URL_DART} kCountrySheetCountries at {cref} "
                f"(only in game: {only_game}, only in site: {only_site})"
            )

    try:
        built_langs = sheet_languages_to_build(root)
        served_langs = site_i18n.sheets_served(root)
    except SystemExit as e:
        return bad + [str(e)]

    is_custom_out = out_dir is not None and out_dir.resolve() != root.resolve()
    short_fromgame_href = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=2)
    full_fromgame_href = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=3)
    policy = bundle["policy"]
    expected_axes = bundle["published_axes"]

    for lang in built_langs:
        try:
            lang_ctx = build_lang_context(bundle, lang, root)
        except (SheetError, SystemExit) as e:
            bad.append(str(e))
            continue
        s = lang_ctx["site_strings"]
        lang_folder = site_i18n.folder(lang)
        for iso in roster:
            try:
                full_spec = compute_sheet_expectation(bundle, iso, layout="full", lang=lang, lang_ctx=lang_ctx)
                short_spec = compute_sheet_expectation(bundle, iso, layout="short", lang=lang, lang_ctx=lang_ctx)
                (short_html, *_), (full_html, *_), _count = _render_both(
                    bundle, iso, root, out_dir if is_custom_out else None, lang, served_langs, lang_ctx)
            except SheetError as e:
                bad.append(f"{lang_folder}countries/{iso}: {e}")
                continue
            cname = full_spec["cname"]
            full_count = sum(1 for card in full_spec["cards"].values() if not card["nodata"])

            rel_full = f"{lang_folder}countries/{iso}/all/index.html"
            p_full = target_dir / rel_full
            if not p_full.is_file():
                bad.append(f"{rel_full}: missing")
            else:
                got_full = p_full.read_text(encoding="utf-8")
                bad += _not_as_built(rel_full, got_full, full_html, ref)
                parsed_full = _parse_sheet_html(got_full)
                bad += _check_single_page(
                    rel_full,
                    sheet_page_url(lang, iso, "full"),
                    parsed_full,
                    "full",
                    policy,
                    deny_list,
                    expected_axes,
                    _spec_to_want_entry(full_spec),
                    f"{ref} dataset",
                    iso=iso,
                    cname=cname,
                    full_fact_count=full_count,
                    fromgame_href=full_fromgame_href,
                    ref_note=ref,
                    lang=lang,
                    site_strings=s,
                    tz_label=full_spec["tz_label"],
                    served_langs=served_langs,
                )

            rel_short = f"{lang_folder}countries/{iso}/index.html"
            p_short = target_dir / rel_short
            if not p_short.is_file():
                bad.append(f"{rel_short}: missing")
            else:
                got_short = p_short.read_text(encoding="utf-8")
                bad += _not_as_built(rel_short, got_short, short_html, ref)
                parsed_short = _parse_sheet_html(got_short)
                bad += _check_single_page(
                    rel_short,
                    sheet_page_url(lang, iso, "short"),
                    parsed_short,
                    "short",
                    policy,
                    deny_list,
                    expected_axes,
                    _spec_to_want_entry(short_spec),
                    f"{ref} dataset",
                    iso=iso,
                    cname=cname,
                    full_fact_count=full_count,
                    fromgame_href=short_fromgame_href,
                    ref_note=ref,
                    lang=lang,
                    site_strings=s,
                    tz_label=short_spec["tz_label"],
                    served_langs=served_langs,
                )

    # Also verify offline checks (manifest, sitemap, .assetsignore, flags, etc.) stay in sync
    bad += check(root, out_dir=out_dir)
    return bad


def _asset_prefix_for(root: pathlib.Path, out_dir: pathlib.Path | None, base_depth: int = 2) -> str:
    if out_dir is None:
        return "../" * base_depth
    try:
        rel_out = out_dir.resolve().relative_to(root.resolve())
        depth = len(rel_out.parts)
        return "../" * (base_depth + depth)
    except ValueError:
        return "../" * base_depth


def build(
    game: pathlib.Path,
    ref: str = "origin/main",
    root: pathlib.Path = ROOT,
    countries_ref: str | None = None,
    out_dir: pathlib.Path | None = None,
) -> None:
    deny_list = load_deny_list(root)
    bundle = load_game_bundle(game, ref, deny_list)
    ref = bundle["ref"]
    countries = roster_countries(bundle)

    if countries_ref is not None:
        require_ref(game, countries_ref)
        dart = game_show(game, countries_ref, SHEET_URL_DART)
        if dart is None:
            raise SheetError(f"{game}: cannot read {SHEET_URL_DART} at {countries_ref}")
        game_countries = parse_game_countries(dart)
        if game_countries is None:
            raise SheetError(f"{SHEET_URL_DART} at {countries_ref}: malformed kCountrySheetCountries")
        if sorted(game_countries) != sorted(countries):
            raise SheetError(
                f"COUNTRIES differs from {SHEET_URL_DART} kCountrySheetCountries at {countries_ref}: "
                f"site={len(countries)} vs game={len(game_countries)}"
            )
    else:
        dart = game_show(game, ref, SHEET_URL_DART)
        if dart is not None:
            game_countries = parse_game_countries(dart)
            if game_countries is not None and sorted(game_countries) != sorted(countries):
                print(
                    f"note {SHEET_URL_DART} kCountrySheetCountries at {ref} has {len(game_countries)} countries "
                    f"vs {len(countries)} in roster; run --check --game once the game branch updates it"
                )

    try:
        sheets_pub = site_i18n.sheets_published(root)
        served_langs = site_i18n.sheets_served(root)
    except SystemExit as e:
        raise SheetError(str(e))

    built_langs: list[str] = ["en"]
    skipped_langs: list[str] = []
    for lg in sheets_pub:
        if lang_has_all_sheet_keys(lg, root):
            built_langs.append(lg)
        else:
            if lg in served_langs:
                raise SheetError(f"{lg}: listed in sheets_served but site ARB is missing sheet* keys")
            skipped_langs.append(lg)
    if skipped_langs:
        print(f"note skipped sheet languages with incomplete site ARB sheet* keys: {', '.join(skipped_langs)}")

    target_dir = out_dir if out_dir is not None else root
    is_custom_out = out_dir is not None and out_dir.resolve() != root.resolve()

    all_flags: set[str] = set()
    per_lang_out: dict[str, dict] = {}
    problems = _check_sheet_css_overflow(root)
    policy = bundle["policy"]
    expected_axes = bundle["published_axes"]

    for lang in built_langs:
        try:
            lang_ctx = build_lang_context(bundle, lang, root)
        except SystemExit as e:
            raise SheetError(str(e))
        short_lang_root = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=2)
        full_lang_root = _asset_prefix_for(root, out_dir if is_custom_out else None, base_depth=3)

        manifest_countries: dict[str, dict] = {}
        short_pages_out: dict[str, str] = {}
        full_pages_out: dict[str, str] = {}
        lang_folder = site_i18n.folder(lang)
        s = lang_ctx["site_strings"]
        tz_label = lang_ctx["app_arb"].get("sortAxisTimeZonesUnits", "Time-zone regions")

        for iso in countries:
            (short_html, short_entry, short_flags, _), (full_html, full_entry, full_flags, cname), full_fact_count = _render_both(
                bundle, iso, root, out_dir if is_custom_out else None, lang, served_langs, lang_ctx)
            short_pages_out[iso] = short_html
            full_pages_out[iso] = full_html
            manifest_countries[iso] = {
                "name": cname,
                "full_fact_count": full_fact_count,
                "short": short_entry,
                "full": full_entry,
            }
            all_flags.update(full_flags)
            all_flags.update(short_flags)

            rel_short = f"{lang_folder}countries/{iso}/index.html"
            parsed_short = _parse_sheet_html(short_html)
            problems += _check_single_page(
                rel_short,
                sheet_page_url(lang, iso, "short"),
                parsed_short,
                "short",
                policy,
                deny_list,
                expected_axes,
                short_entry,
                f"{ref} dataset",
                iso=iso,
                cname=cname,
                full_fact_count=full_fact_count,
                fromgame_href=short_lang_root,
                ref_note=ref,
                lang=lang,
                site_strings=s,
                tz_label=tz_label,
                served_langs=served_langs,
            )
            rel_full = f"{lang_folder}countries/{iso}/all/index.html"
            parsed_full = _parse_sheet_html(full_html)
            problems += _check_single_page(
                rel_full,
                sheet_page_url(lang, iso, "full"),
                parsed_full,
                "full",
                policy,
                deny_list,
                expected_axes,
                full_entry,
                f"{ref} dataset",
                iso=iso,
                cname=cname,
                full_fact_count=full_fact_count,
                fromgame_href=full_lang_root,
                ref_note=ref,
                lang=lang,
                site_strings=s,
                tz_label=tz_label,
                served_langs=served_langs,
            )

        per_lang_out[lang] = {
            "lang_ctx": lang_ctx,
            "tz_label": tz_label,
            "short_pages": short_pages_out,
            "full_pages": full_pages_out,
            "manifest_countries": manifest_countries,
        }

    # Check non-sheet dotfile rules in .assetsignore before writing anything
    if not is_custom_out:
        ai_path = root / ".assetsignore"
        if not ai_path.is_file():
            problems.append(".assetsignore is missing")
    if problems:
        raise SheetError("refusing to write invalid sheet:\n  " + "\n  ".join(problems))

    # Update .assetsignore with /<folder>countries/ for built-but-unserved languages (root builds only)
    if not is_custom_out:
        ai_path = root / ".assetsignore"
        want_ai = _sheets_assetsignore_text(root, built_langs)
        if not ai_path.exists() or set(ai_path.read_text(encoding="utf-8").split()) != set(want_ai.split()):
            ai_path.write_text(want_ai, encoding="utf-8")

    # Copy referenced flag SVGs from the game repo at ref.
    if is_custom_out:
        try:
            target_dir.resolve().relative_to(root.resolve())
            flags_dir = root / "images" / "flags"
        except ValueError:
            flags_dir = target_dir / "images" / "flags"
    else:
        flags_dir = root / "images" / "flags"
    flags_dir.mkdir(parents=True, exist_ok=True)
    for iso in sorted(all_flags):
        svg_bytes = game_show_bytes(game, ref, f"app/assets/flags/{iso}.svg")
        if svg_bytes is None:
            raise SheetError(f"{game}: missing app/assets/flags/{iso}.svg at {ref}")
        dest = flags_dir / f"{iso}.svg"
        if not dest.exists() or dest.read_bytes() != svg_bytes:
            dest.write_bytes(svg_bytes)

    if not is_custom_out:
        for existing in list(flags_dir.glob("*.svg")):
            if existing.stem not in all_flags:
                existing.unlink()

    countries_set = set(countries)
    for lang in built_langs:
        info = per_lang_out[lang]
        lang_folder = site_i18n.folder(lang)
        cdir = target_dir / f"{lang_folder}countries"
        for iso in countries:
            short_dest = cdir / iso / "index.html"
            short_dest.parent.mkdir(parents=True, exist_ok=True)
            short_dest.write_text(info["short_pages"][iso], encoding="utf-8")

            full_dest = cdir / iso / "all" / "index.html"
            full_dest.parent.mkdir(parents=True, exist_ok=True)
            full_dest.write_text(info["full_pages"][iso], encoding="utf-8")

        if cdir.is_dir():
            for sub in list(cdir.iterdir()):
                if sub.is_dir() and sub.name not in countries_set:
                    shutil.rmtree(sub)

        manifest = {
            "lang": lang,
            "dataset_version": bundle["version"],
            "version_num": bundle["vnum"],
            "version_date": info["lang_ctx"]["vdate"],
            "tz_label": info["tz_label"],
            "roster_countries": list(countries),
            "countries_list": list(countries),
            "axis_policy": bundle["policy"],
            "denied_axes": sorted(deny_list),
            "published_axes": bundle["published_axes"],
            "countries": info["manifest_countries"],
        }
        manifest_dest = manifest_path(lang, root, target_dir if is_custom_out else None)
        manifest_dest.write_text(
            json.dumps(manifest, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    # Run offline check immediately to guarantee our own output passes.
    problems = check(root, out_dir=(target_dir if is_custom_out else None))
    if problems:
        raise SheetError("generated sheets failed self-check:\n  " + "\n  ".join(problems))

    dest_note = f" -> {target_dir}" if is_custom_out else ""
    print(
        f"ok   built {len(countries)} country sheets x 2 x {len(built_langs)} lang(s) {built_langs} "
        f"(short + all/{dest_note}, {len(bundle['published_axes'])} allowed axes, "
        f"{sum(1 for v in bundle['policy'].values() if v != 'allowed')} not allowed, "
        f"{len(deny_list)} denied, {len(all_flags)} flags, {bundle['version']})"
    )


def _manifest_country_count(root: pathlib.Path, out_dir: pathlib.Path | None) -> int:
    mp = (out_dir / "sheets_manifest.json") if out_dir is not None else (root / MANIFEST_FILE)
    if not mp.is_file():
        return 0
    return len(json.loads(mp.read_text(encoding="utf-8")).get("countries_list") or [])


def main(argv: list[str]) -> int:
    for opt in ("--game", "--ref", "--countries-ref", "--out"):
        if opt in argv and (argv[-1] == opt or not argv[argv.index(opt) + 1] or argv[argv.index(opt) + 1].startswith("--")):
            print(f"{opt} needs a value", file=sys.stderr)  # never fall back to the check without the game
            return 2
    words = iter(argv)
    for word in words:
        if word in ("--game", "--ref", "--countries-ref", "--out"):
            next(words)
        elif word != "--check":
            print(f"unknown option {word}", file=sys.stderr)  # --game=PATH would skip the game's check
            return 2
    check_mode = "--check" in argv
    game = pathlib.Path(argv[argv.index("--game") + 1]) if "--game" in argv and argv.index("--game") + 1 < len(argv) else None
    ref = argv[argv.index("--ref") + 1] if "--ref" in argv and argv.index("--ref") + 1 < len(argv) else "origin/main"
    cref = (
        argv[argv.index("--countries-ref") + 1]
        if "--countries-ref" in argv and argv.index("--countries-ref") + 1 < len(argv)
        else None
    )
    out_arg = (
        argv[argv.index("--out") + 1]
        if "--out" in argv and argv.index("--out") + 1 < len(argv)
        else None
    )
    out_dir = (ROOT / out_arg) if out_arg is not None else None

    if check_mode and game is not None:
        problems = check_game(game, ref, ROOT, countries_ref=cref, out_dir=out_dir)
        if problems:
            print(f"country sheet check FAILED against {ref}:")
            for b in problems:
                print("  " + b)
            return 1
        n = _manifest_country_count(ROOT, out_dir)
        print(f"ok   country sheets: {n} countries (short + all/, {n * 2} pages) match {ref} and kCountrySheetCountries")
        return 0

    if check_mode:
        problems = check(ROOT, out_dir=out_dir)
        if problems:
            print("country sheet check FAILED (Story 18.6):")
            for b in problems:
                print("  " + b)
            return 1
        n = _manifest_country_count(ROOT, out_dir)
        print(f"ok   country sheets: {n} countries (short + all/, {n * 2} pages) pass all Story 18.6 checks")
        return 0

    if game is None:
        print(
            "usage: build_sheets.py --game PATH [--ref REF] [--countries-ref REF] [--out DIR] "
            "| --check [--game PATH] [--out DIR]",
            file=sys.stderr,
        )
        return 2

    try:
        build(game, ref, ROOT, countries_ref=cref, out_dir=out_dir)
    except SheetError as e:
        print(f"build_sheets FAILED: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
