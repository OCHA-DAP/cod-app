import { devVariant } from "$lib/utils/devVariant";

export const ENDORSEMENT_VARIANTS = ["note", "badge", "header"] as const;
export const endorsementVariant = () => devVariant("endorsement", ENDORSEMENT_VARIANTS);
export const NOT_ENDORSED = "Not endorsed by the government";
