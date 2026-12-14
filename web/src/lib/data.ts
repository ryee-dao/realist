import { useEffect, useState } from 'react'
import { withAreaLabels } from './areaName'

export interface Kpi {
  median: number | null; medianYoY: number | null; ppsf: number | null; ppsf12?: number | null; ppsfYoY: number | null
  sales12: number; salesYoY: number | null; median12: number | null
  median12YoY?: number | null                                   // 12-month median vs the 12 months before (median/medianYoY are 3-month)
}
export interface Source { name: string; publisher: string; url: string; licence?: string }   // licence: "Public domain (PDDL)", "none stated"
/** One police department's incident data (Alameda County: Oakland PD, Berkeley PD). */
export interface CrimeSource { name: string; url: string; licence?: string }
export interface City {
  id: string; name: string; state: string; center: [number, number]; zoom: number; areaNoun: string; notes: string
  sources: Source[]; rows: number; firstSale: string; latestSale: string; through: string; areas: number
  kpi: Kpi; spark: (number | null)[]
  coverage: { zip: number; area: number; coordinates: number; sqft: number }
  context: Context; crimeSource: string | null; crimeLink: string | null   // null: no incident data for the city yet
  /** Several departments behind the incident figures (Alameda County); crimeSource names one where absent. */
  crimeSources?: CrimeSource[]
  hasListings?: boolean                                         // false: no listing reader covers the city yet
  hasPhotoEffects?: boolean                                     // true: <city>/photo-effects.json is published (Philadelphia)
  timeZone?: string                                             // IANA zone for the city's "today" (America/Los_Angeles …)
  /** 'tax roll': every price is inferred from the assessor's roll, not a recorded sale price (San Francisco). */
  priceSource?: 'tax roll'
  /** With priceSource: the caution, in words (engine/cities.py price_note). */
  priceNote?: string
  /** The newest sale year, still filling in (San Francisco: its late sales come with the next roll). */
  provisionalYear?: number
  /** True where counts are sales seen in records, not market volume: no change in them is published. */
  countsNotVolume?: boolean
  /** A short name for the city bar (Alameda County: "Alameda Co."). */
  shortName?: string
  /** Prices are recorded from this day on and estimated from the tax roll (≈) before it (Alameda County); counts are
   *  market volume only from it on. */
  recordedFrom?: string
  /** With recordedFrom: estimated against recorded prices over the months both cover (engine/sources/alameda.py). */
  priceCheck?: PriceCheck
  /** With recordedFrom: the home types whose tax-roll estimates are used before it (absent: all). */
  estimatedTypes?: string[]
  /** Alameda County: the day the county last updated its transfer list; the newest sales are a snapshot of it. */
  listAsOf?: string
  /** San Francisco: homes sold since the newest priced roll, from the newer roll on sf.gov (<city>/newer-roll.json). */
  newerRoll?: { lienYear: number; pending: number; pendingSince: string; datesThrough: string | null; priced: number }
  /** Sales held per sale month, latest 24 months, including months after `through` that are still filling in. */
  byMonth: { month: string; count: number }[]
}
/** What a rent yield divides by: the median of sales of $50k and up, and how much the yield can be trusted (engine/analytics.yield_basis). */
export interface YieldBasis {
  yieldPrice?: number | null
  under50kShare?: number | null                                 // % of sales under $50k: over 20, the yield is flagged and not graded
  apartmentShare?: number | null                                // % condo and co-op sales: over 50, monthly fees are a big unknown
}
export interface Context extends RentPicture, YieldBasis {
  crimeAreas: number; rentAreas: number; residents: number | null; crimeThrough: string | null
  crimeChangeThrough?: string | null                            // the 1-year change: 12 months to this month vs the 12 before
  crimeChange?: number | null                                  // the city's change in incidents on the year before, %, one decimal
  violentTotal?: number | null; propertyTotal?: number | null   // the incidents behind the city's two rates
  crimeAreaTrend?: false                                       // false: no area's 1-year change is marked up or down (shown plain); the city's still is
  crimeChangeNote?: string                                     // what the 1-year change leaves out ("excl. shoplifting"), where it does
  violentRate: number | null; propertyRate: number | null; crimeYoY: number | null
  propertyMin?: number | null                                  // property grade floor: rough only where both the own and the expected count are under it
  violentNote?: string                                         // beside every violent figure where the open file leaves reports out (San Francisco)
  crimeTrend?: 'up' | 'down' | 'flat' | null   // 'flat' = no further from the city's change than areas usually swing (engine stats.swing_trend)
  rent: number | null; rentYoY: number | null; rentMonth: string | null; yield: number | null
  listingAreas?: number
  attentionMonth?: string | null                                // latest month behind buyer competition (3-month average to it)
  buyerViews?: number | null; buyerRanked?: number              // the typical area's views multiple; areas ranked by it
  attentionAreas?: number                                       // areas with a buyer-competition level
  /** Partial incident coverage (Alameda County): the towns with open incident data, and those with none. */
  incidentTowns?: string[]; incidentNone?: string[]; incidentResidents?: number | null
  /** Rent yield switched off for the city. */
  yieldOff?: true
}
/** Rent census: ACS 5-year median gross rent over the catchment's tracts (see engine/rents.py). */
export interface RentPaid {
  value: number; moe: number; renters: number; coverage: number; openShare: number; reliable: boolean
  year: number; period: string                                   // dollars of `year`; survey `period`, e.g. "2020–2024"
  today: number | null                                           // brought to today by the asking-rent change since `year`
  beds: Record<string, number> | null                            // "0" studio … "5" five or more bedrooms
}
/** The rent figures side by side. `rent` (on Area/Context) is the headline; `rentYoY` is the asking-rent change. */
export interface RentPicture {
  rentAsking?: number | null                                     // Zillow asking rent, latest month
  rentPaid?: RentPaid | null
  rentHud?: { year: string | null; beds: Record<string, number>; metroWide?: boolean } | null   // HUD fair market rent: 40th percentile, recent movers; metroWide = one figure for the whole metro (city context only)
  rentBasis?: 'blend' | 'asking' | 'paid' | 'survey' | null
  rentLow?: number | null; rentHigh?: number | null; rentDisagree?: boolean | null
  yieldLow?: number | null; yieldHigh?: number | null
  /** Where prices are old (San Francisco): the yield divides the rent of `yieldYear` (yieldRent) by that year's prices;
   *  `rent` stays today's rent. */
  yieldRent?: number | null; yieldYear?: number | null
}
/** Asking-side figures from Zillow Research by ZIP code (homes and condos). Never mixed with recorded sales. */
export interface Listings {
  month: string; coverage: number                                // % of the area's recent sales in ZIPs with figures
  active: number | null; activeYoY: number | null                // for-sale inventory; for an area, ZIP counts shared out by its sales
  newListings: number | null; newListingsYoY: number | null
  listPrice: number | null; listPriceYoY: number | null          // median list price, sales-weighted across ZIPs
  priceCutShare: number | null; priceCutShareYoY: number | null  // % of listings with a price cut; YoY in percentage points
  newShare?: number | null                                       // newly listed over for sale (0-1), from unrounded counts
  /** Figures resting on few homes, shown but marked a small sample (engine/analytics.py listing_figures). */
  thin?: ('activeYoY' | 'newShare' | 'priceCutShare' | 'priceCutShareYoY')[]
  series?: { months: string[]; active: number[] | null; listPrice: (number | null)[] } | null   // citywide only, latest 13 months
}
export interface Grid {
  city: string; cell: number; crimeThrough: string | null
  columns: { lat: number[]; lon: number[]; violent: number[]; property: number[]; before: number[]; price: (number | null)[]; sales: number[]; area: number[] }   // area = index into areas.json, -1 if none
}
export interface Index { generatedAt: string; cities: City[] }

