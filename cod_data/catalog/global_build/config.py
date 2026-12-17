"""Paths and settings for the global COD-AB build."""

import os
from pathlib import Path

BUILD = Path("tmp/global")
VERSION_FILE = "topo_tools_version.txt"
# The location's valid_from: its valid_from in the explorer's source_metadata.
VALID_FROM_FILE = "valid_from.txt"
FINGERPRINT_FILE = "fingerprint.txt"
RELEASE_FILE = "release.txt"
# Present when a unit other than the ADM0 itself carries the ADM0 name, so a rename rebuilds it.
NAMED_FILE = "adm0_named.txt"
# Unique per build, so a forced rebuild reaches the merge and staging.
BUILD_ID_FILE = "build_id.txt"
# Day version 1 went to HDX; a location built after it carries its build day as updated.
RELEASED = "2026-12-08"
# Row groups small enough for DuckDB to compress them in parallel.
GLOBAL_ROW_GROUP = "32MB"
ADM0_CATALOG = Path(os.environ.get("ADM0_CATALOG", "../adm0-app/catalog"))
# FAO's GAUL 2025 L0 shapefile as received (no public URL), and its GeoParquet copy.
GAUL_L0_DIR = Path(os.environ.get("GAUL_L0_DIR", "tmp/gaul-l0"))
GAUL_L0 = BUILD / "gaul_l0.parquet"
# Releases read for a location's ocha pick before the cod-ab catalog has them:
# iso3 -> (folder of <iso3>_admin{n}.parquet and <iso3>_metadata.csv, deepest full level, lang..lang1).
RELEASES = {"UKR": (BUILD.parent / "releases" / "ukr" / "v01", 3, ("'en'", "'uk'"))}
# Read-only: OCHA picks take their extended geometry from its extended/ tier.
COD_AB_CATALOG = Path(
    os.environ.get("COD_AB_CATALOG", "../hdx-scraper-cod-ab-global/portolan")
)
MAX_LVL = 4
LANG = ("lang", "lang1", "lang2", "lang3")
# Production runs use every core; dev tools and tests keep connect()'s half.
PROD_THREADS = os.cpu_count() or 4
WORKERS = 2
THREADS = max(1, PROD_THREADS // WORKERS)

NAME_FIELD = "adm{n}_name"
CODE_FIELD = "adm{n}_pcode"
MATCH_KEY = "match_key"
# Share of an area (level 1 for a whole level, a parent for its children) that counts as covered.
FULL_COVER = 0.99
# Levels per (iso3, source) whose units are edge-matched to their source parents, so a parent
# they leave partly uncovered (water, unassigned land) counts as covered.
# A current COD-AB goes below its deepest cod-ab extended layer only at these levels.
MATCH = {
    ("ARM", "ocha"): (2,),
    ("BOL", "ocha"): (3,),
    ("BOL", "wfp"): (2,),
    ("COG", "wfp"): (2, 3),
    ("KGZ", "ocha"): (2,),
    ("MDV", "ocha"): (2,),
    ("MWI", "ocha"): (3,),
    ("MWI", "wfp"): (2, 3),
    ("NGA", "ocha"): (3,),
    ("RWA", "wfp"): (2,),
    ("SLV", "ocha"): (2,),
    ("TON", "wfp"): (3,),
}
# Units per (iso3, source) and level, by the source's own unit ids, whose area their children
# leave uncovered (all of it without children) becomes a child with their fields.
REMAINDER = {("KGZ", "ocha"): {2: ("KG11000000000", "KG21000000000")}}
# Units per (iso3, source) and level dropped, by the source's own unit ids: water that neighbours
# fill, or a copy of its parent.
DROP = {
    ("SLV", "ocha"): {
        2: ("SV03999", "SV10899", "SV12998", "SV12999"),
        3: ("SV03999001", "SV10899001", "SV12998001", "SV12999001"),
    },
    ("XJK", "wfp"): {2: ("1048937",)},
}
# Units per (iso3, source) added as one ADM0_SPLIT piece (match key, srcid, name), cut from the
# source's units; their fields repeat below level 1.
SEED = {("XJK", "wfp"): ("XJK_3", "0", "Siachen Glacier")}

# ADM0 candidates: file, iso3, row name, unit id (adm0_srcid); gaul is FAO's L0, the rest adm0-app's.
ADM0_LAYERS = {
    "fieldmaps": (
        ADM0_CATALOG / "fieldmaps/fieldmaps_polygons/fieldmaps_polygons.parquet",
        "iso_3",
        "adm0_name",
        "NULL",
    ),
    "improved": (ADM0_CATALOG / "build/build_adm0.parquet", "iso3", "name", "NULL"),
    "gaul": (
        GAUL_L0,
        "upper(ISO3_CODE)",
        "GAUL0_NAME",
        "GAUL0_CODE::INTEGER::VARCHAR",
    ),
}
# ADM0 units split into match keys at a line (start run past the edge) and straight lines from its
# end through vertices of a polygon (files in ADM0_CATALOG); each key found by a point inside it.
ADM0_SPLIT = {
    "XJK": {
        # UN Geodata Line of Control, ending at NJ9842.
        "line": (
            "ungeodata/ungeodata_lines/ungeodata_lines.parquet",
            "bdytyp = 4 AND iso3cd = 'IND_PAK'",
        ),
        # Corners of US DoS World Polygons' Siachen Glacier.
        "through": (
            "wp/wp_polygons/wp_polygons.parquet",
            "GENC_3 = 'XSQ'",
            (
                (76.76663100000007, 35.659830000000056),
                (77.82232360000006, 35.515070800000046),
            ),
        ),
        "keys": {"XJK_1": (74.3, 35.9), "XJK_2": (74.8, 34.08), "XJK_3": (77.1, 35.3)},
    }
}
# Disputed areas each per-location package also holds, as their own ADM0 units.
ADM0_BUNDLES = Path(__file__).with_name("adm0_bundles.csv")
# The ADM0 layer the build defaults to, the catalog publishes and the explorer takes names from.
ADM0 = "gaul"
# UN map 2019 boundary lines (BNDL), kept local and out of git.
UNMAP_BNDL = Path("data/unmap/bndl_2019.parquet")
# Smallest source unit (m²) conform keeps.
MIN_AREA = 10
# topo_clean maximum_gap_width (degrees) per iso3, for sources' needle gaps above the default fill.
GAP_WIDTH = {"BRA": "1e-7"}
# iso3s whose source fills name1 at every level but leaves name blank below adm1.
PRIMARY_NAME1 = {"CMR"}
# Levels per (iso3, source) whose names the source serves in all capitals.
TITLE_CASE = {
    ("TCD", "ocha"): {1},
    ("SGP", "unicef"): {1, 2},
    ("TON", "wfp"): {1, 2, 3},
}
# Names per (iso3, source) and level, keyed by the source's own unit id, for units it misnames.
RENAME = {
    ("AUS", "fao"): {1: {"3980": "Australian Capital Territory"}},
    ("BLZ", "wfp"): {2: {"1048776": "Belize Rural Central"}},
    # HCP's 2024 census spellings.
    ("MAR", "fao"): {
        1: {"1477": "Casablanca-Settat"},
        2: {
            "104259": "Médiouna",
            "104270": "El Kelâa Des-Sraghna",
            "104290": "Skhirate-Témara",
            "104291": "Agadir-Ida-Ou-Tanane",
            "104292": "Chtouka-Aït Baha",
            "104293": "Inezgane-Aït Melloul",
            "104301": "M'diq-Fnideq",
            "104303": "Tanger-Assilah",
        },
    },
    ("KOR", "unhcr"): {2: {"20KOR028170": "Michuhol-gu"}},
    ("WSM", "unicef"): {1: {"WSM_0005_V2": "Fa'asaleleaga"}},
    ("SMR", "unhcr"): {1: {"20SMR004": "Città di San Marino"}},
    ("SAU", "fao"): {1: {"2957": "Riyadh"}},
    ("SGP", "unicef"): {
        1: {
            "SGP_0010_V2": "Central",
            "SGP_0011_V2": "East",
            "SGP_0012_V2": "North",
            "SGP_0013_V2": "North-East",
            "SGP_0014_V2": "West",
        }
    },
    ("ZAF", "ocha"): {1: {"ZA3": "Northern Cape"}},
    # FAO marks these counties as Virginia's independent cities.
    ("USA", "fao"): {
        1: {"2310": "District of Columbia"},
        2: {
            "122880": "Henrico",
            "122881": "Henry",
            "122843": "Charles City",
            "122885": "James City",
            "121749": "Carson City",
        },
    },
    # Title case leaves the letter after a backtick capitalised.
    ("TON", "wfp"): {
        2: {"1011491": "Ha`ano"},
        3: {"45140": "`O`ua", "45137": "Ha`afeva"},
    },
    ("SUR", "ocha"): {
        2: {
            "SR1004": "Koewarasan",
            "SR0904": "Coeroeni",
            "SR0505": "Westelijke Polders",
        }
    },
    ("SHN", "fao"): {
        1: {"1069": "Tristan da Cunha"},
        2: {"101711": "St Paul's", "101712": "Tristan da Cunha"},
    },
    # The 2021 census spelling.
    ("NRU", "unicef"): {1: {"NRU_0006_V2": "Baitsi"}},
    # Stats NZ 2026 spellings, with "City" and "Territory" left to the admin type.
    ("NZL", "wfp"): {
        1: {
            "902154": "Bay of Plenty",
            "902157": "Hawke's Bay",
            "902158": "Manawatū-Whanganui",
        },
        2: {
            "1027967": "Chatham Islands",
            "1027970": "Ōpōtiki",
            "1027973": "Tauranga",
            "1027974": "Western Bay of Plenty",
            "1027977": "Christchurch",
            "1027987": "Central Hawke's Bay",
            "1027989": "Napier",
            "1027995": "Palmerston North",
            "1028004": "Nelson",
            "1028010": "Dunedin",
            "1028014": "Invercargill",
            "1028020": "Hamilton",
            "1028023": "Ōtorohanga",
            "1028033": "Lower Hutt",
            "1028035": "Porirua",
            "1028038": "Upper Hutt",
            "1028039": "Wellington",
        },
    },
}
# Parents per (iso3, source) and level, keyed by the source's own unit ids, for units it nests under the wrong unit
# (a chain source gives the parent's id path).
PARENT = {
    # Takeo's Samraong communes (source_id 2107xx), served under Oddar Meanchey's Samraong.
    ("KHM", "wfp"): {
        3: {
            i: "904034/1047522"
            for i in (
                "129188",
                "129204",
                "129182",
                "129148",
                "129147",
                "129240",
                "129135",
                "129178",
                "129199",
                "129159",
                "129217",
            )
        }
    },
    ("KOR", "unhcr"): {2: {"20KOR047720": "20KOR027"}},
}
# Units per (iso3, source) and level merged into another unit there, by the source's own unit ids.
MERGE = {("BLZ", "wfp"): {2: {"1048764": "1048771"}}}
# Units per (iso3, source) and level whose parts other than the largest form a new unit (id, name).
SPLIT_PARTS = {
    ("BLZ", "wfp"): {2: (("1048775", "1048776"), "cayes", "Belize Rural South")}
}
# Offsets per (iso3, source) whose layer sits off the government's: projected CRS, east and north in metres.
SHIFT = {("QAT", "ocha"): ("EPSG:32639", -77, 77)}
# ADM0 units (adm0_srcid) the source covers, for locations with several; the others get the ADM0 fill.
PARTS: dict[str, list[str]] = {}
# Levels whose units take the legacy OCHA P-code they match by area as adm{n}_srcid, listed
# where at least 80% of a level's units match.
LEGACY_SRCID = {
    "BEN": (1,),
    "BLZ": (1,),
    "BOL": (1, 2, 3),
    "CHN": (1, 2),
    "CUB": (1,),
    "DZA": (2,),
    "GEO": (1, 2),
    "GHA": (1, 2),
    "GRD": (1,),
    "KHM": (1, 2, 3),
    "MAR": (1, 2),
    "MDA": (1,),
    "MWI": (1, 2, 3),
    "NAM": (1,),
    "PAK": (1,),
    "PAN": (1,),
    "POL": (1, 2),
    "ROU": (1,),
    "SLE": (1, 2, 4),
    "SVK": (1, 2),
    "SWZ": (1,),
    "URY": (1, 2),
    "UZB": (1, 2),
    "VGB": (1,),
    "VNM": (1,),
}
# The legacy OCHA level a location's level matches, where they differ.
LEGACY_LEVEL = {"ROU": {1: 2}}
# Leading source levels left out: groupings above the units ISO 3166-2 lists.
SKIP = {("RUS", "ocha"): 1, ("SYC", "ocha"): 2}
# Share of both areas a unit and its legacy OCHA unit must hold in common.
LEGACY_OVERLAP = 0.9
