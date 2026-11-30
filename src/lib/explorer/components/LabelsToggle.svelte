<script lang="ts">
  import { labelsEnabled } from "$lib/explorer/map/store";
  import Switch from "./Switch.svelte";
</script>

<Switch
  checked={$labelsEnabled}
  label={$labelsEnabled ? "Labels" : "Hover"}
  onchange={(c) => labelsEnabled.set(c)}
/>
