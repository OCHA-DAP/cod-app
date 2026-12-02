<script lang="ts">
  import { downloadBlob } from "$lib/utils/download";
  import { sourceComparisonCsv } from "$lib/explorer/parquet/comparisonCsv";
  import { allLocations } from "$lib/explorer/map/store";
  import { getDecision } from "$lib/explorer/decisions";
  import { getCountries } from "$lib/explorer/parquet/countries";
  import LabelsToggle from "./LabelsToggle.svelte";
  import BasemapToggle from "$lib/explorer/components/BasemapToggle.svelte";
  import StatsComparisonTable from "./StatsComparisonTable.svelte";
  import GlobalStatsTable from "./GlobalStatsTable.svelte";
  import SourceFilter from "./SourceFilter.svelte";

  interface Props {
    iso3: string;
  }

  let { iso3 }: Props = $props();
  const rationale = $derived(iso3 ? (getDecision(iso3)?.rationale ?? "") : "");
  let downloading = $state(false);
  let name = $state("");
  $effect(() => {
    const code = iso3;
    name = "";
    if (code) getCountries().then((cs) => {
      if (iso3 === code) name = cs.find((c) => c.iso3 === code)?.name ?? "";
    });
  });

  async function downloadComparison() {
    downloading = true;
    try {
      downloadBlob(await sourceComparisonCsv(), "source_comparison.csv");
    } finally {
      downloading = false;
    }
  }

</script>

<div class="stats-panel">
  <div class="stats-header">
    <div class="title-group">
      <h2>Compare sources{name ? ` for ${name}` : ""}</h2>
    </div>
    <div class="header-controls">
      <button
        class="download-link"
        onclick={downloadComparison}
        disabled={downloading}
        title="Download all countries comparison (CSV)"
      >
        CSV
      </button>
      {#if iso3 || $allLocations}
        <SourceFilter />
        <p class="hint">
          <kbd>[</kbd> <kbd>]</kbd>
          <span class="tooltip">Use [ and ] to cycle through boundary sources</span>
        </p>
        <LabelsToggle />
        <BasemapToggle />
      {/if}
    </div>
  </div>
  {#if rationale}
    <p class="rationale">{rationale}</p>
  {/if}
  {#if iso3}
    <StatsComparisonTable {iso3} />
  {:else if $allLocations}
    <GlobalStatsTable />
  {:else}
    <p class="muted">Select a location to compare sources.</p>
  {/if}
</div>

<style>
  .stats-panel {
    flex-shrink: 0;
    max-height: 40vh;
    overflow-y: auto;
    background: white;
    border-top: 1px solid var(--brand-grey--border);
    box-shadow: 0 -1px 4px rgba(0, 0, 0, 0.08);
    padding: 16px;
    font-size: 13px;
  }

  .stats-header {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 6px 16px;
    margin-bottom: 10px;
  }

  /* Controls keep a fixed size; the title takes the rest. */
  .title-group {
    display: flex;
    flex: 1 1 16rem;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 6px;
    min-width: 0;
  }

  h2 {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
    color: var(--cd-grey--900);
    flex-shrink: 0;
  }

  .rationale {
    margin: -4px 0 10px;
    font-size: 12px;
    line-height: 1.45;
    color: var(--cd-grey--700);
  }

  .header-controls {
    display: flex;
    margin-left: auto;
    align-items: center;
    gap: 16px;
  }

  .download-link {
    padding: 0;
    border: 0;
    background: none;
    font: inherit;
    font-size: 11px;
    color: var(--cd-grey--800);
    text-decoration: underline;
    white-space: nowrap;
    cursor: pointer;
  }

  .hint {
    position: relative;
    margin: 0;
    font-size: 10px;
    color: var(--cd-grey--600);
    font-family: var(--brand-font-mono);
    white-space: nowrap;
    cursor: default;
  }

  kbd {
    padding: 0 4px;
    border: 1px solid var(--cd-grey--300);
    border-radius: 3px;
    font-family: inherit;
  }

  .tooltip {
    display: none;
    position: absolute;
    top: calc(100% + 4px);
    right: 0;
    background: var(--cd-grey--900);
    color: var(--cd-white);
    font-size: 11px;
    white-space: nowrap;
    padding: 4px 8px;
    border-radius: 4px;
    pointer-events: none;
    z-index: 1;
  }

  .hint:hover .tooltip {
    display: block;
  }

  .muted {
    color: var(--cd-grey--600);
    font-size: 12px;
  }
</style>
