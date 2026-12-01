import { ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

// An instant popover for grades, N/A marks and column definitions: the same mechanism as the listing cards' tag tips
// (listingTags.tsx TagTip), lifted out so tables and panels can share it. It opens at once on mouse hover and on
// keyboard focus; `tap` also opens it on a touch tap (tap elsewhere, Escape or blur closes it). It is drawn in a portal
// with fixed positioning, under the trigger or flipped above it, always inside the viewport, so a table's scroll box
// or a card's edge never clips it and nothing shifts.
//
// Modes:
// - "full" (default): the trigger itself is focusable (tabIndex 0) and a touch tap opens the popover without passing
//   the tap on (a table row's own tap is not triggered from the mark; tapping elsewhere in the row still works).
// - "hover": not focusable and never takes a tap: for marks inside a button whose tap does something else (the area
//   detail rows' tap line, a sortable column header). It still opens when focus lands inside it (a wrapped header button).
const OPEN_EVT = 'realist-info-tip'

export function InfoTip({ tip, children, className = '', mode = 'full', label, tipClass = '' }: {
  tip: ReactNode | null | undefined; children: ReactNode; className?: string; mode?: 'full' | 'hover'
  label?: string     // read out with the mark in place of the popover's text, where the mark alone says too little
  tipClass?: string  // an extra class on the popover itself (a wider layout, say)
}) {
  const id = useId()
  const trig = useRef<HTMLSpanElement>(null)
  const pop = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [pinned, setPinned] = useState(false)
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null)
  const lastPointer = useRef<string>('mouse')
  const show = () => { window.dispatchEvent(new CustomEvent(OPEN_EVT, { detail: id })); setOpen(true) }
  const hide = () => { setOpen(false); setPinned(false); setPos(null) }

  const place = () => {
    if (!trig.current || !pop.current) return
    const r = trig.current.getBoundingClientRect(), p = pop.current.getBoundingClientRect()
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
    const away = (e: PointerEvent) => { if (!trig.current?.contains(e.target as Node)) hide() }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') hide() }
    const follow = () => {
      const r = trig.current?.getBoundingClientRect()
      if (!r || r.bottom < 0 || r.top > document.documentElement.clientHeight) hide()
      else placeRef.current()
    }
    window.addEventListener(OPEN_EVT, other)
    document.addEventListener('pointerdown', away, true)
    document.addEventListener('keydown', key)
    window.addEventListener('scroll', follow, true)
    window.addEventListener('resize', follow)
    return () => {
      window.removeEventListener(OPEN_EVT, other); document.removeEventListener('pointerdown', away, true)
      document.removeEventListener('keydown', key)
      window.removeEventListener('scroll', follow, true); window.removeEventListener('resize', follow)
    }
  }, [open, id])

  useLayoutEffect(() => {
    if (!open) return
    placeRef.current()
    const raf = requestAnimationFrame(() => placeRef.current())
    return () => cancelAnimationFrame(raf)
  }, [open])

  if (tip == null || tip === '') return <span className={className}>{children}</span>
  const full = mode === 'full'
  return <>
    <span ref={trig} className={`info-trig ${full ? 'is-full' : ''} ${className} ${open ? 'is-open' : ''}`}
      tabIndex={full ? 0 : undefined} role={full ? 'button' : undefined} aria-label={label}
      aria-describedby={open ? `${id}-tip` : undefined} aria-expanded={full ? open : undefined}
      onPointerDown={(e) => { lastPointer.current = e.pointerType }}
      onPointerEnter={(e) => { if (e.pointerType === 'mouse') show() }}
      onPointerLeave={(e) => { if (e.pointerType === 'mouse' && !pinned) hide() }}
      onFocus={(e) => { if (!full || e.target === trig.current) show() }}
      onBlur={() => { if (!pinned) hide() }}
      onClick={full ? (e) => {
        if (lastPointer.current === 'mouse') return                  // a mouse already sees it on hover; the click goes on (selects the row)
        e.stopPropagation()
        if (pinned) hide(); else { setPinned(true); show() }
      } : undefined}
      onKeyDown={full ? (e) => { if (e.key === 'Escape' && open) { e.stopPropagation(); hide() } else if ((e.key === 'Enter' || e.key === ' ') && !open) { e.preventDefault(); e.stopPropagation(); show() } } : undefined}>
      {children}
    </span>
    {open && createPortal(<div ref={pop} id={`${id}-tip`} role="tooltip" className={`info-tip ${tipClass}`}
      style={pos ? { left: pos.left, top: pos.top } : { left: 0, top: 0, visibility: 'hidden' }}>{tip}</div>, document.body)}
  </>
}
