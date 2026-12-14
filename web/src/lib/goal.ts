// The goals (profiles) and weights behind every weighted area rank: Find areas ranks with them, and New listings shows
// each home's area fifth from the same goal and weights, so a fifth means the same on both pages. The ranking itself is
// lib/grades.ts rankPool; this file holds the measures, the goal presets, the pool Find areas ranks, and the visitor's
// saved choice (this browser only, no personal data).
import type { Area, City } from './data'
import type { Periods } from './period'
import { activityPercentiles, gradedYield, noIncidentData, percentiles, PROPERTY_DEF, rankPool, shrunkGrowth, weightLink } from './grades'
import { FIFTH_WORDS } from './grades'
import type { Fifth, RankResult } from './grades'
import { yieldOn } from './rent'

// The 1-year change is a weightable data point, off (0) in every goal: much of an area's one-year change in median is
// the luck of which homes sold (tools/area_stress.py), so it is shrunk toward the middle by its engine weight
// (change1yWeight) as the 5-year change is.
// Property incidents are weightable and part of every goal, offered where the city publishes them (elsewhere their
// weight counts as 0). Below their floor an area still ranks on the engine's shrunk rate; one with no rate counts at 50.
// An old ?w= link that matches no goal opens as Custom with its own weights.
export type Factor = 'yield' | 'growth5' | 'growth1' | 'price' | 'activity' | 'crime' | 'property'
export type Weights = Record<Factor, number>
export interface FactorDef { id: Factor; label: string; short: string; hint: string }
export interface Preset { id: string; label: string; w: Weights }

export const FACTORS: FactorDef[] = [
  { id: 'yield', label: 'Rental yield', short: 'Yield', hint: 'A year of ZIP-wide rent divided by the typical sale price' },
  { id: 'growth5', label: '5-yr growth', short: '5-yr growth', hint: 'Change in the median sale price over five years' },
  { id: 'growth1', label: '1-yr growth', short: '1-yr growth', hint: 'Change in the median sale price over one year' },
  { id: 'price', label: 'Lower price', short: 'Price', hint: 'Lower median sale prices score higher' },
  { id: 'activity', label: 'Active market', short: 'Sold', hint: 'Homes sold in the last 12 months (3 parts) and homes listed now (1 part)' },
  { id: 'crime', label: 'Fewer violent incidents', short: 'Violent', hint: 'Police-recorded, per 1,000 residents; fewer scores higher' },
  { id: 'property', label: 'Fewer property incidents', short: 'Property', hint: PROPERTY_DEF },
]
export const IDS: Factor[] = FACTORS.map((f) => f.id)
export const PRESETS: Preset[] = [
  { id: 'rental', label: 'Rental income', w: { yield: 5, growth5: 1, growth1: 0, price: 1, activity: 2, crime: 1, property: 1 } },
  { id: 'hold', label: 'Buy and hold', w: { yield: 1, growth5: 4, growth1: 0, price: 0, activity: 2, crime: 1, property: 1 } },
  { id: 'home', label: 'Homebuyer', w: { yield: 0, growth5: 2, growth1: 0, price: 2, activity: 1, crime: 3, property: 2 } },
  { id: 'balanced', label: 'Balanced', w: { yield: 2, growth5: 2, growth1: 0, price: 2, activity: 2, crime: 2, property: 1 } },
]
// Where no incident weight is offered (Alameda County's all-areas view), the lead factor of Rental income and Buy and
// hold would take 56% and 57% of the weight; one point less keeps it near its share with incidents (45%, 44%): 43%, 50%.
export const PRESETS_NO_INC: Preset[] = PRESETS.map((p) => (p.id === 'rental' ? { ...p, w: { ...p.w, yield: 3 } }
  : p.id === 'hold' ? { ...p, w: { ...p.w, growth5: 3 } } : p))
/** Find areas' default "Min sales / yr": the pool New listings ranks in, so its fifths match Find areas' default view. */
export const MIN_SALES = 30

export const sameWeights = (a: Weights, b: Weights) => IDS.every((id) => a[id] === b[id])
export const presetFor = (w: Weights, list = PRESETS) => list.find((p) => sameWeights(p.w, w))?.id ?? 'custom'
/** "Homebuyer", or "Custom" for weights that match no goal. */
export const goalLabel = (preset: string, list = PRESETS) => list.find((p) => p.id === preset)?.label ?? 'Custom'

