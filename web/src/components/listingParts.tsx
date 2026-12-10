// Types and small visuals shared by the New listings page and its detail panel.
import { InfoTip } from './InfoTip'
import { CSSProperties, useState } from 'react'
import { usdCompact } from '../lib/format'
import { dataPath } from '../lib/safeUrl'
import { clearCount, isPhotoLabelNote, ODD_MSG, photoLabelNote } from '../lib/findings'
import { placeTip } from './bits'
import { cardTags, DescTag, LISTING_SAYS } from './listingTags'


// ---- engine/listing_cards.py output ----
export type Item = { text: string; kind: 'model' | 'area' | 'sold' | 'description' | 'photo'; why?: string }
export type Part = { label: string; pct: number; driver: string; notRecorded?: boolean }
/** Listing facts against the city record a model estimate is built from; `differ` names the fields that disagree. */
export type Facts = { beds?: number | string; baths?: number | string; sqft?: number; type?: string }
export type Compare = { listing: Facts; record: Facts; differ: ('beds' | 'baths' | 'sqft' | 'type')[] }
export type Estimate = {
  /** 'model': the house price model; 'condo': the unit's certified value adjusted to recent condo sales (engine/condos.py) */
  kind: 'model' | 'condo'; value: number
  low?: number; high?: number                          // 8 in 10 similar homes (condos) sold between these
  vsPct?: number; position?: 'in' | 'under' | 'over'   // the asking price against the estimate and that range
  rough?: boolean; roughReason?: string                // "Rough estimate: <roughReason>"
  base?: number; area?: { label: string; pct: number }; parts?: Part[]; compare?: Compare; rating?: string | null
  /** Philadelphia: the estimate with the photos' overall condition priced in (engine/photo_condition.py) */
  photo?: { value: number; pct: number; condition: string }
  /** condo: the unit's certified value for the tax year, and the adjustment to recent condo sales in % */
  cityValue?: number; taxYear?: number; adjustPct?: number; highRise?: boolean
}
export type Card = {
  id: string; url: string; address: string | null; date: string | null; price: number | null; source: string | null
  links: { source: string | null; url: string }[]
  facts: { beds?: number; baths?: number; sqft?: number; type?: string; homeType?: string }
  lat?: number; lon?: number; inSnapshot?: false; firstSeen?: string; lastSeen?: string
  area?: { key: string; name: string; mapping: string }
  sold?: { ppsf12?: number; median12?: number; sales12?: number; vsPpsfPct?: number; vsMedianPct?: number; topType?: string; topTypeShare?: number }
  estimate?: Estimate
  noEstimate?: string   // why there is no estimate, one short line
  lastSale?: { date: string; price: number; recentResale?: boolean }
  /** the latest recorded transfer when it is not an ordinary sale (engine/last_sales.py); price only for a sheriff's sale
   *  with a real price and a sale of several properties (the whole deed's); `before`: the ordinary sale before it */
  lastTransfer?: { date: string; price?: number; kind: string; before?: { date: string; price: number } }
  lastSaleNone?: string   // why there is neither: a code worded by components/LastSold.tsx
  plus: Item[]; minus: Item[]; tags?: string[]; signals?: string[]
  /** one or two sentences from the listing's checked facts (engine/listing_summary.py); absent when there is none */
  summary?: string
  /** why there is no summary / no photo findings: codes worded by lib/reasons.ts (absent in older files) */
  summaryNone?: string; photoNone?: string
  detail?: string   // <city>/listing-detail/<detail>.json
  /** findings: every published finding; clearFindings: those not low confidence, the count shown (lib/findings.ts) */
  photo?: { findings: number; clearFindings?: number; crops: CropRef[]; credit: string | null; creditUrl: string | null; allLow?: boolean
    condition: string | null; coverage: string | null; seen: string | null
    /** how many of the clear findings are photo inconsistencies (lib/findings.ts); absent in files built before them */
    inconsistencies?: number }
}
export type CardsDoc = {
  city: string; asOf: string | null; from: string | null; through: string | null
  model: { error: number | null } | null
  photoTagging: boolean
  cityFigures?: { growth1: number | null }
  summary: { cards: number }
  cards: Card[]
}

