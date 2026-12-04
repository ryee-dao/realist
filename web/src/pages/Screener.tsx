import '../styles/finder.css'
import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { Area, Areas, City, Grid, Listings, useData } from '../lib/data'
import { cssVar, Theme } from '../lib/hooks'
import { monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { rentLines, yieldOn, yieldRange } from '../lib/rent'
import { activityPercentiles, change5Range, incidentNoneLine, noIncidentData, NO_OPEN_DATA, gradeHollow, hollowStyle, hollowTip, shrunkGrowth, propertyHead, PROPERTY_DEF, gradeTip, incidentsWord, Thin, whyThin, Graded, SPREAD_FLOOR_SD, gradedYield, gradeOf, weightLink, gradeStyle, percentiles, rankPool, Tier, TIER_SEQ, TIERS, tierStyle, useRamp, WEAK_BELOW } from '../lib/grades'
import SectionMap, { escapeHtml, SectionFill } from '../components/SectionMap'
import { NAVal, revealOnPhone, Segmented, WatchButton, SortHead, SortHeadTip } from '../components/bits'
import { InfoTip } from '../components/InfoTip'
import { listingsHref, useWatchlist } from '../lib/areaPick'
import { noRanking, periods, Periods, spanNote } from '../lib/period'
import DatedAreas from '../components/DatedAreas'

// The 1-year change is a weightable data point, off (0) in every goal: much of an area's one-year change in median is
// the luck of which homes sold (tools/area_stress.py), so it is shrunk toward the middle by its engine weight
// (change1yWeight) as the 5-year change is. It is never part of the Areas tier.
// Property incidents are weightable and part of every goal, offered where the city publishes them (elsewhere their
// weight counts as 0). Below their floor an area counts at the city middle (50).
// An old ?w= link that matches no goal opens as Custom with its own weights.
type Factor = 'yield' | 'growth5' | 'growth1' | 'price' | 'activity' | 'crime' | 'property'
type Weights = Record<Factor, number>

const FACTORS: { id: Factor; label: string; short: string; hint: string }[] = [
  { id: 'yield', label: 'Rental yield', short: 'Yield', hint: 'A year of ZIP-wide rent divided by the typical sale price' },
  { id: 'growth5', label: '5-yr growth', short: '5-yr growth', hint: 'Change in the median sale price over five years' },
  { id: 'growth1', label: '1-yr growth', short: '1-yr growth', hint: 'Change in the median sale price over one year' },
  { id: 'price', label: 'Lower price', short: 'Price', hint: 'A lower median sale price scores higher' },
  { id: 'activity', label: 'Active market', short: 'Sold', hint: 'Homes sold in the last 12 months (3 parts) and homes listed now (1 part)' },
  { id: 'crime', label: 'Fewer violent incidents', short: 'Violent', hint: 'Police-recorded, per 1,000 residents; fewer scores higher' },
  { id: 'property', label: 'Fewer property incidents', short: 'Property', hint: PROPERTY_DEF },
]
const PRESETS: { id: string; label: string; w: Weights }[] = [
  { id: 'rental', label: 'Rental income', w: { yield: 5, growth5: 1, growth1: 0, price: 1, activity: 2, crime: 1, property: 1 } },
  { id: 'hold', label: 'Buy and hold', w: { yield: 1, growth5: 4, growth1: 0, price: 0, activity: 2, crime: 1, property: 1 } },
  { id: 'home', label: 'Homebuyer', w: { yield: 0, growth5: 2, growth1: 0, price: 2, activity: 1, crime: 3, property: 2 } },
  { id: 'balanced', label: 'Balanced', w: { yield: 2, growth5: 2, growth1: 0, price: 2, activity: 2, crime: 2, property: 1 } },
]
// Where no incident weight is offered (Alameda County's all-areas view), the lead factor of Rental income and Buy and
// hold would take 56% and 57% of the weight; one point less keeps it near its share with incidents (45%, 44%): 43%, 50%.
/** Shown where a county's areas carry property incidents only (Alameda County). */
const VIOLENT_NONE = 'No violent incident figures: the published files don’t match official counts.'
const PRESETS_NO_INC = PRESETS.map((p) => (p.id === 'rental' ? { ...p, w: { ...p.w, yield: 3 } }
  : p.id === 'hold' ? { ...p, w: { ...p.w, growth5: 3 } } : p))

// one method for every area: the change in the median sale price
const g5 = (a: Area) => a.change5y
const sgn = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(0)}%`
/** "−8% to +12%": where a 1-year change likely lies; null without a range. */
const range1 = (a: Area) => (a.medianYoYLow != null && a.medianYoYHigh != null ? `${sgn(a.medianYoYLow)} to ${sgn(a.medianYoYHigh)}` : null)

/** The raw number behind each factor, oriented so that higher is better. */
function raw(a: Area, f: Factor): number | null {
  switch (f) {
    case 'yield': return gradedYield(a)          // none where many sales are homes needing work
    case 'growth5': return g5(a)
    case 'growth1': return a.medianYoY
    case 'price': return a.median12 == null ? null : -a.median12
    case 'activity': return a.sales12
    case 'crime': return a.violentRate == null ? null : -a.violentRate
    case 'property': return a.propertyRate == null ? null : -a.propertyRate
  }
}

/** Short display value for a factor. */
function value(a: Area, f: Factor): string | null {
  if (f === 'yield' ? a.yield == null : raw(a, f) == null) return null   // a flagged yield is shown, not graded
  switch (f) {
    case 'yield': return `${a.yield!.toFixed(1)}%`
    case 'growth5': return pct(g5(a), 0)
    case 'growth1': return pct(a.medianYoY, 0)
    case 'price': return usdCompact(a.median12)
    case 'activity': return num(a.sales12)
    case 'crime': return `${a.violentRate!.toFixed(1)}`
    case 'property': return `${a.propertyRate!.toFixed(1)}`
  }
}
/** Factors whose figure is missing only for being too thin (too few sales or residents): shown as N/A. */
/** The grade each factor shows (lib/grades.ts GRADED), for the N/A box's reason. */
const GRADED_OF: Partial<Record<Factor, Graded>> = { growth5: 'change5y', growth1: 'change1y', crime: 'violentRate', property: 'propertyRate' }
const THIN: Partial<Record<Factor, Thin>> = { growth1: 'change1y', growth5: 'change5y', crime: 'violent', property: 'property' }

interface Scored { area: Area; score: number; pctl: Partial<Record<Factor, number>>; missing: Factor[]; rank: number; tier: Tier; demoted: boolean }
const IDS = FACTORS.map((f) => f.id)
const INC: Factor[] = ['crime', 'property']
/** The factors as one city's period names them: growth by its years where the data is old (lib/period.ts). */
const factorsFor = (P: Periods) => (!P.dated ? FACTORS : FACTORS.map((f) => f.id === 'growth5' ? { ...f, label: P.growth5, short: P.span5, hint: `Change in the median sale price, ${P.span5}` }
  : f.id === 'growth1' ? { ...f, label: P.growth1, short: P.span1, hint: `Change in the median sale price, ${P.span1}` }
  : f.id === 'activity' ? { ...f, hint: `Homes sold ${P.in12} (3 parts) and homes listed now (1 part)` } : f))
const howFor = (P: Periods) => [
  P.dated ? `Each area is ranked against the city on each factor, on ${P.tag12} figures.` : 'Each area is ranked against the city on each factor, today.',
  'A weak result on a heavily weighted factor pulls hard.',
  'Tiers S to D: closest to your weights first.',
]

/** Order of the weights in a ?w= link: the six-number order of the older links (1-year weight second), then property
 *  incidents seventh. A six-number link reads that weight as 0; a five-number link (no 1-year weight) reads
 *  both as 0. */
const LINK_ORDER: Factor[] = ['yield', 'growth1', 'growth5', 'price', 'activity', 'crime', 'property']
/** Optional URL seeds for screenshots and sharing: ?w=5,0,1,1,2,1,0 (LINK_ORDER) and ?must=crime,yield. */
function parseWeights(text: string): Weights | null {
  const nums = weightLink(text)
  return nums ? Object.fromEntries(LINK_ORDER.map((id, i) => [id, nums[i]])) as Weights : null
}
function seed(): { w: Weights | null; must: Factor[]; inc: boolean } {
  const q = new URLSearchParams(window.location.search)
  const h = new URLSearchParams(window.location.hash.split('?')[1] ?? '')   // ?inc=1 also works after the hash route
  const w = parseWeights(q.get('w') ?? '')
  const must = (q.get('must') ?? '').split(',').filter((x): x is Factor => (IDS as string[]).includes(x))
  return { w, must, inc: (q.get('inc') ?? h.get('inc')) === '1' }
}
const SEED = seed()
const presetFor = (w: Weights, list = PRESETS) => list.find((p) => IDS.every((id) => p.w[id] === w[id]))?.id ?? 'custom'

/** Where the newest prices are too old to rank areas for a buyer (lib/period.ts), the page is a dated comparison. */
export default function ScreenerPage({ city, theme }: { city: City; theme: Theme }) {
  return noRanking(city) ? <DatedAreas city={city} theme={theme} /> : <Ranker city={city} theme={theme} />
}

function Ranker({ city, theme }: { city: City; theme: Theme }) {
  const { data } = useData<Areas>(`${city.id}/areas.json`)
  const P = periods(city, data?.through ?? city.through)
  const FACTORS_HERE = factorsFor(P)
  const [w, setW] = useState<Weights>(SEED.w ?? PRESETS[0].w)
  const [preset, setPreset] = useState(() => presetFor(SEED.w ?? PRESETS[0].w))
  const [must, setMust] = useState<Factor[]>(SEED.must)
  const [budget, setBudget] = useState('')
  const [minSales, setMinSales] = useState(30)
  const [picked, setPicked] = useState<string | null>(null)
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 }>({ key: 'rank', dir: 1 })
  const ramp = useRamp(theme)
  const detailRef = useRef<HTMLElement>(null)
  const [allTiers, setAllTiers] = useState(false)
  // the watchlist: starred areas, kept in this browser, carried to New listings (lib/areaPick.ts)
  const [watchlist, toggleWatch, clearWatch] = useWatchlist(city.id)
  const [watchOnly, setWatchOnly] = useState(false)
  // Partial incident coverage (Alameda County: only some towns publish incidents). An area with no incident data is
  // never scored at the middle on incidents: either every area is ranked with incidents left out (incident weights not
  // offered, 0 for all), or only the areas with incident data are ranked, incidents offered (?inc=1 opens this).
  const partial = (city.context.incidentTowns?.length ?? 0) > 0
  const [incOnly, setIncOnly] = useState(SEED.inc)
  const incPool = partial && incOnly
  // The controls answer at once; the scoring, tier list, map and table follow from these deferred copies, so a slider
  // drag or typing a price skips the in-between results instead of queueing a full re-render for each.
  const dw = useDeferredValue(w), dmust = useDeferredValue(must), dbudget = useDeferredValue(budget), dmin = useDeferredValue(minSales)
  // incidents and rent yield are offered where the city has them; elsewhere their weight counts as 0. With partial
  // incident coverage, incidents are offered only when the pool is the areas with incident data.
  // activity is not offered where counts are sales seen in tax records, not market volume (San Francisco)
  const hasYield = useMemo(() => (data?.areas ?? []).some((a) => a.yield != null), [data])
  const offered = (f: Factor) => f === 'property' ? city.context.propertyRate != null && (!partial || incPool)
    : f === 'crime' ? city.context.violentRate != null && (!partial || incPool) : f === 'yield' ? yieldOn(city.context) && hasYield
    : f === 'activity' ? !city.countsNotVolume : true
  const shown = FACTORS_HERE.filter((f) => offered(f.id))
  // the goal presets for this view: rebalanced where no incident weight is offered (PRESETS_NO_INC)
  const noInc = !offered('crime') && !offered('property')
  const presets = noInc ? PRESETS_NO_INC : PRESETS
  useEffect(() => {
    const p = presets.find((x) => x.id === preset)
    if (p && !IDS.every((id) => p.w[id] === w[id])) setW(p.w)
  }, [noInc])   // eslint-disable-line react-hooks/exhaustive-deps
  // tiers in the incident-data view rank only the covered towns' areas: said so wherever the tier shows
  const amongTowns = incPool && city.context.incidentTowns?.length ? `among ${city.context.incidentTowns.join(' and ')}` : null
  const ew = useMemo(() => Object.fromEntries(IDS.map((id) => [id, offered(id) ? dw[id] : 0])) as Weights, [dw, city, incPool, hasYield])   // eslint-disable-line react-hooks/exhaustive-deps

  // percentile of each area within the pool, per factor (mid-rank, ties share a percentile)
  const pool = useMemo(() => {
    const max = parseFloat(dbudget) || Infinity
    const list = (data?.areas ?? []).filter((a) => a.median12 != null && a.median12 <= max && a.sales12 >= dmin && !(incPool && noIncidentData(a)))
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
  }, [data, dbudget, dmin, incPool])

  const { scored, hidden } = useMemo(() => {
    const byKey = new Map(pool.map((r) => [r.key, r]))
    const r = rankPool(pool, IDS, ew, dmust.filter(offered))
    return {
      scored: r.ranked.map((x): Scored => ({ area: byKey.get(x.key)!.area, pctl: byKey.get(x.key)!.pctl, score: x.score, rank: x.rank, tier: x.tier, missing: x.incomplete, demoted: x.demoted })),
      hidden: r.hidden.map((h) => ({ area: byKey.get(h.key)!.area, reasons: h.reasons })),
    }
  }, [pool, ew, dmust, incPool])   // eslint-disable-line react-hooks/exhaustive-deps

  // the map: every area as a filled section, coloured by tier; areas left out by the filters or must-haves are muted
  const { data: grid } = useData<Grid>(`${city.id}/grid.json`)
  const { fillOf, tipOf } = useMemo(() => {
    const list = data?.areas ?? []
    const byKey = new Map(scored.map((s) => [s.area.key, s]))
    const hiddenKeys = new Set(hidden.map((h) => h.area.key))
    const muted = cssVar('--text-2')
    return {
      fillOf: (ai: number): SectionFill | null => {
        const a = list[ai]
        if (!a) return null
        const s = byKey.get(a.key)
        return s ? { color: ramp[TIER_SEQ[s.tier]].bg, opacity: 0.85 } : { color: muted, opacity: 0.35 }
      },
      tipOf: (ai: number) => {
        const a = list[ai]
        if (!a) return ''
        const s = byKey.get(a.key)
        const name = `<b>${escapeHtml(a.name)}</b>`
        if (s) return `${name}<br>${s.tier} tier · #${s.rank} of ${scored.length} · score ${s.score}`
        return `${name}<br>${incPool && noIncidentData(a) ? 'No open incident data' : hiddenKeys.has(a.key) ? 'Hidden by a must-have' : 'Left out by max price or min sales'}`
      },
    }
  }, [data, scored, hidden, ramp, theme, incPool])   // eslint-disable-line react-hooks/exhaustive-deps

  const markedIdx = useMemo(() => (data?.areas ?? []).flatMap((a, i) => (watchlist.includes(a.key) ? [i] : [])), [data, watchlist])
  const rows = useMemo(() => {
    if (sort.key === 'rank') return sort.dir === 1 ? scored : [...scored].reverse()
    if (sort.key === 'name') return [...scored].sort((a, b) => a.area.name.localeCompare(b.area.name) * sort.dir)
    const f = sort.key as Factor
    return [...scored].sort((a, b) => {
      const x = a.pctl[f], y = b.pctl[f]
      if (x == null) return y == null ? 0 : 1
      if (y == null) return -1
      return (y - x) * sort.dir
    })
  }, [scored, sort])
  const showOnlyWatch = watchOnly && watchlist.length > 0
  const listed = useMemo(() => (showOnlyWatch ? rows.filter((s) => watchlist.includes(s.area.key)) : rows), [rows, showOnlyWatch, watchlist])

  if (!data) return <div className="loading">Loading areas…</div>

  const active = shown.filter((f) => ew[f.id] > 0)
  const apply = (id: string) => { setPreset(id); setW(presets.find((p) => p.id === id)!.w); setMust([]) }
  const toggleMust = (f: Factor) => setMust((m) => (m.includes(f) ? m.filter((x) => x !== f) : [...m, f]))
  const short = (f: Factor) => FACTORS_HERE.find((x) => x.id === f)!.short.toLowerCase()
  const missingWord = (a: Area, f: Factor) => (f === 'yield' && a.yield != null ? 'yield grade' : `${short(f)} data`)
  const hiddenTip = hidden.slice(0, 40).map((h) => `${h.area.name}: ${h.reasons.map((f) => (h.area && raw(h.area, f) == null ? `no ${short(f)} data` : `${short(f)} ${gradeOf(pool.find((r) => r.key === h.area.key)?.pctl[f])}`)).join(', ')}`).join('\n') + (hidden.length > 40 ? `\n…and ${hidden.length - 40} more` : '')
  const sel = scored.find((s) => s.area.key === picked) ?? scored[0]
  const flat1 = ((data as { cityGrowth?: { spread1?: number | null } }).cityGrowth?.spread1 ?? 1) <= SPREAD_FLOOR_SD
  const onSort = (key: string) => setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : 1 }))

  const watched = (a: Area) => watchlist.includes(a.key)
  const starButton = (a: Area, className = 'f-star') => {
    const on = watched(a)
    return <button className={`${className} ${on ? 'on' : ''}`} aria-pressed={on} aria-label={on ? `Remove ${a.name} from watchlist` : `Add ${a.name} to watchlist`} title={on ? 'Watching' : 'Watch'}
      onClick={(e) => { e.stopPropagation(); toggleWatch(a.key) }}>{on ? '★' : '☆'}</button>
  }
  const tierBadge = (t: Tier, size = '') => <span className={`f-tier ${size}`} style={tierStyle(t, ramp)} aria-label={`${t} tier`}>{t}</span>
  // the grade square's instant popover: what a letter is ranked on, or why N/A (with the count); `more` adds the cell's
  // own detail (a range, rent lines)
  const gradeBox = (s: Scored, f: Factor, more?: string | null) => {
    void more   // hover is one line; the detail panel has the rest
    const g = gradeOf(s.pctl[f])
    if (g == null) return <span className="f-nodata">{f === 'yield' && s.area.yield != null ? 'not graded' : THIN[f] ? '' : 'no data'}</span>
    const label = FACTORS_HERE.find((x) => x.id === f)!.label
    const id = GRADED_OF[f]
    const hollow = id != null && gradeHollow(s.area, id)      // few sales, or a small area with few incidents (lib/grades.ts gradeHollow)
    const head = hollow ? hollowTip(s.area, id!, g, f === 'growth1' && flat1)
      : id ? gradeTip(g, id, city.name) : `Better than ${s.pctl[f]}% of ranked areas for ${label.toLowerCase()}`
    const tip = head   // one line on hover; the detail panel has the rest
    const sq = <span className={`g-sq ${g === 'E' ? 'e' : ''} ${hollow ? 'hollow' : ''}`} style={hollow ? hollowStyle(g, ramp) : gradeStyle(g, ramp)}>{g}</span>
    return <span className="g-slot"><InfoTip tip={tip} label={head}>{sq}</InfoTip></span>
  }
  const detailOf = (a: Area, f: Factor) => f === 'yield' && a.rent != null ? [...rentLines(a, city.context), yieldRange(a)].filter(Boolean).join(' · ')
    : f === 'growth5' && change5Range(a) ? `Range ${change5Range(a)}` : f === 'growth1' && range1(a) ? `Range ${range1(a)}` : null

  return (
    <div className="finder">
      <section className="card f-controls">
        <div className="f-row">
          <Segmented label="Goal" value={preset} onChange={apply} options={[...PRESETS.map((p) => ({ id: p.id, label: p.label })), ...(preset === 'custom' ? [{ id: 'custom', label: 'Custom' }] : [])]} />
          <div className="f-inputs">
            <label className="field f-inline"><span>Max price ($)</span>
              <input id="scr-budget" inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value.replace(/[^\d]/g, ''))} placeholder="No limit" /></label>
            <label className="field f-inline"><span>Min sales / yr</span>
              <select id="scr-min" value={minSales} onChange={(e) => setMinSales(+e.target.value)}>{[12, 30, 60, 120, 250].map((n) => <option key={n} value={n}>{n}</option>)}</select></label>
          </div>
        </div>
        <div className={`weights f-weights n${shown.length}`}>
          {shown.map((f) => (
            <div className="weight" key={f.id}>
              <label className="weight-top" htmlFor={`w-${f.id}`} title={f.hint}><b><span className="f-lg">{f.label}</span><span className="f-sm">{f.short}</span></b><span>{w[f.id] === 0 ? 'ignored' : `weight ${w[f.id]}`}</span></label>
              <div className="f-slide">
                <input id={`w-${f.id}`} type="range" min={0} max={5} step={1} value={w[f.id]} onChange={(e) => { const nw = { ...w, [f.id]: +e.target.value }; setW(nw); setPreset(presetFor(nw, presets)) }} />
                <button className={`f-must ${must.includes(f.id) ? 'on' : ''}`} aria-pressed={must.includes(f.id)} onClick={() => toggleMust(f.id)}
                  title={`Must: hide areas graded D or E on ${f.label.toLowerCase()} (bottom ${WEAK_BELOW}%)`}>must</button>
              </div>
            </div>
          ))}
        </div>
        <p className="f-goal">0 ignores a factor · must hides its bottom {WEAK_BELOW}%</p>
        {partial && <div className="f-ranked">
          <span className="f-ranked-label">Ranked:</span>
          <Segmented label="Ranked" value={incPool ? 'inc' : 'all'} onChange={(v) => { setIncOnly(v === 'inc'); setPicked(null) }}
            options={[{ id: 'all', label: `All ${data.areas.length} areas` }, { id: 'inc', label: `${data.areas.filter((a) => !noIncidentData(a)).length} with incident data` }]} />
          {incidentNoneLine(city.context) && <p className="muted f-ranked-none">{incidentNoneLine(city.context)}</p>}
          {city.context.violentRate == null && <p className="muted f-ranked-none">{VIOLENT_NONE}</p>}
        </div>}
        <div className="f-how">
          <details><summary>How scoring works</summary><span className="f-how-body">{howFor(P).map((l) => <span key={l}>{l}</span>)}</span></details>
          {hidden.length > 0 && <span className="f-hidden" title={hiddenTip}>{hidden.length} hidden by must-haves</span>}
        </div>
      </section>

      {scored.length > 0 && (
        <section className="card f-tierlist">
          <header className="card-head">
            <div><h3>By tier{amongTowns && <span className="f-among"> {amongTowns}</span>}</h3>{P.dated && <p>On {P.tag12} prices, the newest published</p>}
              {spanNote(city, data?.through) && <p>{spanNote(city, data?.through)}</p>}</div>
            {watchlist.length === 0 && <span className="f-watch-hint">☆ Watch areas to see their listings</span>}
            {scored.length > 60 && <button className="ghost small" aria-expanded={allTiers} onClick={() => setAllTiers(!allTiers)}>{allTiers ? 'Show less' : 'Show all'}</button>}
          </header>
          <div className={`f-tiers ${scored.length > 60 && !allTiers ? 'capped' : ''}`}>
            {TIERS.map((t) => {
              const list = scored.filter((s) => s.tier === t)
              return (
                <div className="f-tier-row" key={t}>
                  {tierBadge(t, 'mid')}
                  <div className="f-chips">
                    {list.length === 0 && <span className="muted">none</span>}
                    {list.map((s) => (
                      <span key={s.area.key} className={`f-chip-pair ${watched(s.area) ? 'watched' : ''}`}>
                        {starButton(s.area, 'f-chip-star')}
                        <button className={`f-chip ${s.area.key === sel?.area.key ? 'on' : ''}`} onClick={() => { setPicked(s.area.key); requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: 'nearest', behavior: 'smooth' })) }} title={`#${s.rank} · score ${s.score}`}>
                          {s.area.name}
                        </button>
                      </span>
                    ))}
                  </div>
                </div>
              )
            })}
          </div>
        </section>
      )}

      <div className="f-split">
        <section className="card">
          {grid ? <SectionMap city={city} theme={theme} grid={grid} fillOf={fillOf} tipOf={tipOf} height={window.innerWidth < 600 ? 300 : 420}
              selected={sel ? data.areas.indexOf(sel.area) : null} marked={markedIdx}
              onSelect={(ai) => { const a = data.areas[ai]; if (a && scored.some((s) => s.area.key === a.key)) { setPicked(a.key); revealOnPhone(detailRef.current) } }} />
            : <div className="map loading" style={{ height: window.innerWidth < 600 ? 300 : 420 }}>Loading the map…</div>}
          <div className="map-legend">
            {TIERS.map((t) => <span key={t}><i className="key-box" style={{ background: ramp[TIER_SEQ[t]].bg }} />{t} tier</span>)}
            <span><i className="key-box f-key-out" />Left out</span>
            {watchlist.length > 0 && <span><i className="key-box f-key-watch" />Watchlist</span>}
          </div>
        </section>

        <section className="card f-detail" ref={detailRef}>
          {sel ? <>
            <header className="f-detail-head">
              {tierBadge(sel.tier, 'big')}
              <div className="f-detail-title">
                <h2>{sel.area.name}</h2>
                <div className="muted f-sub">
                  {sel.area.group && <span>{sel.area.group}</span>}
                  {zipsBeside(sel.area.name, sel.area.zips).length > 0 && <span className="f-zips">{zipsBeside(sel.area.name, sel.area.zips).join(' ')}</span>}
                </div>
              </div>
              <div className="f-detail-score"><b>{sel.score}</b><span>#{sel.rank} of {scored.length}</span>{amongTowns && <span className="f-among">{amongTowns}</span>}</div>
            </header>
            {(sel.demoted || sel.missing.length > 0) && (
              <div className="f-why">
                {sel.demoted && <span className="f-warn">Held out of S: weak on a heavily weighted factor</span>}
                {sel.missing.length > 0 && <span className="f-warn">No {sel.missing.map((f) => missingWord(sel.area, f)).join(', ')}</span>}
              </div>
            )}
            <div className="f-facts">
              {shown.map((f) => {
                const on = ew[f.id] > 0
                const v = f.id === 'activity' && sel.area.listings?.active != null ? `${num(sel.area.sales12)} sold · ${num(sel.area.listings.active)} for sale` : value(sel.area, f.id)
                return (
                  <div className={`f-fact ${on ? '' : 'off'}`} key={f.id}>
                    <span className="f-fact-label">{f.label}{!on && <em>not weighted</em>}</span>
                    <span className="f-fact-val">{v ?? (INC.includes(f.id) && noIncidentData(sel.area) ? <span className="muted">{NO_OPEN_DATA}</span> : THIN[f.id] ? <NAVal title={whyThin(sel.area, THIN[f.id]!)} /> : <span className="muted">no data</span>)}</span>
                    {v == null ? <span /> : gradeBox(sel, f.id, detailOf(sel.area, f.id))}
                    {v != null && f.id === 'crime' && <span className="f-fact-note">{incidentsWord(sel.area.violentCount, num)} in 12 mo</span>}
                    {v != null && f.id === 'property' && <span className="f-fact-note">{incidentsWord(sel.area.propertyCount, num)} in 12 mo</span>}
                    {v != null && f.id === 'yield' && <span className="f-fact-note">Rent {usd(sel.area.rent)}/mo · before costs</span>}
                  </div>
                )
              })}
            </div>
            {sel.area.listings && <ListingLine l={sel.area.listings} />}
            <div className="f-detail-actions">
              <WatchButton on={watched(sel.area)} onClick={() => toggleWatch(sel.area.key)} />
              <a className="ghost small f-more" href={`#/${city.id}/areas?area=${encodeURIComponent(sel.area.key)}`}>Detailed View</a>
            </div>
          </> : <p className="muted">No area selected.</p>}
        </section>
      </div>

      <section className="card f-rank">
        <header className="card-head"><div><h3>{showOnlyWatch ? `${listed.length} on watchlist` : `${scored.length} areas ranked`}</h3></div>
          {watchlist.length > 0 && <button className={`ghost small f-watchchip ${showOnlyWatch ? 'on' : ''}`} aria-pressed={showOnlyWatch} onClick={() => setWatchOnly(!watchOnly)}>★ Watchlist ({watchlist.length})</button>}
        </header>
        {scored.length === 0 ? <p className="muted">Nothing fits. Raise the price limit, lower the sales minimum, or weight at least one factor.</p> : (
          <div className="table-scroll f-table">
            <table className="data compact">
              <thead><tr>
                <th className="f-star-h" title="Watchlist" aria-label="Watchlist">★</th>
                <SortHead id="rank" label="#" sort={sort} onSort={onSort} />
                <SortHead id="name" label={city.areaNoun} sort={sort} onSort={onSort} />
                <SortHead id="score" label="Tier · score" sort={sort} onSort={onSort} />
                {active.map((f) => f.id === 'property'
                  ? <SortHeadTip key={f.id} id={f.id} label={propertyHead()} tip={PROPERTY_DEF} sort={sort} onSort={onSort} num className="f-inc-h" />
                  : <SortHead key={f.id} id={f.id} label={f.id === 'crime' ? 'Violent / 1k' : f.id === 'yield' ? 'Gross yield' : f.short} sort={sort} onSort={onSort} num className={f.id === 'crime' ? 'f-inc-h' : undefined} />)}
              </tr></thead>
              <tbody>
                {listed.map((s) => {
                  const sub = [s.area.group, zipsBeside(s.area.name, s.area.zips).join(' ')].filter(Boolean).join(' · ')
                  return (
                    <tr key={s.area.key} className={`click ${s.area.key === sel?.area.key ? 'sel' : ''}`} onClick={() => { setPicked(s.area.key); revealOnPhone(detailRef.current) }}>
                      <td className="f-star-c">{starButton(s.area)}</td>
                      <td className="rank">{s.rank}</td>
                      <td className="f-name" title={`${s.area.name}${sub ? ` · ${sub}` : ''}`}><b>{s.area.name}</b>{s.missing.length > 0 && <span className="f-inc" title={`No ${s.missing.map((f) => missingWord(s.area, f)).join(', ')}`}>*</span>}{sub && <span className="muted f-name-sub"> {sub}</span>}</td>
                      <td><span className="f-ts">{tierBadge(s.tier)}<b>{s.score}</b><span className="mini"><i style={{ width: `${s.score}%` }} /></span></span></td>
                      {active.map((f) => {
                        const v = value(s.area, f.id)
                        return (
                          <td key={f.id} className="num">
                            {v == null ? (INC.includes(f.id) && noIncidentData(s.area) ? <span className="f-nodata">{NO_OPEN_DATA}</span> : THIN[f.id] ? <NAVal title={whyThin(s.area, THIN[f.id]!)} /> : <span className="f-nodata">no data</span>) : <span className="f-cell">{v}{gradeBox(s, f.id, f.id === 'growth5' || f.id === 'growth1' ? detailOf(s.area, f.id) : null)}</span>}
                          </td>
                        )
                      })}
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {watchlist.length > 0 && <div className="f-pickbar" role="region" aria-label="Watchlist">
        <b>★ {watchlist.length} on watchlist</b>
        <button className="f-clear" onClick={() => { clearWatch(); setWatchOnly(false) }}>Clear</button>
        <a className="ghost small f-go" href={listingsHref(city.id, [], { watch: true })}>See listings →</a>
      </div>}
    </div>
  )
}

/** Current listing figures, kept to one plain line: they are not scored apart from a minor part of "Active market". */
function ListingLine({ l }: { l: Listings }) {
  const parts = [
    l.active != null && `${num(l.active)} for sale`,
    l.newListings != null && `${num(l.newListings)} newly listed`,
    l.priceCutShare != null && `${l.priceCutShare.toFixed(0)}% with a price cut`,
  ].filter(Boolean)
  if (!parts.length) return null
  return <p className="f-listings">Listings, {monthLabel(l.month)}: {parts.join(' · ')}</p>
}
