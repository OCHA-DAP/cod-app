<script lang="ts" generics="T extends string | number">
  let {
    value = $bindable(),
    options,
    label,
    disabled = false,
  }: {
    value: T | null;
    options: { value: T; label: string; count?: string }[];
    label: string;
    disabled?: boolean;
  } = $props();

  const selected = $derived(options.findIndex((opt) => opt.value === value));

  function handleKey(event: KeyboardEvent, index: number) {
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (!step || event.altKey || event.ctrlKey || event.metaKey) return;
    event.preventDefault();
    const next = (index + step + options.length) % options.length;
    value = options[next].value;
    const button = event.currentTarget as HTMLButtonElement;
    button.parentElement?.querySelectorAll("button")[next].focus();
  }
</script>

<div class="segmented" role="radiogroup" aria-label={label}>
  {#each options as opt, index (opt.value)}
    <button
      type="button"
      role="radio"
      tabindex={index === Math.max(0, selected) ? 0 : -1}
      onkeydown={(event) => handleKey(event, index)}
      aria-checked={value === opt.value}
      class="btn"
      class:active={value === opt.value}
      class:counted={opt.count !== undefined}
      {disabled}
      onclick={() => (value = opt.value)}
      title={opt.count !== undefined ? opt.label : undefined}
      >{#if opt.count !== undefined}<span class="label">{opt.label}</span><span class="count">{opt.count}</span
        >{:else}{opt.label}{/if}</button
    >
  {/each}
</div>

<style>
  .segmented {
    display: flex;
    border: 1px solid var(--cd-grey--500);
    border-radius: var(--brand-radius--sm);
    overflow: hidden;
    background: var(--cd-white);
  }
  .btn {
    appearance: none;
    -webkit-appearance: none;
    flex: 1 1 0;
    padding: 0.3rem 0.6rem;
    font-family: inherit;
    font-size: 0.75rem;
    font-weight: 500;
    border: none;
    background: var(--cd-white);
    color: var(--cd-grey--800);
    cursor: pointer;
    border-left: 1px solid var(--cd-grey--400);
    text-align: center;
  }
  .btn:first-child {
    border-left: none;
  }
  .btn:hover:not(:disabled, .active) {
    background: var(--cd-grey--300);
    color: var(--cd-grey--800);
  }
  .btn.active {
    background: var(--brand-primary--text);
    color: var(--cd-white);
  }
  .counted {
    display: flex;
    flex: 0 1 auto;
    min-width: 0;
    white-space: nowrap;
  }
  .counted .label {
    max-width: 24ch;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .count {
    margin-left: 6px;
    opacity: 0.75;
    font-weight: 400;
  }
  .btn:disabled {
    cursor: not-allowed;
    opacity: 0.6;
  }
</style>
