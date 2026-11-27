<script lang="ts">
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

  function setRationale(value: string) {
    editDecision(iso3, {
      selectedSource: current?.selectedSource ?? null,
      noSourceSuitable: current?.noSourceSuitable ?? false,
      accepted: current?.accepted ?? false,
      rationale: value.replace(/\s+/g, " ").trim(),
    });
  }

  function describe(d: PickEdit | null): string {
    if (!d) return "no row";
    const id = d.noSourceSuitable ? "none" : (d.selectedSource ?? "blank");
    return `${id}, ${d.accepted ? "accepted" : "not accepted"}`;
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
  {:else}
    <span class="edits">Not in the sheet</span>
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
    <span class="edits">
      {changed.length} differ from sheet:
      {#each changed as code (code)}
        <span title="Sheet: {describe(sheetDecision(code))}">{code}</span>
      {/each}
    </span>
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

  .error {
    color: var(--brand-error);
  }

  .edits {
    display: inline-flex;
    flex-wrap: wrap;
    gap: 6px;
    color: var(--cd-grey--600);
  }
</style>
