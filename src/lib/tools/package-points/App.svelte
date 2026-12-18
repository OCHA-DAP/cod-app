<script lang="ts">
  import ToolHeader from "$lib/components/ToolHeader.svelte";
  import { duckdbState, initDuckDB, withDb } from "$lib/db/duckdb.svelte";
  import { textParam, syncParam } from "$lib/utils/syncParam.svelte";
  import { loadFile } from "$lib/db/loader";
  import { tableToGeoJSON } from "$lib/db/geojson";
  import { layerBounds } from "$lib/db/layerView";
  import { runPackagePoints, ReferencePointsError, type TargetSchema } from "./pipeline/index";
  import { onMount, untrack } from "svelte";
  import DownloadMenu from "$lib/components/DownloadMenu.svelte";
  import PrivacyNote from "$lib/components/PrivacyNote.svelte";
  import InputStep from "$lib/components/InputStep.svelte";
  import DropZone from "$lib/components/DropZone.svelte";
  import MapView from "$lib/components/MapView.svelte";
  import AdvancedOptions from "$lib/components/AdvancedOptions.svelte";

  let files = $state<File[]>([]);
  let loading = $state(false);
  let loadError = $state<string | null>(null);
  let loaded = $state(false);
  let originalGeoJSON = $state<string | null>(null);
  let loadedBounds = $state<[number, number, number, number] | null>(null);

  let nameField = $state("");
  let codeField = $state("");
  syncParam("name", textParam, () => nameField, (v) => (nameField = v));
  syncParam("code", textParam, () => codeField, (v) => (codeField = v));

  let running = $state(false);
  let error = $state<string | null>(null);
  let ran = $state(false);
  let resultGeoJSON = $state<string | null>(null);
  let resultBounds = $state<[number, number, number, number] | null>(null);
  let levels = $state<number[]>([]);
  let rootLevel = $state<number | null>(null);
  let referenceFiles = $state<File[]>([]);
  let writeDespiteErrors = $state(false);
  let issueCount = $state(0);
  let errorCount = $state(0);
  let skippedCount = $state(0);

  let clearMap: (() => void) | undefined;

  onMount(() => {
    initDuckDB();
  });

  $effect(() => {
    const f = files;
    const ready = duckdbState.ready;
    if (f.length === 0 || !ready) return;
    untrack(() => {
      if (!loading) handleLoad();
    });
  });

  $effect(() => {
    const _r = referenceFiles;
    const _w = writeDespiteErrors;
    untrack(() => {
      if ((ran || issueCount > 0) && !running) handleRun();
    });
  });

  function resetIssues(): void {
    issueCount = 0;
    errorCount = 0;
    skippedCount = 0;
  }

  function resetRun(): void {
    ran = false;
    error = null;
    resultGeoJSON = null;
    resultBounds = null;
    levels = [];
    rootLevel = null;
    resetIssues();
  }

  async function handleLoad(): Promise<void> {
    clearMap?.();
    loadError = null;
    loading = true;
    loaded = false;
    originalGeoJSON = null;
    loadedBounds = null;
    resetRun();

    try {
      await withDb(async (db, conn) => {
        await loadFile(db, conn, files);
        originalGeoJSON = await tableToGeoJSON(conn, "layer_01", null);
        loadedBounds = await layerBounds(conn);
      });
      loaded = true;
    } catch (e) {
      loadError = e instanceof Error ? e.message : String(e);
    } finally {
      loading = false;
    }
  }

  async function handleRun(): Promise<void> {
    error = null;
    running = true;
    resultGeoJSON = null;
    resultBounds = null;
    levels = [];
    rootLevel = null;
    resetIssues();

    const schema: TargetSchema | null =
      nameField.trim() === "" && codeField.trim() === "" ? null : { nameField, codeField };
    try {
      const result = await withDb(async (db, conn) => {
        if (referenceFiles.length === 0) return runPackagePoints(conn, schema);
        await loadFile(db, conn, referenceFiles, { prefix: "refpt_" });
        return runPackagePoints(conn, schema, undefined, null, true, {
          reference: "refpt_layer",
          block: !writeDespiteErrors,
        });
      });
      resultGeoJSON = result.resultGeoJSON;
      resultBounds = result.bounds;
      levels = result.levels;
      rootLevel = result.rootLevel;
      issueCount = result.issueCount;
      errorCount = result.errorCount;
      skippedCount = result.skippedCount;
      ran = true;
    } catch (e) {
      error = e instanceof Error ? e.message : String(e);
      if (e instanceof ReferencePointsError) {
        errorCount = e.errors;
        issueCount = e.issues;
      }
    } finally {
      running = false;
    }
  }

  function fileStem(file: File): string {
    return file.name.replace(/\.[^.]+$/, "");
  }

  const bothBlank = $derived(nameField.trim() === "" && codeField.trim() === "");
  const oneBlank = $derived((nameField.trim() === "") !== (codeField.trim() === ""));
  const templateValid = $derived(
    !oneBlank && (bothBlank || (nameField.includes("{n}") && codeField.includes("{n}"))),
  );
