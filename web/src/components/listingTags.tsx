// Description tags (engine text signals) on the New listings cards and in the detail panel: what each means, a small
// popover on hover, focus or tap, and the publisher's description with each tag's phrase highlighted in place.
import { FocusEvent, ReactNode, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { Block, formatDescription, Match } from '../lib/describe'
import type { Card } from './listingParts'

export type Tone = 'plus' | 'minus' | 'note'
/** Signal names: engine/listing_analysis.py SIGNALS; tones as engine/listing_cards.py SIGNAL_ITEMS. */
export const TAGS: Record<string, { label: string; tone: Tone; means: string }> = {
  renovated: { label: 'Renovated', tone: 'plus', means: 'Seller says it was redone. Less work up front.' },
  new_construction: { label: 'New construction', tone: 'plus', means: 'Newly built. Few repairs expected soon.' },
  new_roof: { label: 'New roof', tone: 'plus', means: 'A big repair you may not face soon.' },
  new_systems: { label: 'New systems', tone: 'plus', means: 'Heating, wiring, plumbing or windows said to be new.' },
  updated_kitchen: { label: 'Updated kitchen', tone: 'plus', means: 'One of the costliest rooms to redo.' },
  updated_bath: { label: 'Updated bath', tone: 'plus', means: 'Less to redo in the bathroom.' },
  tax_abatement: { label: 'Tax abatement', tone: 'plus', means: 'Lower property tax for some years. Check how many are left.' },
  vacant_delivery: { label: 'Delivered vacant', tone: 'note', means: 'Empty at closing: move in or rent it out right away.' },
  as_is: { label: 'Sold as-is', tone: 'minus', means: 'Seller won’t fix anything. Budget for repairs.' },
  needs_work: { label: 'Needs work', tone: 'minus', means: 'Seller says it needs repairs. Expect costs.' },
  disclosed_damage: { label: 'Damage disclosed', tone: 'minus', means: 'Mentions water, fire, mould or structural damage.' },
  investor_special: { label: 'Investor special', tone: 'minus', means: 'Aimed at investors. Often needs repairs.' },
  cash_only: { label: 'Cash only', tone: 'minus', means: 'A regular mortgage won’t work.' },
  financing_limited: { label: 'Financing limits', tone: 'minus', means: 'Some loans, like FHA or VA, may not work.' },
  no_repairs_or_inspections: { label: 'No seller repairs', tone: 'minus', means: 'Seller won’t fix what an inspection finds.' },
  distressed_sale: { label: 'Short sale / REO / auction', tone: 'minus', means: 'Bank or court sale. Often slower, fewer protections.' },
  estate_sale: { label: 'Estate sale', tone: 'note', means: 'Sold by an estate. Often older and sold as it is.' },
  motivated_seller: { label: 'Motivated seller', tone: 'note', means: 'Seller wants a quick sale. May be room to negotiate.' },
  price_reduced: { label: 'Price reduced', tone: 'note', means: 'The price came down. May be room to negotiate.' },
  tenant_occupied: { label: 'Tenant-occupied', tone: 'note', means: 'Rented now. You take over the lease; no move-in yet.' },
  income_property: { label: 'Income property', tone: 'note', means: 'Mentions rent income. Check the figures yourself.' },
  development_opportunity: { label: 'Development', tone: 'note', means: 'Pitched for building. The land may matter most.' },
  coming_soon_or_off_market: { label: 'Coming soon', tone: 'note', means: 'Not fully on the market yet. Showings may be limited.' },
}
const TONE_ORDER: Tone[] = ['minus', 'plus', 'note']
export const toneMark = (t: Tone) => (t === 'plus' ? '+' : t === 'minus' ? '−' : '•')
const toneWord = (t: Tone) => (t === 'plus' ? 'plus' : t === 'minus' ? 'minus' : 'note')

export type DescTag = { signal: string; label: string; tone: Tone; means: string; quote: string | null }

/** A card's description tags, minus first. Quotes: the card's ``quotes``, else the detail file's, else the
 *  quote kept in the matching +/− item's ``why``. */
export function cardTags(c: Card, detailQuotes?: { signal: string; quote: string }[] | null): DescTag[] {
  const fromWhy = new Map<string, string>()
  for (const it of [...c.plus, ...c.minus]) {
    const q = it.kind === 'description' && it.why?.match(/“(.+)”/)?.[1]
    if (q) fromWhy.set(it.text.replace(/ \d{4}$/, ''), q)
  }
  return (c.signals ?? []).map((s) => {
    const info = TAGS[s] ?? { label: s.replace(/_/g, ' '), tone: 'note' as Tone, means: 'A phrase in the listing text.' }
    const quote = c.quotes?.[s] ?? detailQuotes?.find((q) => q.signal === s)?.quote ?? fromWhy.get(info.label) ?? null
    return { signal: s, ...info, quote }
  }).sort((a, b) => TONE_ORDER.indexOf(a.tone) - TONE_ORDER.indexOf(b.tone))
}

// ---- a trigger with a small popover on hover, focus or tap, kept inside the viewport ----
const OPEN_EVT = 'realist-tag-tip'
export function TagTip({ tone, tip, className = '', children }: { tone: Tone; tip: ReactNode | null; className?: string; children: ReactNode }) {
  const id = useId()
  const btn = useRef<HTMLButtonElement>(null)
  const pop = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const show = () => { window.dispatchEvent(new CustomEvent(OPEN_EVT, { detail: id })); setOpen(true) }
  const hide = () => { setOpen(false); setPinned(false); setPos(null) }

  // where the popover goes: under the trigger, else above it, always inside the viewport
  const place = () => {
    if (!btn.current || !pop.current) return
    const r = btn.current.getBoundingClientRect(), p = pop.current.getBoundingClientRect()
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight, m = 8
    const left = Math.min(Math.max(m, r.left + r.width / 2 - p.width / 2), vw - p.width - m)
    const below = r.bottom + 6, above = r.top - 6 - p.height
    const top = below + p.height <= vh - m || above < m ? Math.min(below, vh - p.height - m) : above
    setPos((o) => { const n = { left: Math.round(left), top: Math.round(Math.max(m, top)) }; return o && o.left === n.left && o.top === n.top ? o : n })
  }
  const placeRef = useRef(place)
  placeRef.current = place

  useEffect(() => {
    if (!open) return
    const other = (e: Event) => { if ((e as CustomEvent).detail !== id) hide() }
    const away = (e: PointerEvent) => { if (!btn.current?.contains(e.target as Node) && !pop.current?.contains(e.target as Node)) hide() }
    // scrolling (also a focused highlight being brought into view) moves the popover along; it closes only once its
    // trigger has left the screen
    const opened = performance.now()
    const follow = () => {
      const r = btn.current?.getBoundingClientRect()
      const gone = !r || r.bottom < 0 || r.top > document.documentElement.clientHeight
      if (gone && performance.now() - opened > 800) hide()   // not while the highlight is still being scrolled to
      else placeRef.current()
    }
    window.addEventListener(OPEN_EVT, other)
    document.addEventListener('pointerdown', away, true)
    window.addEventListener('scroll', follow, true)
    window.addEventListener('resize', follow)
    return () => {
      window.removeEventListener(OPEN_EVT, other); document.removeEventListener('pointerdown', away, true)
      window.removeEventListener('scroll', follow, true); window.removeEventListener('resize', follow)
    }
  }, [open, id])

  useLayoutEffect(() => {
    if (!open) return
    placeRef.current()
    const raf = requestAnimationFrame(() => placeRef.current())   // again once the layout settles (the text unfolding)
    return () => cancelAnimationFrame(raf)
  }, [open])

  if (tip == null) return <span className={`${className} tone-${tone}`}>{children}</span>
  return <>
    <button ref={btn} type="button" className={`lc-tiptrig ${className} tone-${tone} ${open ? 'is-open' : ''}`}
      aria-expanded={open} aria-describedby={open ? `${id}-tip` : undefined}
      onPointerEnter={(e) => { if (e.pointerType === 'mouse') show() }}
      onPointerLeave={(e) => { if (e.pointerType === 'mouse' && !pinned) hide() }}
      onFocus={show} onBlur={() => { if (!pinned) hide() }}
      onClick={(e) => { e.stopPropagation(); if (pinned) hide(); else { setPinned(true); show() } }}
      onKeyDown={(e) => { if (e.key === 'Escape' && open) { e.stopPropagation(); hide() } }}>{children}</button>
    {open && createPortal(<div ref={pop} id={`${id}-tip`} role="tooltip" className={`lc-tip tone-${tone}`}
      style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}
      onClick={(e) => e.stopPropagation()}>{tip}</div>, document.body)}
  </>
}

