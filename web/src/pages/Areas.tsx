import '../styles/finder.css'
import '../styles/areas.css'
import { Fragment, ReactNode, startTransition, useEffect, useMemo, useRef, useState } from 'react'
import { MiniBar, Tip } from '../components/MiniBar'
import { Area, Areas, City, Listings, useData } from '../lib/data'
import { Theme, cssVar } from '../lib/hooks'
import { monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { rentLines, rentMuted, rentValue, yieldHead, yieldOn, yieldRange, yieldRentLine } from '../lib/rent'
import MapView, { classOf, MapPoint, quintiles, SCALE } from '../components/MapView'
import LineChart from '../charts/LineChart'
import Sparkline from '../charts/Sparkline'
import { NAVal, revealOnPhone, Segmented, WatchButton, SortHead, SortHeadTip } from '../components/bits'
import { useWatchlist } from '../lib/areaPick'
import { periods, spanNote, tiersShown } from '../lib/period'
import { InfoTip } from '../components/InfoTip'
import { areaStandings, BUYER_LABEL, BUYER_TIP, buyerAbove, buyerLevel, buyerMore, buyerTimes, change5Range, changeClear, growthSure, growth1Sure, gradedYield, gradeOf, gradeHollow, gradeStyle, Graded, hollowLine, hollowStyle, hollowTip, incidentChange, incidentMuted, incidentsWord, PROPERTY_DEF, propertyHead, gradeTip, whyThin, noIncidentData, NO_OPEN_DATA, Ramp, SPREAD_FLOOR_SD, Standing, Tier, TIER_TIP, tierStyle, useRamp, yieldNotes } from '../lib/grades'

type Metric = 'price' | 'change' | 'yield' | 'violent' | 'property'
type SortKey = 'tier' | 'name' | 'median12' | 'medianYoY' | 'change5y' | 'ppsf12' | 'sales12' | 'rent' | 'yield' | 'violentRate' | 'propertyRate'
/** Price change, one method for every area: the change in the median sale price (1 and 5 years). */
const growth1 = (a: Area) => a.medianYoY
const growth5 = (a: Area) => a.change5y
const sortValue = (a: Area, k: Exclude<SortKey, 'tier'>) => a[k]
const rateTip = (a: Area) => (a.violentCount == null ? null : `${incidentsWord(a.violentCount, num)} in 12 months`)
const propertyTip = (a: Area) => (a.propertyCount == null ? null : `${incidentsWord(a.propertyCount, num)} in 12 months`)
/** "−3% to +15%": the 1-year change's range, where the engine gives one. */
const range1 = (a: Area) => (a.medianYoYLow != null && a.medianYoYHigh != null ? `${pct(a.medianYoYLow, 0)} to ${pct(a.medianYoYHigh, 0)}` : null)
/** The 1-year change map shows only whether a change is clear: down, too few sales to tell, up (classes 0, 2, 4). */
const CHANGE_BOUNDS = [-1, -1, 0, 0, 1]
const CHANGE_KEYS: [number, string][] = [[0, 'Down'], [2, 'No clear change'], [4, 'Up']]
/** Citywide price growth, by change in median (and by homes that sold twice, shown beside it). */
interface CityGrowth { repeat1: number | null; repeat5: number | null; median1: number | null; median5: number | null; spread1?: number | null }
type AreasData = Areas & { cityGrowth?: CityGrowth }
const METRICS: { id: Metric; label: string; title: string; ramp: string; value: (a: Area) => number | null; fmt: (v: number) => string }[] = [
  { id: 'price', label: 'Price', title: 'Median sale price', ramp: SCALE.price, value: (a) => a.median12, fmt: usdCompact },
  { id: 'change', label: '1-yr change', title: 'One-year price change', ramp: 'pchg', value: (a) => { const c = changeClear(a); return c == null ? null : c === 'up' ? 1 : c === 'down' ? -1 : 0 }, fmt: (v) => pct(v) },
  { id: 'yield', label: 'Rent yield', title: 'Gross rental yield', ramp: 'seq', value: (a) => a.yield, fmt: (v) => `${v.toFixed(1)}%` },
  { id: 'violent', label: 'Violent', title: 'Violent incidents per 1,000 residents', ramp: SCALE.incidents, value: (a) => a.violentRate, fmt: (v) => v.toFixed(1) },
  { id: 'property', label: 'Property', title: 'Property incidents per 1,000 residents', ramp: SCALE.incidents, value: (a) => a.propertyRate, fmt: (v) => v.toFixed(1) },
]

const LEGEND_ENDS: Partial<Record<Metric, [string, string]>> = {
  price: ['Lower', 'higher price'],
  violent: ['Fewer', 'more incidents per 1,000 residents'],
  property: ['Fewer', 'more property incidents'],
}

/** The area to open, from the hash query: #/<city>/areas?area=<area key, URL-encoded> (an area name also works). */
const areaParam = () => new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('area')

/** Keep ?area= in the hash in step with the open area, without a new history entry or a route change. */
function writeAreaParam(key: string | null) {
  const [route, query = ''] = window.location.hash.split('?')
  const params = new URLSearchParams(query)
  if (key) params.set('area', key)
  else params.delete('area')
  const qs = params.toString()
  window.history.replaceState(window.history.state, '', `${window.location.pathname}${window.location.search}${route}${qs ? `?${qs}` : ''}`)
}

export default function AreasPage({ city, theme }: { city: City; theme: Theme }) {
  const { data } = useData<AreasData>(`${city.id}/areas.json`)
  const [metric, setMetric] = useState<Metric>(() => METRICS.find((m) => m.id === new URLSearchParams(window.location.search).get('metric'))?.id ?? 'price')
  const [picked, setPickedState] = useState<string | null>(areaParam)
  const fromLink = useRef(picked != null)
  const setPicked = (key: string | null) => { setPickedState(key); writeAreaParam(key) }
  useEffect(() => {
    const on = () => setPickedState(areaParam())
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  // San Francisco: the 12 months lie in a provisional year and counts are sales seen in tax records, so no area-level
  // count is shown (circles are one size, no Homes sold column or row)
  const noCounts = !!city.countsNotVolume
  // no floor area on record anywhere in the city (Alameda County): no $/sq ft column
  const noSize = !!data && !data.areas.some((a) => a.ppsf12 != null)
  // old data: periods are named, not "last 12 months" (lib/period.ts); very old: no buyer tier (Find areas says why)
  const P = periods(city, data?.through ?? city.through)
  const noTier = !tiersShown(city)
  const metricLabel = (m: typeof METRICS[number]) => (m.id === 'change' && P.dated ? `Change ${P.span1}` : m.id === 'yield' && cx.yieldYear ? `Yield ${cx.yieldYear}` : m.label)
  const metricTitle = (m: typeof METRICS[number]) => (m.id === 'change' && P.dated ? `Price change, ${P.span1}` : m.id === 'price' && P.dated ? `Median sale price, ${P.tag12}`
    : m.id === 'yield' ? yieldHead(cx, m.title) : m.title)
  // columns and colourings the city has no figure for at all: violent incidents (none published), rent yield (switched off)
  const cx = city.context
  const showViolent = cx.violentRate != null, showProperty = cx.propertyRate != null, showYield = yieldOn(cx)
  const metricOn = (id: Metric) => (id === 'violent' ? showViolent : id === 'property' ? showProperty : id === 'yield' ? showYield : true)
  const [sort, setSort] = useState<{ key: SortKey; dir: 1 | -1 }>({ key: noCounts ? 'median12' : 'sales12', dir: -1 })
  const [query, setQuery] = useState('')
  // The map is made before areas.json arrives (its tiles are what a visitor waits for); the circles follow the data.
  // The table sits below the map: it is drawn just after the map and detail are on screen, in an interruptible render.
  const [tableOn, setTableOn] = useState(false)
  useEffect(() => {
    if (!data) return
    const t = setTimeout(() => startTransition(() => setTableOn(true)), 0)
    return () => clearTimeout(t)
  }, [data])

  const areas = data?.areas ?? []
  const M = METRICS.find((m) => m.id === metric)!
  const bounds = useMemo(() => metric === 'change' ? CHANGE_BOUNDS : quintiles(areas.map(M.value).filter((v): v is number => v != null)), [areas, metric])   // eslint-disable-line react-hooks/exhaustive-deps
  const maxSales = Math.max(1, ...areas.map((a) => a.sales12))
  const ramp = useRamp(theme)

  // percentile of each area within the city on each graded measure, then an even-weight blend and tier (lib/grades.ts)
  // where the newest prices are too old to rank (noTier: San Francisco), no grade rests on them or on that period's
  // sales; current figures (incidents) keep theirs
  const standing = useMemo(() => {
    const s = areaStandings(areas)
    if (noTier) s.forEach((x) => { for (const id of STALE_GRADES) delete x.pctl[id] })
    return s
  }, [areas, noTier])

  const points: MapPoint[] = useMemo(() => {
    const out: MapPoint[] = []
    for (const a of areas) {
      const v = M.value(a)
      if (a.lat == null || a.lon == null || v == null) continue
      out.push({
        id: a.key, lat: a.lat, lon: a.lon, radius: noCounts ? 10 : 5 + Math.sqrt(a.sales12 / maxSales) * 13,
        color: cssVar(`--${M.ramp}-${classOf(v, bounds) + 1}`),
        tip: `${a.name}${a.group ? ` (${a.group})` : ''}: ${M.id === 'price' ? '' : M.id === 'change' ? `${P.dated ? `change ${P.span1}` : '1-yr change'} ${pct(a.medianYoY)} · ` : `${M.label.toLowerCase()} ${M.fmt(v)} · `}${city.priceSource ? '≈' : ''}${usd(a.median12)} median${noCounts ? '' : `, ${num(a.sales12)} sold`}`,
      })
    }
    return out.sort((a, b) => b.radius - a.radius)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [areas, metric, bounds, theme])

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = areas.filter((a) => !q || `${a.name} ${a.group} ${(a.zips ?? []).join(' ')}`.toLowerCase().includes(q))
    return list.sort((a, b) => {
      const [x, y] = sort.key === 'tier' ? [standing.get(a.key)?.blend, standing.get(b.key)?.blend] : [sortValue(a, sort.key), sortValue(b, sort.key)]
      if (x == null) return 1
      if (y == null) return -1
      return (typeof x === 'string' ? x.localeCompare(y as string) : (x as number) - (y as number)) * sort.dir
    })
  }, [areas, sort, query, standing])

  const linked = picked == null ? null : areas.find((a) => a.key === picked) ?? areas.find((a) => a.name.toLowerCase() === picked.toLowerCase()) ?? null
  // opened from a link on a narrow screen: the detail sits below the map, so bring it into view once
  useEffect(() => {
    if (!linked || !fromLink.current || !tableOn) return   // once the table is in, so the page is its full length
    fromLink.current = false
    if (window.innerWidth < 900) document.querySelector('.a-detail')?.scrollIntoView({ block: 'start' })
  }, [linked, tableOn])

  const sel = linked ?? areas[0] ?? null   // open on the busiest area
  const onSort = (key: SortKey) => setSort((s) => ({ key, dir: s.key === key ? (s.dir === 1 ? -1 : 1) : key === 'name' ? 1 : -1 }))
  const noun = city.areaNoun.toLowerCase()
  const flat1 = (data?.cityGrowth?.spread1 ?? 1) <= SPREAD_FLOOR_SD
  const G = (a: Area, id: Graded, more?: string | null) => { const p = standing.get(a.key)?.pctl[id], g = gradeOf(p)
    return <GradeMark ramp={ramp} p={p} id={id} city={city.name} hollow={gradeHollow(a, id)} reason={g && hollowTip(a, id, g, id === 'change1y' && flat1)} more={more} /> }

  return (
    <>
      <div className="split">
        <section className="card a-map-card">
          <header className="card-head">
            <div><h3>{metricTitle(M)} by {noun}</h3>
              <p>{noCounts ? 'Tap a circle for details.' : `Bigger circle = more homes sold ${P.in12}. Tap one for details.`}</p></div>
            {/* a colouring no area has a figure for (San Francisco: rent, incidents) is not offered */}
            <Segmented label="Map colour" value={metric} onChange={setMetric}
              options={METRICS.filter((m) => (m.id === metric || areas.some((a) => m.value(a) != null)) && metricOn(m.id)).map((m) => ({ id: m.id, label: metricLabel(m) }))} />
          </header>
          <MapView center={city.center} zoom={city.zoom} points={points} theme={theme} selected={sel?.key ?? null} onSelect={(id) => { setPicked(String(id)); revealOnPhone(document.querySelector('.a-detail')) }} />
          {data && <div className="map-legend">
            {LEGEND_ENDS[metric] && <span className="muted">{LEGEND_ENDS[metric]![0]}</span>}
            {metric === 'change' ? CHANGE_KEYS.map(([i, label]) => (
              <span key={i}><i className="key-box" style={{ background: `var(--${M.ramp}-${i + 1})` }} />{label}</span>
            )) : [0, 1, 2, 3, 4].map((i) => (
              <span key={i}><i className="key-box" style={{ background: `var(--${M.ramp}-${i + 1})` }} />
                {`${i === 0 ? 'up to' : M.fmt(bounds[i - 1]) + ' –'} ${M.fmt(bounds[i])}`}</span>
            ))}
            {LEGEND_ENDS[metric] && <span className="muted">{LEGEND_ENDS[metric]![1]}</span>}
          </div>}
        </section>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 14, minWidth: 0 }}>
          {!data ? <div className="loading">Loading areas…</div> : sel ? <AreaDetail area={sel} data={data} city={city} ramp={ramp} standing={standing.get(sel.key)} onClose={() => setPicked(null)} P={P} noTier={noTier} /> : (
            <section className="card">
              <header className="card-head"><div><h3>Pick an area</h3><p>Select a circle on the map or a row in the table to see its price trend, sales volume and how it compares with the city.</p></div></header>
              <dl className="kv">
                <dt>Areas tracked</dt><dd>{areas.length}</dd>
                <dt>Highest median</dt><dd>{top(areas, 1)}</dd>
                <dt>Lowest median</dt><dd>{top(areas, -1)}</dd>
                <dt>City median, {P.tag12}</dt><dd>{usd(city.kpi.median12)}</dd>
              </dl>
            </section>
          )}
        </div>
      </div>

      {data && <section className="card a-table-card">
        <header className="card-head">
          <div><h3>All areas</h3><p>{P.dated ? `Prices of ${P.tag12}` : 'Last 12 months'}{!noTier && <> · <a href={`#/${city.id}/find`}>weight the tier yourself</a></>}</p></div>
          <label className="field"><span>Find an area</span><input id="area-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or ZIP" /></label>
        </header>
        <div className="table-scroll" style={{ maxHeight: 560 }}>
          <table className="data">
            <thead><tr>
              <SortHead id="name" label={city.areaNoun} sort={sort} onSort={onSort} />
              {!noTier && <th className="a-tier-col" title={TIER_TIP} aria-sort={sort.key === 'tier' ? (sort.dir === 1 ? 'ascending' : 'descending') : 'none'}>
                <button className="sort" onClick={() => onSort('tier')}>Tier<span className="sort-mark">{sort.key === 'tier' ? (sort.dir === 1 ? '↑' : '↓') : ''}</span></button>
              </th>}
              <SortHead id="median12" label="Median price" sort={sort} onSort={onSort} num />
              <SortHead id="medianYoY" label={P.growth1} sort={sort} onSort={onSort} num />
              <SortHead id="change5y" label={P.growth5} sort={sort} onSort={onSort} num />
              {!noSize && <SortHead id="ppsf12" label="$/sq ft" sort={sort} onSort={onSort} num />}
              {!noCounts && <SortHead id="sales12" label="Homes sold" sort={sort} onSort={onSort} num />}
              <SortHead id="rent" label="Rent / mo" sort={sort} onSort={onSort} num />
              {showYield && <SortHead id="yield" label={yieldHead(cx)} sort={sort} onSort={onSort} num />}
              {showViolent && (cx.violentNote ? <SortHeadTip id="violentRate" label="Violent / 1k" tip={cx.violentNote} sort={sort} onSort={onSort} num />
                : <SortHead id="violentRate" label="Violent / 1k" sort={sort} onSort={onSort} num />)}
              {showProperty && <SortHeadTip id="propertyRate" label={propertyHead()} tip={PROPERTY_DEF} sort={sort} onSort={onSort} num />}
              <th>Trend</th>
            </tr></thead>
            <tbody>
              {tableOn && rows.map((a) => (
                <tr key={a.key} className={`click ${a.key === sel?.key ? 'sel' : ''}`} onClick={() => { setPicked(a.key); revealOnPhone(document.querySelector('.a-detail')) }}>
                  <td><b>{a.name}</b>{a.group && <span className="muted"> {a.group}</span>}{zipsBeside(a.name, a.zips).length > 0 && <span className="muted a-zip">{zipsBeside(a.name, a.zips).join(', ')}</span>}</td>
                  {!noTier && <td className="a-tier-col"><TierMark ramp={ramp} tier={standing.get(a.key)?.tier ?? null} /></td>}
                  <td className="num">{usd(a.median12)}</td>
                  <td className="num">{growth1(a) == null ? <NAVal title={whyThin(a, 'change1y')} /> : pct(growth1(a))}{G(a, 'change1y', range1(a) && `Range ${range1(a)}`)}</td>
                  <td className="num">{growth5(a) == null ? <NAVal title={[whyThin(a, 'change5y'), sameHome(a.repeat5, 0)].filter(Boolean).join(' · ') || null} /> : pct(growth5(a), 0)}{G(a, 'change5y', [change5Range(a) && `Range ${change5Range(a)}`, sameHome(a.repeat5, 0)].filter(Boolean).join(' · '))}</td>
                  {!noSize && <td className="num">{a.ppsf12 == null ? '–' : usd(a.ppsf12)}</td>}
                  {!noCounts && <td className="num">{num(a.sales12)}{G(a, 'sales12')}</td>}
                  <td className={`num ${rentMuted(a) ? 'a-unclear' : ''}`} title={a.rent == null ? undefined : rentLines(a).join('\n')}>{a.rent == null ? '–' : usd(a.rent)}</td>
                  {showYield && <td className={`num ${yieldNotes(a).length && gradedYield(a) == null ? 'a-unclear' : ''}`} title={yieldRentLine(a) ?? undefined}>{a.yield == null ? '–' : `${a.yield.toFixed(1)}%`}{G(a, 'yield', yieldRange(a) && `Range ${yieldRange(a)}`)}</td>}
                  {showViolent && <td className="num">{noIncidentData(a) ? <span className="a-unclear">{NO_OPEN_DATA}</span> : <>{a.violentRate == null ? <NAVal title={whyThin(a, 'violent')} /> : a.violentRate.toFixed(1)}{G(a, 'violentRate', rateTip(a))}</>}</td>}
                  {showProperty && <td className="num">{noIncidentData(a) ? <span className="a-unclear">{NO_OPEN_DATA}</span> : <>{a.propertyRate == null ? <NAVal title={whyThin(a, 'property')} /> : a.propertyRate.toFixed(1)}{G(a, 'propertyRate', propertyTip(a))}</>}</td>}
                  <td><Sparkline values={a.quarterly} /></td>
                </tr>
              ))}
              {tableOn && rows.length === 0 && <tr><td colSpan={12} className="muted">No area matches “{query}”.</td></tr>}
            </tbody>
          </table>
        </div>
        <p className="a-legend">
          <GradeMark ramp={ramp} p={90} /> A = top fifth of {city.name} areas, <GradeMark ramp={ramp} p={0} /> E = bottom fifth; fewer incidents grade higher. <GradeMark ramp={ramp} p={50} hollow /> Hollow = rough grade (few sales, or a small area with few incidents).
        </p>
      </section>}
    </>
  )
}

