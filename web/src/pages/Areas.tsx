import '../styles/finder.css'
import '../styles/areas.css'
import { Fragment, ReactNode, startTransition, useEffect, useId, useMemo, useRef, useState } from 'react'
import { StatBar } from '../components/StatBar'
import AreaPicker from '../components/AreaPicker'
import { caveatOf, type Direction } from '../lib/statBar'
import { Area, Areas, City, Listings, useData } from '../lib/data'
import { countChange, hasListingFigures, isThin, monthName, monthYear, pointsChange, sharePct, withCaveat } from '../lib/listingsCard'
import { Theme, cssVar } from '../lib/hooks'
import { monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { rentLines, rentMuted, rentValue, yieldHead, yieldOn, yieldRange, yieldRentLine } from '../lib/rent'
import MapView, { classOf, MapPoint, quintiles, SCALE } from '../components/MapView'
import LineChart from '../charts/LineChart'
import Sparkline from '../charts/Sparkline'
import { NAVal, revealOnPhone, Segmented, WatchButton, SortHead, SortHeadTip } from '../components/bits'
import { useWatchlist } from '../lib/areaPick'
import { periods, spanNote } from '../lib/period'
import { InfoTip } from '../components/InfoTip'
import { areaStandings, BUYER_LABEL, BUYER_TIP, buyerAbove, buyerLevel, buyerMore, buyerTimes, change5Range, changeClear, CHEAP_NOTE, FLAT_LINE, growthSure, growth1Sure, gradedYield, gradeHollow, hollowWhy, incidentChange, incidentMuted, incidentsWord, percentiles, PROPERTY_DEF, propertyHead, SPREAD_FLOOR_SD, whyThin, noIncidentData, NO_OPEN_DATA, yieldNotes } from '../lib/grades'

type Metric = 'price' | 'change' | 'yield' | 'violent' | 'property'
type SortKey = 'name' | 'median12' | 'medianYoY' | 'change5y' | 'ppsf12' | 'sales12' | 'rent' | 'yield' | 'violentRate' | 'propertyRate'
/** Price change, one method for every area: the change in the median sale price (1 and 5 years). */
const growth1 = (a: Area) => a.medianYoY
const growth5 = (a: Area) => a.change5y
const sortValue = (a: Area, k: SortKey) => a[k]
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
  // old data: periods are named, not "last 12 months" (lib/period.ts)
  const P = periods(city, data?.through ?? city.through)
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
  // the all-areas table is closed until asked for, as on Find areas; opening it brings it into view
  const [tableOpen, setTableOpen] = useState(false)
  const tableRef = useRef<HTMLElement>(null)
  const toggleTable = () => { const o = !tableOpen; setTableOpen(o); if (o) requestAnimationFrame(() => tableRef.current?.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })) }
  useEffect(() => {
    if (!data) return
    const t = setTimeout(() => startTransition(() => setTableOn(true)), 0)
    return () => clearTimeout(t)
  }, [data])

  const areas = data?.areas ?? []
  const M = METRICS.find((m) => m.id === metric)!
  const bounds = useMemo(() => metric === 'change' ? CHANGE_BOUNDS : quintiles(areas.map(M.value).filter((v): v is number => v != null)), [areas, metric])   // eslint-disable-line react-hooks/exhaustive-deps
  const maxSales = Math.max(1, ...areas.map((a) => a.sales12))

  // plain figures, each with its position among the city's areas (the profile's stat bars); no ranking for a goal here
  // (that is Find areas' and New listings')

  const points: MapPoint[] = useMemo(() => {
    const out: MapPoint[] = []
    for (const a of areas) {
      const v = M.value(a)
      if (a.lat == null || a.lon == null || v == null) continue
      out.push({
        id: a.key, lat: a.lat, lon: a.lon, radius: noCounts ? 10 : 5 + Math.sqrt(a.sales12 / maxSales) * 13,
        color: cssVar(`--${M.ramp}-${classOf(v, bounds) + 1}`),
        tip: `${a.name}${a.group ? ` (${a.group})` : ''}: ${M.id === 'price' ? '' : M.id === 'change' ? `${P.dated ? `change ${P.span1}` : '1-yr change'} ${pct(a.medianYoY)}, ` : `${M.label.toLowerCase()} ${M.fmt(v)}, `}${city.priceSource ? '≈' : ''}${usd(a.median12)} median${noCounts ? '' : `, ${num(a.sales12)} sold`}`,
      })
    }
    return out.sort((a, b) => b.radius - a.radius)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [areas, metric, bounds, theme])

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase()
    const list = areas.filter((a) => !q || `${a.name} ${a.group} ${(a.zips ?? []).join(' ')}`.toLowerCase().includes(q))
    return list.sort((a, b) => {
      const [x, y] = [sortValue(a, sort.key), sortValue(b, sort.key)]
      if (x == null) return 1
      if (y == null) return -1
      return (typeof x === 'string' ? x.localeCompare(y as string) : (x as number) - (y as number)) * sort.dir
    })
  }, [areas, sort, query])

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
  const tableBtn = <button className="lc-link f-tablebtn" aria-expanded={tableOpen} onClick={toggleTable}>{tableOpen ? 'Hide the table' : `See all ${areas.length} ${noun}s in a table`}</button>

  return (
    <>
      {data && <AreaHead area={sel} areas={areas} city={city} onPick={setPicked} onClose={() => setPicked(null)} />}
      <div className="a-main">
        <div className="a-profile-col">
          {!data ? <div className="loading">Loading areas…</div> : sel ? <AreaProfile area={sel} data={data} city={city} P={P}
            tableBtn={tableBtn} /> : (
            <section className="card">
              <header className="card-head"><div><h3>Pick an area</h3><p>Pick one above or select a circle on the map to see its price trend, sales volume, and how it compares with the city.</p></div></header>
              <dl className="kv">
                <dt>Areas tracked</dt><dd>{areas.length}</dd>
                <dt>Highest median</dt><dd>{top(areas, 1)}</dd>
                <dt>Lowest median</dt><dd>{top(areas, -1)}</dd>
                <dt>City median, {P.tag12}</dt><dd>{usd(city.kpi.median12)}</dd>
              </dl>
              {tableBtn}
            </section>
          )}
        </div>
        <aside className="a-side">
          <section className="card a-map-card">
            <header className="card-head">
              <div><h3>{metricTitle(M)} by {noun}</h3>
                <p>{noCounts ? 'Tap a circle for details.' : `Bigger circle = more homes sold ${P.in12}. Tap one for details.`}</p></div>
            </header>
            {/* a colouring no area has a figure for (San Francisco: rent, incidents) is not offered */}
            <Segmented label="Map colour" value={metric} onChange={setMetric}
              options={METRICS.filter((m) => (m.id === metric || areas.some((a) => m.value(a) != null)) && metricOn(m.id)).map((m) => ({ id: m.id, label: metricLabel(m) }))} />
            <MapView center={city.center} zoom={city.zoom} points={points} theme={theme} selected={sel?.key ?? null} height={420}
              onSelect={(id) => { setPicked(String(id)); revealOnPhone(document.querySelector('.a-detail')) }} />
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
        </aside>
        {/* a second row in the same two columns: the open area's homes for sale beside its quarterly price chart; with
            no listing figures the chart takes the row alone */}
        {data && sel && hasListingFigures(sel.listings) && <ForSaleCard l={sel.listings} />}
        {data && sel && <AreaTrend area={sel} data={data} city={city} solo={!hasListingFigures(sel.listings)} />}
      </div>

      {data && tableOpen && <section className="card a-table-card" ref={tableRef}>
        <header className="card-head">
          <div><h3>All areas</h3><p>{P.dated ? `Prices of ${P.tag12}` : 'Last 12 months'}</p></div>
          <label className="field"><span>Find an area</span><input id="area-search" type="search" value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or ZIP" /></label>
        </header>
        <div className="table-scroll" style={{ maxHeight: 560 }}>
          <table className="data">
            <thead><tr>
              <SortHead id="name" label={city.areaNoun} sort={sort} onSort={onSort} />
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
                  <td className="num">{usd(a.median12)}</td>
                  <td className="num">{growth1(a) == null ? <NAVal title={whyThin(a, 'change1y')} /> : pct(growth1(a))}</td>
                  <td className="num">{growth5(a) == null ? <NAVal title={[whyThin(a, 'change5y'), sameHome(a.repeat5, 0)].filter(Boolean).join(', ') || null} /> : pct(growth5(a), 0)}</td>
                  {!noSize && <td className="num">{a.ppsf12 == null ? '–' : usd(a.ppsf12)}</td>}
                  {!noCounts && <td className="num">{num(a.sales12)}</td>}
                  <td className={`num ${rentMuted(a) ? 'a-unclear' : ''}`} title={a.rent == null ? undefined : rentLines(a).join('\n')}>{a.rent == null ? '–' : usd(a.rent)}</td>
                  {showYield && <td className={`num ${yieldNotes(a).length && gradedYield(a) == null ? 'a-unclear' : ''}`} title={yieldRentLine(a) ?? undefined}>{a.yield == null ? '–' : `${a.yield.toFixed(1)}%`}</td>}
                  {showViolent && <td className="num">{noIncidentData(a) ? <span className="a-unclear">{NO_OPEN_DATA}</span> : <>{a.violentRate == null ? <NAVal title={whyThin(a, 'violent')} /> : <span title={rateTip(a) ?? undefined}>{a.violentRate.toFixed(1)}</span>}</>}</td>}
                  {showProperty && <td className="num">{noIncidentData(a) ? <span className="a-unclear">{NO_OPEN_DATA}</span> : <>{a.propertyRate == null ? <NAVal title={whyThin(a, 'property')} /> : <span title={propertyTip(a) ?? undefined}>{a.propertyRate.toFixed(1)}</span>}</>}</td>}
                  <td><Sparkline values={a.quarterly} /></td>
                </tr>
              ))}
              {tableOn && rows.length === 0 && <tr><td colSpan={12} className="muted">No area matches “{query}”.</td></tr>}
            </tbody>
          </table>
        </div>
      </section>}
    </>
  )
}

