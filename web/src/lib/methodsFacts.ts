// Numbers on the Methods page that exist only in audit reports, not in the published data files.
// Every figure the engine publishes (typical error, sale ranges, counts) is read from the data at run time instead.
// Each constant names the report it comes from. Reports live under the audit folder
// (/home/node/.devstate/realist-training/analysis/), written by the scripts in tools/.

/** Date the audits below were run. */
export const TESTED = '26 Nov 2026'

/** drivers/driver_stress.txt (tools/driver_stress.py, 2026-11-26). Run on the fit before the leave-out rule
 *  (fit n 143,377); the effect list and correction are not repeated in later reports. */
export const DRIVERS = {
  shown: 26,                 // effects the page showed: 17 headlines + 9 condition levels
  clearAfterBH: 25,          // clear after Benjamini-Hochberg 5%, the same under all six ways of computing ranges
  rangeWays: 6,              // HC1; CR1 by neighbourhood (152), ZIP (118), parcel (119,681); sale and neighbourhood bootstrap
  notClear: 'Building form: detached (q = 0.57)',
  sizeSoft: 16,              // "direction solid, size soft": moves by more than a third in some refit
  solid: 8,
  unreliable: 2,             // Building form: detached; Interior: rehabbed (sign flips)
  clusterRatio: [1.1, 5.0],  // cluster-robust SE / HC1 SE across effects
  newCheapDear: [36.5, 18.4],   // Interior "New construction" in cheaper vs dearer areas
}

/** exclusion/exclusion_check.txt (tools/exclusion_check.py, 2026-11-26): the leave-out rule for sales made before a
 *  likely renovation. "Main split" = fit through 2024, scored on 28,061 sales 2025-01-01..2026-10-13. */
export const EXCLUSION = {
  rehabNone: -0.3,             // Interior "Rehabbed", main split, no rule
  rehabAll: [9.1, 32.5],       // every leave-out rule, split and start date in the report
  rehabPriceBlind: [19.4, 32.1],   // rules that never look at price ("any", "notlast"), all splits and fits
  errNone: 20.9, errAny: 18.8,     // typical error, features + nearby sales, no rule vs the price-blind rule
  rehabTestBefore: 32.5, rehabTestAfter: 21.7,   // typical error on test homes rated rehabbed
  othersBefore: 18.7, othersAfter: 18.7,         // test homes with any other rating
  mirrorLeftOut: 238, mirrorRehab: -0.3, mirrorErr: 20.9,   // placebo: leave out sales before a big price DROP
  averageOnlyRehab: -1.3,      // placebo: the price rule applied to "Average" homes only
  rules: 19,                   // rule variants on the main split
}

/** listings/listing_stress.txt (tools/listing_stress.py, 2026-11-26), "BELOW ESTIMATE = BARGAIN?". */
export const LISTINGS = {
  files: 754, priced: 750, withheld: 35, homes: 715,
  listMiss: 2.7, estMiss: 18.8,           // typical error of the asking price / of our estimate, as a guess of the sale
  slope: 0.018, slopeLo: -0.011, slopeHi: 0.049,   // log(sale/list) on log(estimate/list); 0 = estimate adds nothing
  under10: 133, under10Problem: 41.4, othersProblem: 16.3,   // listed 10%+ under the estimate; a problem in the photos or the ad
  under20: 58, under20Problem: 56.9,
}

/** split-572/photo_effects.txt (tools/photo_effects.py, 2026-11-26), weighted to the frame mix. */
export const PHOTOS = {
  folds: 10, bootstrap: 1000, trimmed: 10, refitSales: 143795,
  clearBeforeBH: 9, chanceExpected: 1.7,
  levelledDiff: -1.9, levelledDiffLo: -3.8, levelledDiffHi: -0.3,   // photo-adjusted minus re-levelled, points
  listCeiling: 3.0,
  maxPhotos: 24,             // README: up to 24 gallery photos per listing are read
}

/** blind/preregistration.txt and blind/blind.txt (tools/photo_effects.py). Update this object when the final run on
 *  the unseen homes is in; the page reads its card from here. status: 'preliminary' | 'pass' | 'fail' | 'inconclusive'. */
