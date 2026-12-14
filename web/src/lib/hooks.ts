import { startTransition, useEffect, useLayoutEffect, useRef, useState } from 'react'

/** Width of an element, tracked as it resizes. */
export function useWidth<T extends HTMLElement>(): [React.RefObject<T>, number] {
  const ref = useRef<T>(null)
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    setWidth(el.clientWidth)
    const ro = new ResizeObserver(() => setWidth(el.clientWidth))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  return [ref, width]
}

/** Where an element starts on the page, kept as --stage-top on it, so a sticky map inside can be no taller than the room
 *  under the page head at the top and show whole, key included (pages/Screener.tsx does the same for Find areas).
 *  Measured again whenever the page's layout changes size; `ready` names the render the element first appears in. */
export function useStageTop(ref: React.RefObject<HTMLElement | null>, ready: unknown) {
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => el.style.setProperty('--stage-top', `${Math.round(el.getBoundingClientRect().top + window.scrollY)}px`)
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(document.body)   // anything above it growing or shrinking moves it
    return () => ro.disconnect()
  }, [ref, ready])
}

/** A map pane held still on screen (Find areas, New listings): `ref` is the in-flow placeholder that keeps its place;
 *  its rectangle as laid out at the top of the page, down to `inset` px above the screen's foot, is written on it as
 *  --fx-left, --fx-top, --fx-w and --fx-h for the CSS to fix the pane at. The numbers come from the placeholder's place
 *  in the page, not the scroll, so they never change as the page scrolls; they are worked out again only when the
 *  window is resized or the layout around the placeholder changes size (the page head, the side navigation).
 *  `ready` names the render the placeholder first appears in. */
export function useFixedPane(ref: React.RefObject<HTMLElement | null>, ready: unknown, inset = 0) {
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const measure = () => {
      const r = el.getBoundingClientRect()
      const top = Math.round(r.top + window.scrollY)
      const set = (k: string, v: number) => { if (el.style.getPropertyValue(k) !== `${v}px`) el.style.setProperty(k, `${v}px`) }
      set('--fx-left', Math.round(r.left + window.scrollX)); set('--fx-top', top); set('--fx-w', Math.round(r.width))
      set('--fx-h', Math.max(300, window.innerHeight - top - inset))
    }
    measure()
    window.addEventListener('resize', measure)
    const ro = new ResizeObserver(measure)
    ro.observe(document.body)   // the page head growing or shrinking moves the placeholder
    ro.observe(el)              // the side navigation or the column beside it changing its width
    return () => { window.removeEventListener('resize', measure); ro.disconnect() }
  }, [ref, ready, inset])
}

/** Whether a media query matches, kept up to date. */
export function useMedia(query: string): boolean {
  const [on, setOn] = useState(() => window.matchMedia(query).matches)
  useEffect(() => {
    const mq = window.matchMedia(query)
    const change = () => setOn(mq.matches)
    change()
    mq.addEventListener('change', change)
    return () => mq.removeEventListener('change', change)
  }, [query])
  return on
}

export interface Route { city: string | null; page: string }

function parse(): Route {
  // a page may keep its own state after '?' in the hash (Explore does), so the route is the part before it
  const parts = window.location.hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  if (parts[0] === 'engine' || parts[0] === 'pipeline') return { city: null, page: 'pipeline' }   // #/engine; #/pipeline is the old address
  if (parts[0] === 'about' || parts[0] === 'methods') return { city: null, page: parts[0] }
  return { city: parts[0] || null, page: parts[1] || 'find' }
}

export function useRoute(): Route {
  const [route, setRoute] = useState(parse)
  useEffect(() => {
    // a transition: while the next page's code loads, the current page stays on screen instead of a placeholder
    const on = () => { startTransition(() => setRoute(parse())); window.scrollTo(0, 0) }
    window.addEventListener('hashchange', on)
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}

export type Theme = 'light' | 'dark'
const THEME_KEY = 'realist-theme'

const applyTheme = (t: Theme) => {
  document.documentElement.dataset.theme = t
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', t === 'light' ? '#EEF1EE' : '#141C22')
}

/** Light or dark. index.html sets data-theme before first paint (?theme=, else the saved choice, else light);
 *  this mirrors it in state so maps and canvases redraw when it changes. Returns the theme and a toggle. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(() => (document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'))
  const toggle = () => {
    const next: Theme = theme === 'light' ? 'dark' : 'light'
    applyTheme(next)
    try { localStorage.setItem(THEME_KEY, next) } catch { /* private window */ }
    setTheme(next)
  }
  return [theme, toggle]
}

/** Read a CSS custom property so charts and the map follow the active theme. */
export const cssVar = (name: string) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()
