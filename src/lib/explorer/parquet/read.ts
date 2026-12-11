import { asyncBufferFromUrl, parquetReadObjects } from "hyparquet";
import { compressors } from "hyparquet-compressors";

export type Row = Record<string, unknown>;

async function readOnce(url: string, columns?: string[]): Promise<Row[]> {
  const head = await fetch(url, { method: "HEAD", cache: "no-store" });
  if (!head.ok) throw new Error(`HEAD ${url}: ${head.status}`);
  const byteLength = Number(head.headers.get("content-length")) || undefined;
  const etag = head.headers.get("etag");
  // Pins every range read to the file the HEAD saw, so a file replaced mid-read fails with 412.
  const requestInit: RequestInit = etag ? { headers: { "If-Match": etag } } : {};
  const file = await asyncBufferFromUrl({ url, byteLength, requestInit });
  return parquetReadObjects({ file, columns, compressors });
}

/** The rows of the parquet file at url, retried once from a fresh HEAD if a read fails. */
export async function readParquet(url: string, columns?: string[]): Promise<Row[]> {
  try {
    return await readOnce(url, columns);
  } catch {
    return readOnce(url, columns);
  }
}

/** load() run once and shared, run again on the next call if it failed. */
export function cached<T>(load: () => Promise<T>): () => Promise<T> {
  let promise: Promise<T> | null = null;
  return () => {
    promise ??= load().catch((error: unknown) => {
      promise = null;
      throw error;
    });
    return promise;
  };
}