</script>

<div class="layout">
  <aside class="sidebar">
    <ToolHeader title="Package Points">
      Produce one representative point per admin unit, at every level a polygon layer's hierarchy contains, in a single combined output.
    </ToolHeader>

    {#if duckdbState.initError}
      <div class="error-panel">
        <strong>Initialisation error:</strong>
        {duckdbState.initError}
      </div>
    {/if}

    <InputStep title="Layer">
      <DropZone
        bind:files
        urlParam="url"
        disabled={loading || running}
        helpText="Polygon layer. GeoJSON · GeoParquet · GeoPackage · Shapefile (ZIP)."
      />
      {#if loading}<p class="status">Loading file…</p>{/if}
      {#if loadError}<div class="error-panel">{loadError}</div>{/if}
    </InputStep>

    {#if loaded}
      <section class="step">
        <h2 class="step-heading">Target schema</h2>
        <p class="field-hint">
          Naming templates for a resolved level's number. Leave both blank to auto-detect the
          hierarchy structurally instead.
        </p>
        <label class="field">
          <span>Name template</span>
          <input type="text" bind:value={nameField} placeholder="auto-detect" disabled={running} />
        </label>
        <label class="field">
          <span>Code template</span>
          <input type="text" bind:value={codeField} placeholder="auto-detect" disabled={running} />
        </label>
        {#if oneBlank}
          <p class="field-error">Both templates must be set, or both left blank to auto-detect.</p>
        {:else if !bothBlank && !templateValid}
          <p class="field-error">Both templates must contain a "{"{n}"}" placeholder.</p>
        {/if}
        <button class="run-btn" onclick={handleRun} disabled={running || !templateValid}>
          {running ? "Packaging…" : "Run"}
        </button>
      </section>

      <AdvancedOptions>
        <div>
          <h3>Reference points</h3>
          <DropZone
            bind:files={referenceFiles}
            urlParam="reference"
            disabled={running}
            helpText="Hand-placed label points with each unit's code and an admin level column. Each one replaces its unit's generated point."
          />
        </div>
        <label class="check-field">
          <input type="checkbox" bind:checked={writeDespiteErrors} disabled={running} />
          <span>Write the points even when reference points have errors</span>
        </label>
      </AdvancedOptions>
    {/if}

    {#if error}
      <div class="error-panel">{error}</div>
    {/if}

    {#if issueCount > 0}
      <section class="step">
        <p class={errorCount > 0 ? "warn-line" : "summary-line"}>
          {issueCount} reference point issue{issueCount === 1 ? "" : "s"}{errorCount > 0
            ? `, ${errorCount} of them error${errorCount === 1 ? "" : "s"}`
            : ""}.
        </p>
        <DownloadMenu
          primaryLabel="Download issues"
          filenameStem={fileStem(files[0])}
          exportSource="package_points_issues"
        />
      </section>
    {/if}

    {#if ran}
      <section class="step">
        <h2 class="step-heading">Result</h2>
        <p class="summary-line">
          Level{levels.length === 1 ? "" : "s"} {levels.join(", ")}{rootLevel !== null
            ? ` (level ${rootLevel} auto-detected as a whole-table root)`
            : ""}.
        </p>
        {#if skippedCount > 0}
          <p class="summary-line">
            {skippedCount} reference point{skippedCount === 1 ? " is" : "s are"} at a level this run
            doesn't package and {skippedCount === 1 ? "was" : "were"} skipped.
          </p>
        {/if}
      </section>

      <section class="step">
        <DownloadMenu
          primaryLabel="Download GeoJSON"
          filenameStem={fileStem(files[0])}
          cachedGeoJSON={resultGeoJSON}
          exportSource="package_points"
        />
      </section>
    {/if}

    <PrivacyNote />
  </aside>

  <div class="map-container">
    <MapView
      geojson={resultGeoJSON}
      originalGeojson={originalGeoJSON}
      bounds={resultBounds ?? loadedBounds}
      processing={loading || running}
      registerClear={(fn: () => void) => {
        clearMap = fn;
      }}
    />
  </div>
</div>

<style>
  .layout {
    display: grid;
    grid-template-columns: 340px 1fr;
    height: var(--app-height, 100dvh);
    overflow: hidden;
  }

  .sidebar {
    display: flex;
    flex-direction: column;
    gap: 1rem;
    padding: 1.25rem;
    overflow-y: auto;
    border-right: 1px solid var(--cd-grey--400);
    background: var(--cd-white);
  }

  :global(.tool-header) + .step {
    border-top: none;
    padding-top: 0;
  }

  .step {
    display: flex;
    flex-direction: column;
    gap: 0.6rem;
    padding-top: 0.75rem;
    border-top: 1px solid var(--cd-grey--400);
  }

  .step-heading {
    font-size: 1rem;
    font-weight: 600;
    color: var(--cd-grey--900);
    margin: 0;
  }

  .status {
    font-size: 0.85rem;
    color: var(--cd-grey--800);
    margin: 0;
    animation: pulse 1s ease-in-out infinite;
  }

  .field-hint {
    font-size: 0.75rem;
    color: var(--cd-grey--800);
    margin: 0;
    line-height: 1.4;
  }

  .field {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
    font-size: 0.8rem;
    color: var(--cd-grey--800);
  }

  .field input {
    padding: 0.4rem 0.55rem;
    border: 1px solid var(--cd-grey--500);
    border-radius: var(--brand-radius--sm);
    font-size: 0.85rem;
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  }

  .field-error {
    font-size: 0.75rem;
    color: var(--brand-error);
    margin: 0;
  }

  .run-btn {
    background: var(--brand-primary--text);
    color: var(--cd-white);
    border: none;
    border-radius: var(--brand-radius--sm);
    padding: 0.6rem 1rem;
    font-size: 0.875rem;
    font-weight: 500;
    cursor: pointer;
  }

  .run-btn:hover:not(:disabled) {
    background: var(--brand-primary--dark);
  }

  .run-btn:disabled {
    opacity: 0.6;
    cursor: not-allowed;
  }

  @keyframes pulse {
    0%,
    100% {
      opacity: 1;
    }
    50% {
      opacity: 0.3;
    }
  }

  .error-panel {
    background: var(--cd-red--300);
    border: 1px solid var(--cd-red--500);
    border-radius: var(--brand-radius--sm);
    padding: 0.6rem 0.75rem;
    font-size: 0.825rem;
    color: var(--brand-error);
    word-break: break-word;
  }

  .summary-line {
    font-size: 0.8rem;
    color: var(--cd-grey--800);
    line-height: 1.4;
    margin: 0;
  }

  .warn-line {
    font-size: 0.8rem;
    color: var(--cd-orange--800);
    line-height: 1.4;
    margin: 0;
  }

  .check-field {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    font-size: 0.8rem;
    color: var(--cd-grey--800);
  }

  .map-container {
    height: 100%;
    overflow: hidden;
  }
</style>
