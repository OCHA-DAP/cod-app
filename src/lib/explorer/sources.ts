import type { AdminLevel } from "$lib/explorer/map/layers/admin";
import { explorerTilesUrl } from "$lib/utils/data";

export const ADMIN_SOURCES = [
  {
    id: "ocha",
    label: "OCHA",
    levels: [1, 2, 3, 4] as AdminLevel[],
  },
  {
    id: "wfp",
    label: "WFP",
    levels: [1, 2, 3, 4] as AdminLevel[],
  },
  {
    id: "unicef",
    label: "UNICEF",
    levels: [1, 2, 3, 4] as AdminLevel[],
  },
  {
    id: "unhcr",
    label: "UNHCR",
    levels: [1, 2] as AdminLevel[],
  },
  {
    id: "fao",
    label: "FAO",
    levels: [1, 2] as AdminLevel[],
  },
  {
    id: "who",
    hiddenByDefault: true,
    label: "WHO",
    levels: [1, 2] as AdminLevel[],
  },
  {
    id: "wb",
    // Not an official partner yet, so Compare sources hides it unless the viewer turns it on.
    hiddenByDefault: true,
    label: "World Bank",
    levels: [1, 2] as AdminLevel[],
  },
  {
    id: "overture",
    hiddenByDefault: true,
    label: "Overture Maps",
    shortLabel: "OVM",
    levels: [1, 2, 3] as AdminLevel[],
    labelCode: false,
  },
  {
    id: "geoboundaries",
    hiddenByDefault: true,
    label: "geoBoundaries",
    shortLabel: "geoB",
    levels: [1, 2, 3, 4] as AdminLevel[],
    // shapeID is an opaque hash, so labels show the name only; the hover popup keeps it.
    labelCode: false,
  },
  {
    id: "eurogeographics",
    label: "EuroGeographics",
    shortLabel: "EG",
    levels: [1, 2, 3, 4] as AdminLevel[],
  },
  {
    id: "gov",
    label: "Government",
    shortLabel: "Gov",
    levels: [1, 2, 3, 4] as AdminLevel[],
  },
];

// Every source's layers are conformed to the global build's schema.
export const COUNTRY_FIELD = "iso3";
export const nameField = (level: number) => `adm${level}_name`;
export const codeField = (level: number) => `adm${level}_srcid`;

export function getLevelsForSource(sourceId: string): AdminLevel[] {
  return ADMIN_SOURCES.find((s) => s.id === sourceId)?.levels ?? [];
}

export interface AdminTiles {
  url: string;
  layer: string;
  labelsUrl: string;
  labelsLayer: string;
  idField: string;
}

// Every source's layers carry a per-row hover_id.
export function adminTiles(sourceId: string, level: number): AdminTiles {
  const layer = `${sourceId}_adm${level}`;
  return {
    url: explorerTilesUrl(layer),
    layer,
    labelsUrl: explorerTilesUrl(layer, `${layer}_labels.pmtiles`),
    labelsLayer: `${layer}_labels`,
    idField: "hover_id",
  };
}
