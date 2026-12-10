import '../styles/drivers.css'
import { useState } from 'react'
import { City, ModelBreakdown, ModelEffect, ModelScore, PhotoEffectPart, PhotoEffects, PhotoStatus, PriceModel, useData } from '../lib/data'
import { monthLabel, num, pct } from '../lib/format'
import { useWidth } from '../lib/hooks'
import { niceTicks } from '../charts/scale'
import ChartCard from '../charts/ChartCard'
import { Segmented, StatTile } from '../components/bits'

const p0 = (v: number | null | undefined) => (v == null ? '–' : `${v.toFixed(1)}%`)

interface Row {
  key: string; label: string; sub?: string
  pct: number; lo: number | null; hi: number | null
  alt?: { pct: number; lo: number | null; hi: number | null } | null   // second estimate, drawn hollow
  tip: [string, string][]
  ref?: boolean
  child?: boolean   // a part of the row above: drawn indented, smaller and lighter
  faint?: boolean   // not clear: the likely range crosses zero (drawn muted)
  band?: string     // only a rough range is known: drawn as a band from lo to hi, labelled with this text
}

/** Interior "Rehabbed" is shown only as a rough range. Its size moves with how sales made just before a renovation
 *  are left out (about +12% to +32% across the rules and test years in the independent check,
 *  tools/exclusion_check.py); its direction does not. */
const ROUGH: Record<string, { level: string; lo: number; hi: number; text: string }> = {
  'Interior condition': { level: 'Rehabbed', lo: 15, hi: 30, text: '+15% to +30%' },
}
/** Levels hidden from a ladder: every home with a rehabbed exterior is also rated rehabbed or new inside, so this
 *  level measures nothing of its own. */
const HIDDEN: Record<string, string[]> = { 'Exterior condition': ['Rehabbed'] }

