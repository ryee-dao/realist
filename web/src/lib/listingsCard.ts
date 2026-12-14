// The Neighborhoods page's "Homes for sale" card: plain wording for its figures and two rings.
// Figures are Zillow's per-ZIP monthly listing figures mapped onto the area (engine/analytics.py listing_figures), left
// unrounded there where shown as a percent or a change, so each is rounded once, here.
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

/** A share (0-1) as a whole percentage, never "0%" for a non-zero share nor "100%" for one short of all. */
export function sharePct(s: number): string {
  const p = Math.round(s * 100)
  return `${s > 0 && p === 0 ? '<1' : s < 1 && p === 100 ? '>99' : p}%`
}

/** Figures the engine marks as resting on few homes (shown, marked a small sample). */
export type ThinFigure = 'activeYoY' | 'newShare' | 'priceCutShare' | 'priceCutShareYoY'

/** Whether a figure rests on few homes (engine/analytics.py listing_figures `thin`). */
export const isThin = (l: Listings, f: ThinFigure) => !!l.thin?.includes(f)

/** A note with the small-sample words after it where the figure rests on few homes: "Up 67% in a year (small sample)". */
export const withCaveat = (note: string | null, thin: boolean): string | null =>
  note == null ? null : thin ? `${note} (small sample)` : note

/** Whether the card has anything to show. */
export const hasListingFigures = (l: Listings | null | undefined): l is Listings =>
  !!l && (l.active != null || l.newListings != null || l.priceCutShare != null)
