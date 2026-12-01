import type { AdminLevel } from "$lib/explorer/map/layers/admin";
import { explorerTilesUrl } from "$lib/utils/data";

// Malawi's adm3 lake polygons in WFP and UNICEF, which OCHA's units leave as water.
const MALAWI_LAKES = ["Lake Malawi", "Lake Chilwa", "Lake Chiuta", "Lake Malombe"];

export const ADMIN_SOURCES = [
  {
    id: "ocha",
    label: "OCHA",
    levels: [1, 2, 3, 4] as AdminLevel[],
    nameField: "adm{level}_name",
    codeField: "adm{level}_pcode",
    countryCodeField: "iso3",
    // LBN's adm3 border slivers, coded 0 with no parent unit.
    junkNameField: "adm{level}_name",
    junkNameValues: ["Conflict"],
  },
  {
    id: "wfp",
    label: "WFP",
    levels: [1, 2, 3, 4] as AdminLevel[],
    nameField: "adm{level}_name",
    codeField: "source_id",
    countryCodeField: "iso3",
    // Filler polygons with no real unit (lakes, the Korea DMZ).
    junkNameField: "adm{level}_name",
    junkNameValues: ["Under National Administration", "N/A", "Undefined"],
    namedWaterBodies: MALAWI_LAKES,
    // Locations whose filler is a level's only unit, the territory itself (adm1).
    fillerTerritories: ["PRI", "VIR"],
  },
  {
    id: "unicef",
    label: "UNICEF",
    levels: [1, 2, 3, 4] as AdminLevel[],
    nameField: "name",
    codeField: "Source_ID",
    countryCodeField: "adm0_ucode",
    // Same filler convention as WFP (see above).
    junkNameField: "name",
    junkNameValues: ["Under National Administration", "N/A", "Undefined"],
    // Hand-picked exact-match names for polygons carried as literal named
    // features rather than routed through a placeholder — never a
    // substring/keyword match, since e.g. "Lake Placid" (a real NY region)
    // would false-positive on any generic "lake" pattern. Verified per name:
    // Burundi's adm2 "Lake Tanganyika" traces the lake shoreline exactly.
    namedWaterBodies: ["Lake Tanganyika", ...MALAWI_LAKES],
  },
  {
    id: "unhcr",
    label: "UNHCR",
    levels: [1, 2] as AdminLevel[],
    nameField: "gis_name",
    codeField: "adm{level}_source_code",
    countryCodeField: "iso3",
  },
  {
    id: "fao",
    label: "FAO",
    levels: [1, 2] as AdminLevel[],
    nameField: "GAUL{level}_NAME",
    codeField: "GAUL{level}_CODE",
    countryCodeField: "ISO3_CODE",
    // Same filler convention as WFP/UNICEF (see above). "Administrative Unit
    // Not Available" is FAO's own no-name-data placeholder — same as "N/A"
    // elsewhere, including several small territories where it's 100% of that
    // territory's rows at this level.
    junkNameField: "GAUL{level}_NAME",
    junkNameValues: ["Waterbody", "Undefined", "Administrative Unit Not Available"],
  },
  {
    id: "who",
    hiddenByDefault: true,
    label: "WHO",
    levels: [1, 2] as AdminLevel[],
    nameField: "ADM{level}_NAME",
    codeField: "ADM{level}_CODE",
    countryCodeField: "ISO_3_CODE",
  },
  {
    id: "wb",
    // Not an official partner yet, so Compare sources hides it unless the viewer turns it on.
    hiddenByDefault: true,
    label: "World Bank",
    levels: [1, 2] as AdminLevel[],
    nameField: "NAM_{level}",
    codeField: "ADM{level}CD_c",
    countryCodeField: "ISO_A3",
    junkNameField: "NAM_{level}",
    junkNameValues: ["Administrative unit not available"],
  },
  {
    id: "overture",
    hiddenByDefault: true,
    label: "Overture Maps",
    shortLabel: "OVM",
    levels: [1, 2, 3] as AdminLevel[],
    nameField: "adm{level}_name",
    codeField: "adm{level}_pcode",
    labelCode: false,
    countryCodeField: "iso3",
  },
  {
    id: "geoboundaries",
    hiddenByDefault: true,
    label: "geoBoundaries",
    shortLabel: "geoB",
    levels: [1, 2, 3, 4] as AdminLevel[],
    nameField: "adm{level}_name",
    codeField: "adm{level}_pcode",
    // shapeID is an opaque hash, so labels show the name only; the hover popup keeps it.
    labelCode: false,
    countryCodeField: "iso3",
  },
  {
    id: "gov",
    hiddenByDefault: true,
    label: "Government",
    shortLabel: "Gov",
    levels: [1, 2, 3, 4] as AdminLevel[],
    nameField: "adm{level}_name",
    codeField: "adm{level}_pcode",
    countryCodeField: "iso3",
  },
];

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