export interface Series { median: (number | null)[]; p25: (number | null)[]; p75: (number | null)[]; count: number[]; ppsf: (number | null)[] }
export interface Overview {
  city: string; name: string; through: string; latestSale: string; months: string[]; typeOrder: string[]
  types: Record<string, { series: Series; kpi: Kpi; hist: { edges: number[]; counts: number[] } }>
  listings?: Listings | null
}
export interface Area extends RentPicture, YieldBasis {
  key: string; name: string; group: string; lat: number | null; lon: number | null
  sales12: number; salesYoY: number | null; median12: number | null; medianYoY: number | null
  ppsf12: number | null; change5y: number | null; topType: string; topTypeShare: number; quarterly: (number | null)[]
  residents: number | null; violentRate: number | null; propertyRate: number | null; crimeYoY: number | null
  rent: number | null; rentYoY: number | null; yield: number | null
  zips: string[]
  // statistically adjusted inputs (see engine/analytics.py); optional until the engine publishes them
  priceGrowth1?: number | null; priceGrowth5?: number | null   // best available growth: repeat-sales index, else change in median
  growthMethod?: 'repeat' | 'median' | null; repeatPairs?: number | null
  medianLow?: number | null; medianHigh?: number | null         // 95% interval for the 12-month median
  medianYoYLow?: number | null; medianYoYHigh?: number | null   // likely range of medianYoY
  change5yLow?: number | null; change5yHigh?: number | null     // 8-in-10 range of change5y
  change5yWeight?: number | null                                // 0–1: share of change5y's distance from the city middle that is likely real
  change1yWeight?: number | null                                // the same for medianYoY (graded and weightable)
  change1ySales?: number | null; change5ySales?: number | null  // sales in the thinner of the two windows behind each change
  repeat1?: number | null; repeat5?: number | null              // homes that sold twice; shown beside the median changes, never ranked
  topTypeSharePrev?: number | null                              // share of topType in the 12 months before, for mix shifts
  netYield?: number | null                                      // rule-of-thumb yield after typical running costs
  violentRaw?: number | null; propertyRaw?: number | null       // unadjusted rates; violentRate/propertyRate are shrunk toward the city rate
  violentCount?: number | null; propertyCount?: number | null   // incidents behind the rates, last 12 months
  propertyMin?: number | null                                   // the city's grade floor for the property rate
  violentExpected?: number | null; propertyExpected?: number | null   // incidents the area would have at the city rate (its size): grade rough only where this and the own count are under the floor
  crimeTrend?: 'up' | 'down' | 'flat' | null                    // 'flat' = no further from the city's change than areas usually swing
  crimeChange?: number | null; crimeChangeFewest?: number | null   // the change in incidents (%, one decimal; none under 10 a year) and the thinner year's count
  medianYoYWhy?: 'few' | 'mix' | 'similar' | null               // engine/price_why.py: why the 1-year change moved
  medianYoYSimilar?: number | null                              // the like-for-like part of it, %
  rentZipShare?: number | null                                  // % of its rent ZIPs' sales that are in this area
  listings?: Listings | null                                    // omitted where under 60% of the area's sales lie in covered ZIPs
  /** Listing views per property (Realtor.com demand figure, 3-month average), sales-weighted over the area's ZIPs; null
   *  under 60% coverage. A neutral attribute: never graded, weighted or ranked. */
  buyerAttention?: number | null
  buyerViews?: number | null; buyerRank?: number | null         // views per listing as a multiple of the US figure; place among the city's areas (1 = most)
  buyerCompetition?: BuyerCompetition | null                    // top third of the city's areas = high, bottom third = low
  /** false: the area lies in a town that publishes no open incident data (Alameda County): "No open data", never N/A or 0. */
  incidentData?: false
  /** The neighbourhoods behind a name like "Rockridge · Oakland", with their % of the area's residential land. */
  nameParts?: [string, number][]
}
export type BuyerCompetition = 'high' | 'typical' | 'low'
export interface Areas { city: string; through: string; quarters: string[]; areas: Area[] }
export interface Sales {
  city: string; from: string | null; latestSale: string; typeNames: string[]; count: number
  columns: {
    date: string[]; price: number[]; type: number[]; address: string[]; zip: string[]; area: number[]
    sqft: (number | null)[]; yb: (number | null)[]; beds?: (number | null)[]; lat: (number | null)[]; lon: (number | null)[]
    vs: (number | null)[]; basis: (number | null)[]; ratio?: (number | null)[]
  }
}
export interface SourceReport {
  name: string; dataset: string; fetched: number; kept: number; new: number; updated: number; unchanged: number
  rejected: Record<string, number>; skipped: string | null; requests: number; context?: boolean
  last?: { fetched: number; kept: number; rejected: Record<string, number>; date: string } | null
}
export interface Check { city: string; name: string; status: 'pass' | 'warn' | 'fail'; detail: string }
export interface Run {
  run_id: string; started: string; finished: string; duration_s: number; mode: string; ok: boolean
  cities: Record<string, { mode: string; since: string; sources: SourceReport[]; seconds: number; error: string | null; rows: number }>
  checks: Check[]; http: { requests: number; retries: number; bytes: number }
}
export interface RunSummary {
  id: string; started: string; duration: number; mode: string; ok: boolean; requests: number; retries: number
  new: number; updated: number; fetched: number; warnings: number; failures: number
}
export interface Status { generatedAt: string; last: Run | null; history: RunSummary[] }
/** Estimated (tax roll) against recorded prices where both exist: per home type and year, medians on each side and the
 *  estimate's gap in %; per home, the share matched to a recorded sale of the same parcel and how close those came. */
