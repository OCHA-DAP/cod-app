<script lang="ts">
  import type { Snippet } from "svelte";
  import { dismiss } from "$lib/utils/dismiss";

  let { label, children }: { label: Snippet; children: Snippet } = $props();

  // Scrolling panels would clip the menu, so it is placed fixed, above the button when there's no room below.
  let pos = $state<{ right: number; top?: number; bottom?: number } | null>(null);
  function place(e: Event) {
    const details = e.currentTarget as HTMLDetailsElement;
    if (!details.open) return;
    const r = details.querySelector("summary")!.getBoundingClientRect();
    const right = window.innerWidth - r.right;
    pos =
      window.innerHeight - r.bottom > 320
        ? { right, top: r.bottom + 4 }
        : { right, bottom: window.innerHeight - r.top + 4 };
  }
</script>

<details class="drop-menu" ontoggle={place} use:dismiss>
  <summary>{@render label()} <span aria-hidden="true">▾</span></summary>
  <ul
    style:right={pos ? `${pos.right}px` : undefined}
    style:top={pos?.top != null ? `${pos.top}px` : undefined}
    style:bottom={pos?.bottom != null ? `${pos.bottom}px` : undefined}
  >
    {@render children()}
  </ul>
</details>

<style>
  .drop-menu {
    position: relative;
    font-size: 11px;
  }
  summary {
    padding: 3px 8px;
    border: 1px solid var(--brand-grey--border);
    border-radius: 4px;
    font-size: 12px;
    color: var(--cd-grey--800);
    white-space: nowrap;
    cursor: pointer;
    list-style: none;
  }
  summary::-webkit-details-marker {
    display: none;
  }
  summary:hover,
  [open] summary {
    border-color: var(--brand-primary--text);
  }
  ul {
    position: fixed;
    z-index: 20;
    max-height: 60vh;
    overflow-y: auto;
    margin: 0;
    padding: 6px 0;
    list-style: none;
    background: var(--cd-white);
    border: 1px solid var(--cd-grey--400);
    border-radius: 4px;
    box-shadow: 0 2px 6px rgba(0, 0, 0, 0.12);
    white-space: nowrap;
  }
</style>
