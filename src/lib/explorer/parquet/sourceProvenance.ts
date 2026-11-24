import { asyncBufferFromUrl, parquetMetadataAsync, parquetReadObjects } from "hyparquet";
import { compressors } from "hyparquet-compressors";
import { referenceUrl } from "$lib/utils/data";

export interface SourceProvenance {
  source: string;
  iso3: string;
  provider: string;
  sourceUpdated: string | null;
  license: string;
  licenseSpdx: string | null;
  licenseUrl: string;
  licenseCondition: string | null;
}

let provenancePromise: Promise<SourceProvenance[]> | null = null;

const COLUMNS = [
  "source",
  "iso3",
  "provider",
  "source_updated",
  "license",
  "license_spdx",
  "license_url",
  "license_condition",
];

async function loadProvenance(): Promise<SourceProvenance[]> {
  const file = await asyncBufferFromUrl({ url: referenceUrl("source_provenance") });
  const metadata = await parquetMetadataAsync(file);
  // A catalog published before the license columns lacks them.
  const present = new Set(metadata.schema.map((s) => s.name));
  const rows = await parquetReadObjects({
    file,
    metadata,
    columns: COLUMNS.filter((c) => present.has(c)),
    compressors,
  });
  return rows.map((r) => ({
    source: r.source,
    iso3: r.iso3,
    provider: r.provider,
    sourceUpdated: r.source_updated ? (r.source_updated as Date).toISOString().slice(0, 10) : null,
    license: r.license ?? "",
    licenseSpdx: r.license_spdx ?? null,
    licenseUrl: r.license_url ?? "",
    licenseCondition: r.license_condition ?? null,
  }));
}

export function getAllSourceProvenance(): Promise<SourceProvenance[]> {
  provenancePromise ??= loadProvenance();
  return provenancePromise;
}

export async function getProvenanceForCountry(iso3: string): Promise<SourceProvenance[]> {
  const provenance = await getAllSourceProvenance();
  return provenance.filter((p) => p.iso3 === iso3);
}