export interface PriceCheck {
  from: string; to: string
  byYear: { key: [string, string]; inferred: number; recorded: number; inferredMedian: number | null; recordedMedian: number | null; gap: number | null }[]
  homes: Record<string, { inferred: number; matched: number; matchedPct: number | null; within2: number | null; within5: number | null }>
  areaGaps: Record<string, { areas: number; medianGap: number | null; within5: number | null }>
}
/** <city>/intake.json: the newest records the engine read on its last real pull, with the verdict each got. */
export interface IntakeRecord { date: string; price: number | null; address: string; kind: string; verdict: 'keep' | 'reject'; reason: string | null; source: string }
export interface Intake {
  city: string; kind: 'read' | 'stored'; runId: string | null; readAt: string | null; sources: string[]; records: IntakeRecord[]
  priceSource?: 'tax roll'; priceNote?: string     // San Francisco: prices estimated from the tax roll
}
/** <city>/listings-intake.json (engine/listings_intake.py): the newest homes the listing harvest took in, and what it
 *  did with each. Prices are asking prices. */
export type ListingTag = 'new' | 'merged' | 'price' | 'unseen' | 'off'
export interface ListingIntakeRecord {
  date: string | null; price: number | null; address: string | null; type: string | null; verdict: 'keep' | 'drop'; tag: ListingTag
  reason: string; sites?: number; firstSeen?: string | null; lastSeen?: string | null; offAt?: string; was?: number
}
export interface ListingIntake {
  city: string; kind: 'listings'; generatedAt: string; readAt: string | null; homes: number; seenThisWeek?: number; unseenDays: number
  sites?: Record<string, number>; offMarket: { count: number; shown: number }; counts: Partial<Record<ListingTag, number>>
  skipped?: { date?: number; price?: number }; records: ListingIntakeRecord[]
}