export const BLIND: {
  status: 'preliminary' | 'pass' | 'fail' | 'inconclusive'
  registered: string; ranAt: string; homes: number
  diff: number; lo: number; hi: number   // P1: photo-adjusted minus re-levelled typical error, points, 95% range
  replicated: string                     // R1 in a few words
} = {
  status: 'pass',
  registered: '26 Nov 2026',
  ranAt: '27 Nov 2026',
  homes: 430,
  diff: -2.0, lo: -4.4, hi: -0.1,
  replicated: '8 of 9 checked findings kept their sign (p = 0.02); 5 were clear again on the unseen homes',
}

/** followup/followup.json (tools/photo_effects.py --followup, 2026-11-28) and engine/photo_condition.json: the listing
 *  cards' photo-adjusted figure, the P3 condition-score model frozen on the fitting homes, scored on the unseen homes
 *  it would not refuse. diff: adjusted minus current typical error, points, 95% range; aloneDiff: the score's effect
 *  alone (no level or slope) minus current. */
export const PHOTO_EST = {
  fitted: 572, tested: 430, homes: 414, minPhotos: 6,
  current: 16.8, adjusted: 14.2, diff: -2.6, lo: -5.3, hi: -0.5,
  aloneDiff: 1.4,
}

/** areas/area_stress.txt (tools/area_stress.py, 2026-11-26) with the three-part tier re-run the same day, corrected by
 *  the meta-audit meta-null/areas/analyse.txt (2026-11-28). Pairings: share of (S or A, C or D) area pairs where the
 *  first rose more over the next 12 months; ranges: 95%, resampling whole areas. */
export const TIER = {
  confirmShare: 53.5, confirmRange: [48.8, 58.0],      // median outcome, Dec 2023 and Dec 2024 cut-offs (6 city-years)
  allShare: 50.7, allRange: [47.2, 53.6], cityYears: 15,   // median outcome, all 15 city-years (5 cut-offs x 3 cities)
  allGap: -1.3, allGapRange: [-2.9, 0.1],              // S/A minus C/D, points a year
  power: [2.2, 97],                                    // a true gap of 2.2 points a year was caught 97% of the time
  same: 61.1, sameRange: [55.9, 65.8], sameCells: 14,  // same homes resold (repeat sales), next 12 months
  sameGap: 2.9, sameGapRange: [1.4, 4.3],
  sameConfirm: 57.4, sameConfirmRange: [50.0, 65.6],
  same24Gap: 4.7, same24GapRange: [2.5, 7.4],          // same homes, next 24 months
  withIncidents: 49.2,                                 // the five-part tier it replaced, confirmation cells
  sBeatsD: 6,
  // sampling noise as a share of the spread (variance) of 1-yr changes, split-half, areas with 20+ sales each year
  noiseShare: { philadelphia: 68, nyc: 66, chicago: 107 },
  noiseShareCuts: { philadelphia: [47, 85], nyc: [28, 66], chicago: [48, 105] },
  mix5Corr: [0.47, 0.69], mix5Gap: [12.9, 20.3],       // 5-yr median vs same-home: Pearson correlation (not rank); mean gap, points; 101 areas
  mix5GapOver10: [65, 71],                             // % of areas where they differ by over 10 points
  rebuilt: 444,                                        // areas rebuilt exactly from the store (131 + 236 + 77)
}

/** Fewest sales in each 12-month window for a 5-year change (engine GROWTH5_MIN_SALES). The 150 cut-off of
 *  tools/growth_min_sales.py was superseded on 2026-11-28 (check-rules review): every area's change is shown with its
 *  8-in-10 range and shrunk toward the city middle in the tier (engine growth5_weights, grades.ts shrunkGrowth);
 *  greyed, ungraded, below weight 0.7 (grades.ts GROWTH_SURE). */
export const GROWTH5 = { minSales: 10 }