/** The range of a price change, for the tap line only: "Range +12% to +25%", or on few sales "Could be ... with this
 *  few sales". */
const rangeLine = (r: string | null | undefined, thin: boolean, plenty = false) =>
  (r == null ? null : !thin ? `Range ${r}` : plenty ? `Likely between ${r.replace(' to ', ' and ')}` : `Could be ${r} with this few sales`)

/** The same-home figure, where enough homes sold twice: a second view, never graded. */
const sameHome = (v: number | null | undefined, digits: number) =>
  v == null ? null : `Homes that sold twice: ${pct(v, digits)}`


function top(areas: Area[], dir: 1 | -1): string {
  const ranked = areas.filter((a) => a.median12 != null).sort((a, b) => ((b.median12 as number) - (a.median12 as number)) * dir)
  return ranked.length ? `${ranked[0].name}, ${usd(ranked[0].median12)}` : '–'
}

/** Rows that are plain figures (no better direction, bar in neutral blue); the rest sit in their own group below. */
const PLAIN_ROWS = ['price', 'ppsf', 'rent', 'sold', 'buyers']

interface DetailRow {
  id: string; label: ReactNode; value: ReactNode
  note?: ReactNode                                                 // a quieter second line under the value
  more?: string                                                    // exact figures, shown on tap
  pctl?: number | null                                             // position among the city's areas, lowest to highest
  ends?: [string, string]                                          // the lowest and highest figures in the city
  better?: Direction                                               // which way is better; null: neither
  rough?: string                                                   // why its data is low confidence: hatched, with "(small sample)" or "(low confidence)"
  tip?: [string, string | null]                                    // [this area, city], shown when the bar is hovered
}

