// An area's rank as fifths of the ranked pool (lib/grades.ts fifthOf): five square pips, as many filled as the fifth is
// high (top fifth all five), then the words. A rank has no good-to-bad colour: the pips use the teal ramp's darkest
// step. Below FIFTH_MIN_POOL ranked areas a fifth would not read true ("top fifth of 3"): nothing is drawn, and the
// caller's rank ("1 of 3") stands alone.
import '../styles/finder.css'
import { Fifth, FIFTH_MIN_POOL, FIFTH_WORDS } from '../lib/grades'
import { InfoTip } from './InfoTip'

const cap = (s: string) => s[0].toUpperCase() + s.slice(1)

/** `words`: the fifth in words beside the pips; "of N" goes in the tip and the read-out label, where the caller's
 *  heading does not already say it. `tip`: the popover on hover and tap. */
export function Fifths({ fifth, n, tip, words = true, size }: { fifth: Fifth; n: number; tip?: string; words?: boolean; size?: 'big' }): JSX.Element {
  if (n < FIFTH_MIN_POOL) return <></>
  const label = `${cap(FIFTH_WORDS[fifth])} of ${n}`
  const mark = <span className={`fifths ${size ?? ''}`} role="img" aria-label={label}>
    <span className="fifths-pips" aria-hidden="true">{[1, 2, 3, 4, 5].map((i) => <i key={i} className={i <= 6 - fifth ? 'on' : ''} />)}</span>
    {words && <span className="fifths-words" aria-hidden="true">{cap(FIFTH_WORDS[fifth])}</span>}
  </span>
  return tip ? <InfoTip tip={tip} label={label}>{mark}</InfoTip> : mark
}