/** Where the model's box sits inside a crop, as fractions of the crop (engine crop_mark); null: the box is the crop. */
export type Mark = { x: number; y: number; w: number; h: number } | null
/** The exact spot of the finding inside a crop, as fractions of the crop (engine locate pass); null: not pinpointed. */
export type Point = { x: number; y: number } | null
export type CropRef = { src: string; label: string; caption?: string; low?: boolean; mark?: Mark; point?: Point }

/** The one marker for a low-confidence finding (listed only when asked for): the same words everywhere. */
export const LOW_MSG = 'Low confidence'
/** The photos' overall condition (the model's label), in the words engine/photo_condition.py uses: what is seen, good
 *  or bad, with no prescription ("needs repair") or verdict ("distressed"). The codes stay the model's. */
const CONDITION_WORDS: Record<string, string> = {
  new_or_fully_renovated: 'Renovated', updated: 'Updated', maintained_original: 'Well kept', dated: 'Dated',
  needs_repair: 'Damage visible in photos', distressed: 'Heavy damage visible in photos',
}
export const conditionWord = (v: string | null | undefined) => (v ? CONDITION_WORDS[v] ?? null : null)
/** "Updated" as a small chip; greyed where few rooms were shown (coverage thin). */
export function ConditionChip({ value, coverage }: { value: string | null | undefined; coverage?: string | null }) {
  const w = conditionWord(value)
  if (!w) return null
  return <span className={`chip lc-cond ${coverage === 'thin' ? 'thin' : ''}`} title={coverage === 'thin' ? 'From a few of the listing photos' : 'From the listing photos'}>{w}</span>
}

/** The one estimate the page shows: the house model's or the condo rule's, with an asking price. */
export const modelEstimate = (c: Card) => (c.price && (c.estimate?.kind === 'model' || c.estimate?.kind === 'condo') ? c.estimate : undefined)
/** What a condo estimate is, in the words the card and panel use. */
export const CONDO_BASIS = 'City’s assessed value, adjusted to recent condo sales'
const similar = (e: Estimate) => (e.kind === 'condo' ? 'condos' : 'homes')

// ---- the estimate chip's tint: how far the asking price sits outside the usual range ----
/** 'redgreen': above the range red, below green. 'single': one amber tone both ways, the direction an arrow in the
 *  chip. Inside the range the chip is plain in both. (A `tint=single|redgreen` query, read once at load, overrides
 *  this for side-by-side review.) */
export type TintMode = 'redgreen' | 'single'
export const ESTIMATE_TINT: TintMode = 'single'
const tintOverride = (() => {
  try {
    const v = new URLSearchParams(window.location.search).get('tint') ?? new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('tint')
    return v === 'single' || v === 'redgreen' ? v : null
  } catch { return null }
})()
export const TINT: TintMode = tintOverride ?? ESTIMATE_TINT
/** Distance beyond the range edge, as a share of the estimate: up to 10% step 1, 10-25% step 2, over 25% step 3. */
export const TINT_STEPS = [0.10, 0.25] as const

export type Look = { rough: boolean; dir: 'over' | 'under' | null; step: 0 | 1 | 2 | 3 }
export function estimateLook(e: Estimate, price: number): Look {
  const rough = !!e.rough
  if (!e.low || !e.high || !e.position || e.position === 'in') return { rough, dir: null, step: 0 }
  const beyond = (e.position === 'over' ? price - e.high : e.low - price) / e.value
  return { rough, dir: e.position, step: beyond <= TINT_STEPS[0] ? 1 : beyond <= TINT_STEPS[1] ? 2 : 3 }
}

/** "Asking 42% over the estimate"; nothing inside the usual range (or with no range). */
export function gapText(e: Estimate): string | null {
  if (!e.position || e.position === 'in' || e.vsPct == null) return null
  return `Asking ${Math.abs(Math.round(e.vsPct))}% ${e.vsPct > 0 ? 'over' : 'under'} the estimate`
}

