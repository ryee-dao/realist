import { KeyboardEvent, useEffect, useRef, useState } from 'react'
import { City } from '../lib/data'

/** The cities listed first, in order; every other city in index.json follows, so a new city needs no change here. */
export const PINNED = ['philadelphia', 'nyc', 'chicago']

/** The page heading's city: its name, large, with a menu of the other cities. Arrows move, Escape and an outside
 *  click close. */
export default function CityPicker({ cities, city, page }: { cities: City[]; city: City; page: string }) {
  const [open, setOpen] = useState(false)
  const wrap = useRef<HTMLSpanElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const items = useRef<(HTMLAnchorElement | null)[]>([])
  const ordered = [...PINNED.flatMap((id) => cities.filter((c) => c.id === id)), ...cities.filter((c) => !PINNED.includes(c.id))]
  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])
  useEffect(() => setOpen(false), [city.id, page])
  const focusItem = (i: number) => items.current[(i + ordered.length) % ordered.length]?.focus()
  const onKey = (e: KeyboardEvent) => {
    const at = items.current.findIndex((el) => el === document.activeElement)
    if (e.key === 'ArrowDown') { e.preventDefault(); if (!open) setOpen(true); requestAnimationFrame(() => focusItem(at + 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); focusItem(at - 1) }
    else if (e.key === 'Escape') { setOpen(false); button.current?.focus() }
  }
  return (
    <span className={`city-pick ${open ? 'open' : ''}`} ref={wrap} onKeyDown={onKey}>
      <button ref={button} type="button" className="city-btn" aria-haspopup="menu" aria-expanded={open} aria-controls="city-menu"
        aria-label={`${city.name}, change city`} onClick={() => setOpen(!open)}>
        {city.name}
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && <span className="city-menu" id="city-menu" role="menu" aria-label="Cities">
        {ordered.map((c, i) => (
          <a key={c.id} ref={(el) => { items.current[i] = el }} role="menuitem" href={`#/${c.id}/${page}`} className={c.id === city.id ? 'on' : ''}
            aria-current={c.id === city.id ? 'true' : undefined} onClick={() => setOpen(false)}>{c.name}</a>
        ))}
      </span>}
    </span>
  )
}