/** The range of a price change, for the tap line only: "Range +12% to +25%", or for an N/A grade "Could be ... with this
 *  few sales". */
const rangeLine = (r: string | null | undefined, thin: boolean) => (r == null ? null : thin ? `Could be ${r} with this few sales` : `Range ${r}`)

/** The same-home figure, where enough homes sold twice: a second view, never graded. */
const sameHome = (v: number | null | undefined, digits: number) =>
  v == null ? null : `Homes that sold twice: ${pct(v, digits)}`


function top(areas: Area[], dir: 1 | -1): string {
  const ranked = areas.filter((a) => a.median12 != null).sort((a, b) => ((b.median12 as number) - (a.median12 as number)) * dir)
  return ranked.length ? `${ranked[0].name} · ${usd(ranked[0].median12)}` : '–'
}

/** A grade in its fixed-width slot: the letter (hollow where it rests on few sales or a small area with few incidents, lib/grades.ts
 *  gradeHollow), or nothing (no figure, or not graded). The popover says what a letter is ranked on, or for a hollow
 *  one what it rests on (`reason`); `more` adds the cell's own detail line. `hover`: inside a button whose tap opens
 *  the tap line (area detail), so the popover is hover only. No `id`: a legend swatch, no popover. */
function GradeMark({ p, ramp, id, city, hollow, reason, more, hover }: { p: number | null | undefined; ramp: Ramp; id?: Graded; city?: string; hollow?: boolean
  reason?: string | null; more?: string | null; hover?: boolean }) {
  const g = gradeOf(p)
  if (g == null) return <span className="g-slot sm" />
  const head = id == null ? null : hollow ? (reason ?? null) : gradeTip(g, id, city ?? 'the city')
  void more   // hover shows the one-line heading only; the cell's detail is in the row's tap line
  const tip = head
  const sq = <span className={`g-sq sm ${g === 'E' ? 'e' : ''} ${hollow ? 'hollow' : ''}`} style={hollow ? hollowStyle(g, ramp) : gradeStyle(g, ramp)}>{g}</span>
  return <span className="g-slot sm">{tip == null ? sq : <InfoTip tip={tip} mode={hover ? 'hover' : 'full'} label={head ?? undefined}>{sq}</InfoTip>}</span>
}