/** What a screen reader hears for the chip: the estimate, how rough it is, and where the asking price sits. */
export function estimateLabel(e: Estimate): string {
  const gap = gapText(e)
  const where = e.position === 'in' ? 'Asking is inside the usual range.'
    : gap ? `${gap}, ${e.position === 'over' ? 'above' : 'below'} the usual range.` : ''
  return [`${e.rough ? 'Rough estimate' : 'Estimate'} ${usdCompact(e.value)}.`, where].filter(Boolean).join(' ')
}

/** The estimate chip: plain inside the usual range, tinted outside it, hollow when rough. */
export function EstChip({ e, price, prefix = 'est. ' }: { e: Estimate; price: number; prefix?: string }) {
  const k = estimateLook(e, price)
  const cls = ['lc-score', 'est', k.rough && 'rough', k.dir && `t-${TINT}`, k.dir && `d-${k.dir}`, k.step && `s${k.step}`].filter(Boolean).join(' ')
  return <span className={cls}>
    <b>{TINT === 'single' && k.dir && <i className="lc-dir" aria-hidden="true">{k.dir === 'over' ? '▲' : '▼'}</i>}{prefix}{usdCompact(e.value)}</b>
  </span>
}

/** The photo-adjusted figure, quiet and secondary: "With photos: $245k · updated". */
export const photoLine = (e: Estimate | undefined) => (e?.photo ? `With photos: ${usdCompact(e.photo.value)} · ${e.photo.condition}` : null)

export const rangeLine = (e: Estimate) => (e.low && e.high ? `8 in 10 similar ${similar(e)} sold between ${usdCompact(e.low)} and ${usdCompact(e.high)}.` : null)
const outside = (e: Estimate | undefined) => e?.position === 'under' || e?.position === 'over'

export const NOT_SHOWN = 'Not shown in photos: '
/** The photo findings' words (card, panel, filter): each states what a photo shows, good or bad, without a conclusion. */
export const PHOTO_METHOD = 'Automated reading of the listing’s photos.'
export const NONE_SEEN = 'No findings in photos'
export const seenCount = (n: number) => `${n} ${n === 1 ? 'finding' : 'findings'} in photos`

/** For a home asking outside the usual range: what our records can't see about this home, from facts the card
 *  already has (the detail panel's Price tab). Empty when there are none; nothing is made up to fill it. */
export type Check = { key: string; text: string; tag?: DescTag }
export function checks(c: Card): Check[] {
  if (!c.price || !outside(c.estimate)) return []
  const out: Check[] = []
  const n = clearCount(c.photo)
  if (n) out.push({ key: 'defects', text: seenCount(n) })
  const miss = c.minus.find((x) => x.kind === 'photo' && x.text.startsWith(NOT_SHOWN))
  if (miss) out.push({ key: 'missing', text: miss.text })
  const label = [...c.minus, ...c.plus].find(isPhotoLabelNote)   // the listing's own staging label (old or new card words)
  if (label) out.push({ key: 'staged', text: photoLabelNote(label.text) })
  for (const t of cardTags(c)) if (t.tone === 'minus') out.push({ key: t.signal, text: `${LISTING_SAYS}: ${t.label}`, tag: t })
  return out
}

/** The usual range as a bar, the asking price as a marker on it. A marker off the bar is outside the range; the
 *  marker's shape and place say so. A rough estimate's band is drawn hollow. */
