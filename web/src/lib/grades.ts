// Grading and ranking maths shared by Find areas and Areas.
// Kept free of runtime imports from other app files so `node src/lib/grades.test.mjs` can load it directly.
import { useMemo } from 'react'
import type { Theme } from './hooks'

export type Grade = 'A' | 'B' | 'C' | 'D' | 'E'
export type Tier = 'S' | 'A' | 'B' | 'C' | 'D'
export const TIERS: Tier[] = ['S', 'A', 'B', 'C', 'D']

/** Position on the --seq ramp (5 = strongest) for each tier and grade. */
export const TIER_SEQ: Record<Tier, number> = { S: 5, A: 4, B: 3, C: 2, D: 1 }
export const GRADE_SEQ: Record<Grade, number> = { A: 5, B: 4, C: 3, D: 2, E: 1 }

/** Percentile below which a factor counts as weak (grade D or E). Used by "must" floors and the S-tier guard. */
export const WEAK_BELOW = 40

/**
 * Percentile (0–100, exclusive) of each item within the list, from a value oriented so that higher is better.
 * Mid-rank method: tied values share their average rank, and percentile = (averageRank − 0.5) / n × 100,
 * so ties get the same percentile and nothing sits exactly at 0 or 100. Items with no value get none.
 * Rounded to one decimal.
 */
export function percentiles<T>(items: T[], key: (t: T) => string, value: (t: T) => number | null): Map<string, number> {
  const vals = items.map((t) => ({ k: key(t), v: value(t) })).filter((x): x is { k: string; v: number } => x.v != null && Number.isFinite(x.v)).sort((x, y) => x.v - y.v)
  const n = vals.length
  const out = new Map<string, number>()
  for (let i = 0; i < n;) {
    let j = i
    while (j + 1 < n && vals[j + 1].v === vals[i].v) j++
    const avgRank = (i + 1 + j + 1) / 2          // 1-based ranks i+1 … j+1
    const p = Math.round(((avgRank - 0.5) / n) * 1000) / 10
    for (let k = i; k <= j; k++) out.set(vals[k].k, p)
    i = j + 1
  }
  return out
}

/** Share of the "Active market" factor that comes from current listings; recorded sales carry the rest. */
export const LISTED_SHARE = 0.25

/**
 * "Active market" percentile: recorded sales dominate (3/4); current listings (homes for sale now,
 * newly listed) add a minor part (1/4, the average of whichever of their percentiles exist). An item
 * with no listing figures is ranked on sales alone. The blend is ranked again so grades keep their
 * meaning (A = top fifth). Sold and listed counts are never added together.
 */
export function activityPercentiles<T>(items: T[], key: (t: T) => string, sold: (t: T) => number | null, listed: ((t: T) => number | null)[]): Map<string, number> {
  const ps = percentiles(items, key, sold)
  const ls = listed.map((f) => percentiles(items, key, f))
  return percentiles(items, key, (t) => {
    const k = key(t), p = ps.get(k)
    if (p == null) return null
    const extra = ls.map((m) => m.get(k)).filter((x): x is number => x != null)
    return extra.length ? (1 - LISTED_SHARE) * p + LISTED_SHARE * (extra.reduce((a, b) => a + b, 0) / extra.length) : p
  })
}

/** Letter grade from a percentile: A top fifth, E bottom fifth. */
export const gradeOf = (p: number | null | undefined): Grade | null =>
  p == null ? null : p >= 80 ? 'A' : p >= 60 ? 'B' : p >= 40 ? 'C' : p >= 20 ? 'D' : 'E'

/**
 * Tier from a 0-based rank among n ranked items: S top 10%, A next 20%, B next 30%, C next 25%, D the rest.
 * S is never empty when there is at least one item.
 */
export function tierOf(rank: number, n: number): Tier {
  const ends = [0.1, 0.3, 0.6, 0.85].map((q) => Math.round(n * q))
  ends[0] = Math.max(ends[0], Math.min(1, n))
  for (let i = 1; i < ends.length; i++) ends[i] = Math.max(ends[i], ends[i - 1])
  const t = ends.findIndex((e) => rank < e)
  return TIERS[t < 0 ? 4 : t]
}

/**
 * Tiers for scores already sorted best first. Items with exactly the same score share the tier of
 * the first of them, so a tie that straddles a boundary goes to the higher tier.
 */
export function tiersForSorted(scores: number[]): Tier[] {
  const out: Tier[] = []
  let first = 0
  scores.forEach((s, i) => {
    if (i === 0 || s !== scores[i - 1]) first = i
    out.push(tierOf(first, scores.length))
  })
  return out
}

