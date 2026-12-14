import { periods } from '../lib/period'
import '../styles/crime.css'
import { Fragment, ReactNode, useEffect, useMemo, useState } from 'react'
import { Area, Areas, City, Grid, useData } from '../lib/data'
import { cssVar, Theme } from '../lib/hooks'
import { monthLabel, num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { classOf, quintiles, SCALE } from '../components/MapView'
import SectionMap, { escapeHtml, SectionFill } from '../components/SectionMap'
import { Delta, NAVal, Segmented, StatTile } from '../components/bits'
import { InfoTip } from '../components/InfoTip'
import { BUYER_LABEL, BUYER_TIP, buyerAbove, buyerLevel, changeMapShown, incidentNoneLine, noIncidentData, incidentChange, incidentMuted, incidentsWord, PROPERTY_DEF, whyThin, propertyGraded, propertyHead, violentGraded } from '../lib/grades'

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
    <div className="map-legend">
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
// a rate on a small area (lib/grades.ts violentGraded / propertyGraded): its bar is drawn muted
const few = (a: Area) => a.violentRate != null && !violentGraded(a)
const fewProperty = (a: Area) => a.propertyRate != null && !propertyGraded(a)
/** 0-4 class for the change map: significant falls and rises either side of a "no clear change" middle. */
const changeClass = (a: Area) => {
  if (a.crimeTrend === 'flat') return 2
  if (a.crimeYoY == null) return null
  return a.crimeYoY <= -20 ? 0 : a.crimeYoY < 0 ? 1 : a.crimeYoY < 20 ? 3 : 4
}

/** Value at quantile q of the non-null values. */
function quantile(values: number[], q: number) {
  const v = [...values].sort((a, b) => a - b)
  return v.length ? v[Math.min(v.length - 1, Math.floor(q * (v.length - 1)))] : 0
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

/** The city's own word for its areas where it is not a neighbourhood ("district", "area"); else "neighbourhood". */
const ownNoun = (city: City) => !!city.context.incidentTowns?.length || city.areaNoun !== 'Neighborhood'
/** " (excl. shoplifting)" where the city's 1-year change leaves a kind out (context.crimeChangeNote). */
const changeNote = (cx: City['context']) => (cx.crimeChangeNote ? ` (${cx.crimeChangeNote})` : '')

function tipHtml(a: Area, violent: boolean, note = '') {
  const esc = escapeHtml
  const head = `<b>${esc(a.name)}</b>${a.group ? ` <span style="color:var(--muted)">${esc(a.group)}</span>` : ''}<br>`
  if (noIncidentData(a)) return `${head}${NO_OPEN}<br>Median ${usdCompact(a.median12)}`
  return head + (violent ? `Violent / 1k ${r1(a.violentRate)} (${incidentsWord(a.violentCount ?? 0, num)})<br>` : '') +
    `${propertyHead()} ${r1(a.propertyRate)} (${incidentsWord(a.propertyCount ?? 0, num)})<br>` +
    `Change${escapeHtml(note)}: ${changeText(a)} · Median ${usdCompact(a.median12)}`
}

function Meter({ label, value, cityValue, lo, hi, log, zero, fmt, text, cityText, color, muted, why }: {
  muted?: boolean; color?: string; label: string; why?: string | null; value: number | null; cityValue: number | null; lo: number; hi: number; log?: boolean; zero?: boolean; fmt: (v: number | null) => string
  text?: string; cityText?: string
}) {
  const pos = (v: number) => {
    const t = log ? (Math.log(v) - Math.log(lo)) / (Math.log(hi) - Math.log(lo)) : (v - lo) / (hi - lo)
    return Math.max(0, Math.min(1, t)) * 100
  }
  const base = zero ? pos(0) : 0
  const p = value == null ? null : pos(value)
  return (
    <div className="meter-row">
      <div className="meter-top"><span>{label}</span><span>{value == null && text == null && why ? <NAVal title={why} /> : <b className={muted ? 'muted' : undefined}>{text ?? fmt(value)}</b>} <small>city {cityText ?? fmt(cityValue)}</small></span></div>
      <div className="meter">
        {zero && <i className="meter-zero" style={{ left: `${base}%` }} />}
        {p != null && <i className="meter-fill" style={{ background: color, left: `${Math.min(base, p)}%`, width: `${Math.max(Math.abs(p - base), 1.5)}%` }} />}
        {cityValue != null && <i className="meter-city" style={{ left: `${pos(cityValue)}%` }} />}
      </div>
    </div>
  )
}

function AreaPanel({ city, areas, selected, onSelect }: { city: City; areas: Area[]; selected: number; onSelect: (i: number) => void }) {
  const a = areas[selected]
  const cx = city.context
  const dom = useMemo(() => {
    const vals = (f: (x: Area) => number | null) => areas.map(f).filter((v): v is number => v != null)
    const prices = vals((x) => x.median12).filter((v) => v > 0)
    return {
      violent: quantile(vals((x) => x.violentRate), 0.95),
      property: quantile(vals((x) => x.propertyRate), 0.95),
      change: Math.max(25, quantile(vals((x) => (x.crimeChange == null ? null : Math.abs(x.crimeChange))), 0.95)),
      pmin: Math.min(...prices), pmax: Math.max(...prices),
    }
  }, [areas])
  const cls = useMemo(() => Object.fromEntries(METRICS.map((m) => [m.id, classify(areas, m.id).cls])) as Record<Metric, (number | null)[]>, [areas])
  const col = (m: Metric) => swatch(m, cls[m][selected])
  const order = useMemo(() => areas.map((x, i) => ({ x, i })).sort((p, q) => p.x.name.localeCompare(q.x.name)), [areas])
  if (!a) return null
  const top = (v: number, c: number | null, cap: number) => Math.max(cap * 1.1, (c ?? 0) * 1.6, v * 1.05)
  const chg = Math.max(dom.change, Math.abs(a.crimeChange ?? 0), Math.abs(cx.crimeChange ?? 0)) * 1.1
  return (
    <aside className="crime-panel">
      <label className="field"><span>{ownNoun(city) ? city.areaNoun : 'Neighbourhood'}</span>
        <select value={selected} onChange={(e) => onSelect(+e.target.value)}>
          {order.map(({ x, i }) => <option key={i} value={i}>{x.name}{x.group ? ` (${x.group})` : ''}</option>)}
        </select>
      </label>
      <div>
        <h4>{a.name}</h4>
        <div className="sub">{[a.residents ? `${num(a.residents)} residents` : null, zipsBeside(a.name, a.zips).length ? `ZIP ${zipsBeside(a.name, a.zips).join(', ')}` : null].filter(Boolean).join(' · ')}</div>
      </div>
      {noIncidentData(a) ? <p className="muted crime-none">{NO_OPEN}</p> : <>
        {hasViolent(city) && <Meter color={few(a) ? 'var(--muted)' : col('violent')} label="Violent / 1k" value={a.violentRate} cityValue={cx.violentRate} lo={0} hi={top(a.violentRate ?? 0, cx.violentRate, dom.violent)} fmt={r1}
          why={whyThin(a, a.violentCount == null ? 'rate' : 'violent')} />}
        <Meter color={fewProperty(a) ? 'var(--muted)' : col('property')} label="Property incidents / 1k" value={a.propertyRate} cityValue={cx.propertyRate} lo={0} hi={top(a.propertyRate ?? 0, cx.propertyRate, dom.property)} fmt={r1}
          why={whyThin(a, a.propertyCount == null ? 'rate' : 'property')} />
        <Meter color={incidentMuted(a) ? 'var(--muted)' : col('change')} label={`Incidents, 1 yr${changeNote(cx)}`} value={a.crimeChange ?? null} cityValue={cx.crimeChange ?? null} lo={-chg} hi={chg} zero fmt={pct0}
          text={changeText(a)} cityText={changeText(cx)} muted={incidentMuted(a)} />
      </>}
      <Meter color={col('price')} label="Median sale price" value={a.median12} cityValue={city.kpi.median12} lo={dom.pmin} hi={dom.pmax} log fmt={usdCompact} />
      <div className="meter-row"><div className="meter-top"><span><InfoTip tip={BUYER_TIP}>{BUYER_LABEL}</InfoTip></span><span><b>{buyerLevel(a) ?? '–'}</b>{buyerAbove(a, cx) && <> <small>{buyerAbove(a, cx)}</small></>}</span></div></div>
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
  return (
    <>
      <div className="crime-bar" style={{ marginBottom: 10 }}>
        <Segmented label="Map shows" options={options} value={metric} onChange={setMetric} />
      </div>
      <div className="crime-split">
        <div>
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
          {cx.violentNote && <span className="muted"> · {cx.violentNote}</span>}
        </StatTile>}
        <StatTile label={<InfoTip tip={PROPERTY_DEF}>{propertyHead()}</InfoTip>} value={r1(cx.propertyRate)}>
          <span className="muted">{num(propertyTotal)} incidents, 12 months to {cx.crimeThrough ? monthLabel(cx.crimeThrough) : '–'}</span>
        </StatTile>
        <StatTile label="Incidents, 1 year" value={changeText(cx)}><span className="muted">{cx.crimeChangeThrough && cx.crimeChangeThrough !== cx.crimeThrough ? `12 months to ${monthLabel(cx.crimeChangeThrough)} vs the 12 before` : 'vs the year before'}{cx.crimeChangeNote ? ` · ${cx.crimeChangeNote}` : ''}</span></StatTile>
        <StatTile label={`Median sale price, ${periods(city).tag12}`} value={usd(city.kpi.median12)}><Delta value={city.kpi.median12YoY ?? null} suffix={periods(city).dated ? periods(city).vsYear : 'vs prior 12'} /></StatTile>
      </div>

      <section className="card">
        <header className="card-head">
          <div><h3>Reported incidents by {ownNoun(city) ? city.areaNoun.toLowerCase() : 'neighbourhood'}</h3>{incidentNoneLine(cx) && <p>{incidentNoneLine(cx)}</p>}</div>
        </header>
        {!data ? <div className="loading">Loading…</div>
          : <Sections city={city} theme={theme} areas={areas} selected={sel} onSelect={setSelected} />}
      </section>

      <p className="footnote">
        Police reports from {depts.length
          ? depts.map((d, i) => <Fragment key={d.url + i}>{i ? (i === depts.length - 1 ? ' and ' : ', ') : ''}<a href={d.url} target="_blank" rel="noopener noreferrer">{d.name}</a></Fragment>)
          : <>the <a href={city.crimeLink ?? undefined} target="_blank" rel="noopener noreferrer">{city.crimeSource}</a></>}, last 12 months.{hasViolent(city) && ' Violent: homicide, rape, robbery, aggravated assault.'} Property: burglary, theft, vehicle theft, arson.
      </p>
    </>
  )
}
