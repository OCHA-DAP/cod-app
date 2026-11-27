<script lang="ts">
  import DropMenu from "$lib/components/DropMenu.svelte";
  import {
    DEFAULT_HIDDEN,
    hiddenSources,
    resetSources,
    toggleSource,
  } from "$lib/explorer/hiddenSources";
  import { ADMIN_SOURCES } from "$lib/explorer/sources";

  const shown = $derived(ADMIN_SOURCES.length - $hiddenSources.length);
  const isDefault = $derived(
    $hiddenSources.length === DEFAULT_HIDDEN.length &&
      DEFAULT_HIDDEN.every((id) => $hiddenSources.includes(id)),
  );
</script>

<DropMenu>
  {#snippet label()}Sources {shown}/{ADMIN_SOURCES.length}{/snippet}
  {#each ADMIN_SOURCES as src (src.id)}
    <li>
      <label>
        <input
          type="checkbox"
          checked={!$hiddenSources.includes(src.id)}
          onchange={() => toggleSource(src.id)}
        />
        {src.label}
      </label>
    </li>
  {/each}
  <li class="reset">
    <button disabled={isDefault} onclick={resetSources}>Reset to default</button>
  </li>
</DropMenu>

<style>
  label {
    display: flex;
    gap: 6px;
    align-items: center;
    padding: 3px 12px;
    cursor: pointer;
  }
  .reset {
    margin-top: 4px;
    padding: 4px 12px 0;
    border-top: 1px solid var(--cd-grey--300);
  }
  .reset button {
    padding: 0;
    border: 0;
    background: none;
    font: inherit;
    color: var(--brand-primary--text);
    text-decoration: underline;
    cursor: pointer;
  }
  .reset button:disabled {
    color: var(--cd-grey--500);
    text-decoration: none;
    cursor: default;
  }
</style>