/** The popover of a highlighted phrase or panel chip: the tag and what it means. */
export const meaningTip = (t: DescTag) => <><b className="lc-tip-head"><i aria-hidden="true">{toneMark(t.tone)}</i>{t.label}
  <span className="lc-sr"> ({toneWord(t.tone)})</span></b><span>{t.means}</span></>

/** A row of tag chips. On the card each opens the listing's own words; in the panel, what the tag means. */
export function TagChips({ tags, show, max, label }: { tags: DescTag[]; show: 'quote' | 'meaning'; max?: number; label?: string }) {
  if (!tags.length) return null
  const shown = max ? tags.slice(0, max) : tags
  return <div className="lc-tagchips">
    {label && <span className="lc-tagchips-k">{label}</span>}
    {shown.map((t) => <TagTip key={t.signal} tone={t.tone} className="lc-tagchip"
      tip={show === 'meaning' ? meaningTip(t) : t.quote ? <q>{t.quote}</q> : null}>
      <i aria-hidden="true">{toneMark(t.tone)}</i>{t.label}<span className="lc-sr"> ({toneWord(t.tone)})</span></TagTip>)}
    {tags.length > shown.length && <span className="lc-tagchips-more">+{tags.length - shown.length}</span>}
  </div>
}

// ---- the publisher's description, folded to about five lines, tags highlighted in place ----
function renderBlocks(blocks: Block[], tag: (m: Match) => DescTag | undefined) {
  const out: ReactNode[] = []
  const piecesOf = (b: Block) => b.pieces.map((p, i) => {
    const t = p.match && tag(p.match)
    return t ? <TagTip key={i} tone={t.tone} tip={meaningTip(t)} className="lp-hl">{p.text}</TagTip> : <span key={i}>{p.text}</span>
  })
  for (let i = 0; i < blocks.length; i++) {
    if (blocks[i].kind === 'li') {
      const items: ReactNode[] = []
      for (; i < blocks.length && blocks[i].kind === 'li'; i++) items.push(<li key={i}>{piecesOf(blocks[i])}</li>)
      i--
      out.push(<ul key={`u${i}`}>{items}</ul>)
    } else out.push(<p key={i}>{piecesOf(blocks[i])}</p>)
  }
  return out
}

