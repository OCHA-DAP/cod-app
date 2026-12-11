import { afterEach, expect, test, vi } from "vitest";
import { cached, readParquet } from "$lib/explorer/parquet/read";
import fixtureUrl from "./fixtures/sxm_maf_notch.parquet?url";

const realFetch = globalThis.fetch;
afterEach(() => vi.unstubAllGlobals());

// Serves the fixture as a ranged file whose ETag changes once, after the first HEAD, the way a
// catalog push replaces a file while a page reads it.
async function swappingServer() {
  const bytes = new Uint8Array(await (await realFetch(fixtureUrl)).arrayBuffer());
  let etag = '"old"';
  let heads = 0;
  const log: string[] = [];
  const fetch = async (_url: string, init: RequestInit = {}) => {
    const headers = new Headers(init.headers);
    if (init.method === "HEAD") {
      heads += 1;
      const sent = etag;
      if (heads === 1) etag = '"new"';
      log.push(`HEAD ${sent}`);
      return new Response(null, {
        headers: { "content-length": String(bytes.length), etag: sent },
      });
    }
    const match = headers.get("If-Match");
    if (match && match !== etag) {
      log.push(`412 ${match}`);
      return new Response(null, { status: 412 });
    }
    const [, start, end] = /bytes=(\d+)-(\d*)/.exec(headers.get("Range") ?? "")!;
    const slice = bytes.slice(Number(start), end ? Number(end) + 1 : undefined);
    return new Response(slice, { status: 206, headers: { etag } });
  };
  return { fetch, log };
}

test("a file replaced between HEAD and range reads is read again from a fresh HEAD", async () => {
  const server = await swappingServer();
  vi.stubGlobal("fetch", server.fetch);
  const rows = await readParquet("https://example.test/t.parquet");
  expect(rows.length).toBeGreaterThan(0);
  expect(server.log[0]).toBe('HEAD "old"');
  expect(server.log).toContain('412 "old"');
  expect(server.log).toContain('HEAD "new"');
});

test("cached runs the load again after a failure and shares a success", async () => {
  let calls = 0;
  const load = cached(async () => {
    calls += 1;
    if (calls === 1) throw new Error("first fails");
    return calls;
  });
  await expect(load()).rejects.toThrow("first fails");
  expect(await load()).toBe(2);
  expect(await load()).toBe(2);
  expect(calls).toBe(2);
});
