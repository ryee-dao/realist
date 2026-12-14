// New listings: the filters and sort kept in the hash query (#/city/listings?min=…&sort=…), and the words for how long
// ago a home was listed. Pure functions (the hash is passed in, window's by default) so they can be tested in node.
import { areasFromParam, areasParam, rawHashParam } from './areaPick'

// `areas` is kept as written in the link (lib/areaPick.ts areasParam: encoded keys joined by commas); `watch` is the watchlist toggle
export type Filters = { min: string; max: string; beds: string; baths: string; tier: string; cond: string; est: string; sort: string; page: string; home: string; areas: string; watch: string }
export const DEFAULTS: Filters = { min: '', max: '', beds: '', baths: '', tier: '', cond: '', est: '', sort: 'new', page: '1', home: '', areas: '', watch: '' }

export function readFilters(hash = window.location.hash): Filters {
  const q = new URLSearchParams(hash.split('?')[1] ?? '')
  const f = Object.fromEntries(Object.entries(DEFAULTS).map(([k, v]) => [k, q.get(k) ?? v])) as Filters
  if (f.sort === 'gap') f.sort = 'below'                    // the old "Most under estimate" link
  if (!['', 'under', 'over', 'in'].includes(f.est)) f.est = ''
  if (!['', '1', '2', '3', '4'].includes(f.tier)) f.tier = ''   // area rank: that fifth or better; an old letter link reads as Any
  f.areas = areasParam(areasFromParam(rawHashParam('areas', hash) ?? ''))
  return f
}

/** The hash for these filters on the current route: defaults left out, areas as written. */
export function hashFor(f: Filters, hash = window.location.hash): string {
  const q = new URLSearchParams(Object.entries(f).filter(([k, v]) => k !== 'areas' && v !== DEFAULTS[k as keyof Filters]))
  const qs = [q.toString(), f.areas ? `areas=${f.areas}` : ''].filter(Boolean).join('&')
  return `${hash.split('?')[0]}${qs ? `?${qs}` : ''}`
}

export function writeFilters(f: Filters) {
  // a link away (the card's neighbourhood link) fires popstate here first: never rewrite another page's hash
  if (!/\/listings$/.test(window.location.hash.split('?')[0])) return
  try {
    if (hashFor(f) !== window.location.hash) history.replaceState(null, '', hashFor(f))
  } catch { /* not allowed: state just is not shared */ }
}

/** Today's date (YYYY-MM-DD) in the city's own time zone, so "Listed today" turns over at the city's midnight. */
export const cityToday = (timeZone: string, now = new Date()) => new Intl.DateTimeFormat('sv-SE', { timeZone }).format(now)
/** Whole days from a YYYY-MM-DD date to `today` (both read as UTC midnights, so daylight saving never adds an hour). */
export const daysBetween = (today: string, d: string) => Math.round((Date.parse(today) - Date.parse(d)) / 86400000)
/** "today", "yesterday", "12 days ago", "3 months ago"; a date after today (a publisher a day ahead) reads "today". */
export const listedAgo = (days: number) => days <= 0 ? 'today' : days === 1 ? 'yesterday' : days < 60 ? `${days} days ago` : `${Math.round(days / 30)} months ago`
/** A map pin's price: "$245K", "$1.2M", "$12M"; never "$1000K". */
export const pinLabel = (n: number) => (n >= 995_000 ? `$${(n / 1e6).toFixed(n >= 9_950_000 ? 0 : 1).replace(/[.]0$/, '')}M` : `$${Math.max(1, Math.round(n / 1e3))}K`)
