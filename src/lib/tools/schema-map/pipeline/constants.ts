// Ported from topo-tools' core.constants.is_noise_column (docs/adr/0068 there).

export const NOISE_COLUMNS = new Set([
  "objectid",
  "globalid",
  "fid",
  "shape_leng",
  "shape_length",
  "shape__length",
  "shape_area",
  "shape__area",
  "ogc_fid",
  "ogc_fid_orig",
  "fid_orig",
]);

const NOISE_SUFFIX_RE = /_(\d+)$/;
const DBF_FIELD_NAME_LIMIT = 10;

export function isNoiseColumn(name: string): boolean {
  const lowered = name.toLowerCase();
  if (NOISE_COLUMNS.has(lowered)) return true;
  const match = NOISE_SUFFIX_RE.exec(lowered);
  if (!match) return false;
  const base = lowered.slice(0, match.index);
  if (NOISE_COLUMNS.has(base)) return true;
  return (
    lowered.length === DBF_FIELD_NAME_LIMIT &&
    [...NOISE_COLUMNS].some((noise) => noise.startsWith(base))
  );
}

// fid/geom are this app's own internal columns, never candidate source data.
export const EXCLUDED_COLUMNS = new Set(["fid", "geom"]);

export const CODE_SHAPE_MAJORITY = 0.5;

// A nameless level needs at least this many shape-only codes before the
// schema's role markers break the tie.
export const MIN_TIED_CODES = 2;

// Collapse-ratio ceiling below which a non-bijective bracket winner becomes a
// numbered sibling instead of supplemental (empirical, topo-tools).
export const WINNER_MAX_COLLAPSE_RATIO = 0.3;

// containmentHolds's one-violator tolerance only applies once there are more
// than this many finer-side groups to evaluate (topo-tools' ADR-0100).
export const MIN_GROUPS_FOR_TOLERANCE = 2;

// spatiallyCoherent is waived under this many evaluated rows: too little
// evidence to judge centroid spread either way.
export const MIN_ROWS_FOR_SPATIAL_COHERENCE = 10;
export const MIN_SPATIAL_R2 = 0.7;

// containmentPerfect needs this many finer-side groups to count as evidence.
export const MIN_GROUPS_FOR_STRICT_CONTAINMENT = 10;
export const MIN_FINEST_UNIQUENESS_RATIO = 0.9;

export const MIN_JOINT_EVIDENCE_FOR_BIJECTION = 2;
// companionHolds tolerates one duplicated pair, never a value spanning more.
export const MAX_TOLERATED_COLLAPSE = 2;

// A lone chain needs at least this many columns to be trusted as real
// hierarchy evidence rather than an arbitrary unrelated column.
export const MIN_ROOT_EVIDENCE_COLUMNS = 2;

// Confidence tier labels embedded in an unresolved mapping's note text.
export const NOTE_AMBIGUOUS = "ambiguous";
export const NOTE_SUPPLEMENTAL = "supplemental";
// A column carrying one level's naming anchor and one value per unit of it.
export const NOTE_ATTRIBUTE = "attribute";