const cache = new Map<string, Promise<unknown>>()

function load<T>(path: string): Promise<T> {
  if (!cache.has(path)) {
    cache.set(path, fetch(`data/${path}`).then((r) => {
      if (!r.ok) throw new Error(`Could not load ${path} (${r.status})`)
      return r.json().then((doc) => withAreaLabels(path, doc))
    }).catch((e) => { cache.delete(path); throw e }))   // one shared copy per file; a failed load is retried next time
  }
  return cache.get(path) as Promise<T>
}

/** Start a file's download now, into the shared copy useData reads (so a page's data is not held behind its own code).
 *  Resolves with the file, or undefined if it failed (useData reports the failure). */
export function prefetch<T = unknown>(path: string): Promise<T | undefined> { return load<T>(path).catch(() => undefined) }

export function useData<T>(path: string | null): { data: T | null; error: string | null } {
  const [state, setState] = useState<{ path: string | null; data: T | null; error: string | null }>({ path: null, data: null, error: null })
  useEffect(() => {
    if (!path) return
    let live = true
    load<T>(path).then(
      (data) => live && setState({ path, data, error: null }),
      (e) => live && setState({ path, data: null, error: String(e.message || e) }),
    )
    return () => { live = false }
  }, [path])
  return state.path === path ? { data: state.data, error: state.error } : { data: null, error: null }
}

/** What photo findings on sold homes say about price vs the estimate (tools/photo_effects.py --publish), Philadelphia only. */
/** status: clear = survives the 5% correction in the fit on all homes AND its 95% range on the unseen homes alone
 *  excludes zero the same way; unconfirmed = survives the correction, not borne out by the unseen homes alone;
 *  unclear = neither. clear is status === 'clear'. unseen: size and range in the unseen homes' own fit. */
export type PhotoStatus = 'clear' | 'unconfirmed' | 'unclear'
export interface PhotoEffectPart {
  label: string; n: number; pct: number; lo: number | null; hi: number | null; clear: boolean; status?: PhotoStatus
  unseen?: { pct: number; lo: number | null; hi: number | null; n: number | null }
}
export interface PhotoEffect extends PhotoEffectPart { group: string; vs?: string; parts?: PhotoEffectPart[] }
/** The unseen homes' typical error; diff: photo-adjusted minus re-levelled, points, [point, lo, hi] (95%). */
export interface PhotoErrorSplit { homes: number; levelled: number; after: number; diff: [number, number, number] }
export interface PhotoEffects {
  city: string; ranAt: string; homes: number; salesFrom?: string | null; salesTo?: string | null
  /** typical miss: current estimate, re-levelled without photos, photo-adjusted, overall condition score only;
   *  over: the same without the unseen homes sold under floor dollars */
  error: { before: number; levelled?: number; after: number; score?: number; diff?: [number, number, number]
    over?: PhotoErrorSplit & { floor: number } }
  effects: PhotoEffect[]
  /** after the blind test: homes the model was fitted on, unseen homes the error is measured on */
  fitted?: number; tested?: number
}

