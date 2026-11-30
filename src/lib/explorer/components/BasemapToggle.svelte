<script lang="ts">
  import { basemap, setBasemap } from "$lib/explorer/map/basemap";
  import Switch from "./Switch.svelte";
</script>

<Switch
  checked={$basemap === "satellite"}
  label="Satellite"
  onchange={(c) => setBasemap(c ? "satellite" : "map")}
/>