export function RangeBar({ e, price, big = false }: { e: Estimate; price: number; big?: boolean }) {
  if (!e.low || !e.high || !e.position) return null
  const lo = Math.min(e.low, price), hi = Math.max(e.high, price)
  const pad = (hi - lo) * 0.1 || hi * 0.1
  const a = lo - pad, span = hi + pad - a
  const at = (v: number) => ((v - a) / span) * 100
  const x = at(price), l = at(e.low), r = at(e.high)
  const out = e.position !== 'in'
  const where = e.position === 'in' ? 'inside that range' : e.position === 'under' ? 'below that range' : 'above that range'
  const label = `Asking ${usdCompact(price)}. ${e.rough ? 'Roughly, 8' : '8'} in 10 similar ${similar(e)} sold between ${usdCompact(e.low)} and ${usdCompact(e.high)}; asking is ${where}.`
  return <div className={`lc-range-bar${big ? ' big' : ''}${out ? ' out' : ''}${e.rough ? ' rough' : ''}`} role="img" aria-label={label}>
    <span className="rb-ask" style={{ left: `${Math.min(92, Math.max(8, x))}%` }} aria-hidden="true">Asking</span>
    <span className="rb-track" aria-hidden="true">
      <i className="rb-band" style={{ left: `${l}%`, width: `${r - l}%` }} />
      {out && <i className="rb-gap" style={{ left: `${Math.min(x, r)}%`, width: `${x < l ? l - x : x - r}%` }} />}
      <i className="rb-mark" style={{ left: `${x}%` }} />
    </span>
    <span className="rb-ends" aria-hidden="true">
      <span style={{ left: `${l}%` }}>{usdCompact(e.low)}</span>
      <span style={{ left: `${r}%` }}>{usdCompact(e.high)}</span>
    </span>
  </div>
}

/** "Worth checking" in the detail panel: the facts, as a plain list. */
export function Checks({ list }: { list: Check[] }) {
  if (!list.length) return null
  return <div className="lc-checks"><p className="lc-sub">Worth checking</p>
    <ul className="lc-pm lc-notes">{list.map((x) => <li key={x.key}><span>{x.text}</span></li>)}</ul></div>
}

// ---- listing facts, with the city record's value beside any that differ ----
const recordFact = (f: Facts, k: 'beds' | 'baths' | 'sqft' | 'type') =>
  f[k] == null ? null : k === 'sqft' ? Number(f[k]).toLocaleString('en-US') : k === 'type' ? String(f[k]).toLowerCase() : String(f[k])
/** The city record's value for a fact the listing states differently ("3"), else null. */
export function recordDiffers(c: Card, k: 'beds' | 'baths' | 'sqft' | 'type'): string | null {
  const cmp = modelEstimate(c)?.compare
  return cmp?.differ.includes(k) ? recordFact(cmp.record, k) : null
}
/** The city record's beds, baths and floor area for the tag, so the reader sees which facts match as well as which
 *  don't: 'differ' is drawn bold; 'half' (the record's bath count is lower only because it leaves out half baths, so
 *  it is not a mismatch) is underlined with the reason on hover; 'same' is plain; 'none' (the record holds no count)
 *  is a muted dash with the reason on hover, so every tag has the same three places. */
const HALF_BATH = 'City records often leave out half baths'
const NOT_RECORDED = 'Not in the city record'
function recordAll(c: Card): [string, 'same' | 'differ' | 'half' | 'none'][] {
  const cmp = modelEstimate(c)?.compare
  if (!cmp) return []
  const out: [string, 'same' | 'differ' | 'half' | 'none'][] = []
  const r = cmp.record, l = cmp.listing
  out.push(r.beds != null ? [`${r.beds} bd`, cmp.differ.includes('beds') ? 'differ' : 'same'] : ['– bd', 'none'])
  out.push(r.baths != null ? [`${r.baths} ba`, cmp.differ.includes('baths') ? 'differ' : String(r.baths) === String(l.baths) ? 'same' : 'half'] : ['– ba', 'none'])
  if (r.sqft) out.push([`${Number(r.sqft).toLocaleString('en-US')} sq ft`, cmp.differ.includes('sqft') ? 'differ' : 'same'])
  if (cmp.differ.includes('type') && r.type) out.push([String(r.type).toLowerCase(), 'differ'])
  return out
}
/** How a difference between the listing and the city record is drawn on the card. 'inline': "2 bd (record 3)";
 *  'line': the facts as listed, then one muted line "City record: 3 bd · 1,062 sq ft"; 'chip': the same as a small
 *  outlined tag under the facts. (A `diff=inline|line|chip` query, read once at load, overrides it for review.) */