/** The factors as one city's period names them: growth by its years where the data is old (lib/period.ts). */
export const factorsFor = (P: Pick<Periods, 'dated' | 'growth5' | 'growth1' | 'span5' | 'span1' | 'in12'>) => (!P.dated ? FACTORS : FACTORS.map((f) => f.id === 'growth5' ? { ...f, label: P.growth5, short: P.span5, hint: `Change in the median sale price, ${P.span5}` }
  : f.id === 'growth1' ? { ...f, label: P.growth1, short: P.span1, hint: `Change in the median sale price, ${P.span1}` }
  : f.id === 'activity' ? { ...f, hint: `Homes sold ${P.in12} (3 parts) and homes listed now (1 part)` } : f))

/** The raw number behind each factor, oriented so that higher is better. */
export function raw(a: Area, f: Factor): number | null {
  switch (f) {
    case 'yield': return gradedYield(a)          // none where many sales are homes needing work
    case 'growth5': return a.change5y
    case 'growth1': return a.medianYoY
    case 'price': return a.median12 == null ? null : -a.median12
    case 'activity': return a.sales12
    case 'crime': return a.violentRate == null ? null : -a.violentRate
    case 'property': return a.propertyRate == null ? null : -a.propertyRate
  }
}

type ScopeCity = Pick<City, 'countsNotVolume'> & { context: Pick<City['context'], 'propertyRate' | 'violentRate' | 'incidentTowns' | 'yieldOff'> }
export interface Scope { offered: (f: Factor) => boolean; partial: boolean; noInc: boolean; presets: Preset[] }
/** Which factors a city offers, and its goal presets. Incidents and rent yield are offered where the city has them;
 *  elsewhere their weight counts as 0. With partial incident coverage (Alameda County: only some towns publish
 *  incidents), incidents are offered only when the pool is the areas with incident data (`incPool`). Activity is not
 *  offered where counts are sales seen in tax records, not market volume (San Francisco). Where no incident weight is
 *  offered, the presets are rebalanced (PRESETS_NO_INC). */
export function goalScope(city: ScopeCity, areas: Pick<Area, 'yield'>[], incPool = false): Scope {
  const partial = (city.context.incidentTowns?.length ?? 0) > 0
  const hasYield = areas.some((a) => a.yield != null)
  const offered = (f: Factor) => f === 'property' ? city.context.propertyRate != null && (!partial || incPool)
    : f === 'crime' ? city.context.violentRate != null && (!partial || incPool) : f === 'yield' ? yieldOn(city.context) && hasYield
    : f === 'activity' ? !city.countsNotVolume : true
  const noInc = !offered('crime') && !offered('property')
  return { offered, partial, noInc, presets: noInc ? PRESETS_NO_INC : PRESETS }
}
/** The weights that count: a factor the city does not offer weighs 0. */
export const effectiveWeights = (w: Weights, offered: (f: Factor) => boolean) => Object.fromEntries(IDS.map((id) => [id, offered(id) ? w[id] : 0])) as Weights

export interface PoolRow { area: Area; key: string; pctl: Partial<Record<Factor, number>> }
/** Percentile of each area within the pool, per factor (mid-rank, ties share a percentile). The pool is the areas at
 *  or under `max` price with at least `minSales` sales (and, with `incPool`, incident data). */
export function goalPool(areas: Area[], { max = Infinity, minSales = MIN_SALES, incPool = false }: { max?: number; minSales?: number; incPool?: boolean } = {}): PoolRow[] {
  const list = areas.filter((a) => a.median12 != null && a.median12 <= max && a.sales12 >= minSales && !(incPool && noIncidentData(a)))
  const pc = FACTORS.map((f) => f.id === 'activity'
    ? activityPercentiles(list, (a) => a.key, (a) => a.sales12, [(a) => a.listings?.active ?? null, (a) => a.listings?.newListings ?? null])
    : percentiles(list, (a) => a.key, (a) => raw(a, f.id)))
  // the 5-year and 1-year changes are pulled toward the middle by their noise, as in the Areas grades (lib/grades.ts shrunkGrowth)
  const g5i = IDS.indexOf('growth5'), g1i = IDS.indexOf('growth1')
  // incidents (violent and property) enter with the percentile of the engine's rate, already shrunk toward the city
  // rate: below the count floor too (the same principle as the shrunk growth figures)
  for (const a of list) {
    const p5 = pc[g5i].get(a.key), p1 = pc[g1i].get(a.key)
    if (p5 != null) pc[g5i].set(a.key, shrunkGrowth(p5, a.change5yWeight))
    if (p1 != null) pc[g1i].set(a.key, shrunkGrowth(p1, a.change1yWeight))
  }
  return list.map((a) => ({ area: a, key: a.key, pctl: Object.fromEntries(IDS.flatMap((id, i) => (pc[i].has(a.key) ? [[id, pc[i].get(a.key)]] : []))) as Partial<Record<Factor, number>> }))
}
/** Score, rank and place in fifths the pool for the weights that count (lib/grades.ts rankPool). */
export const goalRank = (pool: PoolRow[], ew: Weights, must: Factor[] = []): RankResult<Factor> => rankPool(pool, IDS, ew, must)