/** Horizontal effects on one % axis: bars (or dots) from 0, with 95% interval whiskers and a hover tooltip per row. */
function EffectChart({ rows, mode, altName, fmt = (v: number) => pct(v), axisFmt = (v: number) => pct(v, 0), label = 'Price difference, in percent' }: {
  rows: Row[]; mode: 'bar' | 'dot'; altName?: string; fmt?: (v: number) => string; axisFmt?: (v: number) => string; label?: string
}) {
  const [ref, width] = useWidth<HTMLDivElement>()
  const [hover, setHover] = useState<number | null>(null)
  const narrow = width < 560
  const labelW = narrow ? 0 : Math.min(210, width * 0.34)
  const valueW = 58
  const rowH = narrow ? 46 : 32
  const childH = narrow ? 38 : 24
  const indent = narrow ? 12 : 0
  const top = 6, bottom = 24
  const rowTop: number[] = []
  rows.reduce((y, r) => { rowTop.push(y); return y + (r.child ? childH : rowH) }, top)
  const hOf = (i: number) => (rows[i].child ? childH : rowH)
  const lo = Math.min(0, ...rows.flatMap((r) => [r.pct, r.lo ?? r.pct, r.alt?.pct ?? 0, r.alt?.lo ?? 0]))
  const hi = Math.max(0, ...rows.flatMap((r) => [r.pct, r.hi ?? r.pct, r.alt?.pct ?? 0, r.alt?.hi ?? 0]))
  const ticks = niceTicks(lo, hi, narrow ? 4 : 6)
  const x0 = narrow ? 20 : labelW + 4, x1 = Math.max(x0 + 40, width - valueW - 6)
  const x = (v: number) => x0 + ((v - ticks[0]) / (ticks[ticks.length - 1] - ticks[0])) * (x1 - x0)
  const height = (rows.length ? rowTop[rows.length - 1] + hOf(rows.length - 1) : top) + bottom
  const barY = (i: number) => rowTop[i] + (narrow ? (rows[i].child ? 24 : 26) : hOf(i) / 2)

  return (
    <div className="chart eff-chart" ref={ref} style={{ minHeight: height }}>
      {width > 0 && (
        <svg width={width} height={height} role="img" aria-label={label} onPointerLeave={() => setHover(null)}>
          {ticks.map((t) => (
            <g key={t}>
              <line className={t === 0 ? 'baseline' : 'grid'} x1={x(t)} x2={x(t)} y1={top} y2={height - bottom} />
              <text className="axis" x={x(t)} y={height - 8} textAnchor="middle">{axisFmt(t)}</text>
            </g>
          ))}
          {rows.map((r, i) => {
            const y = barY(i)
            const on = hover == null || hover === i
            const cls = r.child ? ' child' : ''
            const bh = r.child ? 8 : 12, tick = r.child ? 3.5 : 5
            const cw = r.child ? 5.9 : 6.4
            return (
              <g key={r.key} className={`${r.child ? 'eff-part' : 'eff-row'}${r.faint ? ' faint' : ''}`} opacity={on ? 1 : 0.5}
                onPointerEnter={() => setHover(i)} onPointerDown={() => setHover(i)}>
                <rect x={0} y={rowTop[i]} width={width} height={hOf(i)} fill="transparent" />
                {narrow
                  ? <text className={`eff-label${cls}`} x={indent * (r.child ? 1 : 0)} y={rowTop[i] + (r.child ? 12 : 13)}>{r.label}{r.sub && (r.label.length + r.sub.length + 3) * cw + (r.child ? indent : 0) < width && <tspan className="eff-sub"> · {r.sub}</tspan>}</text>
                  : <>
                      <text className={`eff-label${cls}`} x={labelW - 6} y={r.sub && !r.child ? y - 3 : y} dy={r.sub && !r.child ? 0 : '0.32em'} textAnchor="end">{r.label}</text>
                      {r.sub && !r.child && <text className="eff-sub" x={labelW - 6} y={y + 10} textAnchor="end">{r.sub}</text>}
                    </>}
                {r.child && narrow && <path className="eff-branch" d={`M${indent / 2} ${rowTop[i] - 6} V${rowTop[i] + 8} H${indent - 2}`} />}
                {mode === 'bar' && !r.ref && (
                  <rect className={`eff-bar${cls}`} x={Math.min(x(0), x(r.pct))} y={y - bh / 2} width={Math.max(1.5, Math.abs(x(r.pct) - x(0)))} height={bh} rx={r.child ? 2 : 3} />
                )}
                {r.lo != null && r.hi != null && !r.ref && !r.band && (
                  <g className={`eff-ci${cls}`}>
                    <line x1={x(r.lo)} x2={x(r.hi)} y1={y} y2={y} />
                    <line x1={x(r.lo)} x2={x(r.lo)} y1={y - tick} y2={y + tick} />
                    <line x1={x(r.hi)} x2={x(r.hi)} y1={y - tick} y2={y + tick} />
                  </g>
                )}
                {r.band && r.lo != null && r.hi != null && <rect className="eff-band" x={x(r.lo)} y={y - 6} width={Math.max(2, x(r.hi) - x(r.lo))} height={12} rx={6} />}
                {mode === 'dot' && r.alt && !r.ref && <circle className="eff-alt" cx={x(r.alt.pct)} cy={y} r={5} />}
                {mode === 'dot' && !r.band && <circle className={r.ref ? 'eff-ref' : 'eff-dot'} cx={x(r.pct)} cy={y} r={r.ref ? 4 : 5} />}
                <text className={`eff-value${cls}`} x={width - 2} y={y} dy="0.32em" textAnchor="end">{r.ref ? 'base' : r.band ? (narrow ? `+${r.lo}–${r.hi}%` : `+${r.lo} to +${r.hi}%`) : fmt(r.pct)}</text>
              </g>
            )
          })}
        </svg>
      )}
      {mode === 'dot' && altName && (
        <div className="legend">
          <span><svg width="12" height="12" aria-hidden="true"><circle className="eff-dot" cx="6" cy="6" r="5" /></svg>All sales since 2019</span>
          <span><svg width="12" height="12" aria-hidden="true"><circle className="eff-alt" cx="6" cy="6" r="4.5" /></svg>{altName}</span>
        </div>
      )}
      {hover != null && rows[hover] && (
        <div className="tooltip" style={{ left: Math.min(Math.max(0, x(rows[hover].pct) - 90), Math.max(0, width - 250)), top: barY(hover) + 12 }}>
          <div className="tooltip-title">{rows[hover].label}{rows[hover].sub ? ` · ${rows[hover].sub}` : ''}</div>
          {rows[hover].tip.map(([k, v]) => <div key={k} className="tooltip-row"><span>{k}</span><b>{v}</b></div>)}
        </div>
      )}
    </div>
  )
}