function TierMark({ tier, ramp }: { tier: Tier | null; ramp: Ramp }) {
  if (tier == null) return <span className="f-nodata" title="No tier">–</span>
  return <span className="f-tier" style={tierStyle(tier, ramp)} title={TIER_TIP}>{tier}</span>
}

/** Grades that rest on the sale prices or sales of the newest price period. */
const STALE_GRADES: Graded[] = ['change5y', 'change1y', 'yield', 'sales12']

/** Rows that are plain figures; the rest are graded or coloured against the city and sit in their own group below. */
const PLAIN_ROWS = ['price', 'ppsf', 'rent', 'sold', 'buyers']

interface DetailRow {
  id: string; label: ReactNode; grade?: Graded; value: ReactNode
  more?: string                                                    // exact figures, shown on hover and on tap
  bar?: { v: number | null; c: number | null; lo: number; hi: number; tone?: 'good' | 'bad' }
  tip?: [string, string | null]                                    // [this area, city], shown when the bar is hovered
  better?: 'up' | 'down'                                           // which way is better, where the site grades it; colours the hover figure
  bar2?: DetailRow['bar']; tip2?: [string, string | null]          // a second, quieter bar under the first
}

/** Scale ends for each bar, from the spread across the city's areas, so one area's bars read the same way as another's. */
function useDomains(areas: Area[]) {
  return useMemo(() => {
    const q95 = (f: (a: Area) => number | null | undefined, abs = false) => {
      const v = areas.map(f).filter((x): x is number => x != null).map((x) => (abs ? Math.abs(x) : x)).sort((a, b) => a - b)
      return v.length ? v[Math.floor(0.95 * (v.length - 1))] : 1
    }
    return {
      price: q95((a) => a.median12), g1: q95(growth1, true), g5: q95(growth5, true), rent: q95((a) => a.rent), yield: q95((a) => a.yield), ppsf: q95((a) => a.ppsf12),
      violent: q95((a) => a.violentRate), property: q95((a) => a.propertyRate), crime: Math.max(20, q95((a) => a.crimeChange, true)),
    }
  }, [areas])
}

