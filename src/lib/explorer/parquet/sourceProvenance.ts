import { asyncBufferFromUrl, parquetRead } from "hyparquet";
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

function loadProvenance(): Promise<SourceProvenance[]> {
  return asyncBufferFromUrl({ url: referenceUrl("source_provenance") }).then(
    (asyncBuffer) =>
      new Promise((resolve) => {
        parquetRead({
          file: asyncBuffer,
          columns: [
            "source",
            "iso3",
            "provider",
            "source_updated",
            "license",
            "license_spdx",
            "license_url",
            "license_condition",
          ],
          compressors,
          rowFormat: "object",
          onComplete(rows) {
            const provenance = (
              rows as Array<{
                source: string;
                iso3: string;
                provider: string;
                source_updated: Date | null;
                license: string;
                license_spdx: string | null;
                license_url: string;
                license_condition: string | null;
              }>
            ).map((r) => ({
              source: r.source,
              iso3: r.iso3,
              provider: r.provider,
              sourceUpdated: r.source_updated ? r.source_updated.toISOString().slice(0, 10) : null,
              license: r.license,
              licenseSpdx: r.license_spdx,
              licenseUrl: r.license_url,
              licenseCondition: r.license_condition,
            }));
            resolve(provenance);
          },
        });
      }),
  );
}

export function getAllSourceProvenance(): Promise<SourceProvenance[]> {
  if (!provenancePromise) provenancePromise = loadProvenance();
  return provenancePromise;
}

export async function getProvenanceForCountry(iso3: string): Promise<SourceProvenance[]> {
  const provenance = await getAllSourceProvenance();
  return provenance.filter((p) => p.iso3 === iso3);
}