/**
 * Weighted geometric mean of percentiles: exp(Σ wᵢ·ln pᵢ / Σ wᵢ).
 * Unlike an arithmetic mean it is only partly compensatory: a weak percentile on a heavily weighted
 * factor pulls the result down more than a strong one elsewhere can lift it.
 */
export function geoMean(parts: { p: number; w: number }[]): number {
  let num = 0, den = 0
  for (const { p, w } of parts) {
    if (!w) continue
    num += w * Math.log(Math.max(p, 0.1))
    den += w
  }
  return den ? Math.exp(num / den) : 0
}

/** Even-weight blend used for the Areas page tier: geometric mean of the available percentiles. */
export const blendOf = (pcts: number[]): number => geoMean(pcts.map((p) => ({ p, w: 1 })))

// ---- what tiers, grades and the figures behind them say, in plain words (shared by Areas, Find areas, Market) ----

// ---- the Areas page tier, shared so a listing never shows a different tier from the Areas page ----

/** The figures an area needs for its tier (a subset of lib/data.ts Area). */
export interface TierArea extends YieldIn {
  key: string; change5y: number | null; change5yWeight?: number | null
  medianYoY?: number | null; change1yWeight?: number | null
  sales12: number; violentRate: number | null; violentCount?: number | null; violentExpected?: number | null
  propertyRate?: number | null; propertyCount?: number | null; propertyMin?: number | null; propertyExpected?: number | null
  listings?: { active?: number | null; newListings?: number | null } | null
}
/** Measures that get a grade, oriented so that A is the higher figure (fewer incidents grade higher).
 *  Property incidents per resident are graded in every city as the owner chose (analysis/property-v2, addendum 2):
 *  they are counted where they happen, so busy shopping and business districts read high. The 1-year change and
 *  property incidents are graded and weightable in Find areas, never part of the tier. */
export type Graded = 'change5y' | 'change1y' | 'sales12' | 'yield' | 'violentRate' | 'propertyRate'
export const GRADED: { id: Graded; label: string; value: (a: TierArea) => number | null }[] = [
  { id: 'change5y', label: '5-yr change', value: (a) => a.change5y },
  { id: 'change1y', label: '1-yr change', value: (a) => a.medianYoY ?? null },
  { id: 'sales12', label: 'Homes sold', value: (a) => a.sales12 },
  { id: 'yield', label: 'Gross yield', value: (a) => gradedYield(a) },
  { id: 'violentRate', label: 'Violent incidents (fewer is higher)', value: (a) => (a.violentRate == null ? null : -a.violentRate) },
  { id: 'propertyRate', label: 'Property incidents (fewer is higher)', value: (a) => (a.propertyRate == null ? null : -a.propertyRate) },
]
/** The measures the Areas tier blends. Incidents are shown beside the tier, never in it (context audit, 2026-11-26:
 *  with incidents in, they decided most of the tier's spread while saying little about prices). */
export const TIER_IDS: Graded[] = ['change5y', 'sales12', 'yield']
/** Floor for a filled (solid) violent grade, in incidents a year; below it the grade is drawn hollow (rough). */
export const VIOLENT_MIN = 50
export const TOO_FEW_TO_GRADE = 'too few to grade'
/** An incident grade is solid where the area's own count OR its expected count reaches the floor: max(own, expected)
 *  ≥ floor. Expected = the incidents it would have at the city's rate (engine violentExpected / propertyExpected =
 *  residents × the rate across rated areas, the rate its own is pulled toward), i.e. its size. So a large area with a
 *  genuinely low count is solid, a small area with many incidents is solid, and only a small area with few incidents
 *  is rough. Data with no expected count (older builds) falls back to the own count alone. Display only: grades, tiers
 *  and Find areas use the shrunk rate. */
export const violentGraded = (a: { violentCount?: number | null; violentExpected?: number | null }) =>
  Math.max(a.violentCount ?? 0, a.violentExpected ?? 0) >= VIOLENT_MIN
/** The same for property incidents, against the city's floor (engine analytics.PROPERTY_FLOOR, published on each area
 *  as propertyMin; guard check 6). No floor published: not solid. */
export const propertyGraded = (a: { propertyCount?: number | null; propertyExpected?: number | null; propertyMin?: number | null }) =>
  a.propertyMin != null && Math.max(a.propertyCount ?? 0, a.propertyExpected ?? 0) >= a.propertyMin