type PosId = 'price' | 'g1' | 'g5' | 'ppsf' | 'sold' | 'rent' | 'yield' | 'buyers' | 'violent' | 'property' | 'crime'

/** Each figure's position among the city's areas (percentile, lowest to highest) and its lowest and highest values.
 *  The 1- and 5-year changes use the grades' positions (pulled toward the middle on few sales), as Find areas does. */
function usePositions(areas: Area[]) {
  return useMemo(() => {
    const raw: Record<PosId, (a: Area) => number | null | undefined> = {
      price: (a) => a.median12, g1: growth1, g5: growth5, ppsf: (a) => a.ppsf12, sold: (a) => a.sales12, rent: (a) => a.rent,
      yield: (a) => a.yield, buyers: (a) => a.buyerViews, violent: (a) => (noIncidentData(a) ? null : a.violentRate),
      property: (a) => (noIncidentData(a) ? null : a.propertyRate), crime: (a) => (noIncidentData(a) ? null : a.crimeChange),
    }
    const standings = areaStandings(areas)
    const out = {} as Record<PosId, { pctl: (key: string) => number | null; lo: number | null; hi: number | null }>
    for (const id of Object.keys(raw) as PosId[]) {
      const vals = areas.map(raw[id]).filter((v): v is number => v != null && Number.isFinite(v))
      const p = percentiles(areas, (a) => a.key, (a) => raw[id](a) ?? null)
      const graded = id === 'g1' ? 'change1y' : id === 'g5' ? 'change5y' : null
      out[id] = {
        pctl: (key) => (graded ? standings.get(key)?.pctl[graded] : p.get(key)) ?? null,
        lo: vals.length ? Math.min(...vals) : null, hi: vals.length ? Math.max(...vals) : null,
      }
    }
    return out
  }, [areas])
}

