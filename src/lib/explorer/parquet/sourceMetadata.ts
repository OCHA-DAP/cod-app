import { asyncBufferFromUrl, parquetRead } from "hyparquet";
import { compressors } from "hyparquet-compressors";
import { referenceUrl } from "$lib/utils/data";

export interface SourceMetadata {
  source: string;
  iso3: string;
  producer: string | null;
  publisher: string | null;
  validFrom: string | null;
  // False for a Government layer not verified as government data.
  endorsed: boolean | null;
  // EuroGeographics product and map scale denominator, EuroGeographics rows only.
  product: string | null;
  scale: number | null;
}

let metadataPromise: Promise<SourceMetadata[]> | null = null;

function loadMetadata(): Promise<SourceMetadata[]> {
  return asyncBufferFromUrl({ url: referenceUrl("source_metadata") }).then(
    (asyncBuffer) =>
      new Promise((resolve) => {
        parquetRead({
          file: asyncBuffer,
          compressors,
          rowFormat: "object",
          onComplete(rows) {
            const metadata = (
              rows as Array<{
                source: string;
                iso3: string;
                producer: string | null;
                publisher: string | null;
                valid_from: Date | null;
                endorsed?: boolean | null;
                product?: string | null;
                scale?: number | bigint | null;
              }>
            ).map((r) => ({
              source: r.source,
              iso3: r.iso3,
              producer: r.producer,
              publisher: r.publisher,
              validFrom: r.valid_from ? r.valid_from.toISOString().slice(0, 10) : null,
              endorsed: r.endorsed ?? null,
              product: r.product ?? null,
              scale: r.scale == null ? null : Number(r.scale),
            }));
            resolve(metadata);
          },
        });
      }),
  );
}

export function getAllSourceMetadata(): Promise<SourceMetadata[]> {
  if (!metadataPromise) metadataPromise = loadMetadata();
  return metadataPromise;
}

export async function getSourceMetadataForCountry(iso3: string): Promise<SourceMetadata[]> {
  const metadata = await getAllSourceMetadata();
  return metadata.filter((m) => m.iso3 === iso3);
}

// OCHA layers on source.coop are published by ISS; the legacy layers from HDX name other OCHA offices.
export const fromHdx = (m: SourceMetadata | undefined): boolean =>
  m?.source === "ocha" && !!m.publisher && !m.publisher.includes("(ISS)");