/** What each graded measure is ranked on, in the grade popover's words. */
export const GRADE_ON: Record<Graded, string> = {
  change5y: '5-yr growth', change1y: '1-yr growth', sales12: 'homes sold', yield: 'rent yield',
  violentRate: 'violent incidents (fewer ranks higher)', propertyRate: 'property incidents (fewer ranks higher)',
}
/** Where a letter sits among the city's areas: the grade bands are fifths of the percentile. */
/** A letter grade's popover, one short line: "Top 40% of Philadelphia areas for 5-yr growth". */
export const gradeTip = (g: string, id: Graded, cityName: string) => `${BAND_CAP[g] ?? ''} of ${cityName} areas for ${GRADE_ON[id]}`
const BAND_CAP: Record<string, string> = { A: 'Top 20%', B: 'Top 40%', C: 'Middle 20%', D: 'Bottom 40%', E: 'Bottom 20%' }
/** Shown in a grade's place where the figure is too thin to grade (a change below GROWTH_SURE): the figure is shown,
 *  its grade is not. */
export const NA = 'N/A'
export interface Standing { pctl: Partial<Record<Graded, number>>; blend: number | null; tier: Tier | null; missing: Graded[] }

/** A 5-year (or 1-year) change's percentile pulled toward the city middle by how much of it is likely real (engine
 *  change5yWeight / change1yWeight, w = real spread² ÷ (real spread² + the area's noise²)): 50 + w × (p − 50). A thin
 *  area's lucky or unlucky median can neither make nor break its tier or Find areas score. Data with no weight is taken
 *  at face value (w = 1). */
export const shrunkGrowth = (p: number, w: number | null | undefined): number => Math.round((50 + (w ?? 1) * (p - 50)) * 10) / 10
/** Weight from which a 5-year or 1-year change shows its grade; below it N/A is shown in the grade's place. About three-quarters
 *  of its distance from the city middle is real there (check-rules review, 2026-11-28: "three-quarters of the
 *  spread is real at about 100–175 sales"), rounded down to 0.7. Display only, never tuned to particular areas: the
 *  tier uses the weight itself. */
export const GROWTH_SURE = 0.7
export const growthSure = (a: { change5y: number | null; change5yWeight?: number | null }) =>
  a.change5y != null && (a.change5yWeight ?? 1) >= GROWTH_SURE
export const growth1Sure = (a: { medianYoY?: number | null; change1yWeight?: number | null }) =>
  a.medianYoY != null && (a.change1yWeight ?? 1) >= GROWTH_SURE
/** Whether a measure's grade is shown solid (otherwise hollow / N/A): the changes from GROWTH_SURE, incidents unless the
 *  area is small and had few (violentGraded, propertyGraded). */
export function gradeShown(a: TierArea, id: Graded): boolean {
  if (id === 'change5y') return growthSure(a)
  if (id === 'change1y') return growth1Sure(a)
  if (id === 'violentRate') return violentGraded(a)
  if (id === 'propertyRate') return propertyGraded(a)
  return true
}
/** The reason a grade is N/A, with the count behind it (the N/A box's hover text and the detail's tap line); null when
 *  graded.
 *  `cityFlat`: the city's areas differ in that change no more than chance (engine spread at its floor). */
export function whyNA(a: TierArea & { change1ySales?: number | null; change5ySales?: number | null }, id: Graded, cityFlat = false): string | null {
  if (gradeShown(a, id)) return null
  const n = (v: number | null | undefined) => (v ?? 0).toLocaleString('en-US')
  if (id === 'violentRate' || id === 'propertyRate') {
    if ((id === 'violentRate' ? a.violentRate : a.propertyRate) == null) return null
    return `Small area, ${incidentRest(a, id)}`
  }
  if (id === 'change1y' && cityFlat) return 'Areas differ by no more than chance in a year'
  const sales = id === 'change1y' ? a.change1ySales : a.change5ySales
  return sales == null ? null : `Only ${n(sales)} sales, too few to grade`
}
/** A grade is drawn hollow (outlined in its colour, same slot) where it rests on few sales, or a small area with few incidents: the
 *  figure is still graded, from the value already pulled toward the city middle (shrunkGrowth for the changes; the
 *  engine's rates are shrunk toward the city rate), so a thin figure lands near the middle grade. Filled from
 *  GROWTH_SURE / incidents unless the area is small and had few (gradeShown). Display only: the tier and Find areas
 *  use the same values. */