/** The open area's name as a picker of the city's areas, where it is, and its watch and close buttons. */
function AreaHead({ area, areas, city, onPick, onClose }: { area: Area | null; areas: Area[]; city: City; onPick: (key: string) => void; onClose: () => void }) {
  const [watchlist, toggleWatch] = useWatchlist(city.id)
  const zips = area ? zipsBeside(area.name, area.zips) : []
  return (
    <header className="a-head a-detail">
      <div>
        <h2>{area && <i className="a-flag" aria-hidden="true" />}<AreaPicker areas={areas} current={area} noun={city.areaNoun.toLowerCase()} onPick={onPick} /></h2>
        {area && <p>{[area.group, zips.length > 0 && `ZIP ${zips.join(', ')}`, `${area.topTypeShare}% ${area.topType.toLowerCase()} homes`].filter(Boolean).join(', ')}</p>}
        {area?.nameParts?.length ? <p className="a-parts">Where its homes are: {area.nameParts.map(([n, v]) => `${n} ${v}%`).join(', ')}</p> : null}
      </div>
      {area && <div className="a-head-actions"><WatchButton on={watchlist.includes(area.key)} onClick={() => toggleWatch(area.key)} /><button className="ghost small" onClick={onClose}>Close</button></div>}
    </header>
  )
}

/** The open area's quarterly median sale price. */
function AreaTrend({ area, data, city, solo }: { area: Area; data: AreasData; city: City; solo?: boolean }) {
  const span = spanNote(city, data.through)
  return (
    <section className={`card a-trend ${solo ? 'solo' : ''}`}>
      <header className="card-head"><div><h3>Median sale price by quarter</h3></div></header>
      <LineChart labels={data.quarters} series={[{ name: 'Median sale price', color: 'var(--series-1)', values: area.quarterly }]}
        ticks={() => data.quarters.map((q, index) => ({ index, label: q.slice(0, 4), first: q.endsWith('Q1') })).filter((t) => t.first)}
        format={usd} axisFormat={usdCompact} height={200} />
      <p className="footnote" style={{ marginTop: 8 }}>Quarterly median{span ? `, ${span}` : ''}. <a href={`#/${city.id}/sales`}>Recent sales</a></p>
    </section>
  )
}

