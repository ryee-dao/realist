// The Neighborhoods page's "Homes for sale" card: plain wording and the share maths behind its two rings.
// Figures are Zillow's per-ZIP monthly listing figures mapped onto the area (engine/analytics.py listing_figures).
import type { Listings } from './data'

const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']

/** "2026-10" -> "October". */
export const monthName = (m: string) => MONTH_NAMES[+m.slice(5, 7) - 1] ?? m

/** "2026-10" -> "October 2026". */
export const monthYear = (m: string) => `${monthName(m)} ${m.slice(0, 4)}`

/** A count's change on a year earlier (%): "Up 17% in a year", "Down 8% in a year", "No change in a year" (under 0.5%). */
export function countChange(v: number | null | undefined): string | null {
  if (v == null) return null
  const r = Math.round(Math.abs(v))
  return r === 0 ? 'No change in a year' : `${v > 0 ? 'Up' : 'Down'} ${r}% in a year`
}

/** A share's change on a year earlier, in percentage points: "Up 1.4 points in a year". */
export function pointsChange(v: number | null | undefined): string | null {
  if (v == null) return null
  const r = Math.round(Math.abs(v) * 10) / 10
  return r === 0 ? 'No change in a year' : `${v > 0 ? 'Up' : 'Down'} ${r} ${r === 1 ? 'point' : 'points'} in a year`
}

/** Newly listed as a share (0-1) of the homes for sale that month; null where either is missing, there are none for
 *  sale, or the new count exceeds it (shares of different counts would then be misread). */
export function newShare(l: Pick<Listings, 'active' | 'newListings'>): number | null {
  if (l.active == null || l.newListings == null || l.active <= 0 || l.newListings > l.active) return null
  return l.newListings / l.active
}

/** A share (0-1) as a whole percentage, never "0%" for a non-zero share nor "100%" for one short of all. */
export function sharePct(s: number): string {
  const p = Math.round(s * 100)
  return `${s > 0 && p === 0 ? '<1' : s < 1 && p === 100 ? '>99' : p}%`
}

/** Whether the card has anything to show. */
export const hasListingFigures = (l: Listings | null | undefined): l is Listings =>
  !!l && (l.active != null || l.newListings != null || l.priceCutShare != null)
