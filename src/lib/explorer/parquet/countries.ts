import { referenceUrl } from "$lib/utils/data";
import { cached, readParquet } from "./read";

export interface Country {
  iso3: string;
  name: string;
}

export const getCountries = cached(async (): Promise<Country[]> => {
  const rows = await readParquet(referenceUrl("m49"), ["ISO-alpha3 Code", "Country or Area"]);
  return (rows as Array<{ "ISO-alpha3 Code": string; "Country or Area": string }>)
    .filter((r) => r["ISO-alpha3 Code"] && r["Country or Area"])
    .map((r) => ({ iso3: r["ISO-alpha3 Code"], name: r["Country or Area"] }))
    .sort((a, b) => a.name.localeCompare(b.name));
});
