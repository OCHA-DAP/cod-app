<script lang="ts">
  import { onMount } from "svelte";
  import { decisions } from "$lib/explorer/decisions";
  import { ADMIN_SOURCES } from "$lib/explorer/sources";
  import { getCountries } from "$lib/explorer/parquet/countries";
  import { getAllSourceMetadata, type SourceMetadata } from "$lib/explorer/parquet/sourceMetadata";
  import { base } from "$lib/utils/paths";

  interface Row {
    iso3: string;
    name: string;
    source: string;
    producer: string;
    updated: string;
    license: string;
    licenseUrl: string;
    condition: string;
    notice: string;
  }

  const COLUMNS: { key: keyof Row; label: string }[] = [
    { key: "name", label: "Location" },
    { key: "source", label: "Contributor" },
    { key: "producer", label: "Source" },
    { key: "updated", label: "Source date" },
    { key: "license", label: "Source license" },
  ];
  const NO_SOURCE = "None suitable";
  const labels = new Map(ADMIN_SOURCES.map((s) => [s.id, s.label]));

  let rows = $state<Row[]>([]);
  let error = $state<string | null>(null);
  let source = $state("");
  let license = $state("");
  let sortKey = $state<keyof Row>("name");
  let ascending = $state(true);

  onMount(async () => {
    try {
      const [metadata, countries] = await Promise.all([getAllSourceMetadata(), getCountries()]);
      const names = new Map(countries.map((c) => [c.iso3, c.name]));
      const byKey = new Map<string, SourceMetadata>(
        metadata.map((m) => [`${m.source}:${m.iso3}`, m]),
      );
      rows = [...decisions.values()].map((d) => {
        const p = d.selectedSource ? byKey.get(`${d.selectedSource}:${d.iso3}`) : undefined;
        return {
          iso3: d.iso3,
          name: names.get(d.iso3) ?? d.iso3,
          source: d.selectedSource ? (labels.get(d.selectedSource) ?? d.selectedSource) : NO_SOURCE,
          producer: p?.producer ?? (d.selectedSource ? "" : "Admin 0 outline only"),
          updated: p?.validFrom ?? "",
          license: p?.licence ?? "",
          licenseUrl: p?.licenceUrl ?? "",
          condition: p?.licenceCondition ?? "",
          notice: p?.notice ?? "",
        };
      });
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
    }
  });

  const options = (key: keyof Row) => [...new Set(rows.map((r) => r[key]).filter(Boolean))].sort();

  const shown = $derived(
    rows
      .filter((r) => (!source || r.source === source) && (!license || r.license === license))
      .sort((a, b) => {
        const va = a[sortKey];
        const vb = b[sortKey];
        if (!va || !vb) return va ? -1 : vb ? 1 : 0;
        return ascending ? va.localeCompare(vb) : vb.localeCompare(va);
      }),
  );

  function sortBy(key: keyof Row) {
    ascending = sortKey === key ? !ascending : true;
    sortKey = key;
  }
</script>

<div class="licenses">
  {#if error}
    <p class="status">The table could not load: {error}</p>
  {:else if !rows.length}
    <p class="status">Loading the table.</p>
  {:else}
    <div class="filters">
      <label>
        Contributor
        <select bind:value={source}>
          <option value="">All</option>
          {#each options("source") as o (o)}<option>{o}</option>{/each}
        </select>
      </label>
      <label>
        License
        <select bind:value={license}>
          <option value="">All</option>
          {#each options("license") as o (o)}<option>{o}</option>{/each}
        </select>
      </label>
      <span class="count" aria-live="polite">{shown.length} of {rows.length} locations</span>
    </div>
    <table>
      <thead>
        <tr>
          {#each COLUMNS as c (c.key)}
            <th aria-sort={sortKey === c.key ? (ascending ? "ascending" : "descending") : "none"}>
              <button type="button" onclick={() => sortBy(c.key)}>{c.label}</button>
            </th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each shown as r (r.iso3)}
          <tr>
            <td><a href={`${base}explorer/?iso3=${r.iso3}`}>{r.name}</a></td>
            <td>{r.source}</td>
            <td class="producer">{r.producer}</td>
            <td class="date">{r.updated}</td>
            <td>
              {#if r.licenseUrl}
                <a href={r.licenseUrl} target="_blank" rel="noopener">{r.license}</a>
              {:else}{r.license}{/if}
              {#if r.condition}<span class="flag">{r.condition}</span>{/if}
              {#if r.notice}<span class="notice">{r.notice}</span>{/if}
            </td>
          </tr>
        {/each}
      </tbody>
    </table>
  {/if}
</div>

<style>
  .licenses {
    margin: 1.5rem 0 2rem;
    font-size: 0.9rem;
    line-height: 1.4;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.5rem 1.25rem;
    margin-bottom: 0.75rem;
  }
  .filters label {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-weight: 700;
  }
  .count {
    color: var(--brand-grey--text);
  }
  table {
    margin-top: 0;
  }
  th,
  td {
    padding: 0.6rem 0.75rem;
  }
  .producer {
    overflow-wrap: anywhere;
  }
  thead th {
    position: sticky;
    top: 0;
    white-space: normal;
  }
  th button {
    all: unset;
    cursor: pointer;
    font-weight: 700;
  }
  th[aria-sort="ascending"] button::after {
    content: " ▲";
  }
  th[aria-sort="descending"] button::after {
    content: " ▼";
  }
  th button:focus-visible {
    outline: 2px solid currentColor;
  }
  .date {
    white-space: nowrap;
  }
  .filters select {
    width: auto;
    max-width: 16rem;
  }
  .notice {
    display: block;
    font-size: 0.8em;
    color: var(--brand-grey--text);
  }
  .flag {
    display: block;
    font-size: 0.85em;
    font-weight: 600;
    color: var(--cd-red--aa);
  }
</style>