/** The price-drivers model (engine/model.py), published only for cities with property characteristics. */
export interface ModelEffect { level: string; pct: number; lo: number | null; hi: number | null; n?: number; ref?: boolean; missing?: boolean }
export interface ModelDriver {
  name: string; kind: 'log' | 'cat' | 'fe'; ref?: string | null; coverage: number
  note?: string               // how to read the contrast ("at the same floor area")
  headline: ModelEffect | null; levels?: ModelEffect[]
  partialR2?: number | null   // unique share of in-sample variation, %
  oos?: number | null         // rise in out-of-sample squared log error when left out, % of test variance
}
export interface ModelScore { n: number; mdape: number | null; within10: number | null; within20: number | null; bias: number | null }
export interface ModelMethod { id: string; name: string; aligned: ModelScore; forecast: ModelScore }   // assessor, model, nearby, adjusted, ppsf, assessorNow
export type ModelBreakdown = { label: string; n: number; forecast: Record<string, ModelScore>; [method: string]: ModelScore | Record<string, ModelScore> | string | number }
export interface CondoRatio { ratio: number | null; n: number; own?: boolean }
export interface CondoSection {
  basis: string; estimateDate: string; taxYear: number; status: 'ok' | 'stale' | 'few' | 'values'
  window: { from: string; to: string }; sales: number; salesInWindow: number; newestSale: string | null
  ratios: { high: CondoRatio; other: CondoRatio; pooled: CondoRatio }
  minEstimate: number; minWindowSales: number; maxAgeMonths: number
  ranges: { from: string; to: string; pooled: { low: number; high: number; n: number }
    bands: { label: string; min: number; max: number | null; low: number; high: number; n: number; pooled: boolean }[] } | null
  stored: { units: number; sales: number; latestSale: string | null }
  clockSale: string | null; clockRank: number
  walkForward: { protocol: string; naive: string; testedThrough: string; deedsStopped: string
    underFloorBias: string; januaryMoved: { share: string; over: number; note: string }
    years: { year: string; mdape: number; within20: number; held: number; coverage: number; n: number; matched: number; naive: number }[] }
}
export interface PriceModel {
  city: string; through: string | null; latestSale: string; seconds?: number
  sales: number; modelled: number; dropped?: Record<string, number>
  fit: { n: number; trimmed: number; r2: number; rmse: number; columns: number; areas: number; quarters: number; se: string; clusters?: number; leftOut?: number }
  drivers: ModelDriver[]
  coverage?: { name: string; coverage: number }[]
  marketLevel?: { from: string; to: string; series: { q: string; pct: number }[] }
  neighbourhoods?: { key: string; name: string; premium: number; n: number }[]
  backtest: {
    trainThrough: string; testFrom: string | null; testTo: string | null; testSales: number; n: number; share: number | null
    forecastLevel?: string; methods: ModelMethod[]; byType: ModelBreakdown[]; byBand: ModelBreakdown[]
    /** The same back-test scores grouped by interior condition rating (most test sales first). */
    byInterior?: ModelBreakdown[]
    nearby?: { k: number; min: number; days: number; km: number; seconds: number; share: number | null }
    /** The listing card's "8 in 10 similar homes sold between" ranges (engine/model.py sale_ranges). */
    saleRanges?: {
      protocol: string; choiceCuts: string[]; confirmCut: string
      bands: { label: string; min: number; max: number; low: number; high: number; n: number; choiceHeld: number; confirmN: number; confirmHeld: number }[]
      choice: { n: number; held: number }; confirm: { n: number; held: number }
      confirmByInterior?: Record<string, { n: number; held: number }>
    } | null
  }
  /** The condo rule as applied on the build date (engine/condos.py, engine/condo_rule.json). */
  condo?: CondoSection
  assessorMisses?: { assessorElasticity: number; drivers: { name: string; oos: number | null; headline?: ModelEffect | null }[] } | null
  assessorHistory?: boolean
  currentRecord?: {
    rehabResidualByYear?: { year: string; n: number; pct: number }[]
    allYears?: { from: string | null; n: number; backtest: ModelScore }
    recentOnly?: { from: string; n: number; backtest: ModelScore }
    conditions?: Record<string, { allYears?: ModelEffect[] | null; recentOnly?: ModelEffect[] | null }>
    preRenovation?: { rule: string; leftOut: number; share: number } | null
  }
  caveat?: string | null; missing?: string; outliers?: string
}
