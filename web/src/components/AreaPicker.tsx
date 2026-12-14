import { FocusEvent, KeyboardEvent, useEffect, useRef, useState } from 'react'
import { byAreaName } from '../lib/areaPick'

/** The Neighborhoods heading's area: its name, large, with a menu of the city's areas in alphabetical order and a search
 *  box over them (the city picker's pattern, components/CityPicker.tsx, with New listings' area search). Typing filters;
 *  arrows move between the box and the names, Enter picks, Escape, an outside click and Tab out of it close. With no area open the
 *  button reads as an invitation ("Pick a neighborhood"). */
export default function AreaPicker({ areas, current, noun, onPick }: {
  areas: { key: string; name: string; group?: string | null }[]; current: { key: string; name: string } | null
  noun: string                       // the city's word for its areas, lower case: "neighborhood", "district"
  onPick: (key: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const wrap = useRef<HTMLSpanElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const items = useRef<(HTMLButtonElement | null)[]>([])
  useEffect(() => {
    if (!open) return
    const away = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])
  useEffect(() => setOpen(false), [current?.key])
  const needle = q.trim().toLowerCase()
  const list = areas.filter((a) => !needle || `${a.name} ${a.group ?? ''}`.toLowerCase().includes(needle))
    .sort(byAreaName)
  const show = () => { setQ(''); setOpen(true); requestAnimationFrame(() => input.current?.focus()) }
  const pick = (key: string) => { setOpen(false); onPick(key); button.current?.focus() }
  const focusItem = (i: number) => {
    if (i < 0) { input.current?.focus(); return }
    items.current[Math.min(i, list.length - 1)]?.focus()
  }
  const onKey = (e: KeyboardEvent) => {
    const at = items.current.findIndex((el) => el === document.activeElement)
    if (e.key === 'ArrowDown') { e.preventDefault(); if (!open) show(); else focusItem(at + 1) }
    else if (e.key === 'ArrowUp') { if (open) { e.preventDefault(); focusItem(at - 1) } }
    else if (e.key === 'Escape' && open) { e.stopPropagation(); setOpen(false); button.current?.focus() }
  }
  // Tab out of the picker closes it, as a click outside does (focus moving within it, or to nothing, leaves it open)
  const leave = (e: FocusEvent) => { const to = e.relatedTarget as Node | null; if (open && to && !wrap.current?.contains(to)) setOpen(false) }
  items.current.length = list.length
  return (
    <span className={`city-pick area-pick ${open ? 'open' : ''}`} ref={wrap} onKeyDown={onKey} onBlur={leave}>
      <button ref={button} type="button" className={`city-btn ${current ? '' : 'invite'}`} aria-haspopup="listbox" aria-expanded={open} aria-controls="area-menu"
        aria-label={current ? `${current.name}, change ${noun}` : `Pick a ${noun}`} onClick={() => (open ? setOpen(false) : show())}>
        {current ? current.name : `Pick a ${noun}`}
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && <span className="city-menu area-menu" id="area-menu">
        <input ref={input} type="search" placeholder="Search" value={q} aria-label={`Search ${noun}s`} onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && list[0]) { e.preventDefault(); pick(list[0].key) } }} />
        <span className="area-menu-list" role="listbox" aria-label={`${noun[0].toUpperCase()}${noun.slice(1)}s`}>
          {list.map((a, i) => (
            <button key={a.key} type="button" ref={(el) => { items.current[i] = el }} role="option" aria-selected={a.key === current?.key}
              className={a.key === current?.key ? 'on' : ''} onClick={() => pick(a.key)}>{a.name}</button>
          ))}
          {!list.length && <span className="muted area-menu-none">No match</span>}
        </span>
      </span>}
    </span>
  )
}
