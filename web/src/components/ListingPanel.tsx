// The listing detail panel: slides in over the map and cards (a full-screen sheet on phones).
import '../styles/areas.css'
import { ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { Area, City, useData } from '../lib/data'
import { incidentsWord, noIncidentData, NO_OPEN_DATA, PROPERTY_DEF, propertyGraded, propertyHead, Ramp, Tier, TIER_TIP, tierStyle, violentGraded, whyThin } from '../lib/grades'
import { InfoTip } from './InfoTip'
import { NAVal } from './bits'
import { num, pct, usd, usdCompact, zipsBeside } from '../lib/format'
import { rentLines, rentMuted, rentValue, yieldHead, yieldOn, yieldRange, yieldRentLine } from '../lib/rent'
import { Breakdown, Card, ConditionChip, CropImage, EstChip, estimateLabel, gapText, LOW_MSG, Mark, modelEstimate, Point, money, monthYear, NOT_SHOWN, Pair, recordDiffers, shortDate, WarnMark } from './listingParts'
import { safeUrl } from '../lib/safeUrl'
import { MiniBar, Tip } from './MiniBar'
import { cardTags, Description, TagChips } from './listingTags'
import type { Match } from '../lib/describe'

/** <city>/listing-detail/<name>.json, written by engine/listing_cards.py and loaded on first open. */
export interface Detail {
  id: string
  quotes?: { signal: string; label: string; quote: string }[]
  description?: string      // the publisher's description (within 30 days of the list date)
  matches?: Match[]         // where each text signal matched in it (UTF-16 offsets)
  photo?: {
    findings: { type: string; label: string; item?: string | null; room: string; rooms: number; confidence: number | null; evidence: string | null; crops: string[]
      lowConfidence?: boolean; caption?: string; marks?: Mark[]; points?: Point[]; places?: Place[] }[]
    missing: string[]; coverage: string | null; analysed: number | null; labelled: string[]; possiblyEdited: boolean
    condition: string | null; credit: string | null; creditUrl: string | null
  }
  record?: { yearBuilt?: number; assessed?: number }
  comps?: { address: string; price: number; date: string; sqft?: number; type?: string; km?: number }[]
}

/** Which room a finding's crops (indexes into ``crops``) were seen in: n numbers rooms of a type told apart
 *  ("Bedroom 1"); unsure marks one of several rooms of that type ("Unknown bedroom"); neither, a plain room. */
export interface Place { room: string; n: number | null; unsure?: boolean; crops: number[] }

type Tab = 'overview' | 'photos' | 'price' | 'area'
type Crop = { src: string; caption: string; evidence: string | null; short?: string; low?: boolean; mark?: Mark; point?: Point }

interface Props {
  c: Card; city: City; area: Area | null; areas: Area[]; tier: Tier | undefined; ramp: Ramp
  cityGrowth: number | null; photoCity: boolean; hidden: boolean; daysSince: (d: string | null) => number
  /** false where no home in the place has an estimate: the panel then says nothing about one */
  priced?: boolean
  onHide: () => void; onClose: () => void
}

export default function ListingPanel({ c, city, area, areas, tier, ramp, cityGrowth, photoCity, hidden, onHide, onClose, priced = true }: Props) {
  const { data: detail } = useData<Detail>(c.detail ? `${city.id}/listing-detail/${c.detail}.json` : null)
  const [tab, setTab] = useState<Tab>('overview')
  const [zoom, setZoom] = useState<number | null>(null)
  const panel = useRef<HTMLElement>(null)
  const closeBtn = useRef<HTMLButtonElement>(null)

  // focus moves into the panel and returns to where it was on close
  useEffect(() => {
    const back = document.activeElement as HTMLElement | null
    closeBtn.current?.focus()
    return () => back?.focus?.()
  }, [])
  useEffect(() => { setTab('overview'); panel.current?.scrollTo(0, 0) }, [c.id])
  useEffect(() => {
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape' && zoom == null) onClose() }
    document.addEventListener('keydown', key)
    return () => document.removeEventListener('keydown', key)
  }, [zoom, onClose])

  const rooms = useMemo(() => byRoom(detail?.photo?.findings ?? []), [detail])
  // the lightbox steps through the crops in the order the Defects tab shows them
  const crops: Crop[] = useMemo(() => rooms.flatMap((r) => r.lines.flatMap((l) => l.crops.map((x) => ({
    src: x.src, caption: `${l.text} · ${r.name}`, evidence: x.evidence, short: x.caption, low: l.low, mark: x.mark, point: x.point })))), [rooms])
  const e = modelEstimate(c)
  const gap = e ? gapText(e) : null
  const publisher = c.links[0]?.source ?? c.source ?? 'the publisher'
  const findingCount = c.photo?.findings ?? 0

  return <div className="lp-layer" onMouseDown={(ev) => { if (ev.target === ev.currentTarget) onClose() }}>
    <aside className="lp" ref={panel} role="dialog" aria-modal="true" aria-label={`Listing: ${c.address ?? 'home for sale'}`}>
      <header className="lp-head">
        <div className="lp-top">
          <div>
            <div className="lc-price"><small>Asking</small> {c.price ? money(c.price) : 'not given'}</div>
            {(e || priced) && <div className={`lp-verdict ${e ? '' : 'none'}`}>
              {!e ? <InfoTip tip={c.noEstimate} label={c.noEstimate ? `No estimate: ${c.noEstimate}` : undefined}><span className="lc-score none"><b>No estimate</b></span></InfoTip>
                : <><span className="lp-est-k">Estimate</span><span role="img" aria-label={estimateLabel(e)}><EstChip e={e} price={c.price!} prefix="" /></span>
                  {gap && <span className="lp-gap" aria-hidden="true">{gap}</span>}</>}
            </div>}
          </div>
          <button ref={closeBtn} className="ghost small" onClick={onClose} aria-label="Close">✕ Close</button>
        </div>
        <div className="lp-addr">{c.address ?? 'Address not given'}</div>
        {c.area && <div className="lc-area">
          {tier && <span className="f-tier" style={tierStyle(tier, ramp)} title={TIER_TIP} aria-hidden="true">{tier}</span>}
          <span title={tier ? TIER_TIP : undefined}>{tier ? `Tier ${tier} · ` : ''}{city.areaNoun}: {c.area.name}</span>
        </div>}
        <div className="lp-tabs" role="tablist">
          {([['overview', 'Overview'], ['photos', photoCity && c.photo ? `Defects (${findingCount})` : 'Defects'], ['price', 'Price'], ['area', 'Area']] as [Tab, string][]).map(([id, label]) =>
            <button key={id} role="tab" aria-selected={tab === id} className={tab === id ? 'on' : ''} onClick={() => setTab(id)}>{label}</button>)}
        </div>
      </header>

      <div className="lp-body">
        {tab === 'overview' && <Overview c={c} detail={detail} loaded={!c.detail || detail != null} publisher={publisher} />}
        {tab === 'photos' && <Photos c={c} detail={detail} photoCity={photoCity} rooms={rooms} hasCrops={crops.length > 0} open={setZoom} publisher={publisher} />}
        {tab === 'price' && <Price c={c} detail={detail} priced={priced} />}
        {tab === 'area' && <AreaTab c={c} area={area} areas={areas} city={city} tier={tier} ramp={ramp} cityGrowth={cityGrowth} />}
      </div>

      <footer className="lp-foot">
        <a className="lp-go" href={safeUrl(c.url)} target="_blank" rel="noopener noreferrer">View on {publisher} ↗</a>
        <button className="lc-link" onClick={onHide}>{hidden ? 'Unhide' : 'Hide'}</button>
      </footer>
    </aside>
    {zoom != null && crops[zoom] && <Lightbox crops={crops} at={zoom} go={setZoom} credit={detail?.photo?.credit ?? publisher}
      href={safeUrl(detail?.photo?.creditUrl ?? c.url)} />}
  </div>
}

function Section({ title, children }: { title?: string; children: ReactNode }) {
  return <section className="lp-sec">{title && <h4>{title}</h4>}{children}</section>
}

function Overview({ c, detail, loaded, publisher }: { c: Card; detail: Detail | null; loaded: boolean; publisher: string }) {
  const f = c.facts
  // each fact with the city record's value beside it where the two differ
  const facts: [string, string, string | null][] = ([
    ['Beds', f.beds != null ? String(f.beds) : null, recordDiffers(c, 'beds')], ['Baths', f.baths != null ? String(f.baths) : null, recordDiffers(c, 'baths')],
    ['Size', f.sqft ? `${f.sqft.toLocaleString('en-US')} sq ft` : null, recordDiffers(c, 'sqft')],
    ['$/sq ft', f.sqft && c.price ? `$${Math.round(c.price / f.sqft)}` : null, null],
    ['Built', detail?.record?.yearBuilt ? String(detail.record.yearBuilt) : null, null], ['Type', f.homeType ?? f.type ?? null, recordDiffers(c, 'type')],
  ] as [string, string | null, string | null][]).filter((x): x is [string, string, string | null] => x[1] != null)
  // the description's tags are highlighted in the description below; defects are in their own tab
  const tags = cardTags(c, detail?.quotes)
  const text = detail?.description?.trim() ? detail.description : null
  const highlighted = new Set(text ? (detail?.matches ?? []).map((m) => m.signal) : [])
  const loose = tags.filter((t) => !highlighted.has(t.signal))   // tags with no phrase to highlight (or no text)
  return <>
    {facts.length > 0 && <div className="lp-facts">{facts.map(([k, v, rec]) => <div key={k}><span>{k}</span><b>{v}</b>
      {rec && <small className="lc-rec">record {rec}</small>}</div>)}</div>}
    {loaded && (text || tags.length > 0) ? <Section title={text ? 'Description' : 'From the description'}>
      <TagChips tags={loose} show="meaning" />
      {text && <Description text={text} matches={detail?.matches ?? []} tags={tags} url={safeUrl(c.url)} publisher={publisher} />}
    </Section> : null}
    <p className="muted lc-small">
      {c.date ? `Listed ${shortDate(c.date)}` : 'List date not given'}
      {c.firstSeen ? ` · first seen ${shortDate(c.firstSeen)}` : ''}
      {c.lastSeen ? ` · last seen ${shortDate(c.lastSeen)}` : ''}
    </p>
  </>
}

// ---- defects, grouped by where they were seen ----
type Finding = NonNullable<Detail['photo']>['findings'][number]
type Line = { text: string; low: boolean; crops: { src: string; mark: Mark; point: Point | undefined; caption?: string; evidence: string | null }[] }
type Room = { name: string; count: number; lines: Line[] }
const ROOM_NAMES: Record<string, string> = {
  'exterior front': 'Exterior', 'exterior rear or side': 'Exterior', 'map aerial or street': 'Exterior',
  'yard or outdoor space': 'Yard', 'mechanical or utility': 'Utility room', unclear: 'Unknown room', '': 'Unknown room',
}
const UNCLEAR = 'Unknown room'
const roomName = (r: string) => ROOM_NAMES[r] ?? r.charAt(0).toUpperCase() + r.slice(1)
const placeName = (p: Place) => p.n != null ? `${roomName(p.room)} ${p.n}`
  : p.unsure ? `Unknown ${roomName(p.room).toLowerCase()}` : roomName(p.room)
/** One header per room ("Bedroom 1", "Unknown bedroom", "Kitchen"), and under it one line per defect seen there:
 *  "Exposed wiring — wall wiring, junction box". A defect seen in two rooms is listed under each with that room's
 *  crops. Rooms with most defects first, but the rooms of one type stay together (numbered, then "Unknown …");
 *  "Unknown room" last. Low-confidence findings keep a line of their own. */
function byRoom(findings: Finding[]): Room[] {
  const rooms = new Map<string, { type: string; n: number; count: number; lines: Map<string, Line & { items: string[]; base: string }> }>()
  for (const f of findings) {
    const places: Place[] = f.places?.length ? f.places : [{ room: f.room ?? '', n: null, crops: f.crops.map((_, i) => i) }]
    for (const p of places) {
      const name = placeName(p)
      // numbered rooms in number order, then the type's "Unknown …"
      const room = rooms.get(name) ?? rooms.set(name, { type: roomName(p.room), n: p.n ?? Infinity, count: 0, lines: new Map() }).get(name)!
      room.count++
      const low = !!f.lowConfidence
      const base = f.item ? f.label.replace(` (${f.item})`, '') : f.label
      const key = `${f.type}|${low}`
      const line = room.lines.get(key) ?? room.lines.set(key, { text: '', base, low, items: [], crops: [] }).get(key)!
      if (f.item && !line.items.includes(f.item)) line.items.push(f.item)
      for (const i of p.crops) {
        if (f.crops[i]) line.crops.push({ src: f.crops[i], mark: f.marks?.[i] ?? null, point: f.points?.[i], caption: f.caption, evidence: f.evidence })
      }
    }
  }
  const most = new Map<string, number>()   // a type ranks by its room with most defects
  for (const r of rooms.values()) most.set(r.type, Math.max(most.get(r.type) ?? 0, r.count))
  return [...rooms.entries()]
    .sort(([, a], [, b]) => Number(a.type === UNCLEAR) - Number(b.type === UNCLEAR) || most.get(b.type)! - most.get(a.type)!
      || a.type.localeCompare(b.type) || (a.n === b.n ? 0 : a.n - b.n))
    .map(([name, r]) => ({ name, count: r.count,
      lines: [...r.lines.values()].map((l) => ({ text: l.items.length ? `${l.base} — ${l.items.join(', ')}` : l.base, low: l.low, crops: l.crops })) }))
}

function Photos({ c, detail, photoCity, rooms, hasCrops, open, publisher }: { c: Card; detail: Detail | null; photoCity: boolean; rooms: Room[]; hasCrops: boolean; open: (i: number) => void; publisher: string }) {
  if (!photoCity) return <p className="muted">No photos analysed for this place.</p>
  const p = detail?.photo
  if (!c.photo) return <p className="muted">Photos not analysed yet.</p>
  if (!p) return <p className="muted">Loading…</p>
  const credit = p.credit ?? publisher
  let n = 0
  return <>
    <p className="lp-lead"><ConditionChip value={p.condition ?? c.photo.condition} coverage={p.coverage ?? c.photo.coverage} />{' '}
      {c.photo.findings ? `${c.photo.findings} ${c.photo.findings === 1 ? 'defect' : 'defects'} noted` : 'No defects seen'}</p>
    {rooms.map((r) => <Section key={r.name} title={r.name}>
      {r.lines.map((l, j) => <div key={j} className="lp-line">
        <p className="lp-find">{l.text}{l.low && <> <WarnMark /></>}</p>
        {l.crops.length > 0 && <div className="lp-crops">{l.crops.map((x) => {
          const at = n++
          return <button key={x.src} className="lp-crop" onClick={() => open(at)}
            aria-label={`Enlarge: ${l.text}${l.low ? ` (${LOW_MSG.toLowerCase()})` : ''}`}>
            <CropImage src={x.src} alt={`${l.text}, detected in a listing photo`} mark={x.mark} point={x.point} low={l.low}
              caption={x.caption} cover /></button>
        })}</div>}
      </div>)}
    </Section>)}
    {hasCrops && <p className="muted lc-small">Crops of {credit} photos (tap to enlarge) · <a href={safeUrl(p.creditUrl ?? c.url)} target="_blank" rel="noopener noreferrer">all photos on {credit} ↗</a></p>}
    {p.labelled.length > 0 && <p className="lc-small">Virtually staged (labelled: “{p.labelled[0]}”)</p>}
    {!p.labelled.length && p.possiblyEdited && <p className="lc-small muted">Possibly edited</p>}
    {p.missing.length > 0 && <p className="lc-small muted">{NOT_SHOWN}{p.missing.join(', ')}</p>}
  </>
}

function Price({ c, detail, priced }: { c: Card; detail: Detail | null; priced: boolean }) {
  const e = modelEstimate(c)
  const ppsf = c.facts.sqft && c.price ? c.price / c.facts.sqft : null
  const more = (ppsf && c.sold?.ppsf12 && e?.kind !== 'condo') || c.lastSale || detail?.record?.assessed || detail?.comps?.length
  return <>
    {(e || priced) && <Section title="Estimate">{e ? <Breakdown c={c} e={e} max={8} panel />
      : <p className="muted">No estimate{c.noEstimate ? `: ${c.noEstimate.charAt(0).toLowerCase()}${c.noEstimate.slice(1)}` : ''}</p>}</Section>}
    {!e && !priced && !more && <p className="muted">Asking {c.price ? money(c.price) : 'not given'}{ppsf ? ` · $${Math.round(ppsf)}/sq ft` : ''}</p>}
    {ppsf && c.sold?.ppsf12 && e?.kind !== 'condo' && <Section title="$/sq ft">   {/* sold $/sq ft is houses only */}
      <Pair rows={[{ label: 'Asking', value: ppsf, text: `$${Math.round(ppsf)}`, asking: true },
        { label: 'Sold here', value: c.sold.ppsf12, text: `$${c.sold.ppsf12}` }]} /></Section>}
    {(c.lastSale || detail?.record?.assessed) && <Section title="This address">
      {c.lastSale && <p className="lc-small">Last recorded sale <b>{usd(c.lastSale.price)}</b>, {monthYear(c.lastSale.date)}</p>}
      {detail?.record?.assessed && <p className="lc-small">City assessment <b>{usd(detail.record.assessed)}</b></p>}
    </Section>}
    {detail?.comps?.length ? <Section title="Recently sold nearby">
      <ul className="lp-comps">{detail.comps.map((s, i) => <li key={i}>
        <span>{s.address}</span><b>{usdCompact(s.price)}</b>
        <span className="muted">{monthYear(s.date)}{s.sqft ? ` · ${s.sqft.toLocaleString('en-US')} sq ft` : ''}{s.km != null ? ` · ${s.km < 1 ? `${Math.round(s.km * 1000)} m` : `${s.km} km`}` : ''}</span></li>)}</ul>
    </Section> : null}
  </>
}

function AreaTab({ c, area, areas, city, tier, ramp, cityGrowth }: { c: Card; area: Area | null; areas: Area[]; city: City; tier: Tier | undefined; ramp: Ramp; cityGrowth: number | null }) {
  const top = useMemo(() => {
    const q95 = (f: (a: Area) => number | null | undefined) => {
      const v = areas.map(f).filter((x): x is number => x != null).map(Math.abs).sort((a, b) => a - b)
      return v.length ? v[Math.floor(0.95 * (v.length - 1))] : 1
    }
    return { price: q95((a) => a.median12), g1: q95((a) => a.priceGrowth1 ?? a.medianYoY), yield: q95((a) => a.yield),
      violent: q95((a) => a.violentRate), property: q95((a) => a.propertyRate) }
  }, [areas])
  if (!c.area || !area) return <p className="muted">This home is not placed in an area.</p>
  const cx = city.context
  const level = (v: number | null | undefined, cv: number | null | undefined, t: number) => ({ v: v ?? null, c: cv ?? null, lo: 0, hi: Math.max(t, v ?? 0, cv ?? 0) * 1.05 })
  const g1 = area.priceGrowth1 ?? area.medianYoY
  const m = Math.max(top.g1, Math.abs(g1 ?? 0), Math.abs(cityGrowth ?? 0)) * 1.1
  const pc = (v: number | null | undefined) => (v == null ? null : `${v.toFixed(1)}%`)
  const rows: { label: ReactNode; value: string; sub?: string; muted?: boolean; title?: string; why?: string | null; bar?: ReturnType<typeof level>; tip?: Tip }[] = [
    { label: 'Median sold', value: usd(area.median12), bar: level(area.median12, city.kpi.median12, top.price), tip: { area: usdCompact(area.median12), city: usdCompact(city.kpi.median12) } },
    { label: 'Growth, 1 yr', value: g1 == null ? 'N/A' : pct(g1), muted: g1 == null, why: g1 == null ? whyThin(area, 'change1y') ?? 'Too few sales to tell' : undefined, bar: { v: g1 ?? null, c: cityGrowth, lo: -m, hi: m }, tip: { area: pct(g1), city: cityGrowth == null ? null : pct(cityGrowth), better: 'up' } },
    { label: 'Rent / mo', value: area.rent == null ? rentValue(area) : usd(area.rent),
      muted: rentMuted(area), title: area.rent == null ? undefined : rentLines(area, cx).join('\n') },
    ...(yieldOn(cx) ? [{ label: yieldHead(area.yieldYear ? area : cx), value: area.yield == null ? '–' : `${area.yield.toFixed(1)}%`, bar: level(area.yield, cx.yield, top.yield),
      title: [yieldRange(area), yieldRentLine(area)].filter(Boolean).join('\n') || undefined, tip: { area: pc(area.yield) ?? '–', city: pc(cx.yield), better: 'up' as const } }] : []),
  ]
  // incidents: "No open data" where the town publishes none (Alameda County); no violent row where the city has none
  if (noIncidentData(area)) rows.push({ label: 'Incidents', value: NO_OPEN_DATA, muted: true })
  else rows.push(...[
    ...(cx.violentRate == null ? [] : [{ label: 'Violent / 1,000', value: area.violentRate?.toFixed(1) ?? 'N/A', sub: area.violentRate == null ? undefined : incidentsWord(area.violentCount, num), muted: area.violentRate == null || !violentGraded(area),
      why: area.violentRate == null ? whyThin(area, area.violentCount == null ? 'rate' : 'violent') : undefined,
      bar: level(area.violentRate, cx.violentRate, top.violent), tip: { area: area.violentRate?.toFixed(1) ?? 'N/A', city: cx.violentRate?.toFixed(1) ?? null, better: 'down' as const } }]),
    { label: <InfoTip tip={PROPERTY_DEF}>{propertyHead('1,000')}</InfoTip>, value: area.propertyRate?.toFixed(1) ?? 'N/A', sub: area.propertyRate == null ? undefined : incidentsWord(area.propertyCount, num), muted: area.propertyRate == null || !propertyGraded(area),
      why: area.propertyRate == null ? whyThin(area, area.propertyCount == null ? 'rate' : 'property') : undefined,
      bar: level(area.propertyRate, cx.propertyRate, top.property), tip: { area: area.propertyRate?.toFixed(1) ?? 'N/A', city: cx.propertyRate?.toFixed(1) ?? null, better: 'down' as const } },
  ])
  return <>
    <div className="lp-area-head">
      {tier && <span className="f-tier mid" style={tierStyle(tier, ramp)}>{tier}</span>}
      <b>{c.area.name}</b>
      {zipsBeside(c.area.name, area.zips).length > 0 && <span className="muted lp-zip">ZIP {zipsBeside(c.area.name, area.zips).join(', ')}</span>}
      <a className="lc-small" href={`#/${city.id}/areas?area=${encodeURIComponent(c.area.key)}`}>Detailed View ›</a>
    </div>
    <div className="a-rows">{rows.map((r, i) => <div key={i} className="a-row" title={r.title}>
      <span className="a-label">{r.label}</span>
      <span className="a-val">{r.why !== undefined ? <NAVal title={r.why} /> : r.sub ? <span className={`a-two ${r.muted ? 'a-unclear' : ''}`}><span>{r.value}</span><span className="a-faint">{r.sub}</span></span> : <span className={r.muted ? 'a-unclear' : undefined}>{r.value}</span>}</span>
      {r.bar ? <MiniBar {...r.bar} tip={r.tip} /> : <span className="a-bar none" />}
    </div>)}</div>
  </>
}

function Lightbox({ crops, at, go, credit, href }: { crops: Crop[]; at: number; go: (i: number | null) => void; credit: string; href: string | undefined }) {
  const cur = crops[at]
  const n = crops.length
  const touch = useRef<number | null>(null)
  const closeRef = useRef<HTMLButtonElement>(null)
  const [size, setSize] = useState<number | null>(null)   // up to twice the stored crop's width (crops are at most 320 px)
  const [marks, setMarks] = useState(true)
  useEffect(() => setSize(null), [at])
  useEffect(() => {
    closeRef.current?.focus()
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.stopPropagation(); go(null) }
      if (e.key === 'ArrowRight') go((at + 1) % n)
      if (e.key === 'ArrowLeft') go((at - 1 + n) % n)
    }
    document.addEventListener('keydown', key, true)
    return () => document.removeEventListener('keydown', key, true)
  }, [at, n, go])
  return <div className="lp-lightbox" role="dialog" aria-modal="true" aria-label="Enlarged crop"
    onMouseDown={(e) => { if (e.target === e.currentTarget) go(null) }}
    onTouchStart={(e) => { touch.current = e.touches[0].clientX }}
    onTouchEnd={(e) => { const s = touch.current; touch.current = null; if (s == null) return; const dx = e.changedTouches[0].clientX - s; if (Math.abs(dx) > 40) go(((dx < 0 ? at + 1 : at - 1) + n) % n) }}>
    <figure>
      <CropImage key={cur.src} src={cur.src} alt={cur.caption} mark={cur.mark} point={cur.point} low={cur.low} caption={cur.short} marks={marks}
        style={size ? { width: size } : undefined} onSize={(w) => setSize(Math.min(2 * w, 640))} />
      <figcaption>
        <b>{cur.caption}</b>{cur.low && <> <WarnMark /></>}{cur.evidence ? <span> — {cur.evidence}</span> : null}
        <span className="muted"> · {at + 1} of {n} · crop of a {credit} photo, enlarged · <a href={href} target="_blank" rel="noopener noreferrer">listing ↗</a></span>
        {(cur.mark || cur.short) && <button type="button" className="lc-link lp-marks" onClick={() => setMarks(!marks)}
          aria-pressed={!marks}>{marks ? 'Hide marks' : 'Show marks'}</button>}
      </figcaption>
    </figure>
    {n > 1 && <button className="lp-nav prev" onClick={() => go((at - 1 + n) % n)} aria-label="Previous crop">‹</button>}
    {n > 1 && <button className="lp-nav next" onClick={() => go((at + 1) % n)} aria-label="Next crop">›</button>}
    <button ref={closeRef} className="lp-x" onClick={() => go(null)} aria-label="Close">✕</button>
  </div>
}