export const gradeHollow = (a: TierArea, id: Graded) => !gradeShown(a, id)
/** What a rough incident grade rests on, after "small area": "only 4 incidents" (rough only where the count is under
 *  the floor too). */
const incidentRest = (a: TierArea, id: 'violentRate' | 'propertyRate') =>
  `only ${incidentsWord((id === 'violentRate' ? a.violentCount : a.propertyCount) ?? 0)}`
/** What a hollow growth grade rests on: "36 sales". */
function thinCount(a: TierArea & { change1ySales?: number | null; change5ySales?: number | null }, id: Graded): string | null {
  const c = id === 'change1y' ? a.change1ySales : id === 'change5y' ? a.change5ySales : null
  if (c == null) return null
  return `${c.toLocaleString('en-US')} ${c === 1 ? 'sale' : 'sales'}`
}
/** Every city's areas differing by no more than chance in a year (a flat 1-year spread). */
export const FLAT_LINE = 'Rough grade: areas here barely differ in one year'
/** Why a grade is hollow, in one shared phrase: "Rough grade: only 36 sales", "Rough grade: small area, only 4 incidents". */
export function hollowWhy(a: TierArea & { change1ySales?: number | null; change5ySales?: number | null }, id: Graded, cityFlat = false): string {
  if (cityFlat && id === 'change1y') return FLAT_LINE
  // plenty of sales but still rough: the reason is the spread of prices or the short period, not the count
  const sales = id === 'change1y' ? a.change1ySales : id === 'change5y' ? a.change5ySales : null
  if (sales != null && sales >= 100) return id === 'change1y' ? 'Rough grade: one year is too short to be sure' : 'Rough grade: sale prices here vary widely'
  if (id === 'violentRate' || id === 'propertyRate') return `Rough grade: small area, ${incidentRest(a, id)}`
  const n = thinCount(a, id)
  return n ? `Rough grade: only ${n}` : 'Rough grade: few to go on'
}
/** A hollow grade's popover, one short line: "Rough grade: only 36 sales". */
export const hollowTip = (a: TierArea & { change1ySales?: number | null; change5ySales?: number | null }, id: Graded, g: Grade, cityFlat = false) =>
  (void g, hollowWhy(a, id, cityFlat))
/** A hollow grade's tap line (area detail): "Rough grade: only 36 sales. Could be +35% to +64%." */
export const hollowLine = (a: TierArea & { change1ySales?: number | null; change5ySales?: number | null }, id: Graded, range?: string | null, cityFlat = false) =>
  `${hollowWhy(a, id, cityFlat)}.${range ? ` Could be ${range}.` : ''}`
/** Real spread at or below this (log sd; engine stats.SPREAD_FLOOR is 0.01²) means the city's areas differ no more
 *  than chance in that change: every weight is near 0 and every grade N/A. */
export const SPREAD_FLOOR_SD = 0.0101

/** Each area's percentile on every graded measure within the city, the even-weight blend of the tier's measures and
 *  the tier. The 5-year change's percentile is shrunk toward 50 by its weight (shrunkGrowth). "Homes sold" in the
 *  blend is the Active market percentile (mostly sales, a minor part from current listings). An area missing more
 *  than half the tier's measures gets no tier. A measure with no figure at all (a flagged yield; under 10 sales five
 *  years back) counts as the city middle (50), as in Find areas, and keeps the area out of S: it is never ranked as
 *  if the missing figure matched its others. */
export function areaStandings(areas: TierArea[]): Map<string, Standing> {
  const out = new Map<string, Standing>()
  const byKey = new Map(areas.map((a) => [a.key, a]))
  for (const a of areas) out.set(a.key, { pctl: {}, blend: null, tier: null, missing: [] })
  for (const g of GRADED) percentiles(areas, (a) => a.key, g.value).forEach((p, k) => {
    out.get(k)!.pctl[g.id] = g.id === 'change5y' ? shrunkGrowth(p, byKey.get(k)!.change5yWeight)
      : g.id === 'change1y' ? shrunkGrowth(p, byKey.get(k)!.change1yWeight) : p
  })
  const active = activityPercentiles(areas, (a) => a.key, (a) => a.sales12, [(a) => a.listings?.active ?? null, (a) => a.listings?.newListings ?? null])
  const blended: Standing[] = []
  out.forEach((s, key) => {
    const ps = TIER_IDS.filter((id) => s.pctl[id] != null).map((id) => (id === 'sales12' ? active.get(key) ?? s.pctl[id]! : s.pctl[id]!))
    if (ps.length * 2 < TIER_IDS.length) return
    s.missing = TIER_IDS.filter((id) => s.pctl[id] == null)
    s.blend = blendOf([...ps, ...s.missing.map(() => 50)])
    blended.push(s)
  })
  blended.sort((x, y) => (y.blend as number) - (x.blend as number)).forEach((s, i) => {
    const t = tierOf(i, blended.length)
    s.tier = t === 'S' && s.missing.length ? 'A' : t     // as in Find areas, S is not backfilled
  })
  return out
}