/** context/context_stress.txt (tools/context_stress.py, 2026-11-26). */
export const CONTEXT = {
  tierMovedWithoutIncidents: 277, tierAreas: 444,      // 76/131, 145/236, 56/77 areas change tier when incidents leave
  violentSameNextYear: [67, 92],                       // % of areas with the same violent grade the next year (yearToYear: raw
                                                       // rates, four adjacent 12-month pairs to Oct 2026; was [70, 92], whose low end matched no pair)
  changesBefore: 179, beyondSwing: 19,                 // 1-yr incident changes shown before the swing rule / beyond it
  swing: [10, 14],                                     // usual yearly move beyond chance and the city, %, engine/context.py (tools/incident_swing.py)
  rentRank: { philadelphia: 0.75, nyc: 0.49, chicago: 0.79 },   // asking vs tenant-reported rent, rank correlation
  hudRank: [0.82, 0.85],                               // federal fair-market rent vs the headline rent
  nycAskOverPaid: 1.45,
  listingSum: [98.9, 100],                             // area listing estimates summed, % of the city total
  listingRank: [0.84, 0.93],                           // area active listings vs sales, rank correlation
  feedShare: [1.3, 4.4],                               // feed homes as % of homes for sale (ZIP totals)
}

/** growth-why/preregistration.txt and growth_why.txt (tools/growth_why.py, 2026-11-26), corrected by the meta-audit
 *  meta-null/growth_why/meta_growth_why.txt (2026-11-28, planted-effect power, 500 reps). */
export const GROWTH = {
  signals: 8, tests: 18, passed: 0, suggestive: 0, contradicted: 4,
  passDetect: [8, 12],       // smallest planted effect (log points x 100) the pass rule caught 8 in 10 times; some tests not even at 12
  finerPerSD: [1, 1.25],     // finer check (continuous signal, all areas, split-half outcome): 8 in 10 at 1-1.25 points per SD
  finerMaxZ: 1.58,           // its largest z of 12; pass needed 2.87
  splitZ: [-0.94, 0.6],      // the "contradicted" signals re-tested on separate sales (split-half outcome)
  z: 2.99, sha: '90ad7956ed57',
}

/** context-v2/rule_check.json (tools/incident_swing.py --evaluate, 2026-11-28): smallest true rise in incidents, beyond
 *  the city's, the swing rule shows, at each city's median area count; real noise of similar-size areas on the two
 *  earliest year pairs. [count a year, % rise shown half the time, % rise shown 8 in 10 times]. */
export const SWING = {
  philadelphia: [386, 43, 62], nyc: [684, 28, 42], chicago: [1066, 24, 35],
  at100: [38, 49, 63, 90],      // an area with 100 incidents: half the time 38-49%, 8 in 10 63-90%
  old: { philadelphia: [56, 81], nyc: [36, 50], chicago: [24, 41], at100: [87, 111, 131, 162] },   // the replaced rule
  falseShow: 5,                 // % shown with no real change if the noise model fits (4.9 in each city, both sizes)
  falseShowUpper100: [9, 16],   // ...replaying similar areas' real moves (real changes included): 100-incident areas
  kept: [79, 73],               // % of shown changes whose year-after vs year-before change has the same sign: new / old
}

/** meta-fixes/model_split.json and model_split.log (2026-11-28): the leave-out rule, on two splits the audits never used
 *  (fit to 2021, score 2022; fit to 2022, score 2023). Typical error (estimate with nearby sales), before -> after. */
export const LEAVEOUT = {
  all: [[20.2, 19.0], [19.7, 18.1]],
  resold: [[39.3, 51.6], [44.5, 57.9]],          // sales whose parcel sold again within 3 years
  rehabResold: [[50, 76], [61, 94]],             // the same, rated Rehabbed
  rehabRangeHeld: [58.9, 63.6],                  // 8-in-10 range on Rehabbed-rated homes, confirm cuts Dec 2022, Dec 2023
  caught: [30, 44], caught2025: 20, caught2026: 3.6,   // % of Rehabbed sales that are the earlier sale of a quick resale
}

