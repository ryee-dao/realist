// Light, text-only formatting of a publisher's listing description for the detail panel. Never builds HTML: it
// returns blocks of plain-text pieces, and the highlighted phrases (engine text-signal matches, given as UTF-16
// offsets into the original string) stay on exactly their characters. Tested by describe.test.mjs.

export type Match = { signal: string; label: string; start: number; end: number }
export type Piece = { text: string; match?: Match }
export type Block = { kind: 'p' | 'li'; pieces: Piece[] }
type Range = [number, number]

const LONG = 480       // a paragraph longer than this is split at sentence ends
const CHUNK = 260      // ... into paragraphs of at least about this many characters
const MIN_TAIL = 120   // a shorter last piece stays with the paragraph before it
// sentence end: . ! ? (and a closing quote or bracket), space, then something that starts a sentence
const SENTENCE_END = /[.!?]+["”’)]?\s+(?=["“(]?[A-Z0-9])/g
// list markers: a bullet character, or "-"/"*" standing alone between spaces; at the start or after a space
const BULLET = /(^|\s)([•●▪◦‣✔✓✅★☆➤►▶]|[-*](?=\s))\s*/g
// trailing lines that are about the listing service, not the home; only dropped at the very end and never with a highlight
const BOILERPLATE = /^(?:\(?(?:all )?information (?:is )?(?:deemed|believed) (?:to be )?reliable\b|equal housing opportunity\b|listing (?:courtesy|provided) (?:of|by)\b|courtesy of\b|copyright\b|©)/i
// words kept in capitals when a shouting sentence is toned down
const ACRONYMS = new Set(['I', 'HVAC', 'FHA', 'VA', 'HOA', 'REO', 'NOI', 'ADU', 'AC', 'A/C', 'USA', 'PA', 'NJ', 'NY', 'IL', 'LLC',
  'MLS', 'TV', 'II', 'III', 'IV', 'BR', 'BA', 'SF', 'SQFT', 'CMX', 'RM', 'RSA', 'ICMX', 'IRMX', 'BBQ', 'EV', 'DIY', 'TLC', 'OK', 'WIFI'])

const isSpace = (ch: string) => /\s/.test(ch)
const inMatch = (i: number, ms: Match[]) => ms.some((m) => i > m.start && i < m.end)

/** Matches that fit the text, in order, without overlaps (the first wins). */
export function cleanMatches(text: string, matches: Match[]): Match[] {
  const out: Match[] = []
  for (const m of [...matches].sort((a, b) => a.start - b.start)) {
    if (!(Number.isInteger(m.start) && Number.isInteger(m.end) && m.start >= 0 && m.end > m.start && m.end <= text.length)) continue
    if (out.length && m.start < out[out.length - 1].end) continue
    out.push(m)
  }
  return out
}

/** Sentence ranges inside [a, b). */
function sentences(text: string, a: number, b: number): Range[] {
  const out: Range[] = []
  let s = a
  SENTENCE_END.lastIndex = 0
  const part = text.slice(a, b)
  for (let m = SENTENCE_END.exec(part); m; m = SENTENCE_END.exec(part)) {
    const end = a + m.index + m[0].length
    out.push([s, end])
    s = end
  }
  if (s < b) out.push([s, b])
  return out
}

function trimRange(text: string, [a, b]: Range): Range {
  while (a < b && isSpace(text[a])) a++
  while (b > a && isSpace(text[b - 1])) b--
  return [a, b]
}

/** Shouting: mostly capitals, with enough words to be a sentence rather than an acronym or a heading word. */
export function isShouting(s: string): boolean {
  const letters = s.replace(/[^A-Za-z]/g, '')
  if (letters.length < 12) return false
  const upper = letters.replace(/[^A-Z]/g, '').length
  return upper / letters.length >= 0.8 && s.split(/\s+/).filter((w) => /[A-Za-z]{2,}/.test(w)).length >= 3
}

/** A shouting run in sentence case; acronyms and words with digits keep their capitals. Same length for ASCII. */
export function toneDown(s: string, sentenceStart: boolean): string {
  let out = s.replace(/[A-Za-z][A-Za-z/'’]*[A-Za-z0-9]*|[A-Za-z]/g, (w) => {
    const bare = w.replace(/['’]S$/, '')
    return ACRONYMS.has(bare) || /\d/.test(w) ? w : w.toLowerCase()
  })
  if (sentenceStart) out = out.replace(/[a-z]/, (c) => c.toUpperCase())
  return out
}

/** Paragraph ranges: real line breaks, then long paragraphs split at sentence ends (never inside a highlight). */
function paragraphs(text: string, a: number, b: number, ms: Match[]): Range[] {
  const out: Range[] = []
  let s = a
  const breaks = /\s*\n\s*/g
  breaks.lastIndex = a
  for (let m = breaks.exec(text); m && m.index < b; m = breaks.exec(text)) {
    out.push([s, m.index])
    s = m.index + m[0].length
  }
  out.push([s, b])
  return out.map((r) => trimRange(text, r)).filter(([x, y]) => y > x).flatMap(([x, y]) => {
    if (y - x <= LONG) return [[x, y] as Range]
    const parts: Range[] = []
    let start = x
    for (const [, end] of sentences(text, x, y)) {
      if (end - start >= CHUNK && y - end >= MIN_TAIL && !inMatch(end, ms)) {
        parts.push(trimRange(text, [start, end]))
        start = end
      }
    }
    parts.push(trimRange(text, [start, y]))
    return parts
  })
}

/** List items when a paragraph has two or more bullet markers; the markers themselves are left out. */
function listItems(text: string, [a, b]: Range, ms: Match[]): { kind: 'p' | 'li'; range: Range }[] | null {
  const marks: { at: number; after: number }[] = []
  const part = text.slice(a, b)
  BULLET.lastIndex = 0
  for (let m = BULLET.exec(part); m; m = BULLET.exec(part)) {
    const at = a + m.index + m[1].length
    if (!inMatch(at, ms)) marks.push({ at, after: a + m.index + m[0].length })
  }
  if (marks.length < 2) return null
  const out: { kind: 'p' | 'li'; range: Range }[] = []
  const lead = trimRange(text, [a, marks[0].at])
  if (lead[1] > lead[0]) out.push({ kind: 'p', range: lead })
  marks.forEach((m, i) => {
    const r = trimRange(text, [m.after, i + 1 < marks.length ? marks[i + 1].at : b])
    if (r[1] > r[0]) out.push({ kind: 'li', range: r })
  })
  return out
}

/** The description as blocks of plain-text pieces, highlights on their own pieces. */
export function formatDescription(text: string, matches: Match[] = []): Block[] {
  if (typeof text !== 'string') return []
  const ms = cleanMatches(text, matches)
  let [a, b] = trimRange(text, [0, text.length])
  // conservative: drop trailing boilerplate sentences that carry no highlight
  for (;;) {
    const ss = sentences(text, a, b)
    const last = ss[ss.length - 1]
    if (ss.length < 2 || !last) break
    const [x, y] = trimRange(text, last)
    if (!BOILERPLATE.test(text.slice(x, y)) || ms.some((m) => m.end > x && m.start < y)) break
    b = trimRange(text, [a, x])[1]
  }
  const blocks: { kind: 'p' | 'li'; range: Range }[] = paragraphs(text, a, b, ms)
    .flatMap((r) => listItems(text, r, ms) ?? [{ kind: 'p' as const, range: r }])
  return blocks.map(({ kind, range: [x, y] }) => {
    // shouting sentences inside this block
    const caps = sentences(text, x, y).map((r) => trimRange(text, r)).filter(([p, q]) => isShouting(text.slice(p, q)))
    const cuts = new Set<number>([x, y])
    for (const m of ms) if (m.start >= x && m.end <= y) { cuts.add(m.start); cuts.add(m.end) }
    for (const [p, q] of caps) { cuts.add(p); cuts.add(q) }
    const at = [...cuts].filter((i) => i >= x && i <= y).sort((p, q) => p - q)
    const pieces: Piece[] = []
    for (let i = 0; i + 1 < at.length; i++) {
      const [p, q] = [at[i], at[i + 1]]
      if (q <= p) continue
      let s = text.slice(p, q)
      const shout = caps.find(([c0, c1]) => p >= c0 && q <= c1)
      if (shout) s = toneDown(s, p === shout[0])
      s = s.replace(/\s+/g, ' ').replace(/([a-z]{2}[.!?])([A-Z][a-z])/g, '$1 $2')   // "area.The": a space the text lost
      const match = ms.find((m) => m.start === p && m.end === q)
      const last = pieces[pieces.length - 1]
      if (!match && last && !last.match) last.text += s
      else pieces.push(match ? { text: s, match } : { text: s })
    }
    return { kind, pieces }
  }).filter((blk) => blk.pieces.some((x) => x.text.trim()))
}