export type DiffStyle = 'inline' | 'line' | 'chip'
export const RECORD_DIFF: DiffStyle = 'chip'
const diffOverride = (() => {
  try {
    const v = new URLSearchParams(window.location.search).get('diff') ?? new URLSearchParams(window.location.hash.split('?')[1] ?? '').get('diff')
    return v === 'inline' || v === 'line' || v === 'chip' ? v : null
  } catch { return null }
})()
const DIFF: DiffStyle = diffOverride ?? RECORD_DIFF
/** "2 bd (record 3) · 1 ba · 1,114 sq ft · Single family" */
export function FactsLine({ c }: { c: Card }) {
  const fx = c.facts
  const items: [string, string | null, string][] = ([
    [fx.beds != null ? `${fx.beds} bd` : null, recordDiffers(c, 'beds'), ' bd'],
    [fx.baths != null ? `${fx.baths} ba` : null, recordDiffers(c, 'baths'), ' ba'],
    [fx.sqft ? `${fx.sqft.toLocaleString('en-US')} sq ft` : null, recordDiffers(c, 'sqft'), ' sq ft'],
    [fx.homeType ?? fx.type ?? null, recordDiffers(c, 'type'), ''],
  ] as [string | null, string | null, string][]).filter((x): x is [string, string | null, string] => x[0] != null)
  if (!items.length) return null
  const recs = items.filter(([, rec]) => rec).map(([, rec, unit]) => `${rec}${unit}`)
  return <>
    <div className="muted lc-small lc-facts">{items.map(([v, rec], i) => <span key={i}>{i ? ' · ' : ''}{v}
      {DIFF === 'inline' && rec && <span className="lc-rec"> (record {rec})</span>}</span>)}</div>
    {DIFF === 'line' && recs.length > 0 && <div className="lc-small lc-rec-line">City record: {recs.join(' · ')}</div>}
    {DIFF === 'chip' && recs.length > 0 && <div className="lc-rec-chip-row"><span className="lc-rec-chip">City record: {recordAll(c).map(([v, kind], i) =>
      <span key={i}>{i ? ' · ' : ''}{kind === 'differ' ? <b>{v}</b> : kind === 'half' ? <InfoTip tip={HALF_BATH} className="lc-rec-half">{v}</InfoTip> : kind === 'none' ? <InfoTip tip={NOT_RECORDED} className="lc-rec-none">{v}</InfoTip> : v}</span>)}</span></div>}
  </>
}
/** "Based on the city record: 3 bd, 1,114 sq ft": only when the listing and the record differ. */
export function basedOn(e: Estimate): string | null {
  const cmp = e.compare
  if (!cmp?.differ.length) return null
  const r = cmp.record
  const bits = [r.beds != null && `${r.beds} bd`, cmp.differ.includes('baths') && r.baths != null && `${r.baths} ba`,
    r.sqft && `${r.sqft.toLocaleString('en-US')} sq ft`, cmp.differ.includes('type') && r.type && String(r.type).toLowerCase()].filter(Boolean)
  return bits.length ? `Based on the city record: ${bits.join(', ')}` : null
}

/** The yellow "!" warning marker (same look and hover/tap behaviour as the few-sales marker on the Market page). */
export function WarnMark({ tip = LOW_MSG }: { tip?: string }) {
  return <button type="button" className="few-mark" aria-label={tip} data-tip={tip} onFocus={placeTip} onPointerEnter={placeTip} onPointerDown={placeTip}>!</button>
}

/** The purple mark of a photo inconsistency (lib/findings.ts): a line-drawn triangle with "!", its words as label and
 *  tooltip. Never on the seller's own "virtually staged" label, which is a disclosure. */
export function OddMark({ tip = ODD_MSG }: { tip?: string }) {
  return <button type="button" className="odd-mark" aria-label={tip} data-tip={tip} onFocus={placeTip} onPointerEnter={placeTip} onPointerDown={placeTip}>
    <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 3.5 2.8 19.5h18.4Z" /><path d="M12 10v4.2" /><path d="M12 17.1v.1" /></svg></button>
}