/** The open area's figures as stat bars: each bar is the area's position among the city's areas. */
function AreaProfile({ area, data, city, P, tableBtn }: { area: Area; data: AreasData; city: City; P: ReturnType<typeof periods>; tableBtn: ReactNode }) {
  const [open, setOpen] = useState<string | null>(null)
  const pos = usePositions(data.areas)
  const cx = city.context
  const vs = (c: string | null) => (c == null ? '' : `, city ${c}`)
  const ends = (id: PosId, fmt: (v: number) => string): [string, string] | undefined =>
    pos[id].lo == null || pos[id].hi == null ? undefined : [fmt(pos[id].lo!), fmt(pos[id].hi!)]
  const at = (id: PosId) => pos[id].pctl(area.key)
  const fixed1 = (v: number) => v.toFixed(1)
  const pct1 = (v: number) => `${v.toFixed(1)}%`

  const g1 = growth1(area), g5 = growth5(area), g1Sure = growth1Sure(area), g5Sure = growthSure(area)
  const flat1 = (data.cityGrowth?.spread1 ?? 1) <= SPREAD_FLOOR_SD
  // A rough change on plenty of sales (100+), rough only for its period or spread, or in a year the city's areas barely
  // differ, is drawn plain with no words (lib/statBar.ts caveatOf); its likely range stays on the tap line. A rough
  // change on few sales is hatched with "(small sample)".
  const plenty = (id: 'change1y' | 'change5y') => hollowWhy(area, id, id === 'change1y' && flat1) === FLAT_LINE ||
    ((id === 'change1y' ? area.change1ySales : area.change5ySales) ?? 0) >= 100
  const lowConf = (id: 'change1y' | 'change5y') => (plenty(id) ? undefined : hollowWhy(area, id, id === 'change1y' && flat1))
  // a change's range for the tap line: "Could be ... with this few sales" on few sales, "Likely between ..." on plenty
  const rangeOf = (id: 'change1y' | 'change5y', range: string | null) => rangeLine(range, gradeHollow(area, id), plenty(id))
  const c1 = data.cityGrowth?.median1 ?? null, c5 = data.cityGrowth?.median5 ?? null
  const gap = area.median12 != null && city.kpi.median12 ? (area.median12 / city.kpi.median12 - 1) * 100 : null
  const cityPpsf = city.kpi.ppsf12 ?? city.kpi.ppsf
  const netShare = area.yield && area.netYield != null ? area.netYield / area.yield : null   // the engine's flat costs share
  const cxYield = cx.yield == null ? null : `${cx.yield.toFixed(1)}%`
  const rows: DetailRow[] = [
    { id: 'price', label: 'Median price', value: usd(area.median12), tip: [usdCompact(area.median12), usdCompact(city.kpi.median12)],
      pctl: at('price'), ends: ends('price', usdCompact), better: null,
      more: `${usd(area.median12)}${vs(usd(city.kpi.median12))}${gap == null ? '' : Math.abs(gap) < 0.5 ? ' (the same)' : ` (${Math.abs(gap).toFixed(0)}% ${gap > 0 ? 'above' : 'below'})`}` +
        (area.medianLow != null && area.medianHigh != null ? `. Range ${usdCompact(area.medianLow)}–${usdCompact(area.medianHigh)}.` : '') },
    { id: 'g1', label: `Growth, ${P.span1}`, value: g1 == null ? <NAVal hover title={whyThin(area, 'change1y')} /> : pct(g1),
      tip: [pct(g1), c1 == null ? null : pct(c1)], better: 'up', pctl: g1 == null ? null : at('g1'), ends: ends('g1', (v) => pct(v, 0)),
      rough: g1 != null && !g1Sure ? lowConf('change1y') : undefined,
      more: g1 == null ? whyThin(area, 'change1y') ?? undefined : [rangeOf('change1y', range1(area)),
        area.medianYoYWhy === 'mix' && area.medianYoYSimilar != null ? `Similar homes alone: ${pct(area.medianYoYSimilar)}` : null, sameHome(area.repeat1, 1)].filter(Boolean).join('\n') || undefined },
    { id: 'g5', label: `Growth, ${P.span5}`,
      value: g5 == null ? <NAVal hover title={whyThin(area, 'change5y')} /> : pct(g5, 0),
      tip: [pct(g5, 0), c5 == null ? null : pct(c5, 0)], better: 'up', pctl: g5 == null ? null : at('g5'), ends: ends('g5', (v) => pct(v, 0)),
      rough: g5 != null && !g5Sure ? lowConf('change5y') : undefined,
      more: g5 == null ? [whyThin(area, 'change5y'), sameHome(area.repeat5, 0)].filter(Boolean).join('\n') || undefined
        : [rangeOf('change5y', change5Range(area)), sameHome(area.repeat5, 0)].filter(Boolean).join('\n') || undefined },
    { id: 'ppsf', label: 'Price / sq ft', value: area.ppsf12 == null ? '–' : usd(area.ppsf12), tip: [usd(area.ppsf12), cityPpsf == null ? null : usd(cityPpsf)],
      pctl: area.ppsf12 == null ? null : at('ppsf'), ends: ends('ppsf', usd), better: null },
    { id: 'sold', label: 'Homes sold', value: num(area.sales12), pctl: at('sold'), ends: ends('sold', num), better: null,
      more: `${num(area.sales12)} ${P.in12}${area.salesYoY != null ? `, ${pct(area.salesYoY, 0)} on the year before` : ''}` },
    { id: 'rent', label: 'Rent / mo', value: area.rent == null ? rentValue(area) : <span className={rentMuted(area) ? 'a-unclear' : undefined}>{usd(area.rent)}</span>,
      tip: [usd(area.rent), cx.rent == null ? null : usd(cx.rent)], pctl: area.rent == null || rentMuted(area) ? null : at('rent'), ends: ends('rent', usd), better: null,
      more: area.rent == null ? undefined : rentLines(area, cx).join('\n') },
    { id: 'yield', label: yieldHead(area.yieldYear ? area : cx),
      value: area.yield == null ? '–' : <span className={gradedYield(area) == null ? 'a-unclear' : undefined}>{area.netYield == null ? `${area.yield.toFixed(1)}%` : `${area.netYield.toFixed(1)}% net`}</span>,
      note: area.yield != null && area.netYield != null ? `${area.yield.toFixed(1)}% gross` : undefined,
      better: 'up', pctl: area.yield == null ? null : at('yield'), ends: ends('yield', pct1),
      rough: area.yield != null && gradedYield(area) == null ? yieldNotes(area)[0] ?? CHEAP_NOTE : undefined,
      tip: area.yield == null ? undefined : area.netYield == null || netShare == null ? [`${area.yield.toFixed(1)}%`, cxYield]
        : [`${area.netYield.toFixed(1)}% net, ${area.yield.toFixed(1)}% gross`, cx.yield == null ? null : `${(cx.yield * netShare).toFixed(1)}% net, ${cxYield} gross`],
      more: area.yield == null ? undefined : [`${area.yield.toFixed(1)}% before costs${area.netYield != null ? `, ${area.netYield.toFixed(1)}% after typical costs` : ''}${vs(cxYield)}.`,
        yieldRange(area) && `Range ${yieldRange(area)}.`, yieldRentLine(area)].filter(Boolean).join('\n') },
    { id: 'buyers', label: <InfoTip tip={BUYER_TIP}>{BUYER_LABEL}</InfoTip>,
      value: buyerLevel(area) ?? '–', note: buyerLevel(area) == null || area.buyerViews == null ? undefined : buyerAbove(area, cx) ?? `${buyerTimes(area.buyerViews)} US views`,
      pctl: area.buyerViews == null ? null : at('buyers'), ends: ends('buyers', (v) => buyerTimes(v)!), better: null,
      more: buyerMore(area, cx) },
  ]
  // San Francisco: no area-level count (provisional year; sales seen in tax records, not market volume)
  // Alameda County: no floor area on record, so no price per sq ft row
  const noSize = city.kpi.ppsf12 == null && city.kpi.ppsf == null && area.ppsf12 == null
  const shown = () => rows.filter((r) => !(city.countsNotVolume && r.id === 'sold') && !(noSize && r.id === 'ppsf') && !(cx.yieldOff && r.id === 'yield'))   // read after the rows below are added

  const changeSpan = (cx.crimeChangeThrough && cx.crimeChangeThrough !== cx.crimeThrough ? `, to ${monthLabel(cx.crimeChangeThrough)}` : '') +
    (cx.crimeChangeNote ? `, ${cx.crimeChangeNote}` : '')
  const chg = incidentChange(area), cityChg = incidentChange(cx)
  // the town publishes no open incident data (Alameda County): said so, never N/A or zero
  if (noIncidentData(area)) rows.push({ id: 'inc', label: 'Incidents', value: <span className="a-unclear">{NO_OPEN_DATA}</span> })
  else if (area.violentCount == null && (cx.violentRate != null || area.propertyCount == null)) rows.push({ id: 'inc', label: 'Incidents', value: <NAVal hover title={whyThin(area, 'rate')} />, more: whyThin(area, 'rate') ?? undefined })
  else rows.push(
    ...(cx.violentRate == null ? [] : [(area.violentRate == null ? { id: 'violent', label: 'Violent / 1k', value: <NAVal hover title={whyThin(area, 'violent')} />, more: whyThin(area, 'violent') ?? undefined }
      : { id: 'violent', label: 'Violent / 1k', value: area.violentRate.toFixed(1), note: incidentsWord(area.violentCount, num),
      tip: [area.violentRate.toFixed(1), cx.violentRate?.toFixed(1) ?? null] as [string, string | null], better: 'down' as const,
      pctl: at('violent'), ends: ends('violent', fixed1), rough: gradeHollow(area, 'violentRate') ? hollowWhy(area, 'violentRate') : undefined,
      more: cx.violentNote || undefined }) as DetailRow]),
    ...(area.propertyCount == null ? [] : area.propertyRate == null
      ? [{ id: 'property', label: propertyHead(), value: <NAVal hover title={whyThin(area, 'property')} />, more: whyThin(area, 'property') ?? undefined }]
      : [{ id: 'property', label: propertyHead(), value: area.propertyRate.toFixed(1), note: incidentsWord(area.propertyCount, num),
      tip: [area.propertyRate.toFixed(1), cx.propertyRate?.toFixed(1) ?? null] as [string, string | null], better: 'down' as const,
      pctl: at('property'), ends: ends('property', fixed1), rough: gradeHollow(area, 'propertyRate') ? hollowWhy(area, 'propertyRate') : undefined }]),
    { id: 'crime', label: 'Incidents, 1 yr', value: chg == null ? <NAVal hover title={whyThin(area, 'crime')} /> : <span className={incidentMuted(area) ? 'a-unclear' : undefined}>{chg}</span>,
      tip: chg == null ? undefined : [chg, cityChg], better: incidentMuted(area) ? null : 'down',
      pctl: chg == null ? null : at('crime'), ends: ends('crime', (v) => incidentChange({ crimeChange: v })!),
      more: chg == null ? whyThin(area, 'crime') ?? undefined : `City ${cityChg ?? 'N/A'}${changeSpan}` },
  )

  const renderRow = (r: DetailRow) => {
    const tip = [r.rough, r.tip && `Area ${r.tip[0]}${r.tip[1] != null ? `, city ${r.tip[1]}` : ''}`].filter(Boolean).join('\n') || undefined
    const inner = <StatBar label={r.label} value={r.value} note={r.note} pctl={r.pctl ?? null} better={r.better ?? null} rough={!!r.rough} roughWhy={r.rough} tip={tip} ends={r.ends}
      caveat={caveatOf(r.rough) ?? undefined}
      pool={`${city.name}'s ${city.areaNoun.toLowerCase()}s`} />
    if (!r.more) return <div key={r.id} className="a-stat" role="listitem">{inner}</div>
    const on = open === r.id
    return (
      <div key={r.id} className="a-stat" role="listitem">
        <button className={`a-stat-btn ${on ? 'on' : ''}`} aria-expanded={on} onClick={() => setOpen(on ? null : r.id)}>{inner}</button>
        {on && <p className="a-more">{r.more}</p>}
      </div>
    )
  }

  const list = [...shown().filter((r) => PLAIN_ROWS.includes(r.id)), ...shown().filter((r) => !PLAIN_ROWS.includes(r.id))]
  return (
    <section className="card a-profile">
      <h3>How it compares with {city.name}'s {city.areaNoun.toLowerCase()}s</h3>
      <div className="sb-legend">
        <span>More favourable<span className="sb-key" aria-hidden="true">{[1, 2, 3, 4, 5].map((s) => <i key={s} style={{ background: `var(--inc-${s})` }} />)}</span>Less favourable</span>
        <span><i className="sb-key-one" aria-hidden="true" />Neither better nor worse</span>
        <span><i className="sb-key-mid" aria-hidden="true" />Middle {city.areaNoun.toLowerCase()}</span>
        <span><i className="sb-key-one rough" aria-hidden="true" />Low confidence</span>
      </div>
      <div className="a-stats" role="list">
        {list.map((r, i) => {
          const head = i === 0 ? 'Prices and sales' : i === PLAIN_ROWS.filter((id) => list.some((x) => x.id === id)).length ? 'Growth, yield, and incidents' : null
          const row = renderRow(r)
          return head ? <Fragment key={r.id}><div className="a-group" role="presentation">{head}</div>{row}</Fragment> : row
        })}
      </div>
      <p className="footnote a-profile-foot">Bars show position among {city.name}'s {city.areaNoun.toLowerCase()}s, lowest to highest. Colour shows whether that position is favourable.</p>
      {tableBtn}
    </section>
  )
}

