import { useEffect, useState } from 'react'

// Carrying areas from Find areas to New listings (#/city/listings?areas=<key>,<key>). Each area key is encoded with
// encodeURIComponent, as the site's ?area= links do, and the keys are joined with a plain comma.

/** The raw (still encoded) value of a parameter in the hash query, or null. */
export function rawHashParam(name: string, hash = window.location.hash): string | null {
  const q = hash.split('?')[1] ?? ''
  for (const part of q.split('&')) {
    const i = part.indexOf('=')
    if ((i < 0 ? part : part.slice(0, i)) === name) return i < 0 ? '' : part.slice(i + 1)
  }
  return null
}
const decode = (s: string) => { try { return decodeURIComponent(s) } catch { return s } }
/** "Richmond%7C,Mayfair%7C" → ["Richmond|", "Mayfair|"] */
export const areasFromParam = (raw: string) => [...new Set(raw.split(',').filter(Boolean).map(decode))]
/** ["Richmond|", "Mayfair|"] → "Richmond%7C,Mayfair%7C" */
export const areasParam = (keys: string[]) => [...new Set(keys)].map(encodeURIComponent).join(',')

/** New listings, filtered to these areas (none: unfiltered); `watch` turns on the watchlist filter. */
export function listingsHref(cityId: string, keys: string[], opts: { watch?: boolean } = {}) {
  const q = [keys.length ? `areas=${areasParam(keys)}` : '', opts.watch ? 'watch=1' : ''].filter(Boolean).join('&')
  return `#/${cityId}/listings${q ? `?${q}` : ''}`
}

// ---- the watchlist ("Your areas"): starred areas per city, kept in this browser ----
/** The list with `key` added at the end, or taken out if it was there. */
export const toggled = (list: string[], key: string) => (list.includes(key) ? list.filter((k) => k !== key) : [...list, key])
const WATCH_KEY = (city: string) => `realist-watchlist:${city}`
const WATCH_EVENT = 'realist-watchlist'
/** The saved areas for a city; anything malformed in storage reads as none. */
export function readWatch(city: string): string[] {
  try { const v = JSON.parse(localStorage.getItem(WATCH_KEY(city)) ?? '[]'); return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : [] } catch { return [] }
}
export function useWatchlist(cityId: string): [string[], (key: string) => void, () => void] {
  const [list, setList] = useState(() => readWatch(cityId))
  useEffect(() => {
    setList(readWatch(cityId))
    const on = () => setList(readWatch(cityId))
    window.addEventListener('storage', on)
    window.addEventListener(WATCH_EVENT, on)
    return () => { window.removeEventListener('storage', on); window.removeEventListener(WATCH_EVENT, on) }
  }, [cityId])
  const save = (next: string[]) => {
    setList(next)
    try { localStorage.setItem(WATCH_KEY(cityId), JSON.stringify(next)) } catch { /* private window: kept for this visit only */ }
    window.dispatchEvent(new Event(WATCH_EVENT))
  }
  const toggle = (key: string) => save(toggled(list, key))
  return [list, toggle, () => save([])]
}

/** The area menu's order (components/AreaPicker.tsx): by name, as the browser's locale sorts text. */
export const byAreaName = (a: { name: string }, b: { name: string }) => a.name.localeCompare(b.name)
/** The area menu's first entry: where the Neighborhoods page opens when no area is named. */
export const firstByName = <T extends { name: string }>(areas: T[]): T | null => areas.reduce<T | null>((best, a) => (!best || byAreaName(a, best) < 0 ? a : best), null)
