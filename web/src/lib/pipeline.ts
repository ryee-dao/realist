import { Run, SourceReport } from './data'

/** What a city's sales sources read and kept. A source unchanged today reports its last real pull. */
export function cityFunnel(run: Run, cityId: string) {
  const srcs = (run.cities[cityId]?.sources ?? []).filter((s) => !s.context).map((s) => (s.skipped && s.last ? { ...s, ...s.last } : s))
  const read = srcs.reduce((t, s) => t + s.fetched, 0)
  const kept = srcs.reduce((t, s) => t + s.kept, 0)
  const reasons: Record<string, number> = {}
  for (const s of srcs) for (const [k, v] of Object.entries(s.rejected)) reasons[k] = (reasons[k] ?? 0) + v
  const ranked = Object.entries(reasons).sort((a, b) => b[1] - a[1])
  const asOf = srcs.find((s) => s.skipped && s.last)?.last?.date
  return { read, kept, ranked, asOf }
}

/** Seconds until the next scheduled daily run (09:17 UTC). */
export function secondsToNextRun(now = new Date()): number {
  const next = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), 9, 17, 0))
  if (next.getTime() <= now.getTime()) next.setUTCDate(next.getUTCDate() + 1)
  return Math.round((next.getTime() - now.getTime()) / 1000)
}

/** hh:mm:ss for a number of seconds. */
export function hms(s: number): string {
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(Math.floor(s / 3600))}:${pad(Math.floor((s % 3600) / 60))}:${pad(s % 60)}`
}

/** How a source fared in the last run. */
export function sourceState(s: SourceReport): 'pulled' | 'unchanged' | 'failed' {
  return !s.skipped ? 'pulled' : s.skipped.startsWith('failed') ? 'failed' : 'unchanged'
}

/** Stage counts for one city's part of a run: requests, read/kept (via cityFunnel), checks passed. */
export function cityStages(run: Run, cityId: string) {
  const f = cityFunnel(run, cityId)
  const requests = (run.cities[cityId]?.sources ?? []).reduce((t, s) => t + s.requests, 0)
  const checks = run.checks.filter((c) => c.city === cityId)
  return { ...f, requests, checks, passed: checks.filter((c) => c.status === 'pass').length }
}

/** listing-sources.json (engine/source_status.py): every listing source by an opaque code, never its name. */
export type SourceKind = 'for_sale' | 'sold' | 'rent'
export interface ListingSource {
  code: string
  kind: SourceKind
  /** the city it reads for (one entry per source, kind and city); missing in the older one-card format */
  city?: string
  status: 'up' | 'down' | 'paused'
  reason: 'refused' | 'failing' | 'no recent read' | null
  since: string | null
  lastGood: string | null
  retryAfter: string | null
  /** down now, and not down in the previous build (the run is flagged red only then); the card ignores it */
  new?: boolean
}
export interface ListingSources { generatedAt: string; noCleanReadDays?: number; sources: ListingSource[] }

export const KIND_LABEL: Record<SourceKind, string> = { for_sale: 'For sale', sold: 'Sold', rent: 'Rentals' }

/** Why a down source is down, in a few plain words. */
export function downWhy(s: ListingSource, days = 7): string {
  if (s.reason === 'refused') return 'the site declined our read, retrying after the wait'
  if (s.reason === 'failing') return 'reads keep failing, retried each run'
  return `no good read in ${days} days`
}