function AreaDetail({ area, data, city, ramp, standing, onClose, P, noTier }: { area: Area; data: AreasData; city: City; ramp: Ramp; standing?: Standing; onClose: () => void
  P: ReturnType<typeof periods>; noTier: boolean }) {
  const [watchlist, toggleWatch] = useWatchlist(city.id)
  const [open, setOpen] = useState<string | null>(null)
  const dom = useDomains(data.areas)
  const cx = city.context
  const level = (v: number | null | undefined, c: number | null | undefined, top: number) =>
    ({ v: v ?? null, c: c ?? null, lo: 0, hi: Math.max(top, v ?? 0, c ?? 0) * 1.05 })
  const change = (v: number | null | undefined, c: number | null | undefined, top: number, goodWhenUp: boolean, neutral = false) => {
    const m = Math.max(top, Math.abs(v ?? 0), Math.abs(c ?? 0)) * 1.1
    const tone: 'good' | 'bad' | undefined = neutral || v == null || v === 0 ? undefined : (v > 0) === goodWhenUp ? 'good' : 'bad'
    return { v: v ?? null, c: c ?? null, lo: -m, hi: m, tone }
  }
  const vs = (c: string | null) => (c == null ? '' : ` · city ${c}`)

  const g1 = growth1(area), g5 = growth5(area), g1Sure = growth1Sure(area), g5Sure = growthSure(area)
  const flat = (id: Graded) => id === 'change1y' && (data.cityGrowth?.spread1 ?? 1) <= SPREAD_FLOOR_SD
  // a hollow grade's tap line: what it rests on, and its range (null where the grade is filled)
  const why = (id: Graded, range?: string | null) => (gradeHollow(area, id) ? hollowLine(area, id, range, flat(id)) : null)
  const c1 = data.cityGrowth?.median1 ?? null, c5 = data.cityGrowth?.median5 ?? null
  const gap = area.median12 != null && city.kpi.median12 ? (area.median12 / city.kpi.median12 - 1) * 100 : null
  const cityPpsf = city.kpi.ppsf12 ?? city.kpi.ppsf
  const netShare = area.yield && area.netYield != null ? area.netYield / area.yield : null   // the engine's flat costs share
  const cxYield = cx.yield == null ? null : `${cx.yield.toFixed(1)}%`
  const tipOf = (t: [string, string | null] | undefined, better?: 'up' | 'down'): Tip | undefined => t && { area: t[0], city: t[1], better }
  const rows: DetailRow[] = [
    { id: 'price', label: 'Median price', value: usd(area.median12), tip: [usdCompact(area.median12), usdCompact(city.kpi.median12)], bar: level(area.median12, city.kpi.median12, dom.price),
      more: `${usd(area.median12)}${vs(usd(city.kpi.median12))}${gap == null ? '' : Math.abs(gap) < 0.5 ? ' (the same)' : ` (${Math.abs(gap).toFixed(0)}% ${gap > 0 ? 'above' : 'below'})`}` +
        (area.medianLow != null && area.medianHigh != null ? `. Range ${usdCompact(area.medianLow)}–${usdCompact(area.medianHigh)}.` : '') },
    { id: 'g1', label: `Growth, ${P.span1}`, grade: g1 == null ? undefined : 'change1y', value: g1 == null ? <NAVal hover title={whyThin(area, 'change1y')} /> : pct(g1),
      tip: [pct(g1), c1 == null ? null : pct(c1)], better: 'up', bar: g1Sure ? change(g1, c1, dom.g1, true) : undefined,
      more: g1 == null ? whyThin(area, 'change1y') ?? undefined : [why('change1y', range1(area)) ?? rangeLine(range1(area), false),
        area.medianYoYWhy === 'mix' && area.medianYoYSimilar != null ? `Similar homes alone: ${pct(area.medianYoYSimilar)}` : null, sameHome(area.repeat1, 1)].filter(Boolean).join('\n') || undefined },
    { id: 'g5', label: `Growth, ${P.span5}`, grade: g5 == null ? undefined : 'change5y',
      value: g5 == null ? <NAVal hover title={whyThin(area, 'change5y')} /> : pct(g5, 0),
      tip: [pct(g5, 0), c5 == null ? null : pct(c5, 0)], better: 'up', bar: g5 == null || !g5Sure ? undefined : change(g5, c5, dom.g5, true),
      more: g5 == null ? [whyThin(area, 'change5y'), sameHome(area.repeat5, 0)].filter(Boolean).join('\n') || undefined
        : [why('change5y', change5Range(area)) ?? rangeLine(change5Range(area), false), sameHome(area.repeat5, 0)].filter(Boolean).join('\n') || undefined },
    { id: 'ppsf', label: 'Price / sq ft', value: area.ppsf12 == null ? '–' : usd(area.ppsf12), tip: [usd(area.ppsf12), cityPpsf == null ? null : usd(cityPpsf)],
      bar: area.ppsf12 == null ? undefined : level(area.ppsf12, cityPpsf, dom.ppsf) },
    { id: 'sold', label: 'Homes sold', grade: 'sales12', value: num(area.sales12),
      more: `${num(area.sales12)} ${P.in12}${area.salesYoY != null ? `, ${pct(area.salesYoY, 0)} on the year before` : ''}` },
    { id: 'rent', label: 'Rent / mo', value: area.rent == null ? rentValue(area) : <span className={rentMuted(area) ? 'a-unclear' : undefined}>{usd(area.rent)}</span>,
      tip: [usd(area.rent), cx.rent == null ? null : usd(cx.rent)], bar: area.rent == null || rentMuted(area) ? undefined : level(area.rent, cx.rent, dom.rent),
      more: area.rent == null ? undefined : rentLines(area, cx).join('\n') },
    { id: 'yield', label: yieldHead(area.yieldYear ? area : cx), grade: gradedYield(area) == null ? undefined : 'yield', value: area.yield == null ? '–' : area.netYield == null ? `${area.yield.toFixed(1)}%`
        : <span className={`a-two ${gradedYield(area) == null ? 'a-unclear' : ''}`}><span>{area.netYield.toFixed(1)}% net</span><span className="a-faint">{area.yield.toFixed(1)}% gross</span></span>,
      better: 'up', ...(area.yield == null ? {} : area.netYield == null || netShare == null
        ? { tip: [`${area.yield.toFixed(1)}%`, cxYield] as [string, string | null], bar: level(area.yield, cx.yield, dom.yield) }
        : { tip: [`${area.netYield.toFixed(1)}% net`, cx.yield == null ? null : `${(cx.yield * netShare).toFixed(1)}%`] as [string, string | null],
            bar: level(area.netYield, cx.yield == null ? null : cx.yield * netShare, dom.yield * netShare),
            tip2: [`${area.yield.toFixed(1)}% gross`, cxYield] as [string, string | null], bar2: level(area.yield, cx.yield, dom.yield) }),
      more: area.yield == null ? undefined : [`${area.yield.toFixed(1)}% before costs${area.netYield != null ? `, ${area.netYield.toFixed(1)}% after typical costs` : ''}${vs(cx.yield == null ? null : `${cx.yield.toFixed(1)}%`)}.`,
        yieldRange(area) && `Range ${yieldRange(area)}.`, yieldRentLine(area)].filter(Boolean).join('\n') },
    { id: 'buyers', label: <InfoTip tip={BUYER_TIP}>{BUYER_LABEL}</InfoTip>,
      value: buyerLevel(area) == null ? '–' : area.buyerViews == null ? buyerLevel(area)! : <span className="a-two"><span>{buyerLevel(area)}</span><span className="a-faint">{buyerAbove(area, cx) ?? `${buyerTimes(area.buyerViews)} US views`}</span></span>,
      more: buyerMore(area, cx) },
  ]
  // San Francisco: no area-level count (provisional year; sales seen in tax records, not market volume)
  // Alameda County: no floor area on record, so no price per sq ft row
  const noSize = city.kpi.ppsf12 == null && city.kpi.ppsf == null && area.ppsf12 == null
  const shown = () => rows.filter((r) => !(city.countsNotVolume && r.id === 'sold') && !(noSize && r.id === 'ppsf') && !(cx.yieldOff && r.id === 'yield'))   // read after the rows below are added

  const changeSpan = cx.crimeChangeThrough && cx.crimeChangeThrough !== cx.crimeThrough ? ` · to ${monthLabel(cx.crimeChangeThrough)}` : ''
  const chg = incidentChange(area), cityChg = incidentChange(cx)
  // the town publishes no open incident data (Alameda County): said so, never N/A or zero
  if (noIncidentData(area)) rows.push({ id: 'inc', label: 'Incidents', value: <span className="a-unclear">{NO_OPEN_DATA}</span> })
  else if (area.violentCount == null && (cx.violentRate != null || area.propertyCount == null)) rows.push({ id: 'inc', label: 'Incidents', value: <NAVal hover title={whyThin(area, 'rate')} />, more: whyThin(area, 'rate') ?? undefined })
  else rows.push(
    ...(cx.violentRate == null ? [] : [(area.violentRate == null ? { id: 'violent', label: 'Violent / 1k', value: <NAVal hover title={whyThin(area, 'violent')} />, more: whyThin(area, 'violent') ?? undefined }
      : { id: 'violent', label: 'Violent / 1k', grade: 'violentRate', value: <span className="a-two"><span>{area.violentRate.toFixed(1)}</span><span className="a-faint">{incidentsWord(area.violentCount, num)}</span></span>,
      tip: [area.violentRate.toFixed(1), cx.violentRate?.toFixed(1) ?? null] as [string, string | null], better: 'down' as const, bar: level(area.violentRate, cx.violentRate, dom.violent), more: [cx.violentNote, why('violentRate')].filter(Boolean).join(' · ') || undefined }) as DetailRow]),
    ...(area.propertyCount == null ? [] : area.propertyRate == null
      ? [{ id: 'property', label: propertyHead(), value: <NAVal hover title={whyThin(area, 'property')} />, more: whyThin(area, 'property') ?? undefined }]
      : [{ id: 'property', label: propertyHead(), grade: 'propertyRate' as Graded,
      value: <span className="a-two"><span>{area.propertyRate.toFixed(1)}</span><span className="a-faint wrap">{incidentsWord(area.propertyCount, num)}</span></span>,
      tip: [area.propertyRate.toFixed(1), cx.propertyRate?.toFixed(1) ?? null] as [string, string | null], better: 'down' as const,
      bar: level(area.propertyRate, cx.propertyRate, dom.property), more: why('propertyRate') ?? undefined }]),
    { id: 'crime', label: 'Incidents, 1 yr', value: chg == null ? <NAVal hover title={whyThin(area, 'crime')} /> : <span className={incidentMuted(area) ? 'a-unclear' : undefined}>{chg}</span>,
      tip: chg == null ? undefined : [chg, cityChg], better: incidentMuted(area) ? undefined : 'down',
      bar: chg == null ? undefined : change(area.crimeChange, cx.crimeChange, dom.crime, false, incidentMuted(area)),
      more: chg == null ? whyThin(area, 'crime') ?? undefined : `City ${cityChg ?? 'N/A'}${changeSpan}` },
  )

  const renderRow = (r: DetailRow) => {
    const inner = <>
      <span className="a-label">{r.label}{r.grade && <GradeMark ramp={ramp} p={standing?.pctl[r.grade]} id={r.grade} city={city.name} hollow={gradeHollow(area, r.grade)}
        reason={gradeOf(standing?.pctl[r.grade]) && hollowTip(area, r.grade, gradeOf(standing?.pctl[r.grade])!, flat(r.grade))} hover />}</span>
      <span className="a-val">{r.value}</span>
      {!r.bar ? <span className="a-bar none" /> : !r.bar2 ? <MiniBar {...r.bar} tip={tipOf(r.tip, r.better)} />
        : <span className="a-bars"><MiniBar {...r.bar} tip={tipOf(r.tip, r.better)} /><MiniBar {...r.bar2} tip={tipOf(r.tip2, r.better)} quiet /></span>}
    </>
    if (!r.more) return <div key={r.id} className="a-row">{inner}</div>
    const on = open === r.id
    return (
      <div key={r.id} className="a-row-wrap">
        <button className={`a-row ${on ? 'on' : ''}`} aria-expanded={on} onClick={() => setOpen(on ? null : r.id)}>{inner}</button>
        {on && <p className="a-more">{r.more}</p>}
      </div>
    )
  }

  return (
    <section className="card a-detail">
      <header className="card-head">
        <div><h3>{area.name}{area.group ? ` · ${area.group}` : ''}</h3>
          <p>{zipsBeside(area.name, area.zips).length > 0 && <>ZIP {zipsBeside(area.name, area.zips).join(', ')} · </>}{area.topTypeShare}% {area.topType.toLowerCase()} homes</p>
          {area.nameParts?.length ? <p className="a-parts">Where its homes are: {area.nameParts.map(([n, v]) => `${n} ${v}%`).join(' · ')}</p> : null}</div>
        <div className="a-tier-head">{!noTier && <TierMark tier={standing?.tier ?? null} ramp={ramp} />}<WatchButton on={watchlist.includes(area.key)} onClick={() => toggleWatch(area.key)} /><button className="ghost small" onClick={onClose}>Close</button></div>
      </header>
      <div className="a-rows">
        {[...shown().filter((r) => PLAIN_ROWS.includes(r.id)), ...shown().filter((r) => !PLAIN_ROWS.includes(r.id))].map((r, i) => {
          const head = i === 0 ? 'Prices and sales' : i === PLAIN_ROWS.length ? 'Compared with the city' : null
          const row = renderRow(r)
          return head ? <Fragment key={r.id}><div className="a-group">{head}</div>{row}</Fragment> : row
        })}
      </div>
      {area.listings && <ListingLine l={area.listings} />}
      <LineChart labels={data.quarters} series={[{ name: 'Median sale price', color: 'var(--series-1)', values: area.quarterly }]}
        ticks={() => data.quarters.map((q, index) => ({ index, label: q.slice(0, 4), first: q.endsWith('Q1') })).filter((t) => t.first)}
        format={usd} axisFormat={usdCompact} height={230} />
      <p className="footnote" style={{ marginTop: 8 }}>Quarterly median{spanNote(city, data.through) ? ` · ${spanNote(city, data.through)}` : ''} · <a href={`#/${city.id}/sales`}>Recent sales</a></p>
    </section>
  )
}

/** Current listing figures, kept to one plain line next to the recorded-sales figures above. */
function ListingLine({ l }: { l: Listings }) {
  const parts = [
    l.active != null && `${num(l.active)} for sale`,
    l.newListings != null && `${num(l.newListings)} newly listed`,
    l.priceCutShare != null && `${l.priceCutShare.toFixed(0)}% with a price cut`,
  ].filter(Boolean)
  if (!parts.length) return null
  return <p className="f-listings">Listings, {monthLabel(l.month)}: {parts.join(' · ')}</p>
}