/** meta-null/listings/power.json (2026-11-28). */
export const LISTING_POWER = {
  detect: 0.04, detectPower: 90,                 // slope the test finds 9 in 10 times
  rerunN: 957, rerunNew: 246, rerunSlope: 0.008, rerunLo: -0.024, rerunHi: 0.036,
  rangeHeld: 79.9, over10: [64.4, 491], within10: [99.7, 307], under10: [89.9, 159],   // 8-in-10 range on these homes
  confirmAll: [75.2, 7870],                      // confirmation sales including those over twice the estimate
}

/** meta-fixes/report.txt, PHOTO BLIND TEST (2026-11-28, recomputed from blind/homes.csv). */
export const BLIND_FRAGILE = { under100k: 33, diff: -1.3, lo: -3.7, hi: 0.7, trim5: [-1.95, -4.1, 0.4] }

/** Live forward test (tools/scorecard.py): the site's figures frozen on `frozen`, graded against sales that had not
 *  happened yet, by a rule written that day. Snapshot and rule: /home/node/.devstate/realist-scorecard/2026-12-01/
 *  (snapshot.json, preregistration.txt, rule version 2; it replaced the 2026-11-28 snapshot, kept as
 *  superseded-2026-11-28, before any grading). Horizons 2027-06-01 and 2027-12-01. `listings`: estimates shown with an
 *  in / under / over position (102 + 26 + 4 of 263 snapshot listings). Update `status` when a final result is in. */
export const SCORECARD = {
  frozen: '1 Dec 2026', firstResults: 'Jun 2027', finalLagDays: 90,
  status: 'progress' as 'progress' | 'holds' | 'partly' | 'fail',
  listings: 132, areas: 444, statedError: 19.4,
  tierExpected: 61, minSold: 30, slopeBar: 0.25, growthSure: 0.7,
  snapshotSha: '7a1599a968a895eb', ruleSha: 'd61fa60ee36e5f98cce0e70d',
}

/** A comparison point, not ours: Zillow's Zestimate accuracy page as reported in November 2026 (zillow.com/zestimate).
 *  Not verified by us. */
export const LISTING_SITE_ERROR = { onMarket: 1.8, offMarket: 7.2 }

/** Buyer competition (listing views per property by ZIP, 3-month average, ranked within the city): pre-registered test
 *  and independent audit, 2026-12-01 (analysis/buyer-attention summary.txt, analysis/buyer-attention-audit audit.txt).
 *  Confirmation origins 2022-01..2025-07, next 12 months' ZIP price growth, top fifth minus bottom fifth, points a year:
 *  `gap` with its 95% year-block range, `beyondMomentum` the gap left after recent price momentum. Shown as a neutral
 *  attribute only (owner decision): never graded, weighted or in the tier. */
export const BUYERS = { gap: 3.8, gapRange: [1.8, 6.3], beyondMomentum: 2.7, from: 2022, to: 2025 }

/** San Francisco publishes no sale prices: they are inferred from the assessor's yearly roll (engine/sources/
 *  san_francisco.py). The rule was set on a test the owner ran on two nearby counties that publish both rolls and real
 *  prices (2026-12): with a known sale date, `within2` % of inferred prices fell within 2% of the real price there
 *  (one county, the other); the rest were mostly remodels, partial interests and family transfers. `notSales`: share of
 *  value changes that were not sales when the sale-date condition was dropped. It cannot be checked in San Francisco.
 *  `lagMonths`: in those counties prices appeared 6-22 months after the sale; DataSF loads each San Francisco roll
 *  about 18 months after its 1 January lien date (data_as_of: 2024 roll 2025-06-09, 2025 roll 2026-06-26), so there a
 *  sale shows 17-30 months later. */
export const SF_ROLL = { within2: [96, 89], notSales: [21, 39], testLagMonths: [6, 22], lagMonths: [17, 30], tolerance: 0.2,
  /** independent audit (2026-12): yearly citywide medians against published market reports, within about this % */
  benchmark: 5,
  /** the same audit: sales of a year that reach the roll a year late (2019-2023), and partial-ownership homes priced
   *  like the rest (price per sq ft ratio 0.996-1.009), so neither is left out any more */
  lateMin: 14, lateMax: 731 }
