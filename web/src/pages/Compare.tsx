import { periods } from '../lib/period'
import '../styles/areas.css'   // the stat bars' rows and legend keys (components/StatBar.tsx)
import '../styles/crime.css'
import { Fragment, ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { Area, Areas, City, Grid, useData } from '../lib/data'
import { cssVar, Theme, useStageTop } from '../lib/hooks'
import { monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { classOf, quintiles, SCALE } from '../components/MapView'
import SectionMap, { escapeHtml, SectionFill } from '../components/SectionMap'
import { Delta, NAVal, Segmented, StatTile } from '../components/bits'
import { StatBar } from '../components/StatBar'
import { InfoTip } from '../components/InfoTip'
import { BUYER_LABEL, BUYER_TIP, buyerAbove, buyerLevel, changeMapShown, incidentNoneLine, noIncidentData, incidentChange, incidentMuted, incidentsWord, percentiles, PROPERTY_DEF, whyThin, propertyGraded, propertyHead, violentGraded } from '../lib/grades'

type Metric = 'violent' | 'property' | 'change' | 'price'
type Rate = 'violent' | 'property'

const METRICS: { id: Metric; label: string }[] = [
  { id: 'violent', label: 'Violent rate' },
  { id: 'property', label: 'Property rate' },
  { id: 'change', label: '1-year change' },
  { id: 'price', label: 'Median price' },
]
const RAMP: Record<Metric, string> = { violent: SCALE.incidents, property: SCALE.incidents, change: SCALE.change, price: SCALE.price }
/** Words at each end of a legend; the swatches between carry the class ranges. */
const ENDS: Record<Metric, [string, string]> = {
  violent: ['Fewer', 'more incidents per 1,000 residents'],
  property: ['Fewer', 'more property incidents per 1,000 residents'],
  change: ['Change in reported incidents:', ''],
  price: ['Lower', 'higher price'],
}
const swatch = (m: Metric, cls: number | null | undefined) => (cls == null ? undefined : `var(--${RAMP[m]}-${cls + 1})`)

function Legend({ metric, labels, extra }: { metric: Metric; labels: string[]; extra?: ReactNode }) {
  const [lo, hi] = ENDS[metric]
  return (
    <div className="map-legend over">
      <span className="muted">{lo}</span>
      {labels.map((t, i) => <span key={i}><i className="key-box" style={{ background: swatch(metric, i) }} />{t}</span>)}
      {hi && <span className="muted">{hi}</span>}
      {extra}
    </div>
  )
}
const CHANGE_LABELS = ['Down 20%+', 'Down', 'Little change', 'Up', 'Up 20%+']

const rateOf = (a: Area, r: Rate) => (r === 'violent' ? a.violentRate : a.propertyRate)
const valueOf = (a: Area, m: Metric) => (m === 'change' ? a.crimeYoY : m === 'price' ? a.median12 : rateOf(a, m))
const r1 = (v: number | null | undefined) => (v == null ? 'N/A' : v.toFixed(1))   // none here means too few to tell
const fmtMetric = (m: Metric, v: number | null | undefined) => (m === 'price' ? usdCompact(v) : m === 'change' ? pct0(v) : r1(v))
const pct0 = (v: number | null | undefined) => (v != null && Math.abs(v) < 0.5 ? '0%' : pct(v, 0))
/** The year-on-year change, or "no clear change" when it is no further from the city's than an ordinary year's swing. */
const changeText = (a: { crimeTrend?: string | null; crimeChange?: number | null }) => incidentChange(a) ?? 'N/A'
// a rate on a small area (lib/grades.ts violentGraded / propertyGraded): its bar hatched, "(small sample)" beside it
const few = (a: Area) => a.violentRate != null && !violentGraded(a)
const fewProperty = (a: Area) => a.propertyRate != null && !propertyGraded(a)
/** 0-4 class for the change map: significant falls and rises either side of a "no clear change" middle. */
const changeClass = (a: Area) => {
  if (a.crimeTrend === 'flat') return 2
  if (a.crimeYoY == null) return null
  return a.crimeYoY <= -20 ? 0 : a.crimeYoY < 0 ? 1 : a.crimeYoY < 20 ? 3 : 4
}

/* ---------------- map and area panel ---------------- */
interface Classing { cls: (number | null)[]; legend: string[] }

function classify(areas: Area[], m: Metric): Classing {
  if (m === 'change') return { cls: areas.map(changeClass), legend: CHANGE_LABELS }
  const vals = areas.map((a) => valueOf(a, m))
  const b = quintiles(vals.filter((v): v is number => v != null))
  const f = (v: number) => fmtMetric(m, v)
  return {
    cls: vals.map((v) => (v == null ? null : classOf(v, b))),
    legend: b.map((x, i) => (i === 0 ? `Up to ${f(x)}` : i === 4 ? `Over ${f(b[3])}` : `${f(b[i - 1])}–${f(x)}`)),
  }
}

/** The city publishes violent incidents (Alameda County: none, only property incidents for some towns). */
const hasViolent = (city: City) => city.context.violentRate != null
const NO_OPEN = 'No open incident data'

/** The city's word for its areas, lower case ("neighborhood", "district", "community area"), as the other pages use it. */
const nounOf = (city: City) => city.areaNoun.toLowerCase()
/** " (excl. shoplifting)" where the city's 1-year change leaves a kind out (context.crimeChangeNote). */
const changeNote = (cx: City['context']) => (cx.crimeChangeNote ? ` (${cx.crimeChangeNote})` : '')

function tipHtml(a: Area, violent: boolean, note = '') {
  const esc = escapeHtml
  const head = `<b>${esc(a.name)}</b>${a.group ? ` <span style="color:var(--muted)">${esc(a.group)}</span>` : ''}<br>`
  if (noIncidentData(a)) return `${head}${NO_OPEN}<br>Median ${usdCompact(a.median12)}`
  return head + (violent ? `Violent / 1k ${r1(a.violentRate)} (${incidentsWord(a.violentCount ?? 0, num)})<br>` : '') +
    `${propertyHead()} ${r1(a.propertyRate)} (${incidentsWord(a.propertyCount ?? 0, num)})<br>` +
    `Change${escapeHtml(note)}: ${changeText(a)}<br>Median ${usdCompact(a.median12)}`
}

type Pos = 'violent' | 'property' | 'change' | 'price'
const POS: Record<Pos, (a: Area) => number | null | undefined> = {
  violent: (a) => (noIncidentData(a) ? null : a.violentRate), property: (a) => (noIncidentData(a) ? null : a.propertyRate),
  change: (a) => (noIncidentData(a) ? null : a.crimeChange), price: (a) => a.median12,
}
/** Each panel figure's position among the city's areas (percentile, lowest to highest) and its lowest and highest values. */
function usePositions(areas: Area[]) {
  return useMemo(() => Object.fromEntries((Object.keys(POS) as Pos[]).map((id) => {
    const vals = areas.map(POS[id]).filter((v): v is number => v != null && Number.isFinite(v))
    return [id, { pctl: percentiles(areas, (a) => a.key, (a) => POS[id](a) ?? null), lo: Math.min(...vals), hi: Math.max(...vals) }]
  })) as Record<Pos, { pctl: Map<string, number>; lo: number; hi: number }>, [areas])
}

/** A rate's bar: hatched with "(small sample)" beside it on a small area with few incidents (its reason on hover), N/A with its reason where none. */
function RateBar({ label, value, cityValue, count, few, why, pos, areaKey, pool }: {
  label: ReactNode; value: number | null | undefined; cityValue: number | null | undefined; count: number | null | undefined
  few: boolean; why: string | null; pos: { pctl: Map<string, number>; lo: number; hi: number }; areaKey: string; pool: string
}) {
  const roughWhy = few ? `Small area, only ${incidentsWord(count ?? 0, num)}` : undefined
  const tip = [roughWhy, value == null ? null : `Area ${r1(value)}, city ${r1(cityValue)}`].filter(Boolean).join('\n')
  return <StatBar label={label} value={value == null && why ? <NAVal title={why} /> : r1(value)} note={`city ${r1(cityValue)}`} better="down"
    pctl={value == null ? null : pos.pctl.get(areaKey) ?? null} rough={few} roughWhy={roughWhy} pool={pool} tip={tip || undefined} ends={[r1(pos.lo), r1(pos.hi)]} />
}

function AreaPanel({ city, areas, selected, onSelect }: { city: City; areas: Area[]; selected: number; onSelect: (i: number) => void }) {
  const a = areas[selected]
  const cx = city.context
  const pos = usePositions(areas)
  const order = useMemo(() => areas.map((x, i) => ({ x, i })).sort((p, q) => p.x.name.localeCompare(q.x.name)), [areas])
  if (!a) return null
  const zips = zipsBeside(a.name, a.zips)
  const chg = pos.change.pctl.get(a.key) ?? null
  const pool = `${city.name}'s ${nounOf(city)}s`
  return (
    <aside className="crime-panel">
      <label className="field"><span>{city.areaNoun}</span>
        <select value={selected} onChange={(e) => onSelect(+e.target.value)}>
          {order.map(({ x, i }) => <option key={i} value={i}>{x.name}{x.group ? ` (${x.group})` : ''}</option>)}
        </select>
      </label>
      <div>
        <h4><i className="a-flag" aria-hidden="true" />{a.name}</h4>
        <div className="sub">{[a.residents ? `${num(a.residents)} residents` : null, zips.length ? `ZIP ${zips.join(', ')}` : null].filter(Boolean).join(', ')}</div>
      </div>
      <div className="crime-stats">
        {noIncidentData(a) ? <p className="muted crime-none">{NO_OPEN}</p> : <>
          {hasViolent(city) && <RateBar label="Violent / 1k" value={a.violentRate} cityValue={cx.violentRate} count={a.violentCount} few={few(a)} pool={pool}
            why={whyThin(a, a.violentCount == null ? 'rate' : 'violent')} pos={pos.violent} areaKey={a.key} />}
          <RateBar label="Property incidents / 1k" value={a.propertyRate} cityValue={cx.propertyRate} count={a.propertyCount} few={fewProperty(a)} pool={pool}
            why={whyThin(a, a.propertyCount == null ? 'rate' : 'property')} pos={pos.property} areaKey={a.key} />
          <StatBar label={`Incidents, 1 yr${changeNote(cx)}`} value={<span className={incidentMuted(a) ? 'a-unclear' : undefined}>{changeText(a)}</span>}
            note={`city ${changeText(cx)}`} better={incidentMuted(a) ? null : 'down'} pctl={chg} pool={pool}
            tip={chg == null ? undefined : `Area ${changeText(a)}, city ${changeText(cx)}`} ends={[incidentChange({ crimeChange: pos.change.lo })!, incidentChange({ crimeChange: pos.change.hi })!]} />
        </>}
        <StatBar label="Median sale price" value={usdCompact(a.median12)} note={`city ${usdCompact(city.kpi.median12)}`} better={null}
          pctl={pos.price.pctl.get(a.key) ?? null} pool={pool} ends={[usdCompact(pos.price.lo), usdCompact(pos.price.hi)]} />
        <StatBar label={<InfoTip tip={BUYER_TIP}>{BUYER_LABEL}</InfoTip>} value={buyerLevel(a) ?? '–'} note={buyerAbove(a, cx) || undefined} better={null} pctl={null} />
      </div>
      <div className="sb-legend crime-legend">
        <span><i className="sb-key-mid" aria-hidden="true" />Middle {city.areaNoun.toLowerCase()}</span>
        {!noIncidentData(a) && <span><i className="sb-key-one rough" aria-hidden="true" />Low confidence</span>}
        <span>Bars show where it sits among {pool}, lowest to highest.</span>
      </div>
    </aside>
  )
}

function Sections({ city, theme, areas, selected, onSelect }: { city: City; theme: Theme; areas: Area[]; selected: number; onSelect: (i: number) => void }) {
  const { data: grid } = useData<Grid>(`${city.id}/grid.json`)
  const violent = hasViolent(city)
  // a city that marks no area's 1-year change (context crimeAreaTrend false) has no change map: every area would read
  // "Little change" whatever its raw change. A link to ?metric=change falls back to the first tab.
  const options = METRICS.filter((m) => (violent || m.id !== 'violent') && (m.id !== 'change' || changeMapShown(city.context)))
  const [chosen, setMetric] = useState<Metric>(() => options.find((m) => m.id === new URLSearchParams(window.location.search).get('metric'))?.id ?? options[0].id)
  const metric = options.some((m) => m.id === chosen) ? chosen : options[0].id
  const classing = useMemo(() => classify(areas, metric), [areas, metric])
  const partial = (city.context.incidentTowns?.length ?? 0) > 0
  const fillOf = useMemo(() => {
    const colors = [1, 2, 3, 4, 5].map((k) => cssVar(`--${RAMP[metric]}-${k}`))
    return (ai: number): SectionFill | null => { const c = classing.cls[ai]; return c == null ? null : { color: colors[c] } }
  }, [classing, metric, theme])   // eslint-disable-line react-hooks/exhaustive-deps
  const tipOf = useMemo(() => (ai: number) => (areas[ai] ? tipHtml(areas[ai], violent, changeNote(city.context)) : ''), [areas, city, violent])
  const missing = classing.cls.some((c) => c == null)
  const splitRef = useRef<HTMLDivElement>(null)
  useStageTop(splitRef, true)   // the pane's height: no taller than the room under the page head (crime.css)
  return (
    <>
      {/* the map with its "Map shows" switch and key: one pane, held in view while the area panel beside it scrolls
          (styles/crime.css .crime-pane) */}
      <div className="crime-split" ref={splitRef}>
        <div className="map-pane crime-pane">
          <div className="crime-bar">
            <Segmented label="Map shows" options={options} value={metric} onChange={setMetric} />
          </div>
          {grid ? <SectionMap className="crime-map" city={city} theme={theme} grid={grid} fillOf={fillOf} tipOf={tipOf} selected={selected} onSelect={onSelect} />
            : <div className="map crime-map loading">Loading the map…</div>}
          <Legend metric={metric} labels={classing.legend} extra={<>
            {missing && <span><i className="key-box hollow" />{partial && metric !== 'price' ? 'No figure or no open data' : 'No figure'}</span>}
            {metric === 'change' && city.context.crimeChangeNote && <span className="muted">{city.context.crimeChangeNote}</span>}
          </>} />
        </div>
        <AreaPanel city={city} areas={areas} selected={selected} onSelect={onSelect} />
      </div>
    </>
  )
}

/* ---------------- page ---------------- */
export default function ComparePage({ city, theme }: { city: City; theme: Theme }) {
  const { data } = useData<Areas>(`${city.id}/areas.json`)
  const [selected, setSelected] = useState<number | null>(null)
  const areas = data?.areas ?? []

  // Start on the most populous area with a rate so every view is complete at rest.
  useEffect(() => {
    if (!data || selected != null) return
    let best = 0
    data.areas.forEach((a, i) => { if ((a.violentRate ?? a.propertyRate) != null && (a.residents ?? 0) > (data.areas[best].residents ?? 0)) best = i })
    setSelected(best)
  }, [data, selected])

  const cx = city.context
  const sel = selected ?? 0
  const depts = city.crimeSources ?? []
  if (!city.crimeSource && !depts.length) return <section className="card"><p className="muted">No incident data for {city.name} yet.</p></section>
  // the counts the city's rates are computed from (all listed areas); summed from rated areas only for older data
  const violentTotal = cx.violentTotal ?? areas.reduce((t, a) => t + (a.violentCount ?? 0), 0)
  const propertyTotal = cx.propertyTotal ?? areas.reduce((t, a) => t + (a.propertyCount ?? 0), 0)
  return (
    <>
      <div className="tiles crime-tiles">
        {hasViolent(city) && <StatTile label="Violent per 1,000" value={r1(cx.violentRate)}>
          <span className="muted">{num(violentTotal)} incidents, 12 months to {cx.crimeThrough ? monthLabel(cx.crimeThrough) : '–'}</span>
          {cx.violentNote && <span className="muted tile-note">{cx.violentNote}</span>}
        </StatTile>}
        <StatTile label={<InfoTip tip={PROPERTY_DEF}>{propertyHead()}</InfoTip>} value={r1(cx.propertyRate)}>
          <span className="muted">{num(propertyTotal)} incidents, 12 months to {cx.crimeThrough ? monthLabel(cx.crimeThrough) : '–'}</span>
        </StatTile>
        <StatTile label="Incidents, 1 year" value={changeText(cx)}>
          <span className="muted">{cx.crimeChangeThrough && cx.crimeChangeThrough !== cx.crimeThrough ? `12 months to ${monthLabel(cx.crimeChangeThrough)} vs the 12 before` : 'vs the year before'}</span>
          {cx.crimeChangeNote && <span className="muted tile-note">{cx.crimeChangeNote}</span>}
        </StatTile>
        <StatTile label={`Median sale price, ${periods(city).tag12}`} value={usd(city.kpi.median12)}><Delta value={city.kpi.median12YoY ?? null} suffix={periods(city).dated ? periods(city).vsYear : 'vs prior 12'} /></StatTile>
      </div>

      <section className="card">
        <header className="card-head">
          <div><h3>Reported incidents by {nounOf(city)}</h3>{incidentNoneLine(cx) && <p>{incidentNoneLine(cx)}</p>}</div>
        </header>
        {!data ? <div className="loading">Loading…</div>
          : <Sections city={city} theme={theme} areas={areas} selected={sel} onSelect={setSelected} />}
      </section>

      <p className="footnote">
        Police reports from {depts.length
          ? depts.map((d, i) => <Fragment key={d.url + i}>{i ? (i < depts.length - 1 ? ', ' : depts.length > 2 ? ', and ' : ' and ') : ''}<a href={d.url} target="_blank" rel="noopener noreferrer">{d.name}</a></Fragment>)
          : <>the <a href={city.crimeLink ?? undefined} target="_blank" rel="noopener noreferrer">{city.crimeSource}</a></>}, last 12 months.{hasViolent(city) && ' Violent: homicide, rape, robbery, aggravated assault.'} Property: burglary, theft, vehicle theft, arson.
      </p>
    </>
  )
}
