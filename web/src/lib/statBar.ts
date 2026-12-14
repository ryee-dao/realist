// The stat bars of the Neighborhoods profile: where an area's figure sits among the city's areas, and its colour.
// Kept free of runtime imports so `node src/lib/statBar.test.mjs` can load it directly.

/** Which way a figure is better: 'up' higher is better, 'down' lower is better, null neither (a size, not a merit). */
export type Direction = 'up' | 'down' | null
export type Step = 1 | 2 | 3 | 4 | 5

/** The fifth of the city's areas a percentile falls in, 1 the lowest figures, 5 the highest (20-point bands, as gradeOf). */
export function barStep(pctl: number | null): Step | null {
  if (pctl == null) return null
  return pctl >= 80 ? 5 : pctl >= 60 ? 4 : pctl >= 40 ? 3 : pctl >= 20 ? 2 : 1
}

/** A bar's fill: one neutral blue where no direction is better (the fill length shows the position); otherwise green
 *  (the better end) to red by step. */
export function barColour(step: Step, better: Direction): string {
  if (better == null) return 'var(--price-3)'
  return `var(--inc-${better === 'up' ? 6 - step : step})`
}
