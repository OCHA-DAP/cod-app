<script lang="ts">
  import { selectCountry, selectSource } from "$lib/explorer/map/admin";
  import { shownSources } from "$lib/explorer/hiddenSources";
  import { allLocations, mapStore, selectedIso3, selectedSource } from "$lib/explorer/map/store";
  import { getCountries } from "$lib/explorer/parquet/countries";
  import { getAllOfficeTypes, type OfficeType } from "$lib/explorer/parquet/officeType";
  import { getAllPlanStatus, type PlanStatus } from "$lib/explorer/parquet/planStatus";
  import { decisions, type Decision } from "$lib/explorer/decisions";
  import { ADMIN_SOURCES } from "$lib/explorer/sources";
  import ToolHeader from "$lib/components/ToolHeader.svelte";
  import { choiceParam, syncParam } from "$lib/utils/syncParam.svelte";
  import { base } from "$lib/utils/paths";
  import { onMount, tick } from "svelte";
  import { get } from "svelte/store";
  import ExplorerTabs from "./ExplorerTabs.svelte";
  import OfficeTypeBadge from "./OfficeTypeBadge.svelte";
  import RelevanceBadge from "./RelevanceBadge.svelte";

  let { view = "partners" }: { view?: "cod-ab" | "partners" } = $props();


  interface Row {
    iso3: string;
    name: string;
    plan: PlanStatus | null;
    decision: Decision | null;
    officeType: OfficeType | null;
  }

  let rows: Row[] = $state([]);
  let loading = $state(true);
  let filter = $state("");
  let searchInput: HTMLInputElement | undefined = $state();
  let sortKey: "officeType" | "relevance" | "name" = $state("officeType");
  let listEl: HTMLUListElement | undefined = $state();
  // "" shows every location, "none" the ones where no source was suitable.
  let picked = $state("");
  const pickedIds = new Set(
    [...decisions.values()].map((d) => (d.noSourceSuitable ? "none" : d.selectedSource)),
  );
  const PICKED_VALUES = ["none", ...ADMIN_SOURCES.map((s) => s.id)].filter((v) => pickedIds.has(v));
  if (view === "partners") {
    syncParam("picked", choiceParam(PICKED_VALUES), () => picked, (v) => (picked = v));
  }
  let skipNextCenter = false;

  onMount(async () => {
    const [countries, plans, officeTypes] = await Promise.all([
      getCountries(),
      getAllPlanStatus(),
      getAllOfficeTypes(),
    ]);
    rows = countries.map((c) => ({
      iso3: c.iso3,
      name: c.name,
      plan: plans.get(c.iso3) ?? null,
      decision: decisions.get(c.iso3) ?? null,
      officeType: officeTypes.get(c.iso3) ?? null,
    }));
    loading = false;
  });

  // Scrolls the selected country's row to the middle of the list whenever the
  // selection changes — covers the initial URL view load (?iso3= or #iso3=) and
  // clicking a country directly on the map. Skipped when the selection change
  // came from clicking a row in this list itself (skipNextCenter), since the
  // row is already in view and re-centering it under the user's cursor is
  // disorienting.
  $effect(() => {
    const iso3 = $selectedIso3;
    if (!iso3 || loading) return;

    if (skipNextCenter) {
      skipNextCenter = false;
      return;
    }

    tick().then(() => {
      listEl
        ?.querySelector<HTMLElement>(`[data-iso3="${iso3}"]`)
        ?.scrollIntoView({ block: "center" });
    });
  });

  function sourceLabel(id: string): string {
    const src = ADMIN_SOURCES.find((s) => s.id === id);
    return src?.shortLabel ?? src?.label ?? id;
  }

  const OFFICE_TYPE_RANK: Record<OfficeType, number> = { CO: 0, RO: 1, HAT: 2 };

  function relevanceCompare(a: Row, b: Row): number {
    const rankA = a.plan?.rank ?? 5;
    const rankB = b.plan?.rank ?? 5;
    if (rankA !== rankB) return rankA - rankB;
    const yearA = Number(a.plan?.planYear ?? -Infinity);
    const yearB = Number(b.plan?.planYear ?? -Infinity);
    if (yearA !== yearB) return yearB - yearA;
    return a.name.localeCompare(b.name);
  }

  function pickedValue(r: Row): string {
    if (r.decision?.noSourceSuitable) return "none";
    return r.decision?.selectedSource ?? "";
  }

  let pickedOptions = $derived(
    PICKED_VALUES.map((value) => ({
      value,
      label: value === "none" ? "None suitable" : sourceLabel(value),
      count: rows.filter((r) => pickedValue(r) === value).length,
    })),
  );

  let filtered: Row[] = $derived(
    rows.filter((r) => {
      if (picked && pickedValue(r) !== picked) return false;
      const q = filter.trim().toLowerCase();
      if (!q) return true;
      return r.name.toLowerCase().includes(q) || r.iso3.toLowerCase().includes(q);
    }),
  );

  let sorted: Row[] = $derived(
    [...filtered].sort((a, b) => {
      if (sortKey === "name") return a.name.localeCompare(b.name);
      if (sortKey === "officeType") {
        const rankA = a.officeType ? OFFICE_TYPE_RANK[a.officeType] : 3;
        const rankB = b.officeType ? OFFICE_TYPE_RANK[b.officeType] : 3;
        if (rankA !== rankB) return rankA - rankB;
        return relevanceCompare(a, b);
      }
      return relevanceCompare(a, b);
    }),
  );

  function selectRow(iso3: string) {
    skipNextCenter = !!iso3;
    if (view === "partners") selectCountry(get(mapStore), iso3);
    else {
      selectedIso3.set(iso3);
      allLocations.set(!iso3);
    }
  }

  function onKeydown(e: KeyboardEvent) {
    if (view !== "partners") return;
    if (e.target instanceof HTMLInputElement && e.target.type !== "checkbox") return;
    if (e.key !== "[" && e.key !== "]") return;

    const sources = get(shownSources);
    const idx = sources.findIndex((s) => s.id === get(selectedSource));
    const next =
      e.key === "]" ? (idx + 1) % sources.length : (idx - 1 + sources.length) % sources.length;
    selectSource(get(mapStore), get(selectedIso3), sources[next].id);
  }