/** What goes into the Areas page tier. */
export const TIER_PARTS = 'Tier (S to D) blends three figures with equal weight: 5-year price change, homes sold, rent yield. A price change on few sales counts for less. Incidents are shown beside it, not in it.'
/** Every tier and grade: a description of today, not a prediction. */
export const NOT_FORECAST = 'Not a forecast'
/** The blind back-test in one line: tiers built with sales up to Dec 2023 and Dec 2024 only, then the next 12 months'
 *  change in each area's median against the city, all three cities (tools/area_stress.py cut-offs, re-run on
 *  2026-11-26 for the three-part tier): S and A areas rose faster than C and D areas in 54% of pairings (38–67% across
 *  cities and years; the five-part tier with incidents: 49%). */
export const BACKTEST_LINE = 'Tested on 2024 and 2025 prices, S and A areas rose faster than C and D areas about half the time: a coin flip.'
// ---- buyer competition: a neutral attribute (engine analytics.attention_levels), never graded, weighted or tiered ----
export const BUYER_LABEL = 'Buyer competition'
export const BUYER_TIP = 'Views per listing here vs the rest of the city'
const BUYER_WORD: Record<string, string> = { high: 'High', typical: 'Typical', low: 'Low' }
/** High / Typical / Low, or null where the area has no figure. */
/** "1.8×": views per listing as a multiple of the US figure. */
export const buyerTimes = (v: number | null | undefined) => (v == null ? null : `${v.toFixed(1)}×`)
/** "#12 of 131": the area's place in the city by views per listing, most viewed first. */
export const buyerAbove = (a: { buyerRank?: number | null }, cx: { buyerRanked?: number }) =>
  a.buyerRank == null || !cx.buyerRanked ? null : `#${a.buyerRank} of ${cx.buyerRanked}`
/** The click detail behind High / Typical / Low, in plain words: views against the city's typical area, and the area's place. */
export const buyerMore = (a: { buyerViews?: number | null; buyerRank?: number | null }, cx: { buyerViews?: number | null; buyerRanked?: number }) => {
  if (a.buyerViews == null) return undefined
  const d = cx.buyerViews ? Math.round((a.buyerViews / cx.buyerViews - 1) * 100) : null
  const views = d == null ? null : Math.abs(d) < 5 ? 'Homes for sale here get about as many online views as the typical area'
    : `Homes for sale here get ${Math.abs(d)}% ${d > 0 ? 'more' : 'fewer'} online views than the typical area`
  return [views, a.buyerRank != null && cx.buyerRanked ? '#1 is the most viewed area' : null].filter(Boolean).join('\n')
}
export const buyerLevel = (a: { buyerCompetition?: string | null }) => (a.buyerCompetition ? BUYER_WORD[a.buyerCompetition] ?? null : null)

/** The tier's hover text, wherever a tier is shown. */
export const TIER_TIP = 'Tier S–D: this area against the rest of the city'

// ---- reported incidents, in plain words (Areas, Crime, Find areas, listing panel) ----

/** What the incident figures are. */
export const INCIDENT_NOTE = 'Police-recorded, per 1,000 residents'
/** In an incident figure's place where the area's town publishes no open incident data (area.incidentData === false). */
export const NO_OPEN_DATA = 'No open data'
export const noIncidentData = (a: { incidentData?: false } | null | undefined) => a?.incidentData === false
/** "No open incident data: Alameda, Fremont, …" for a city with partial coverage (context.incidentNone); null elsewhere. */
export const incidentNoneLine = (cx: { incidentNone?: string[] }) =>
  cx.incidentNone?.length ? `No open incident data: ${cx.incidentNone.join(', ')}` : null