/** Data labels in plain words, e.g. the neighbourhood contrast. */
const plain = (s: string) => s.replace('upper vs lower quartile area', 'top vs bottom quarter of areas').replace(/^Characteristics are the city's current property record, not the record at the time of each sale\.$/, "Home details are today's city record, not as of each sale.")

const interval = (e: { lo: number | null; hi: number | null }) => (e.lo == null || e.hi == null ? 'n/a' : `${pct(e.lo)} to ${pct(e.hi)}`)
/** The likely range includes zero: the data cannot tell this apart from no difference. */
const unclear = (e: { lo: number | null; hi: number | null; ref?: boolean }) => !e.ref && e.lo != null && e.hi != null && e.lo <= 0 && e.hi >= 0

function ladderRows(name: string, levels: ModelEffect[], alt: ModelEffect[] | null | undefined): Row[] {
  const altBy = new Map((alt ?? []).map((a) => [a.level, a]))
  const rough = ROUGH[name]
  return ladderLevels(name, levels).map((l) => {
    const a = altBy.get(l.level)
    const faint = unclear(l)
    if (rough && l.level === rough.level) {
      return { key: l.level, label: l.level, pct: (rough.lo + rough.hi) / 2, lo: rough.lo, hi: rough.hi, band: rough.text,
        tip: [['Sold for', rough.text], ['Homes sold', num(l.n)]] }
    }
    return {
      key: l.level, label: l.level, pct: l.pct, lo: l.lo, hi: l.hi, ref: l.ref, faint,
      alt: a && !a.ref ? { pct: a.pct, lo: a.lo, hi: a.hi } : null,
      tip: l.ref ? [['Others compared with', 'this'], ['Homes sold', num(l.n)]] : [
        ['Sold for', moreLess(l.pct)], ['Range', interval(l)],
        ...(a ? [['2023–24 sales only', pct(a.pct)] as [string, string]] : []), ['Homes sold', num(l.n)],
      ],
    }
  })
}

/** The levels a ladder shows: recorded ones, less any that measure nothing on their own (HIDDEN). */
const ladderLevels = (name: string, levels: ModelEffect[]) => levels.filter((l) => !l.missing && !(HIDDEN[name] ?? []).includes(l.level))

const SHORT: Record<string, string> = {
  assessor: 'City assessment', model: 'Home features', nearby: 'Features + nearby sales',
  adjusted: 'Assessment + features', ppsf: 'Price per sq ft', assessorNow: "Today's assessment",
}
const TINY: Record<string, string> = {
  assessor: 'Assessed', model: 'Features', nearby: '+ Nearby', adjusted: 'Assessed + adj.', ppsf: '$/sq ft', assessorNow: 'Assessed now',
}
const SUB: Record<string, string> = {
  assessor: 'set before the sale',
  model: 'and neighborhood',
  adjusted: 'fine-tuned with features, nearby sales',
  ppsf: "area's typical $/sq ft × size",
  assessorNow: 'set after many of these sales',
}

const more = (v: number) => `${Math.abs(v).toFixed(0)}% ${v < 0 ? 'less' : 'more'}`
const moreLess = (v: number) => `${Math.abs(v).toFixed(1)}% ${v < 0 ? 'less' : 'more'}`

const statusOf = (e: PhotoEffectPart): PhotoStatus => e.status ?? (e.clear ? 'clear' : 'unclear')

/** "1–2 points better": the gain on all unseen homes and without the cheapest ones (data.error.over). */
function gainText(all: number, over: number | null) {
  const [a, b] = [all, over ?? all].map((v) => Math.max(0, Math.round(v))).sort((x, y) => x - y)
  return `${a === b ? a : `${a}–${b}`} point${b === 1 ? '' : 's'} better`
}

/** Photo findings on recently sold homes against the estimate; renders nothing when the city has no such file. */
function PhotoFindings({ city }: { city: City }) {
  const { data } = useData<PhotoEffects>(`${city.id}/photo-effects.json`)
  if (!data?.effects?.length || !data.error) return null
  // the page shows the findings that held up on unseen homes; the rest are on Methods
  const clear = data.effects.filter((e) => statusOf(e) === 'clear')
  const tip = (e: PhotoEffectPart & { vs?: string }): [string, string][] => [
    ['Sold for', `${more(e.pct)} than the estimate`], ['Range', interval(e)],
    ...(e.vs ? [['Compared with', e.vs] as [string, string]] : []), ['Homes', num(e.n)],
  ]
  const rows: Row[] = clear.flatMap((e) => [
    { key: e.label, label: e.label, sub: `${num(e.n)} homes`, pct: e.pct, lo: e.lo, hi: e.hi, tip: tip(e) },
    ...(e.parts ?? []).filter((p) => statusOf(p) === 'clear').map((p) => ({
      key: `${e.label}/${p.label}`, label: p.label, sub: `${num(p.n)} homes`,
      pct: p.pct, lo: p.lo, hi: p.hi, tip: tip(p), child: true,
    })),
  ])
  const { levelled, after, over } = data.error
  const from = levelled ?? data.error.before
  const tableRows = clear.flatMap((e) => [e, ...(e.parts ?? []).filter((p) => statusOf(p) === 'clear').map((p) => ({ ...p, label: `– ${p.label}` }))])
  return (
    <ChartCard title="What photos tell us" subtitle={`${num(data.homes)} homes sold in the last year`}
      table={{ head: ['Photo finding', 'Vs estimate', 'Range', 'Homes'], rows: tableRows.map((e) => [e.label, pct(e.pct), interval(e), num(e.n)]) }}>
      <p className="photo-gain">
        <span>Typical error</span>
        <b className="num">{p0(from)}</b><span aria-label="to">→</span><b className="num after">{p0(after)}</b>
        <span className="muted">with photos</span>
        <span className="muted photo-gain-note">{gainText(from - after, over ? -over.diff[0] : null)}</span>
      </p>
      {rows.length > 0 && <>
        <p className="photo-lead">Sold for more (or less) than the estimate</p>
        <EffectChart rows={rows} mode="bar" label="Photo findings and sale price vs the estimate, in percent" />
      </>}
      {data.tested ? <p className="footnote">Tested on {num(data.tested)} unseen homes</p> : null}
    </ChartCard>
  )
}

export default function Drivers({ city }: { city: City }) {
  const { data, error } = useData<PriceModel>(`${city.id}/model.json`)
  const [split, setSplit] = useState<'type' | 'band'>('band')
  const [mode, setMode] = useState<'aligned' | 'forecast'>('forecast')
  if (error) return <div className="notice">Price drivers are not available for {city.name} yet.</div>
  if (!data) return <div className="loading">Loading {city.name}…</div>

  const bt = data.backtest
  const m = Object.fromEntries(bt.methods.map((x) => [x.id, x]))
  const s = (id: string) => m[id]?.[mode]
  const err = (id: string) => s(id)?.mdape ?? null
  // the blind yardstick: the assessment certified before each sale; where none is published, the price-per-sq-ft rule
  // (today's assessment was set after, and partly from, these same sales, so it is no blind comparison)
  const ref = m.assessor ? 'assessor' : 'ppsf'
  const refName = ref === 'assessor' ? "the city's assessment" : 'price per sq ft'
  const fair = ['nearby', 'adjusted', 'model'].filter((id) => m[id])
  const best = fair.reduce((a, b) => ((err(b) ?? 99) < (err(a) ?? 99) ? b : a), fair[0])
  const beats = (id: string) => (err(id) ?? 99) < (err(ref) ?? 0)

  const headline = beats('nearby')
    ? `Home features plus nearby sales beat ${refName}: typical error ${p0(err('nearby'))} vs ${p0(err(ref))}.`
    : beats('adjusted')
      ? `Features and nearby sales alone miss by ${p0(err('nearby'))}, vs ${p0(err(ref))} for the city's assessment. Fine-tuning the assessment with them gets ${p0(err('adjusted'))}.`
      : `${refName[0].toUpperCase()}${refName.slice(1)} is still closest: typical error ${p0(err(ref))}, vs ${p0(err(best))} for our best estimate.`

  const methodRows: Row[] = bt.methods.map((x) => ({
    key: x.id, label: SHORT[x.id] ?? x.name, sub: SUB[x.id], pct: x[mode].mdape ?? 0, lo: null, hi: null,
    tip: [['Typical error', p0(x[mode].mdape)], ['Within 10% of price', p0(x[mode].within10)], ['Within 20% of price', p0(x[mode].within20)], ['Leans high (+) or low (−)', pct(x[mode].bias)]],
  }))

  const drivers = data.drivers.filter((d) => d.headline)
  const driverRows: Row[] = drivers.map((d) => {
    const h = d.headline as ModelEffect
    const faint = unclear(h)
    return {
      key: d.name, label: d.name,
      sub: (d.kind === 'cat' ? `${h.level} vs ${d.ref}` : plain(h.level)) + (d.note ? `, ${d.note}` : ''),
      pct: h.pct, lo: h.lo, hi: h.hi, faint,
      tip: [
        ['Sold for', moreLess(h.pct)], ['Range', interval(h)],
        ['Explains', d.oos == null ? '–' : `${d.oos.toFixed(2)}% of price gaps`],
        ['Known for', `${d.coverage.toFixed(0)}% of sales`],
      ],
    }
  })
  const misses = (data.assessorMisses?.drivers ?? []).filter((d) => (d.oos ?? 0) > 0.005).slice(0, 6)
  const cond = data.currentRecord?.conditions ?? {}
  const ladders = ['Interior condition', 'Exterior condition'].map((name) => ({ name, d: data.drivers.find((x) => x.name === name) })).filter((x) => x.d?.levels)
  const ids = bt.methods.map((x) => x.id)
  const breakdown: ModelBreakdown[] = split === 'type' ? bt.byType : bt.byBand
  const pick = (b: ModelBreakdown, id: string) => (mode === 'aligned' ? b[id] as ModelScore | undefined : b.forecast[id])

  const lean = s('nearby')?.bias
  const level = mode === 'forecast' && lean != null && Math.abs(lean) >= 1 ? `Estimates run ${Math.abs(lean).toFixed(0)}% ${lean < 0 ? 'low' : 'high'}` : null

  return (
    <>
      <p className={`drivers-headline ${beats(best) ? '' : 'flag'}`}>{headline}</p>
      {m.nearby && <p className="drivers-accuracy">Half of estimates were within {Math.round(m.nearby.forecast.mdape ?? 0)}% of the later sale price.
        {level && <span className="muted drivers-level">{level}</span>}</p>}
      <div className="filters">
        <Segmented label="How the model was tested" value={mode} onChange={setMode}
          options={[{ id: 'forecast', label: 'Blind test' }, { id: 'aligned', label: 'Not blind' }]} />
        <span className="muted">{mode === 'forecast'
          ? `Saw nothing after ${monthLabel(bt.trainThrough)}, then guessed ${num(bt.n)} later sales`
          : `Same ${num(bt.n)} sales, but shown how prices moved after ${monthLabel(bt.trainThrough)}`}</span>
      </div>
      <div className="tiles">
        <StatTile hero label={SHORT.nearby} value={p0(err('nearby'))}>
          <span className="muted">typical error</span>
        </StatTile>
        {m.adjusted && <StatTile label={SHORT.adjusted} value={p0(err('adjusted'))}>
          <span className="muted">{p0(s('adjusted')?.within10)} within 10%</span>
        </StatTile>}
        <StatTile label={SHORT[ref]} value={p0(err(ref))}>
          <span className="muted">{p0(s(ref)?.within10)} within 10%</span>
        </StatTile>
      </div>

      <div className="split">
        <ChartCard title="How close each estimate gets" subtitle="Typical error · shorter is better"
          table={{ head: ['Estimate', 'Typical error', 'Within 10%', 'Within 20%', 'Leans high (+) / low (−)'], rows: bt.methods.map((x) => [SHORT[x.id] ?? x.name, p0(x[mode].mdape), p0(x[mode].within10), p0(x[mode].within20), pct(x[mode].bias)]) }}>
          <EffectChart rows={methodRows} mode="bar" fmt={(v) => p0(v)} axisFmt={(v) => `${v}%`} label="Typical error by estimate" />
        </ChartCard>
        {misses.length > 0 && (
          <section className="card misses">
            <header className="card-head"><div>
              <h3>What the assessment misses</h3>
              <p>Adding these to it cuts the error most</p>
            </div></header>
            <ol>
              {misses.map((d) => (
                <li key={d.name}>
                  <b>{d.name}</b>
                  <span>{d.headline && d.headline.pct != null ? `${pct(d.headline.pct)} · ${d.headline.level}` : 'location within the city'}</span>
                  <em className="num">{d.oos?.toFixed(2)}%</em>
                </li>
              ))}
            </ol>
            <p className="footnote">Right: price gaps each explains beyond the assessment.</p>
          </section>
        )}
      </div>

      <ChartCard title="What moves price" subtitle="Price gap between otherwise similar homes · most telling first"
        table={{ head: ['Feature', 'Compared', 'Difference', 'Range', 'Explains', 'Known for'], rows: drivers.map((d) => [d.name, plain(d.headline?.level ?? ''), pct(d.headline?.pct), d.headline ? interval(d.headline) : '', d.oos == null ? '–' : `${d.oos.toFixed(2)}%`, `${d.coverage.toFixed(0)}%`]) }}>
        <EffectChart rows={driverRows} mode="bar" />
      </ChartCard>

      <div className="grid-2">
        {ladders.map(({ name, d }) => (
          <ChartCard key={name} title={name} subtitle={`Price difference vs "${d!.ref}"`}
            table={{ head: ['Rating', 'Difference', 'Range', '2023–24 only', 'Sales'], rows: ladderLevels(name, d!.levels!).map((l) => {
              const a = cond[name]?.recentOnly?.find((x) => x.level === l.level)
              if (ROUGH[name]?.level === l.level) return [l.level, ROUGH[name].text, '', '–', num(l.n)]
              return [l.level, l.ref ? 'base' : pct(l.pct), l.ref ? '' : interval(l), a && !a.ref ? pct(a.pct) : '–', num(l.n)]
            }) }}>
            <EffectChart rows={ladderRows(name, d!.levels!, cond[name]?.recentOnly)} mode="dot" altName="2023–24 sales only" />
          </ChartCard>
        ))}
      </div>

      {city.hasPhotoEffects && <PhotoFindings city={city} />}

      <ChartCard title="Error by price and home type" subtitle="Typical error, % · lower is better"
          table={{ head: ['Group', 'Sales', ...ids.map((id) => `${SHORT[id] ?? id}: leans`)], rows: breakdown.map((b) => [b.label, b.n, ...ids.map((id) => pct(pick(b, id)?.bias))]) }}>
          <Segmented label="Group by" value={split} onChange={setSplit}
            options={[{ id: 'band', label: 'Estimated price' }, { id: 'type', label: 'Home type' }]} />
          <div className="table-scroll">
            <table className="data compact drivers-table">
              <thead><tr><th>Group</th><th className="num">Sales</th>{ids.map((id) => <th key={id} className="num">{TINY[id] ?? id}</th>)}</tr></thead>
              <tbody>
                {breakdown.map((b) => {
                  const low = Math.min(...ids.filter((id) => id !== 'assessorNow').map((id) => pick(b, id)?.mdape ?? 999))
                  return (
                    <tr key={b.label}><td>{b.label}</td><td className="num">{num(b.n)}</td>
                      {ids.map((id) => <td key={id} className={`num ${pick(b, id)?.mdape === low ? 'best' : ''}`}>{p0(pick(b, id)?.mdape)}</td>)}
                    </tr>
                  )
                })}
                <tr className="total"><td>All</td><td className="num">{num(bt.n)}</td>{ids.map((id) => <td key={id} className="num">{p0(err(id))}</td>)}</tr>
              </tbody>
            </table>
          </div>
          <p className="footnote">Bold: closest{split === 'band' && ' · by estimated price'}</p>
      </ChartCard>
    </>
  )
}
