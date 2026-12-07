// Description tags (engine text signals) on the New listings cards and in the detail panel: what each means, in a
// small popover on hover, focus or tap. Only our own label is shown, never the listing's words that matched.
import { ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { Card } from './listingParts'

export type Tone = 'plus' | 'minus' | 'note'
/** Signal names: engine/listing_analysis.py SIGNALS; labels and tones as engine/listing_cards.py SIGNAL_ITEMS. Each tag is
 *  the listing's own claim, shown under "Listing says"; ``means`` explains the phrase without judging the home. */
export const LISTING_SAYS = 'Listing says'
export const TAGS: Record<string, { label: string; tone: Tone; means: string }> = {
  renovated: { label: 'Renovated', tone: 'plus', means: 'Seller says it was redone. Less work up front.' },
  new_construction: { label: 'New construction', tone: 'plus', means: 'Newly built. Few repairs expected soon.' },
  new_roof: { label: 'New roof', tone: 'plus', means: 'A big repair you may not face soon.' },
  new_systems: { label: 'New systems', tone: 'plus', means: 'Heating, wiring, plumbing or windows said to be new.' },
  updated_kitchen: { label: 'Updated kitchen', tone: 'plus', means: 'One of the costliest rooms to redo.' },
  updated_bath: { label: 'Updated bath', tone: 'plus', means: 'Less to redo in the bathroom.' },
  tax_abatement: { label: 'Tax abatement', tone: 'plus', means: 'Lower property tax for some years. Check how many are left.' },
  vacant_delivery: { label: 'Delivered vacant', tone: 'note', means: 'Empty at closing: move in or rent it out right away.' },
  as_is: { label: 'Sold as-is', tone: 'minus', means: 'Sold in its current state, with no repairs by the seller.' },
  needs_work: { label: 'Needs work', tone: 'minus', means: 'The listing says work is needed.' },
  disclosed_damage: { label: 'Damage disclosed', tone: 'minus', means: 'The listing mentions water, fire, mould or structural damage.' },
  investor_special: { label: 'Investor special', tone: 'minus', means: 'Marketed to investors.' },
  cash_only: { label: 'Cash only', tone: 'minus', means: 'A regular mortgage won’t work.' },
  financing_limited: { label: 'Financing limits', tone: 'minus', means: 'Some loans, like FHA or VA, may not work.' },
  no_repairs_or_inspections: { label: 'No seller repairs', tone: 'minus', means: 'The seller makes no repairs after an inspection.' },
  distressed_sale: { label: 'Short sale / REO / auction', tone: 'minus', means: 'Bank or court sale. Often slower, fewer protections.' },
  estate_sale: { label: 'Estate sale', tone: 'note', means: 'Sold by an estate.' },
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

export type DescTag = { signal: string; label: string; tone: Tone; means: string }

/** A card's description tags, minus first. */
export function cardTags(c: Card): DescTag[] {
  return (c.signals ?? []).map((s) => {
    const info = TAGS[s] ?? { label: s.replace(/_/g, ' '), tone: 'note' as Tone, means: 'A phrase in the listing text.' }
    return { signal: s, ...info }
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
    // scrolling (also a focused chip being brought into view) moves the popover along; it closes only once its
    // trigger has left the screen
    const opened = performance.now()
    const follow = () => {
      const r = btn.current?.getBoundingClientRect()
      const gone = !r || r.bottom < 0 || r.top > document.documentElement.clientHeight
      if (gone && performance.now() - opened > 800) hide()   // not while the chip is still being scrolled to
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

/** The popover of a panel chip: the tag and what it means. */
export const meaningTip = (t: DescTag) => <><b className="lc-tip-head"><i aria-hidden="true">{toneMark(t.tone)}</i>{t.label}
  <span className="lc-sr"> ({toneWord(t.tone)})</span></b><span>{t.means}</span></>

/** A row of tag chips. In the panel each opens what the tag means; on the card ('plain') they are labels only. */
export function TagChips({ tags, show, max, label }: { tags: DescTag[]; show: 'plain' | 'meaning'; max?: number; label?: string }) {
  if (!tags.length) return null
  const shown = max ? tags.slice(0, max) : tags
  return <div className="lc-tagchips">
    {label && <span className="lc-tagchips-k">{label}</span>}
    {shown.map((t) => <TagTip key={t.signal} tone={t.tone} className="lc-tagchip"
      tip={show === 'meaning' ? meaningTip(t) : null}>
      <i aria-hidden="true">{toneMark(t.tone)}</i>{t.label}<span className="lc-sr"> ({toneWord(t.tone)})</span></TagTip>)}
    {tags.length > shown.length && <span className="lc-tagchips-more">+{tags.length - shown.length}</span>}
  </div>
}