/** A finding's crop with an arrow pointing at the model's box (decorative) and, when given, a short caption chip.
 *  ``cover``: the image fills a square box (object-fit: cover), so the arrow is mapped into what is visible. */
export function CropImage({ src, alt, mark, point, low, caption, cover, marks = true, style, onSize }: {
  src: string; alt: string; mark?: Mark; point?: Point; low?: boolean; caption?: string; cover?: boolean; marks?: boolean
  style?: CSSProperties; onSize?: (naturalWidth: number, naturalHeight: number) => void
}) {
  const [ratio, setRatio] = useState<number | null>(null)   // natural width / height
  // The arrow tip: the pinpointed spot when the engine has one; otherwise the middle of the model's box, but only
  // when that box is small enough to mean something (a box over most of the crop says nothing about where).
  let m: Mark = point ? { x: point.x, y: point.y, w: 0, h: 0 }
    : mark && Math.max(mark.w, mark.h) <= 0.5 ? mark : null
  if (m && cover && ratio) {
    // object-fit: cover crops the longer side symmetrically; re-express the mark in the visible square
    const keep = ratio > 1 ? 1 / ratio : ratio
    const off = (1 - keep) / 2
    const map = (v: number, len: number) => ({ v: (v - off) / keep, len: len / keep })
    if (ratio > 1) { const a = map(m.x, m.w); m = { ...m, x: a.v, w: a.len } } else { const a = map(m.y, m.h); m = { ...m, y: a.v, h: a.len } }
    const x0 = Math.max(0, m.x), y0 = Math.max(0, m.y)
    const x1 = Math.min(1, m.x + m.w), y1 = Math.min(1, m.y + m.h)
    m = x1 >= x0 && y1 >= y0 && x0 < 1 && y0 < 1 && x1 > 0 && y1 > 0 ? { x: x0, y: y0, w: x1 - x0, h: y1 - y0 } : null
  }
  return <span className={`lc-cropbox${cover ? ' cover' : ''}`}>
    <img src={dataPath(src)} alt={alt} loading="lazy" decoding="async" style={style}
      onLoad={(e) => { const i = e.currentTarget; setRatio(i.naturalWidth / Math.max(1, i.naturalHeight)); onSize?.(i.naturalWidth, i.naturalHeight) }} />
    {marks && m && (!cover || ratio) && (() => {
      // An arrow, not an outline: crops are small, and an outline often swallows most of the picture. The tip sits
      // on the middle of the model's box; the tail comes from whichever side of the picture has more room.
      const cx = m.x + m.w / 2, cy = m.y + m.h / 2
      const angle = Math.atan2(cy < 0.5 ? 1 : -1, cx < 0.5 ? 1 : -1) * 180 / Math.PI
      return <span className={`lc-arrow${low ? ' low' : ''}`} aria-hidden="true" style={{ left: `${cx * 100}%`, top: `${cy * 100}%` }}>
        <svg viewBox="0 0 40 16" style={{ transform: `rotate(${angle}deg)` }}>
          <path className="halo" d="M3 8H38M3 8l9-6M3 8l9 6" />
          <path d="M3 8H38M3 8l9-6M3 8l9 6" />
        </svg>
      </span>
    })()}
    {marks && caption && <span className="lc-cap" aria-hidden="true">{caption}</span>}
  </span>
}

export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const shortDate = (d: string) => `${MONTHS[+d.slice(5, 7) - 1]} ${+d.slice(8, 10)}`
export const monthYear = (d: string) => `${MONTHS[+d.slice(5, 7) - 1]} ${d.slice(0, 4)}`
export const money = (n: number) => '$' + Math.round(n).toLocaleString('en-US')