</script>

<svelte:window onkeydown={onKeydown} />

<aside class="sidebar">
  <ToolHeader title="Boundaries Explorer" back={{ href: base, label: "Home" }} />
  <ExplorerTabs current={view} iso3={$selectedIso3 || ($allLocations ? "all" : "")} />

  <div class="toolbar" class:partners={view === "partners"}>
    <div class="search">
      <input
        type="text"
        placeholder="Filter by name or ISO3…"
        aria-label="Filter by name or ISO3"
        bind:this={searchInput}
        bind:value={filter}
      />
      {#if filter}
        <button
          type="button"
          class="clear"
          aria-label="Clear filter"
          title="Clear filter"
          onclick={() => {
            filter = "";
            searchInput?.focus();
          }}>×</button
        >
      {/if}
    </div>
    <select aria-label="Sort by" title="Sort by" bind:value={sortKey}>
      <option value="officeType">Sort: Office type</option>
      <option value="relevance">Sort: Relevance</option>
      <option value="name">Sort: Name</option>
    </select>
    {#if view === "partners"}
      <select aria-label="Picked source" title="Picked source" bind:value={picked}>
        <option value="">All sources</option>
        {#each pickedOptions as o (o.value)}
          <option value={o.value}>{o.label} ({o.count})</option>
        {/each}
      </select>
    {/if}
  </div>

  {#if loading}
    <p class="empty">Loading countries…</p>
  {:else}
    <div class="country-row-header">
      <span class="header-label">Country or Area</span>
      <span class="header-label tooltip"
        >Type<span class="tooltip-text">OCHA office type</span></span
      >
      <span class="header-label tooltip"
        >Plan<span class="tooltip-text">Humanitarian plan relevance</span></span
      >
      <span class="header-label tooltip"
        >Source<span class="tooltip-text">Team's selected source</span></span
      >
    </div>
    <ul class="country-list" bind:this={listEl}>
      <li>
        <button
          type="button"
          class="country-row all-row"
          class:selected={$allLocations && !$selectedIso3}
          onclick={() => selectRow("")}
        >
          <span class="name">All locations</span>
        </button>
      </li>
      {#each sorted as row (row.iso3)}
        <li>
          <button
            type="button"
            class="country-row"
            class:selected={row.iso3 === $selectedIso3}
            data-iso3={row.iso3}
            onclick={() => selectRow(row.iso3)}
          >
            <span class="name">{row.name}</span>
            <OfficeTypeBadge officeType={row.officeType} />
            <RelevanceBadge
              rank={row.plan?.rank ?? 5}
              planType={row.plan?.planType ?? null}
              planYear={row.plan?.planYear ?? null}
            />
            {#if row.decision?.noSourceSuitable}
              <span class="decision-source none" title="None suitable">None</span>
            {:else if row.decision?.selectedSource}
              <span class="decision-source">{sourceLabel(row.decision.selectedSource)}</span>
            {:else}
              <span class="decision-source" aria-hidden="true"></span>
            {/if}
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</aside>

<style>
  .sidebar {
    width: 300px;
    flex-shrink: 0;
    height: 100%;
    display: flex;
    flex-direction: column;
    background: white;
    border-right: 1px solid var(--cd-grey--400);
    color: var(--cd-grey--900);
    --tool-header-margin: 12px 12px 0;
  }

  .sidebar :global(.tool-header) {
    padding: 0.625rem 0.75rem 0.625rem 1.125rem;
  }

  .sidebar :global(.tool-header h1) {
    font-size: 1.25rem;
    margin-block: 0.25rem 0;
  }

  .toolbar {
    display: grid;
    grid-template-columns: 1fr;
    gap: 8px;
    padding: 8px 12px;
    border-bottom: 1px solid var(--cd-grey--400);
  }

  .toolbar.partners {
    grid-template-columns: 1fr 1fr;
  }

  .toolbar.partners .search {
    grid-column: 1 / -1;
  }

  .toolbar input,
  .toolbar select {
    min-width: 0;
    padding: 6px 8px;
    border: 1px solid var(--brand-grey--border);
    border-radius: 4px;
    font-size: 13px;
  }

  .search {
    position: relative;
    display: grid;
  }

  .search input {
    padding-right: 28px;
  }

  .clear {
    position: absolute;
    top: 50%;
    right: 4px;
    transform: translateY(-50%);
    width: 22px;
    height: 22px;
    padding: 0;
    border: 0;
    border-radius: 50%;
    background: none;
    color: var(--cd-grey--600);
    font-size: 16px;
    line-height: 1;
    cursor: pointer;
  }

  .clear:hover,
  .clear:focus-visible {
    background: var(--cd-grey--300);
    color: var(--cd-grey--900);
  }

  .empty {
    color: var(--cd-grey--600);
    font-size: 13px;
    padding: 16px;
  }

  .country-row-header {
    display: grid;
    grid-template-columns: 1fr 28px 28px 44px;
    align-items: center;
    gap: 8px;
    padding: 6px 12px;
    border-bottom: 1px solid var(--cd-grey--400);
  }

  .header-label {
    font-size: 9px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--cd-grey--600);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    position: relative;
  }

  .header-label.tooltip .tooltip-text {
    visibility: hidden;
    opacity: 0;
    position: absolute;
    bottom: 125%;
    left: 50%;
    transform: translateX(-50%);
    background: var(--cd-grey--900);
    color: var(--cd-white);
    padding: 4px 8px;
    border-radius: 4px;
    font-size: 11px;
    font-weight: 400;
    text-transform: none;
    letter-spacing: normal;
    white-space: nowrap;
    transition: opacity 0.15s;
    z-index: 10;
  }

  .header-label.tooltip:hover .tooltip-text {
    visibility: visible;
    opacity: 1;
  }

  .country-list {
    list-style: none;
    margin: 0;
    padding: 0;
    flex: 1;
    overflow-y: auto;
  }

  .all-row .name {
    font-weight: 600;
  }

  .country-row {
    width: 100%;
    text-align: left;
    background: none;
    border: none;
    border-bottom: 1px solid var(--cd-grey--300);
    padding: 6px 12px;
    cursor: pointer;
    display: grid;
    grid-template-columns: 1fr 28px 28px 44px;
    align-items: center;
    gap: 8px;
    font-family: inherit;
  }

  .country-row:hover {
    background: var(--cd-grey--300);
  }

  .country-row.selected {
    background: var(--brand-primary--lightest);
  }

  .name {
    font-size: 13px;
    font-weight: 400;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }


  .decision-source {
    font-size: 10px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--cd-grey--800);
    font-weight: 600;
  }

  .decision-source.none {
    color: var(--cd-red--aaa);
    font-weight: 400;
    font-style: italic;
  }
</style>
