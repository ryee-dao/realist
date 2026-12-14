import '../styles/finder.css'
import { useDeferredValue, useEffect, useMemo, useRef, useState } from 'react'
import { Area, Areas, City, Grid, Listings, useData } from '../lib/data'
import { cssVar, Theme, useMedia } from '../lib/hooks'
import { andList, monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { isThin, sharePct } from '../lib/listingsCard'
import { incidentNoneLine, noIncidentData, NO_OPEN_DATA, gradeHollow, hollowStyle, hollowTip, propertyHead, PROPERTY_DEF, gradeTip, incidentsWord, Thin, whyThin, Graded, SPREAD_FLOOR_SD, gradeOf, gradeStyle, Fifth, FIFTH_MIN_POOL, FIFTH_WORDS, FIFTHS, fifthStyle, useRamp, WEAK_BELOW } from '../lib/grades'
import { goalFifthTip, goalLabel, effectiveWeights, Factor, factorsFor, goalPool, goalRank, goalScope, IDS, parseWeights, raw, Weights } from '../lib/goal'
import { useGoal } from '../lib/useGoal'
import { GoalPicker, WeightSliders } from '../components/GoalWeights'
import SectionMap, { escapeHtml, SectionFill } from '../components/SectionMap'
import { NAVal, revealOnPhone, Segmented, SortHead, SortHeadTip } from '../components/bits'
import { InfoTip } from '../components/InfoTip'
import { Fifths } from '../components/Fifths'
import { listingsHref, useWatchlist } from '../lib/areaPick'
import { noRanking, periods, Periods, spanNote } from '../lib/period'
import DatedAreas from '../components/DatedAreas'
import { RankList, YourAreas } from '../components/RankList'

// The goals, factors, weights, pool and ranking are shared with New listings (lib/goal.ts), so a fifth means the same
// on both pages; the chosen goal and weights are kept in this browser (lib/useGoal.ts).
/** Shown where a county's areas carry property incidents only (Alameda County). */
const VIOLENT_NONE = 'No violent incident figures: the published files don’t match official counts.'

// one method for every area: the change in the median sale price
const g5 = (a: Area) => a.change5y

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
/** The ranked list's words after a figure, where the factor's label does not fit ("2.6 violent per 1,000 residents"). */
const FIGURE_WORDS: Partial<Record<Factor, string>> = { crime: 'violent per 1,000 residents', property: 'property per 1,000 residents' }
/** The grade each factor shows (lib/grades.ts GRADED), for the N/A box's reason. */
const GRADED_OF: Partial<Record<Factor, Graded>> = { growth5: 'change5y', growth1: 'change1y', crime: 'violentRate', property: 'propertyRate' }
/** Factors whose figure is missing only for being too thin (too few sales or residents): shown as N/A. */
const THIN: Partial<Record<Factor, Thin>> = { growth1: 'change1y', growth5: 'change5y', crime: 'violent', property: 'property' }

interface Scored { area: Area; score: number; pctl: Partial<Record<Factor, number>>; missing: Factor[]; rank: number; fifth: Fifth; heavyWeak: boolean }
const INC: Factor[] = ['crime', 'property']
const howFor = (P: Periods) => [
  P.dated ? `Each area is ranked against the city on each factor, on ${P.tag12} figures.` : 'Each area is ranked against the city on each factor, today.',
  'A weak result on a heavily weighted factor pulls hard.',
  'Fifths: closest to your weights first.',
]
/** Under "By fifth": what a fifth is, in plain words (lib/grades.ts fifthOf). */
const FIFTH_LINE = 'Fifths split the ranked areas into five equal groups on the measures above, weighted for your goal. The rank is not a rating of the area.'
const cap = (s: string) => s[0].toUpperCase() + s.slice(1)

/** Optional URL seeds for screenshots and sharing: ?w=5,0,1,1,2,1,0 (lib/goal.ts LINK_ORDER) and ?must=crime,yield. */
function seed(): { w: Weights | null; must: Factor[]; inc: boolean } {
  const q = new URLSearchParams(window.location.search)
  const h = new URLSearchParams(window.location.hash.split('?')[1] ?? '')   // ?inc=1 also works after the hash route
  const w = parseWeights(q.get('w') ?? '')
  const must = (q.get('must') ?? '').split(',').filter((x): x is Factor => (IDS as string[]).includes(x))
  return { w, must, inc: (q.get('inc') ?? h.get('inc')) === '1' }
}
const SEED = seed()
/** Where sheets sit over the map (styles/finder.css, from 1000px): the goal and list column over its left, the selected
 *  area's sheet over its right (from 1280px) and the key over its foot. The room each covers, measured, so the city is
 *  fitted clear of them; null where the sheets stack under the map. */
function sheetPad(stage: HTMLElement | null): { left: number; right: number; top: number; bottom: number } | null {
  const rect = (sel: string) => stage?.querySelector(sel)?.getBoundingClientRect() ?? null
  const map = rect('.f-mapbox')
  if (!map) return null
  const across = (r: DOMRect | null) => !!r && r.left < map.right && r.right > map.left && r.top < map.bottom
  const side = rect('.f-sidecol'), detail = rect('.f-mapcard .f-detail'), key = rect('.f-legend')
  const sideOver = across(side) && side!.bottom > map.top, detailOver = across(detail) && detail!.bottom > map.top
  if (!sideOver && !detailOver) return null
  const keyOver = across(key) && key!.bottom > map.top
  return { left: sideOver ? Math.round(side!.right - map.left) + 16 : 16, right: detailOver ? Math.round(map.right - detail!.left) + 16 : 16,
    top: 16, bottom: keyOver ? Math.max(16, Math.round(map.bottom - key!.top) + 8) : 16 }
}

/** Where the newest prices are too old to rank areas for a buyer (lib/period.ts), the page is a dated comparison. */
export default function ScreenerPage({ city, theme }: { city: City; theme: Theme }) {
  return noRanking(city) ? <DatedAreas city={city} theme={theme} /> : <Ranker city={city} theme={theme} />
}

function Ranker({ city, theme }: { city: City; theme: Theme }) {
  const { data, error } = useData<Areas>(`${city.id}/areas.json`)
  const P = periods(city, data?.through ?? city.through)
  const FACTORS_HERE = factorsFor(P)
  const [must, setMust] = useState<Factor[]>(SEED.must)
  const [budget, setBudget] = useState('')
  const [minSales, setMinSales] = useState(30)
  const [picked, setPicked] = useState<string | null>(null)
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 }>({ key: 'rank', dir: 1 })
  const ramp = useRamp(theme)
  const detailRef = useRef<HTMLElement>(null)
  const tableRef = useRef<HTMLElement>(null)
  // the sheets' room over the map, re-measured when the stage changes size (a resize or a turn across the breakpoint)
  const stageRef = useRef<HTMLDivElement>(null)
  const [pad, setPad] = useState<{ left: number; right: number; top: number; bottom: number } | null>(null)
  useEffect(() => {
    const el = stageRef.current
    if (!el) return
    // where the stage starts on screen, 12px at least: from 1000px the map's height runs from there to 12px above the
    // screen's foot (finder.css --stage-above), so it fills the screen below the page head at the top and the screen
    // once pinned. Kept in the scroll handler itself, not a frame later, so the map's foot never lifts
    const above = () => el.style.setProperty('--stage-above', `${Math.max(12, Math.round(el.getBoundingClientRect().top))}px`)
    const measure = () => { above(); setPad((old) => { const p = sheetPad(el); return p?.left === old?.left && p?.right === old?.right && p?.top === old?.top && p?.bottom === old?.bottom ? old : p }) }
    measure()
    window.addEventListener('scroll', above, { passive: true })
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    if (el.parentElement) ro.observe(el.parentElement)   // the band above the stage grows (e.g. "Your areas" appears)
    return () => { window.removeEventListener('scroll', above); ro.disconnect() }
  }, [data != null])   // eslint-disable-line react-hooks/exhaustive-deps
  const [byFifth, setByFifth] = useState(false)   // the ranked list, or every area's chip grouped by fifth
  const [tableOpen, setTableOpen] = useState(false)   // the full table, one tap away
  // the selected area's sheet: over the map's right edge from 1280px, stacked beside the list under 1000px; between,
  // where the map is too narrow for it beside the column, in the column above the list (styles/finder.css)
  const detailOnMap = !useMedia('(min-width: 1000px) and (max-width: 1279.98px)')
  const [tuning, setTuning] = useState(false)   // the goal, sliders and limits open on "Change"
  // the watchlist: starred areas, kept in this browser, carried to New listings (lib/areaPick.ts)
  const [watchlist, toggleWatch] = useWatchlist(city.id)
  const [watchOnly, setWatchOnly] = useState(false)
  // Partial incident coverage (Alameda County: only some towns publish incidents). An area with no incident data is
  // never scored at the middle on incidents: either every area is ranked with incidents left out (incident weights not
  // offered, 0 for all), or only the areas with incident data are ranked, incidents offered (?inc=1 opens this).
  const partial = (city.context.incidentTowns?.length ?? 0) > 0
  const [incOnly, setIncOnly] = useState(SEED.inc)
  const incPool = partial && incOnly
  // The controls answer at once; the scoring, fifth list, map and table follow from these deferred copies, so a slider
  // drag or typing a price skips the in-between results instead of queueing a full re-render for each.
  // incidents and rent yield are offered where the city has them; elsewhere their weight counts as 0. With partial
  // incident coverage, incidents are offered only when the pool is the areas with incident data.
  // activity is not offered where counts are sales seen in tax records, not market volume (San Francisco)
  // (lib/goal.ts goalScope; its presets are rebalanced where no incident weight is offered)
  const { offered, presets } = useMemo(() => goalScope(city, data?.areas ?? [], incPool), [city, data, incPool])
  const goal = useGoal(presets, SEED.w)
  // a ?w= link sets the goal once, on the first Find areas of the visit; the link stays in the address, so without this
  // every later mount (another city, back from New listings) put the link's weights back over the goal chosen since
  useEffect(() => { SEED.w = null }, [])
  const { w } = goal
  const dw = useDeferredValue(w), dmust = useDeferredValue(must), dbudget = useDeferredValue(budget), dmin = useDeferredValue(minSales)
  const shown = FACTORS_HERE.filter((f) => offered(f.id))
  // ranks in the incident-data view cover only the covered towns' areas: said so wherever the rank shows
  const amongTowns = incPool && city.context.incidentTowns?.length ? `among ${andList(city.context.incidentTowns)}` : null
  const ew = useMemo(() => effectiveWeights(dw, offered), [dw, offered])

  // percentile of each area within the pool, per factor (lib/goal.ts goalPool)
  const pool = useMemo(() => goalPool(data?.areas ?? [], { max: parseFloat(dbudget) || Infinity, minSales: dmin, incPool }), [data, dbudget, dmin, incPool])

  const { scored, hidden } = useMemo(() => {
    const byKey = new Map(pool.map((r) => [r.key, r]))
    const r = goalRank(pool, ew, dmust.filter(offered))
    return {
      scored: r.ranked.map((x): Scored => ({ area: byKey.get(x.key)!.area, pctl: byKey.get(x.key)!.pctl, score: x.score, rank: x.rank, fifth: x.fifth, missing: x.incomplete, heavyWeak: x.heavyWeak })),
      hidden: r.hidden.map((h) => ({ area: byKey.get(h.key)!.area, reasons: h.reasons })),
    }
  }, [pool, ew, dmust, incPool])   // eslint-disable-line react-hooks/exhaustive-deps

  // the map: every area as a filled section, shaded by fifth; areas left out by the filters or must-haves are muted
  const { data: grid, error: gridError } = useData<Grid>(`${city.id}/grid.json`)
  const { fillOf, tipOf } = useMemo(() => {
    const list = data?.areas ?? []
    const byKey = new Map(scored.map((s) => [s.area.key, s]))
    const hiddenKeys = new Set(hidden.map((h) => h.area.key))
    const muted = cssVar('--paper')   // left out: blank paper, as an unsurveyed lot, with lot lines that show on paper
    const outEdge = cssVar('--line')
    return {
      fillOf: (ai: number): SectionFill | null => {
        const a = list[ai]
        if (!a) return null
        const s = byKey.get(a.key)
        // under FIFTH_MIN_POOL ranked areas no fifths are claimed: every ranked area takes the one strongest shade
        return s ? { color: fifthStyle(byKey.size >= FIFTH_MIN_POOL ? s.fifth : 1, ramp).background, opacity: 0.95 } : { color: muted, opacity: 0.9, edge: outEdge }
      },
      tipOf: (ai: number) => {
        const a = list[ai]
        if (!a) return ''
        const s = byKey.get(a.key)
        const name = `<b>${escapeHtml(a.name)}</b>`
        if (s) return `${name}<br>${scored.length >= FIFTH_MIN_POOL ? `${cap(FIFTH_WORDS[s.fifth])}, ` : ''}${s.rank} of ${scored.length}, score ${s.score}`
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

  if (!data) return <div className="loading">{error ? 'The areas could not be loaded. Check your connection and reload the page.' : 'Loading areas…'}</div>

  const active = shown.filter((f) => ew[f.id] > 0)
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
    return <button className={`${className} ${on ? 'on' : ''}`} aria-pressed={on} aria-label={on ? `Remove ${a.name} from your areas` : `Save ${a.name} to your areas`} title={on ? 'Saved: its listings are in New listings' : 'Save: follow its listings'}
      onClick={(e) => { e.stopPropagation(); toggleWatch(a.key) }}>{on ? '★' : '☆'}</button>
  }
  // a fifth's popover: where the area sits, the pool and the goal
  const fifthTip = (s: Scored) => goalFifthTip(s.fifth, scored.length, goalLabel(goal.preset, presets), city.name)
  // the grade square's instant popover, one line: what a letter is ranked on, or why N/A (with the count)
  const gradeBox = (s: Scored, f: Factor) => {
    const g = gradeOf(s.pctl[f])
    if (g == null) return <span className="f-nodata">{f === 'yield' && s.area.yield != null ? 'not graded' : THIN[f] ? '' : 'no data'}</span>
    const label = FACTORS_HERE.find((x) => x.id === f)!.label
    const id = GRADED_OF[f]
    const hollow = id != null && gradeHollow(s.area, id)      // few sales, or a small area with few incidents (lib/grades.ts gradeHollow)
    const head = hollow ? hollowTip(s.area, id!, g, f === 'growth1' && flat1)
      : id ? gradeTip(g, id, city.name) : `Better than ${s.pctl[f]}% of ranked areas for ${label.toLowerCase()}`
    const sq = <span className={`g-sq ${g === 'E' ? 'e' : ''} ${hollow ? 'hollow' : ''}`} style={hollow ? hollowStyle(g, ramp) : gradeStyle(g, ramp)}>{g}</span>
    return <span className="g-slot"><InfoTip tip={head} label={head}>{sq}</InfoTip></span>
  }

  // the goal's main figure for the ranked list ("14.4%"), named once under it ("Rental yield"); incident rates read as
  // what they are, per 1,000 residents (their factor labels, "Fewer violent incidents", would misread)
  const top = [...active].filter((f) => f.id !== 'price').sort((a, b) => ew[b.id] - ew[a.id])[0]
  const figure = (a: Area) => (top ? value(a, top.id) : null)
  const figureLabel = top ? cap(FIGURE_WORDS[top.id] ?? top.label.toLowerCase()) : null
  // a tap on a row or chip: select it, and on a phone bring its card into view (the map and keyboard select only)
  const openArea = (key: string) => { setPicked(key); revealOnPhone(detailRef.current) }
  const goalWords = goalLabel(goal.preset, presets).toLowerCase()
  // the goal's "?" help: how ranking works, the median price's window and what a star does (once said under the list)
  const medianWindow = `12 months to ${monthLabel((data.through ?? city.through).slice(0, 7))}`
  const helpTip = [...howFor(P), `Median prices cover the ${medianWindow}.`, 'Star an area to follow its homes for sale.'].join(' ')
  const fifthsShown = scored.length >= FIFTH_MIN_POOL
  // the page's one sentence under the heading: what is ranked, and from what (the footer's sales count)
  const noun = city.areaNoun.toLowerCase()
  const from = [`${city.rows.toLocaleString('en-US')} ${city.name} home sales`, offered('yield') && 'rents', (offered('crime') || offered('property')) && 'police incident reports'].filter(Boolean) as string[]
  const lede = `See where to buy, ${noun} by ${noun}: every one ranked for your goal from ${andList(from)}.`
  // the table opens under the map, out of sight on a wide screen: bring it into view
  const toggleTable = () => { const open = !tableOpen; setTableOpen(open); if (open) requestAnimationFrame(() => tableRef.current?.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })) }

  const detailSheet = (
    <section className="f-sheet f-detail" ref={detailRef}>
      {sel ? <>
        <header className="f-detail-head">
          <div className="f-detail-title">
            <h2><i className="f-flag" aria-hidden="true" />{sel.area.name}</h2>
            <div className="f-standing">
              <Fifths fifth={sel.fifth} n={scored.length} tip={fifthTip(sel)} />
              <span>{sel.rank} of {scored.length} for {goalWords}{amongTowns && <span className="f-among"> {amongTowns}</span>}</span>
            </div>
            <div className="muted f-sub">
              {sel.area.group && <span>{sel.area.group}</span>}
              {zipsBeside(sel.area.name, sel.area.zips).length > 0 && <span className="f-zips">{zipsBeside(sel.area.name, sel.area.zips).join(' ')}</span>}
            </div>
          </div>
          <div className="f-detail-score"><b>{sel.score}</b><span>score</span></div>
        </header>
        {(sel.heavyWeak || sel.missing.length > 0) && (
          <div className="f-why">
            {sel.heavyWeak && <span>Weak on a heavily weighted measure</span>}
            {sel.missing.length > 0 && <span className="f-warn">No {sel.missing.map((f) => missingWord(sel.area, f)).join(', ')}</span>}
          </div>
        )}
        <div className="f-facts">
          {shown.map((f) => {
            const on = ew[f.id] > 0
            const v = f.id === 'activity' && sel.area.listings?.active != null ? `${num(sel.area.sales12)} sold, ${num(sel.area.listings.active)} for sale` : value(sel.area, f.id)
            return (
              <div className={`f-fact ${on ? '' : 'off'}`} key={f.id}>
                <span className="f-fact-label">{f.label}{!on && <em>not weighted</em>}</span>
                <span className="f-fact-val">{v ?? (INC.includes(f.id) && noIncidentData(sel.area) ? <span className="muted">{NO_OPEN_DATA}</span> : THIN[f.id] ? <NAVal title={whyThin(sel.area, THIN[f.id]!)} /> : <span className="muted">no data</span>)}</span>
                {v == null ? <span /> : gradeBox(sel, f.id)}
                {v != null && f.id === 'crime' && <span className="f-fact-note">{incidentsWord(sel.area.violentCount, num)} in 12 months</span>}
                {v != null && f.id === 'property' && <span className="f-fact-note">{incidentsWord(sel.area.propertyCount, num)} in 12 months</span>}
                {v != null && f.id === 'yield' && <span className="f-fact-note">Rent {usd(sel.area.rent)} a month, before costs</span>}
              </div>
            )
          })}
        </div>
        {sel.area.listings && <ListingLine l={sel.area.listings} />}
        <div className="f-detail-actions">
          <a className="f-open" href={`#/${city.id}/areas?area=${encodeURIComponent(sel.area.key)}`}>Detailed view</a>
          <button className={`ghost sv-save ${watched(sel.area) ? 'on' : ''}`} aria-pressed={watched(sel.area)} onClick={() => toggleWatch(sel.area.key)}>{watched(sel.area) ? 'Saved ✓' : 'Save area'}</button>
        </div>
      </> : <p className="muted">No area selected.</p>}
    </section>
  )
  return (
    <div className="finder">
      <p className="f-lede">{lede}</p>
      <YourAreas list={watchlist} nameOf={(k) => data.areas.find((x) => x.key === k)?.name ?? k} remove={toggleWatch} href={listingsHref(city.id, [], { watch: true })} />

      {/* wide screens: the goal and ranked list in a column at the left, the map card beside them held in view as the
          page scrolls, with its key and the selected area's sheet over it; narrower, the map on top and the sheets under
          it (styles/finder.css; .f-mapcard is display: contents there) */}
      <div className="f-stage" ref={stageRef}>

        {/* laid over the map from 1000px (styles/finder.css): the goal in its own small sheet, the ranked list in the
            sheet under it and the all-areas table when open, running down the page over the pinned map */}
        <div className="f-over">
        <div className="f-sidecol">
          <section className={`f-sheet f-goalsheet f-controls ${tuning ? 'open' : ''}`} aria-label="Your goal">
            <div className="lc-goal-line f-goalline">
              <span className="f-goalname">Ranked for <b>{goalWords}</b>{budget && <>, up to ${Number(budget).toLocaleString('en-US')}</>}
                <InfoTip tip={helpTip} label="How ranking works" className="f-goal-q"><span className="q-mark" aria-hidden="true">?</span></InfoTip></span>
              <button className="lc-link" aria-expanded={tuning} onClick={() => setTuning(!tuning)}>{tuning ? 'Done' : 'Change'}</button>
              {hidden.length > 0 && <span className="f-hidden muted" title={hiddenTip}>{hidden.length} hidden by must-haves</span>}
            </div>
            {tuning && <>
              <GoalPicker goal={{ ...goal, choose: (id) => { goal.choose(id); setMust([]) } }} presets={presets} />
              <div className="f-inputs">
                <label className="field f-inline"><span>Max price ($)</span>
                  <input id="scr-budget" inputMode="numeric" value={budget} onChange={(e) => setBudget(e.target.value.replace(/[^\d]/g, ''))} placeholder="No limit" /></label>
                <label className="field f-inline"><span>Min sales / yr</span>
                  <select id="scr-min" value={minSales} onChange={(e) => setMinSales(+e.target.value)}>{[12, 30, 60, 120, 250].map((n) => <option key={n} value={n}>{n}</option>)}</select></label>
              </div>
              <WeightSliders factors={shown} goal={goal} must={{ on: must, toggle: toggleMust }} />
              <p className="f-goal">0 ignores a factor, must hides its bottom {WEAK_BELOW}%</p>
              {partial && <div className="f-ranked">
                <span className="f-ranked-label">Ranked:</span>
                <Segmented label="Ranked" value={incPool ? 'inc' : 'all'} onChange={(v) => { setIncOnly(v === 'inc'); setPicked(null) }}
                  options={[{ id: 'all', label: `All ${data.areas.length} areas` }, { id: 'inc', label: `${data.areas.filter((a) => !noIncidentData(a)).length} with incident data` }]} />
                {incidentNoneLine(city.context) && <p className="muted f-ranked-none">{incidentNoneLine(city.context)}</p>}
                {city.context.violentRate == null && <p className="muted f-ranked-none">{VIOLENT_NONE}</p>}
              </div>}
              <div className="f-how">
                <details><summary>How scoring works</summary><span className="f-how-body">{howFor(P).map((l) => <span key={l}>{l}</span>)}</span></details>
              </div>
            </>}
          </section>

          {!detailOnMap && detailSheet}

          <section className="f-sheet f-side">
            {scored.length > 0 && !byFifth && <RankList rows={scored} selKey={sel?.area.key} select={setPicked} open={openArea} onFifths={fifthsShown ? () => setByFifth(true) : undefined}
              medianWindow={medianWindow}
              figure={figure} figureLabel={figureLabel} mark={(a) => starButton(a, 'sv-star tv-star')} />}
            {scored.length > 0 && byFifth && (
              <div className="f-fifthlist">
                <header className="f-fifthlist-head">
                  <h3>Best matches first{amongTowns && <span className="f-among"> {amongTowns}</span>} <InfoTip tip={FIFTH_LINE} label="About ranks"><span className="q-mark" aria-hidden="true">?</span></InfoTip></h3>
                  <button className="ghost small" onClick={() => setByFifth(false)}>Back to list</button>
                  {P.dated && <p>On {P.tag12} prices, the newest published</p>}
                  {spanNote(city, data?.through) && <p>{spanNote(city, data?.through)}</p>}
                </header>
                <div className="f-fifths">
                  {/* under FIFTH_MIN_POOL ranked areas, one group in rank order: a fifth of so few would not read true */}
                  {(fifthsShown ? FIFTHS : [null]).map((t) => {
                    const list = t == null ? scored : scored.filter((s) => s.fifth === t)
                    return (
                      <div className={`f-fifth-row ${t == null ? 'all' : ''}`} key={t ?? 'all'}>
                        {t != null && <Fifths fifth={t} n={scored.length} />}
                        <div className="f-chips">
                          {list.length === 0 && <span className="muted">none</span>}
                          {list.map((s) => (
                            <span key={s.area.key} className={`sv-pair ${watched(s.area) ? 'saved' : ''} ${s.area.key === sel?.area.key ? 'sel' : ''}`}>
                              <button className={`f-chip sv-chip ${s.area.key === sel?.area.key ? 'on' : ''}`} aria-current={s.area.key === sel?.area.key ? 'true' : undefined}
                                onClick={() => openArea(s.area.key)} title={`${s.rank} of ${scored.length}, score ${s.score}`}>
                                {s.area.name}
                              </button>
                              {starButton(s.area, 'sv-star')}
                            </span>
                          ))}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            )}
            {scored.length === 0 && <p className="muted">Nothing fits. Raise the price limit, lower the sales minimum, or weight at least one factor.</p>}
            {scored.length > 0 && <button className="lc-link f-tablebtn" aria-expanded={tableOpen} onClick={toggleTable}>{tableOpen ? 'Hide the table' : `See all ${scored.length} areas in a table`}</button>}
          </section>
        </div>

          {tableOpen && <section className="card f-rank" ref={tableRef}>
            <header className="card-head"><div><h3>{showOnlyWatch ? `${listed.length} of your areas` : `${scored.length} areas ranked`}</h3></div>
              {watchlist.length > 0 && <button className={`ghost small f-watchchip ${showOnlyWatch ? 'on' : ''}`} aria-pressed={showOnlyWatch} onClick={() => setWatchOnly(!watchOnly)}>★ Your areas ({watchlist.length})</button>}
            </header>
            {scored.length === 0 ? <p className="muted">Nothing fits. Raise the price limit, lower the sales minimum, or weight at least one factor.</p> : (
              <div className="table-scroll f-table">
                <table className="data compact">
                  <thead><tr>
                    <th className="f-star-h" title="Your areas" aria-label="Save">★</th>
                    <SortHead id="rank" label="#" sort={sort} onSort={onSort} />
                    <SortHead id="name" label={city.areaNoun} sort={sort} onSort={onSort} />
                    <SortHead id="score" label="Fifth, score" sort={sort} onSort={onSort} />
                    {active.map((f) => f.id === 'property'
                      ? <SortHeadTip key={f.id} id={f.id} label={propertyHead()} tip={PROPERTY_DEF} sort={sort} onSort={onSort} num className="f-inc-h" />
                      : <SortHead key={f.id} id={f.id} label={f.id === 'crime' ? 'Violent / 1k' : f.id === 'yield' ? 'Gross yield' : f.short} sort={sort} onSort={onSort} num className={f.id === 'crime' ? 'f-inc-h' : undefined} />)}
                  </tr></thead>
                  <tbody>
                    {listed.map((s) => {
                      const sub = [s.area.group, zipsBeside(s.area.name, s.area.zips).join(' ')].filter(Boolean).join(', ')
                      return (
                        <tr key={s.area.key} className={`click ${s.area.key === sel?.area.key ? 'sel' : ''}`} onClick={() => openArea(s.area.key)}>
                          <td className="f-star-c">{starButton(s.area)}</td>
                          <td className="rank">{s.rank}</td>
                          <td className="f-name" title={`${s.area.name}${sub ? `, ${sub}` : ''}`}><b>{s.area.name}</b>{s.missing.length > 0 && <span className="f-inc" title={`No ${s.missing.map((f) => missingWord(s.area, f)).join(', ')}`}>*</span>}{sub && <span className="muted f-name-sub"> {sub}</span>}</td>
                          <td><span className="f-ts"><Fifths fifth={s.fifth} n={scored.length} tip={fifthTip(s)} words={false} /><b>{s.score}</b><span className="mini"><i style={{ width: `${s.score}%` }} /></span></span></td>
                          {active.map((f) => {
                            const v = value(s.area, f.id)
                            return (
                              <td key={f.id} className="num">
                                {v == null ? (INC.includes(f.id) && noIncidentData(s.area) ? <span className="f-nodata">{NO_OPEN_DATA}</span> : THIN[f.id] ? <NAVal title={whyThin(s.area, THIN[f.id]!)} /> : <span className="f-nodata">no data</span>) : <span className="f-cell">{v}{gradeBox(s, f.id)}</span>}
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
          </section>}
        </div>

        <div className="f-mapcard">
          <div className="f-mapbox">
            {grid ? <SectionMap city={city} theme={theme} grid={grid} fillOf={fillOf} tipOf={tipOf} className="f-map"
                look={{ plat: true, pad: pad ?? undefined }}
                selected={sel ? data.areas.indexOf(sel.area) : null} marked={markedIdx}
                onSelect={(ai) => { const a = data.areas[ai]; if (a && scored.some((s) => s.area.key === a.key)) setPicked(a.key) }} />
              : <div className="map f-map loading">{gridError ? 'The map could not be loaded. Check your connection and reload the page.' : 'Loading the map…'}</div>}
          </div>

          <div className="f-sheet f-legend map-legend">
            <b>Rank for {goalWords}</b>
            {fifthsShown ? <>
              <span className="f-ramp" role="img" aria-label="Five shades, bottom fifth lightest, top fifth darkest">{[...FIFTHS].reverse().map((t) => <i key={t} title={cap(FIFTH_WORDS[t])} style={{ background: fifthStyle(t, ramp).background }} />)}</span>
              <span className="f-ramp-ends"><span>Bottom fifth</span><span>Top fifth</span></span>
            </> : <span><i className="key-box" style={{ background: fifthStyle(1, ramp).background }} />Ranked</span>}
            <span><i className="key-box f-key-out" />Left out</span>
            <span><i className="key-box f-key-sel" />Selected area</span>
            {watchlist.length > 0 && <span><i className="key-box f-key-watch" />Your areas</span>}
          </div>

          {detailOnMap && detailSheet}

        </div>
      </div>

    </div>
  )
}

/** Current listing figures, kept to one plain line: they are not scored apart from a minor part of "Active market". */
function ListingLine({ l }: { l: Listings }) {
  const parts = [
    l.active != null && `${num(l.active)} for sale`,
    l.newListings != null && `${num(l.newListings)} newly listed`,
    l.priceCutShare != null && `${sharePct(l.priceCutShare / 100)} with a price cut${isThin(l, 'priceCutShare') ? ' (small sample)' : ''}`,
  ].filter((p): p is string => !!p)
  if (!parts.length) return null
  return <p className="f-listings">Listings, {monthLabel(l.month)}: {andList(parts)}</p>
}