/** The ranking New listings shows: as Find areas ranks by default (every area with MIN_SALES sales or more, no price
 *  limit, no must-haves, all areas where incident coverage is partial). Areas outside that pool have no fifth. */
const defaultRank = (city: ScopeCity, areas: Area[], w: Weights) =>
  goalRank(goalPool(areas), effectiveWeights(w, goalScope(city, areas).offered)).ranked
/** Each area's fifth for a goal, in Find areas' default view. */
export function goalFifths(city: ScopeCity, areas: Area[], w: Weights): Map<string, Fifth> {
  return new Map(defaultRank(city, areas, w).map((r) => [r.key, r.fifth]))
}
/** How many areas that ranking holds (the N of "top fifth of N"). */
export const goalPoolSize = (city: ScopeCity, areas: Area[], w: Weights): number => defaultRank(city, areas, w).length
/** A fifth's hover text, naming the pool and the goal it is for: "Upper fifth of 102 Philadelphia areas for Homebuyer: …". */
export function goalFifthTip(f: Fifth, n: number, goal: string, cityName: string): string {
  const words = FIFTH_WORDS[f]
  return `${words[0].toUpperCase()}${words.slice(1)} of ${n} ${cityName} areas for ${goal === 'Custom' ? 'your custom weights' : goal}: this area's rank on the measures weighted for that goal. The rank is not a rating of the area.`
}

// ---- the visitor's choice, kept in this browser (never required: a private window just forgets) ----

/** Order of the weights in a ?w= link: the six-number order of the older links (1-year weight second), then property
 *  incidents seventh. A six-number link reads that weight as 0; a five-number link (no 1-year weight) reads
 *  both as 0. */
export const LINK_ORDER: Factor[] = ['yield', 'growth1', 'growth5', 'price', 'activity', 'crime', 'property']
export function parseWeights(text: string): Weights | null {
  const nums = weightLink(text)
  return nums ? Object.fromEntries(LINK_ORDER.map((id, i) => [id, nums[i]])) as Weights : null
}
export interface Goal { preset: string; w: Weights }
export const GOAL_KEY = 'realist-goal'
type Store = Pick<Storage, 'getItem' | 'setItem'>
const store = (): Store | null => { try { return globalThis.localStorage ?? null } catch { return null } }
/** The saved goal, or null when none is saved or it does not read as one (any weight outside 0–5, or all 0). */
export function readGoal(s: Store | null = store()): Goal | null {
  try {
    const v = JSON.parse(s?.getItem(GOAL_KEY) ?? 'null') as Partial<Goal> | null
    if (!v || typeof v.preset !== 'string' || !v.w) return null
    const w = Object.fromEntries(IDS.map((id) => [id, (v.w as Record<string, unknown>)[id]])) as Weights
    if (!IDS.every((id) => Number.isInteger(w[id]) && w[id] >= 0 && w[id] <= 5) || !IDS.some((id) => w[id] > 0)) return null
    // a saved goal id whose weights match neither preset list reads as Custom
    const preset = PRESETS.some((p) => p.id === v.preset && (sameWeights(p.w, w) || sameWeights(PRESETS_NO_INC.find((q) => q.id === p.id)!.w, w))) ? v.preset : 'custom'
    return { preset, w }
  } catch { return null }
}
export function writeGoal(g: Goal, s: Store | null = store()) {
  try { s?.setItem(GOAL_KEY, JSON.stringify({ preset: g.preset, w: g.w })) } catch { /* storage unavailable */ }
}
/** The goal a page opens on: a ?w= link's weights, else the saved goal, else the first preset. A saved goal's weights
 *  follow the page's preset list (a goal chosen where incidents are not offered is the same goal elsewhere). */
export function startGoal(presets: Preset[], seed: Weights | null, saved: Goal | null): Goal {
  if (seed) return { preset: presetFor(seed, presets), w: seed }
  if (saved) {
    const p = presets.find((x) => x.id === saved.preset)
    return p ? { preset: p.id, w: p.w } : saved
  }
  return { preset: presets[0].id, w: presets[0].w }
}
