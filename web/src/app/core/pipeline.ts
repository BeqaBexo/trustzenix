/**
 * The trust pipeline every purchase walks through (ADR-0023 journal → ADR-0024 Guard). The steps, who acts at
 * each, which Guard status lights a step and which 313 reason stops at it are data from the database
 * (ADR-0026, table pipeline_stages); this file only maps the latest transaction onto them.
 */
import type { Bilingual } from './content';

export interface StageDef {
  code: string;
  icon: string;
  actor: string;
  name: Bilingual;
  desc: Bilingual;
  active_on: number[];
  blocked_by: string[];
  optional: boolean;
}

export type StageState = 'idle' | 'active' | 'done' | 'blocked' | 'skipped';
export type Pipeline = Record<string, StageState>;

/** What the pipeline needs of a Guard transaction. */
export interface PipelineTx {
  status: number;
  reason: string | null;
}

const PAID = 0; // Guard domain: the money moved (ADR-0024)
const CANCELLED = 313; // Guard domain: stopped, with a reason

/** Pure mapping from the latest transaction to step states; null = the idle, explanatory picture. */
export function pipelineOf(tx: PipelineTx | null, stages: readonly StageDef[]): Pipeline {
  const p: Pipeline = Object.fromEntries(stages.map((s) => [s.code, 'idle' as StageState]));
  if (!tx || !stages.length) return p;
  if (tx.status === PAID) {
    for (const s of stages) p[s.code] = s.optional ? 'skipped' : 'done';
    return p;
  }
  const blocked = tx.status === CANCELLED;
  const at = blocked
    ? (stages.find((s) => s.blocked_by.includes(tx.reason ?? '')) ?? stages[stages.length - 1])
    : stages.find((s) => s.active_on.includes(tx.status));
  if (!at) return p; // an unknown status lights nothing rather than guessing
  for (const s of stages) {
    if (s.code === at.code) {
      p[s.code] = blocked ? 'blocked' : 'active';
      break;
    }
    p[s.code] = s.optional ? 'skipped' : 'done';
  }
  return p;
}

/** The step the purchase is at now (for the mascot), or null when idle. */
export function currentStage(p: Pipeline, stages: readonly StageDef[]): string | null {
  const order = stages.map((s) => s.code);
  const pick = (state: StageState) => order.find((id) => p[id] === state);
  const last = [...order].reverse().find((id) => p[id] === 'done' || p[id] === 'skipped');
  return pick('blocked') ?? pick('active') ?? last ?? null;
}
