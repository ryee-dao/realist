// The visitor's goal and weights as React state, shared by Find areas and New listings through this browser's storage
// (lib/goal.ts readGoal / writeGoal): a choice made on one page opens on the other.
import { useEffect, useState } from 'react'
import { Factor, Goal, GOAL_KEY, Preset, presetFor, readGoal, sameWeights, startGoal, Weights, writeGoal } from './goal'

export interface GoalState extends Goal { choose: (id: string) => void; setWeight: (f: Factor, v: number) => void }

/** `presets`: the page's goal list (lib/goal.ts goalScope); `seed`: weights from a ?w= link, which open first and are saved. */
export function useGoal(presets: Preset[], seed: Weights | null = null): GoalState {
  const [g, setG] = useState<Goal>(() => {
    const s = startGoal(presets, seed, readGoal())
    if (seed) writeGoal(s)
    return s
  })
  // the page's list changed (incidents offered or not): a goal keeps its own weights for this list
  useEffect(() => {
    setG((x) => { const p = presets.find((q) => q.id === x.preset); return p && !sameWeights(p.w, x.w) ? { ...x, w: p.w } : x })
  }, [presets])
  // a choice made in another tab
  useEffect(() => {
    const on = (e: StorageEvent) => { if (e.key === GOAL_KEY) { const s = readGoal(); if (s) setG(startGoal(presets, null, s)) } }
    window.addEventListener('storage', on)
    return () => window.removeEventListener('storage', on)
  }, [presets])
  const save = (n: Goal) => { setG(n); writeGoal(n) }
  return {
    ...g,
    choose: (id) => { const p = presets.find((x) => x.id === id); if (p) save({ preset: p.id, w: p.w }) },
    setWeight: (f, v) => { const w = { ...g.w, [f]: v }; save({ preset: presetFor(w, presets), w }) },
  }
}