export function Description({ text, matches, tags, url, publisher }: { text: string; matches: Match[]; tags: DescTag[]; url: string | undefined; publisher: string }) {
  const id = useId()
  const box = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [fold, setFold] = useState<{ needed: boolean; hidden: number }>({ needed: true, hidden: 0 })
  const bySignal = useMemo(() => new Map(tags.map((t) => [t.signal, t])), [tags])
  // only the card's own tags are highlighted, so the chips and the highlights always agree
  const blocks = useMemo(() => formatDescription(text, matches.filter((m) => bySignal.has(m.signal))), [text, matches, bySignal])
  useEffect(() => setOpen(false), [text])
  useLayoutEffect(() => {
    const el = box.current
    if (!el || open) return
    const limit = el.clientHeight
    const needed = el.scrollHeight > limit + 4
    const hidden = needed ? [...el.querySelectorAll<HTMLElement>('.lp-hl')].filter((h) => h.offsetTop + h.offsetHeight > limit).length : 0
    setFold((f) => (f.needed === needed && f.hidden === hidden ? f : { needed, hidden }))
  }, [blocks, open])
  if (!blocks.length) return null
  const folded = fold.needed && !open
  const total = blocks.reduce((n, b) => n + b.pieces.filter((p) => p.match && bySignal.has(p.match.signal)).length, 0)
  const hiddenNote = !fold.hidden ? '' : ` · ${fold.hidden}${fold.hidden < total ? ' more' : ''} ${fold.hidden === 1 ? 'highlight' : 'highlights'}`
  // keyboard focus on a highlight below the fold unfolds the text; one in view leaves it as it is
  const onFocus = (e: FocusEvent) => {
    const el = e.target as HTMLElement
    const b = box.current
    if (!folded || !b || el.offsetTop + el.offsetHeight <= b.clientHeight) return
    setOpen(true)
    // focus may have scrolled the clipped box itself; once unfolded, bring the highlight into view instead
    const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches
    requestAnimationFrame(() => { b.scrollTop = 0; el.scrollIntoView({ block: 'nearest', behavior: smooth ? 'smooth' : 'auto' }) })
  }
  return <div className="lp-desc-wrap">
    <div ref={box} id={`${id}-desc`} className={`lp-desc ${folded ? 'is-folded' : ''}`} onFocusCapture={onFocus}>
      {renderBlocks(blocks, (m) => bySignal.get(m.signal))}
    </div>
    {fold.needed && <button type="button" className="lc-link lp-fold" aria-expanded={open} aria-controls={`${id}-desc`} onClick={() => setOpen(!open)}>
      {open ? 'Show less' : `Read more${hiddenNote}`}</button>}
    <p className="lp-credit">From the listing · <a href={url} target="_blank" rel="noopener noreferrer">View on {publisher} ↗</a></p>
  </div>
}
