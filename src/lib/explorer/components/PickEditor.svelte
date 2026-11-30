<script lang="ts">
  import { get } from "svelte/store";
  import DropMenu from "$lib/components/DropMenu.svelte";
  import { selectCountry } from "$lib/explorer/map/admin";
  import { mapStore } from "$lib/explorer/map/store";
  import {
    differsFromSheet,
    editDecision,
    getDecision,
    resetDecision,
    saveErrors,
    sheetDecision,
    type PickEdit,
  } from "$lib/explorer/decisions";

  interface Props {
    iso3: string;
  }

  let { iso3 }: Props = $props();

  const current = $derived(getDecision(iso3));
  const changed = $derived(differsFromSheet());
  const go = (code: string) => selectCountry(get(mapStore), code);

  function update(change: Partial<PickEdit>) {
    editDecision(iso3, {
      selectedSource: current?.selectedSource ?? null,
      noSourceSuitable: current?.noSourceSuitable ?? false,
      accepted: current?.accepted ?? false,
      rationale: current?.rationale ?? "",
      ...change,
    });
  }

  const setRationale = (value: string) => update({ rationale: value.replace(/\s+/g, " ").trim() });

  // What a location's pick changed from the sheet: "wfp → ocha", "rationale", or both.
  function change(code: string): string {
    const [was, now] = [sheetDecision(code), getDecision(code)];
    const parts = [];
    if (describe(was) !== describe(now)) parts.push(`${describe(was)} → ${describe(now)}`);
    if (was?.rationale !== now?.rationale) parts.push("rationale");
    return parts.join(", ");
  }

  function describe(d: PickEdit | null): string {
    if (!d) return "no row";
    return d.noSourceSuitable ? "none" : (d.selectedSource ?? "blank");
  }
</script>

<div class="pick-editor">
  {#if sheetDecision(iso3)}
    <input
      class="rationale"
      type="text"
      placeholder="Rationale"
      value={current?.rationale ?? ""}
      onchange={(e) => setRationale(e.currentTarget.value)}
    />
    <label class="accept">
      <input
        type="checkbox"
        checked={current?.accepted ?? false}
        onchange={(e) => update({ accepted: e.currentTarget.checked })}
      />
      Accepted
    </label>
  {:else}
    <span class="sheet">Not in the sheet</span>
  {/if}
  {#if saveErrors.has(iso3)}
    <span class="error" title={saveErrors.get(iso3)}>Not saved</span>
  {/if}
  {#if changed.includes(iso3)}
    <button
      class="link"
      onclick={() => resetDecision(iso3)}
      title="Back to sheet: {describe(sheetDecision(iso3))}"
    >
      Reset
    </button>
  {/if}
  {#if changed.length}
    <DropMenu>
      {#snippet label()}{changed.length} differ from sheet{/snippet}
      {#each changed as code (code)}
        <li>
          <button
            class="item"
            onclick={(e) => {
              e.currentTarget.closest("details")?.removeAttribute("open");
              go(code);
            }}
          >
            {code} <span class="sheet">{change(code)}</span>
          </button>
        </li>
      {/each}
    </DropMenu>
  {/if}
</div>

<style>
  .pick-editor {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    flex: 1 1 16rem;
    min-width: 0;
    gap: 4px 8px;
    font-size: 12px;
    color: var(--cd-grey--800);
  }

  input,
  button {
    font: inherit;
  }

  .rationale {
    flex: 1 1 12rem;
    min-width: 0;
  }

  .link {
    padding: 0;
    border: 0;
    background: none;
    text-decoration: underline;
    cursor: pointer;
  }

  .accept {
    display: flex;
    gap: 4px;
    align-items: center;
    white-space: nowrap;
    cursor: pointer;
  }

  .error {
    color: var(--brand-error);
  }

  .item {
    display: flex;
    gap: 8px;
    width: 100%;
    padding: 3px 12px;
    border: 0;
    background: none;
    font: inherit;
    text-align: left;
    cursor: pointer;
  }

  .item:hover {
    background: var(--cd-grey--100);
  }

  .sheet {
    color: var(--cd-grey--600);
  }
</style>
