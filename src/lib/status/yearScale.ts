/** Left offset of year `v` on a track spanning `lo`..`hi`, as a CSS percentage. */
export const yearPos = (v: number, lo: number, hi: number) => `${((v - lo) / (hi - lo)) * 100}%`;