/** The open area's listing figures for the month (Zillow, by ZIP code, shared out by where the area's sales are): homes
 *  for sale at some point in the month, those newly listed that month with their share of the homes for sale, and the
 *  share of homes for sale whose asking price was cut. Two rings for the two shares, never one pie: they overlap. A
 *  figure resting on few homes is shown marked: "(small sample)" in its words, its ring hatched and its number muted,
 *  as the stat bars mark low confidence. */
function ForSaleCard({ l }: { l: Listings }) {
  const month = monthName(l.month)
  const share = l.newShare ?? null
  const cut = l.priceCutShare
  const shareThin = isThin(l, 'newShare'), cutThin = isThin(l, 'priceCutShare')
  const activeNote = withCaveat(countChange(l.activeYoY), isThin(l, 'activeYoY'))
  const cutNote = withCaveat(pointsChange(l.priceCutShareYoY), !cutThin && isThin(l, 'priceCutShareYoY'))   // once a figure
  const anyThin = (l.thin ?? []).some((f) => (f === 'activeYoY' ? l.activeYoY : f === 'newShare' ? share : f === 'priceCutShare' ? cut : l.priceCutShareYoY) != null)
  return (
    <section className="card a-forsale">
      <header className="card-head"><div><h3>Homes for sale, {monthYear(l.month)}</h3></div></header>
      <div className="fs-figs">
        {l.active != null && <div className="fs-fig fs-total">
          <div className="fs-text"><b className="fs-num big">{num(l.active)}</b><span className="fs-label">for sale in {month}</span>
            {activeNote && <span className="fs-note">{activeNote}</span>}</div>
        </div>}
        {l.newListings != null && <div className="fs-fig">
          {share != null && <Ring share={share} rough={shareThin} />}
          <div className="fs-text"><b className="fs-num">{num(l.newListings)}</b><span className="fs-label">newly listed in {month}</span>
            {share != null && <span className="fs-note">{withCaveat(`${sharePct(share)} of those for sale`, shareThin)}</span>}</div>
        </div>}
        {cut != null && <div className="fs-fig">
          <Ring share={cut / 100} rough={cutThin} />
          <div className="fs-text"><b className={`fs-num ${cutThin ? 'rough' : ''}`}>{sharePct(cut / 100)}</b>
            <span className="fs-label">of homes for sale had a price cut{cutThin && <span className="fs-caveat"> (small sample)</span>}</span>
            {cutNote && <span className="fs-note">{cutNote}</span>}</div>
        </div>}
      </div>
      {anyThin && <div className="sb-legend fs-legend"><span><i className="sb-key-one rough" aria-hidden="true" />Low confidence</span></div>}
    </section>
  )
}

/** A share drawn as a ring filled clockwise from the top to `share` (0-1): a picture only, hidden from screen readers,
 *  since the text beside it states the figure. `rough`: hatched, for a share resting on few homes. */
function Ring({ share, rough = false }: { share: number; rough?: boolean }) {
  const R = 15, C = 2 * Math.PI * R
  const s = Math.min(1, Math.max(0, share))
  const id = `fs-hatch${useId().replace(/[^a-zA-Z0-9_-]/g, '')}`
  return (
    <svg className="fs-ring" viewBox="0 0 40 40" aria-hidden="true">
      {rough && <defs><pattern id={id} width="3" height="3" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
        <rect width="3" height="3" className="fs-ring-hatch-bg" /><rect width="1.6" height="3" className="fs-ring-hatch" /></pattern></defs>}
      <circle cx="20" cy="20" r={R} className="fs-ring-track" />
      {s > 0 && <circle cx="20" cy="20" r={R} className="fs-ring-fill" style={rough ? { stroke: `url(#${id})` } : undefined} strokeDasharray={`${C * s} ${C}`} transform="rotate(-90 20 20)" />}
    </svg>
  )
}