export function Bar({ pct, max }: { pct: number; max: number }) {
  const w = Math.min(50, (Math.abs(pct) / max) * 50)
  return <span className="lc-bar-track" aria-hidden="true"><i className={pct >= 0 ? 'up' : 'down'} style={pct >= 0 ? { left: '50%', width: `${w}%` } : { right: '50%', width: `${w}%` }} /></span>
}

/** Two values side by side as plain bars from zero (asking against what sold). */
export function Pair({ rows }: { rows: { label: string; value: number; text: string; asking?: boolean }[] }) {
  const max = Math.max(...rows.map((r) => r.value)) || 1
  return <div className="lc-rows">
    {rows.map((r) => <div className="lc-row pair" key={r.label}><span>{r.label}</span>
      <span className="lc-bar-track plain" aria-hidden="true"><i className={r.asking ? 'ask' : 'sold'} style={{ left: 0, width: `${(r.value / max) * 100}%` }} /></span>
      <span className="lc-v">{r.text}</span></div>)}
  </div>
}

/** The estimate, one layout: the card's popover and the panel's Price tab (which adds the bar and what is worth
 *  checking). Title, then at most a rough line and a city-record line (muted), the gap in words, then the factors. */
export function Breakdown({ c, e, max: most = 5, panel = false }: { c: Card; e: Estimate; max?: number; panel?: boolean }) {
  const condo = e.kind === 'condo'
  const parts = condo ? [] : [e.area!, ...(e.parts ?? []).filter((p) => !p.notRecorded && p.driver !== 'other')]
    .filter((p) => p && Math.abs(p.pct) >= 3).sort((a, b) => Math.abs(b.pct) - Math.abs(a.pct)).slice(0, most)
  const max = Math.max(20, ...parts.map((r) => Math.abs(r.pct)))
  const gap = gapText(e), used = basedOn(e)
  const list = panel ? checks(c) : []
  return <>
    <p className="lc-pop-title">{usdCompact(e.value)}{e.low && e.high ? <span className="muted"> · {usdCompact(e.low)}–{usdCompact(e.high)}</span> : null}</p>
    {condo && <CondoBasis e={e} />}
    {e.rough && <p className="lc-pop-note">Rough estimate: {e.roughReason}</p>}
    {used && <p className="lc-pop-note">{used}</p>}
    {panel && c.price && <RangeBar e={e} price={c.price} big />}
    {panel && rangeLine(e) && <p className="lc-small">{rangeLine(e)}</p>}
    {gap && <p className="lc-pop-gap">{gap}</p>}
    {photoLine(e) && <p className="lc-pop-note">{photoLine(e)}</p>}
    {list.length > 0 && <Checks list={list} />}
    {parts.length > 0 && <>
      {panel && <p className="lc-sub">What the estimate allows for</p>}
      <div className="lc-rows">
        <div className="lc-row base"><span>Typical home</span><span className="lc-v">{usdCompact(e.base)}</span></div>
        {parts.map((r) => <div className="lc-row" key={r.label}><span>{r.label}{r === e.area && c.area ? ` (${c.area.name})` : ''}</span><Bar pct={r.pct} max={max} />
          <span className="lc-v">{r.pct > 0 ? '+' : '−'}{Math.abs(Math.round(r.pct))}%</span></div>)}
      </div>
    </>}
  </>
}

/** A condo estimate in a line and two rows: the city's value for the unit, and the adjustment to recent sales. */
function CondoBasis({ e }: { e: Estimate }) {
  const adj = Math.round(e.adjustPct ?? 0)
  return <>
    <p className="lc-pop-note">{CONDO_BASIS}</p>
    {e.cityValue != null && <div className="lc-rows">
      <div className="lc-row base"><span>City value{e.taxYear ? ` (${e.taxYear})` : ''}</span><span className="lc-v">{usdCompact(e.cityValue)}</span></div>
      <div className="lc-row"><span>{e.highRise ? 'Recent high-rise condo sales' : 'Recent condo sales'}</span><Bar pct={adj} max={20} />
        <span className="lc-v">{adj > 0 ? '+' : adj < 0 ? '−' : ''}{Math.abs(adj)}%</span></div>
    </div>}
  </>
}
