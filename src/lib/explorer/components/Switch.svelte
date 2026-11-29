<script lang="ts">
  let {
    checked,
    label,
    onchange,
  }: { checked: boolean; label: string; onchange: (checked: boolean) => void } = $props();
</script>

<label class="switch">
  <input type="checkbox" {checked} onchange={(e) => onchange(e.currentTarget.checked)} />
  <span class="track"><span class="thumb"></span></span>
  <span class="label">{label}</span>
</label>

<style>
  .switch {
    display: flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    user-select: none;
  }

  input {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
  }

  .track {
    position: relative;
    width: 32px;
    height: 18px;
    background: var(--cd-grey--500);
    border-radius: 9px;
    transition: background 0.15s;
    flex-shrink: 0;
  }

  input:checked ~ .track {
    background: var(--brand-primary--text);
  }

  .thumb {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 14px;
    height: 14px;
    background: white;
    border-radius: 50%;
    transition: transform 0.15s;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.2);
  }

  input:checked ~ .track .thumb {
    transform: translateX(14px);
  }

  .label {
    font-size: 13px;
    color: var(--cd-grey--900);
  }
</style>
