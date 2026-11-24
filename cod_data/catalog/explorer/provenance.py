"""Per-source provenance (data provider, source date, license) per location. Run after every source download.
OCHA and FAO providers come from hand-maintained CSVs in data/provenance/. Each date is the latest value
of the source's date field: OCHA valid_on, ERM src_date, UNHCR update_date, WFP source_date, UNICEF
start_date, FAO's "Accessed on" from GAUL's metadata spreadsheets, and World Bank's latest admin 2 P_DATE."""

from pathlib import Path

from cod_data.catalog.common import FAO_ACCESSED, PARTNERS, WB_DATES, connect, path_of
from cod_data.shared.geoparquet import TABLE_OPTIONS

RAW_DIR = Path(__file__).parent / "data" / "provenance"
OUT = path_of("source_provenance")
# How provider text names another partner, to follow lineage through it.
PARTNER_CITES = {
    "ocha": r"hdx cod-ab|\bocha\b",
    "fao": r"\bgaul\b|\bfao\b",
    "unhcr": r"\bunhcr\b",
    "wfp": r"\bwfp\b",
    "unicef": r"\bunicef\b",
    "wb": r"world bank",
    "erm": r"eurogeographics|euroregionalmap",
}
CITES = ", ".join(f"('{k}', '{v}')" for k, v in PARTNER_CITES.items())


for dates, step in ((FAO_ACCESSED, "fao"), (WB_DATES, "wb")):
    if not dates.exists():
        raise FileNotFoundError(f"{dates} missing: run the {step} step first")
con = connect()
multi = con.execute(f"""
    SELECT iso3 FROM read_parquet('{path_of("ocha_adm1")}')
    GROUP BY iso3 HAVING count(DISTINCT valid_on) > 1
""").fetchall()
if multi:
    raise ValueError(
        f"OCHA locations with several valid_on dates: {[r[0] for r in multi]}"
    )
con.execute(f"""
    CREATE TABLE provenance AS
        SELECT 'ocha' AS source, iso3, provider, v.valid_on::DATE AS source_updated
        FROM read_csv('{RAW_DIR / "ocha.csv"}', header=true)
        LEFT JOIN (
            SELECT iso3, max(valid_on) AS valid_on FROM read_parquet('{path_of("ocha_adm1")}') GROUP BY iso3
        ) v USING (iso3)
    UNION ALL
        SELECT 'fao' AS source, iso3, provider, a.accessed AS source_updated
        FROM read_csv('{RAW_DIR / "fao.csv"}', header=true)
        LEFT JOIN read_parquet('{FAO_ACCESSED}') a USING (iso3)
    UNION ALL
        SELECT 'wfp' AS source, iso3,
            array_to_string(list_sort(list_distinct(list(source))), '; ') AS provider,
            max(source_date) AS source_updated
        FROM read_parquet('{path_of("wfp_adm1")}')
        GROUP BY iso3
    UNION ALL
        SELECT 'unicef' AS source, left(adm0_ucode, 3) AS iso3,
            '{PARTNERS["unicef"]["provider"]}' AS provider, max(start_date)::DATE AS source_updated
        FROM read_parquet('{path_of("unicef_adm1")}')
        GROUP BY 2
    UNION ALL
        SELECT 'unhcr' AS source, iso3,
            array_to_string(list_sort(list_distinct(list(source))), '; ') AS provider,
            max(update_date) AS source_updated
        FROM read_parquet('{path_of("unhcr_adm1")}')
        GROUP BY iso3
    UNION ALL
        SELECT 'wb' AS source, ISO_A3 AS iso3,
            '{PARTNERS["wb"]["provider"]}' AS provider, d.produced AS source_updated
        FROM (SELECT DISTINCT ISO_A3 FROM read_parquet('{path_of("wb_adm1")}'))
        LEFT JOIN read_parquet('{WB_DATES}') d ON d.iso3 = ISO_A3
    UNION ALL
        SELECT 'erm' AS source, iso3,
            array_to_string(list_sort(list_distinct(list(src_name))), '; ') AS provider,
            max(src_date) AS source_updated
        FROM read_parquet('{path_of("erm_adm1")}')
        GROUP BY iso3;

    CREATE TABLE rules AS
        SELECT row_number() OVER () AS rank, *
        FROM read_csv('{RAW_DIR / "licenses.csv"}', header=true, all_varchar=true);
    CREATE TABLE cites AS SELECT * FROM (VALUES {CITES}) t(partner, pattern);

    -- A provider naming another partner adds that partner's provider for the location (one hop).
    CREATE TABLE lineage AS
        SELECT p.source, p.iso3,
            lower(concat_ws(' ', any_value(p.provider), string_agg(q.provider, ' '))) AS text
        FROM provenance p
        LEFT JOIN cites c ON c.partner <> p.source AND regexp_matches(lower(coalesce(p.provider, '')), c.pattern)
        LEFT JOIN provenance q ON q.source = c.partner AND q.iso3 = p.iso3
        GROUP BY p.source, p.iso3;
    CREATE TABLE matched AS
        SELECT l.source, l.iso3,
            string_agg(r.license, '; ' ORDER BY r.rank) AS license,
            CASE WHEN count(*) = 1 THEN any_value(r.spdx) END AS license_spdx,
            arg_min(r.license_url, r.rank) AS license_url,
            string_agg(r.condition, '; ' ORDER BY r.rank) AS license_condition
        FROM lineage l
        JOIN rules r ON r.source = '*' AND regexp_matches(l.text, r.lineage_pattern)
        GROUP BY l.source, l.iso3;
    CREATE TABLE licensed AS
        SELECT p.*,
            coalesce(m.license, d.license, f.license) AS license,
            CASE WHEN m.license IS NOT NULL THEN m.license_spdx WHEN d.license IS NOT NULL THEN d.spdx ELSE f.spdx END AS license_spdx,
            coalesce(m.license_url, d.license_url, f.license_url) AS license_url,
            CASE WHEN m.license IS NOT NULL THEN m.license_condition WHEN d.license IS NOT NULL THEN d.condition ELSE f.condition END AS license_condition
        FROM provenance p
        LEFT JOIN matched m USING (source, iso3)
        LEFT JOIN rules d ON d.source = p.source AND d.lineage_pattern IS NULL
        LEFT JOIN rules f ON f.source = '*' AND f.lineage_pattern IS NULL;
""")
unlicensed = con.execute(
    "SELECT source, iso3 FROM licensed WHERE license IS NULL"
).fetchall()
if unlicensed:
    raise ValueError(f"No licenses.csv rule matches: {unlicensed}")
con.execute(f"""
    -- UNHCR fills unknown dates with spreadsheet placeholders (1899-12-30, 1900-01-01).
    COPY (
        SELECT * REPLACE (
            CASE WHEN source_updated > DATE '1900-01-01' THEN source_updated END AS source_updated
        ) FROM licensed
    ) TO '{OUT}' {TABLE_OPTIONS};
""")
con.close()
print(f"Wrote source provenance -> {OUT}")