/** Why property incidents are shown as a count. */
export const THEFT_NOTE = 'Counted where they happen'
/** The definition of the property rate, the same in every city (the header's popover, hints, tooltips). */
export const PROPERTY_DEF = 'Police-recorded property incidents per 1,000 residents'
/** The short column label, the same in every city. */
export const propertyHead = (k = '1k') => `Property / ${k}`
/** "1 incident", "74 incidents". */
export const incidentsWord = (n: number | null | undefined, fmt: (n: number) => string = (x) => x.toLocaleString('en-US')) =>
  n == null ? '' : `${fmt(n)} ${n === 1 ? 'incident' : 'incidents'}`
/** When a 1-year change in incidents is shown (engine stats.swing_trend). */
export const INCIDENT_CHANGE_NOTE = 'The change is muted when it differs from the city’s by no more than areas usually swing in a year.'
type IncChange = { crimeTrend?: string | null; crimeChange?: number | null }
/** "+6.2%" / "−3.2%": the change in incidents on the year before, one decimal; null where too few to tell. */
export const incidentChange = (t: IncChange): string | null =>
  t.crimeChange == null ? null : `${t.crimeChange > 0 ? '+' : t.crimeChange < 0 ? '−' : ''}${Math.abs(t.crimeChange).toFixed(1)}%`
/** Shown muted (and its bar neutral): within the usual year-to-year swing (engine stats.swing_trend 'flat'). */
export const incidentMuted = (t: IncChange) => t.crimeTrend === 'flat'

/** The one line shown on hover and tap where a figure (not a grade) is N/A for being too thin to work out, with the
 *  real count. Grades use whyNA; both live here so the box, the tooltip and the tap line always agree. */
export type Thin = 'change1y' | 'change5y' | 'rate' | 'violent' | 'property' | 'crime'
export function whyThin(a: { change1ySales?: number | null; change5ySales?: number | null; residents?: number | null; crimeChangeFewest?: number | null
  violentCount?: number | null; propertyCount?: number | null }, what: Thin): string | null {
  const n = (v: number | null | undefined) => (v == null ? null : v.toLocaleString('en-US'))
  if ((what === 'violent' || what === 'property') && (what === 'violent' ? a.violentCount : a.propertyCount) === 0)
    return '0 incidents in 12 months, too few for a rate'
  const c = what === 'change1y' ? n(a.change1ySales) : what === 'change5y' ? n(a.change5ySales) : what === 'crime' ? n(a.crimeChangeFewest) : n(a.residents)
  if (c == null) return null
  if (what === 'crime') return `Only ${c} ${c === '1' ? 'incident' : 'incidents'}, too few to tell`
  return what === 'change1y' || what === 'change5y' ? `Only ${c} ${c === '1' ? 'sale' : 'sales'}, too few to tell` : `Only ${c} residents, too few for a rate`
}

// ---- why an area's 1-year price change moved (engine/price_why.py) ----

export type PriceWhy = 'few' | 'mix' | 'similar'
/** One plain sentence for the 1-year change; null when no change is published. */
export function priceWhy(why: PriceWhy | null | undefined, change: number | null | undefined): string | null {
  if (why == null || change == null) return null
  if (why === 'few') return 'Too few sales to tell'
  if (why === 'mix') return 'Mostly different homes selling'
  return `Similar homes, ${change >= 0 ? 'higher' : 'lower'} price`
}
/** The change is shown muted unless similar homes really sold for more or less. */
export const priceWhyMuted = (why: PriceWhy | null | undefined) => why === 'few' || why === 'mix'

type Change = { medianYoY: number | null; medianYoYLow?: number | null; medianYoYHigh?: number | null }
/** Whether a 1-year change is clear: its likely range lies wholly above or below zero. */
export function changeClear(a: Change): 'up' | 'down' | 'unclear' | null {
  if (a.medianYoY == null) return null
  if (a.medianYoYLow == null || a.medianYoYHigh == null) return 'unclear'
  return a.medianYoYLow > 0 ? 'up' : a.medianYoYHigh < 0 ? 'down' : 'unclear'
}
const sgn = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(0)}%`
/** "−33% to −13%": where a 5-year change likely lies, 8 times in 10; null without a range. */
export const change5Range = (a: { change5yLow?: number | null; change5yHigh?: number | null }): string | null =>
  a.change5yLow != null && a.change5yHigh != null ? `${sgn(a.change5yLow)} to ${sgn(a.change5yHigh)}` : null
/** "Likely −8% to +12%. Too few sales to tell." */
export function CHANGE_RANGE(a: Change): string {
  if (a.medianYoY == null) return ''
  const range = a.medianYoYLow != null && a.medianYoYHigh != null ? `Likely ${sgn(a.medianYoYLow)} to ${sgn(a.medianYoYHigh)}.` : ''
  return `${range}${changeClear(a) === 'unclear' ? `${range ? ' ' : ''}Too few sales to tell.` : ''}`
}

type YieldIn = { yield: number | null; under50kShare?: number | null; apartmentShare?: number | null; rentBasis?: string | null }
/** Share of sales under $50k above which a yield is flagged and left out of grades and tiers. */
export const CHEAP_SHARE = 20
export const CHEAP_NOTE = 'Many very cheap sales'
export const FEES_NOTE = 'Not adjusted for co-op/HOA fees'
/** The yield used for grades and tiers: none where many sales are under $50k. */
export const gradedYield = (a: YieldIn): number | null => ((a.under50kShare ?? 0) > CHEAP_SHARE ? null : a.yield)
/** What the yield is, in one line, by where its rent comes from. */
export const yieldWhat = (a: YieldIn): string => (a.rentBasis === 'blend'
  ? 'Yield: a year of rent (the ZIP code’s asking rent and what tenants say they pay, averaged) divided by the typical price of sales over $50k.'
  : 'Yield: a year of the ZIP code’s asking rent for new leases divided by the typical price of sales over $50k.') +
  ' The rent is for the typical rented home, not necessarily one like those sold.'
/** The flags that go with a yield: homes needing work, condo and co-op fees. */
export function yieldNotes(a: YieldIn): string[] {
  const out: string[] = []
  if ((a.under50kShare ?? 0) > CHEAP_SHARE) out.push(CHEAP_NOTE)
  if ((a.apartmentShare ?? 0) > 50) out.push(FEES_NOTE)
  return out
}

// ---- Find areas ranking ----

/** The numbers of a ?w= weights link, in the current order of `n` weights (1-year weight second, property
 *  incidents seventh). Older links still work: six numbers (before property incidents) read the seventh as 0; five numbers (before
 *  the 1-year weight) read the second and seventh as 0. Null for anything else, or when every weight is 0. */
export function weightLink(text: string, n = 7): number[] | null {
  let nums = text.split(',').map(Number)
  if (n === 7 && nums.length === 5) nums = [nums[0], 0, ...nums.slice(1)]
  if (n === 7 && nums.length === 6) nums = [...nums, 0]
  return nums.length === n && nums.every((x) => Number.isInteger(x) && x >= 0 && x <= 5) && nums.some((x) => x > 0) ? nums : null
}

export interface RankRow<F extends string> { key: string; pctl: Partial<Record<F, number>> }
export interface Ranked<F extends string> {
  key: string; score: number; rank: number; tier: Tier
  incomplete: F[]                       // weighted factors with no data, counted at the city median
  demoted: boolean                      // ranked in the S share but held to A by the guard
}
export interface RankResult<F extends string> {
  ranked: Ranked<F>[]
  hidden: { key: string; reasons: F[] }[]   // removed by "must" floors
}

/**
 * Score and tier a pool of areas.
 * - score: weighted geometric mean of percentiles; missing weighted factors count as the median (50)
 * - areas missing more than 40% of the total weight are left out
 * - `must` factors remove areas below WEAK_BELOW (or with no data) on that factor
 * - tiers by rank share with ties at a boundary going up; an area cannot be S if it is incomplete or
 *   weak on any factor weighted 4 or more (it is shown as A; S is not backfilled)
 */
export function rankPool<F extends string>(rows: RankRow<F>[], factors: F[], w: Record<F, number>, must: Iterable<F> = []): RankResult<F> {
  const musts = [...must]
  const wanted = factors.reduce((t, f) => t + (w[f] || 0), 0)
  const hidden: RankResult<F>['hidden'] = []
  const scored: { key: string; score: number; incomplete: F[]; heavyWeak: boolean }[] = []
  for (const r of rows) {
    const reasons = musts.filter((f) => r.pctl[f] == null || (r.pctl[f] as number) < WEAK_BELOW)
    if (reasons.length) { hidden.push({ key: r.key, reasons }); continue }
    if (!wanted) continue
    const incomplete: F[] = []
    let missingW = 0
    const parts: { p: number; w: number }[] = []
    for (const f of factors) {
      if (!w[f]) continue
      const p = r.pctl[f]
      if (p == null) { incomplete.push(f); missingW += w[f]; parts.push({ p: 50, w: w[f] }) }
      else parts.push({ p, w: w[f] })
    }
    if (missingW > wanted * 0.4) continue      // too little data to rank fairly
    const heavyWeak = factors.some((f) => w[f] >= 4 && r.pctl[f] != null && (r.pctl[f] as number) < WEAK_BELOW)
    scored.push({ key: r.key, score: Math.round(geoMean(parts)), incomplete, heavyWeak })
  }
  scored.sort((a, b) => b.score - a.score || a.key.localeCompare(b.key))
  const tiers = tiersForSorted(scored.map((s) => s.score))
  const ranked = scored.map((s, i): Ranked<F> => {
    const blocked = tiers[i] === 'S' && (s.heavyWeak || s.incomplete.length > 0)
    return { key: s.key, score: s.score, rank: i + 1, tier: blocked ? 'A' : tiers[i], incomplete: s.incomplete, demoted: blocked }
  })
  return { ranked, hidden }
}

/** Small seeded PRNG (mulberry32) so the robustness readout is stable between renders. */
export function prng(seed: number): () => number {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

export interface Robust { top10: number; lo: number; hi: number; runs: number }

/**
 * Cheap sensitivity analysis: re-rank `runs` times with each non-zero weight nudged by −1, 0 or +1
 * (clamped to 0–5, at least one weight kept above 0). Returns, per area, the share of runs in which it
 * made the top 10 and its 5th–95th percentile rank.
 */
export function robustness<F extends string>(rows: RankRow<F>[], factors: F[], w: Record<F, number>, must: Iterable<F> = [], runs = 200, seed = 1234): Map<string, Robust> {
  const rnd = prng(seed)
  const musts = [...must]
  const seen = new Map<string, number[]>()
  for (let r = 0; r < runs; r++) {
    const ww = { ...w }
    for (const f of factors) if (w[f] > 0) ww[f] = Math.min(5, Math.max(0, w[f] + Math.floor(rnd() * 3) - 1))
    if (!factors.some((f) => ww[f] > 0)) { const f = factors.find((x) => w[x] > 0); if (f) ww[f] = 1 }
    rankPool(rows, factors, ww, musts).ranked.forEach((x) => { const a = seen.get(x.key); if (a) a.push(x.rank); else seen.set(x.key, [x.rank]) })
  }
  const out = new Map<string, Robust>()
  seen.forEach((ranks, key) => {
    ranks.sort((a, b) => a - b)
    const q = (p: number) => ranks[Math.min(ranks.length - 1, Math.max(0, Math.round(p * (ranks.length - 1))))]
    out.set(key, { top10: ranks.filter((x) => x <= 10).length / runs, lo: q(0.05), hi: q(0.95), runs })
  })
  return out
}

// ---- colours ----

const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()

/** Pick the more readable ink (page background or text colour) for a fill colour. */
function inkFor(fill: string): string {
  const lum = (c: string) => {
    const m = c.match(/^#([0-9a-f]{6})$/i)
    if (!m) return null
    const v = [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255).map((x) => (x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4))
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2]
  }
  const f = lum(fill), b = lum(cssVar('--bg')), t = lum(cssVar('--text'))
  if (f == null || b == null || t == null) return 'var(--text)'
  const ratio = (x: number, y: number) => (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)
  return ratio(f, b) >= ratio(f, t) ? 'var(--bg)' : 'var(--text)'
}

export type Ramp = Record<number, { bg: string; ink: string }>

/** Fill and ink for each step of the --seq ramp, re-read when the theme changes. */
export function useRamp(theme: Theme): Ramp {
  return useMemo(() => {
    const out: Ramp = {}
    for (let i = 1; i <= 5; i++) { const c = cssVar(`--seq-${i}`); out[i] = { bg: c || `var(--seq-${i})`, ink: inkFor(c) } }
    return out
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [theme])
}

/** Inline style for a tier tile or grade square. Grade E is styled by the `.e` class instead. */
export const tierStyle = (t: Tier, ramp: Ramp) => ({ background: ramp[TIER_SEQ[t]].bg, color: ramp[TIER_SEQ[t]].ink })
export const gradeStyle = (g: Grade, ramp: Ramp) => (g === 'E' ? undefined : { background: ramp[GRADE_SEQ[g]].bg, color: ramp[GRADE_SEQ[g]].ink })
/** A hollow grade (gradeHollow): outlined in the grade's colour, no fill; E keeps its own colour from `.e.hollow`. */
export const hollowStyle = (g: Grade, ramp: Ramp) => (g === 'E' ? undefined : { boxShadow: `inset 0 0 0 1.5px ${ramp[GRADE_SEQ[g]].bg}`, color: 'var(--text-2)' })
