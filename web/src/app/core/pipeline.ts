import { RunView } from './models';

/** The trust pipeline every purchase walks through (spec §1, §10): who decides at each step (the payment rail is dynamic: TBC, Solana…), and where it is now. */
export const STAGES = [
  { id: 'mandate', icon: 'rules', actor: 'human' },
  { id: 'agent', icon: 'bot', actor: 'ai' },
  { id: 'checks', icon: 'shield', actor: 'guard' }, // firewall + Decision Binding + 8 policy checks
  { id: 'approval', icon: 'user', actor: 'human' },
  { id: 'hold', icon: 'card', actor: 'rail' },
  { id: 'settle', icon: 'truck', actor: 'rail' }, // delivery confirmed → pay only for what arrived
] as const;

export type StageId = (typeof STAGES)[number]['id'];
export type StageState = 'idle' | 'active' | 'done' | 'blocked' | 'skipped';
export type Pipeline = Record<StageId, StageState>;

/** Which stage stopped the run, from `blocked_reason` ("policy:<layer>") or the run status. */
function blockedStage(r: RunView): StageId | null {
  const reason = r.blocked_reason ?? '';
  if (reason.startsWith('policy:')) {
    const layer = reason.slice(7);
    return layer === 'token' ? 'hold' : 'checks'; // quarantine, Decision Binding and the 8 checks are one step
  }
  if (r.status === 'payment_failed') return 'hold';
  if (reason === 'rejected_by_owner' || reason === 'approval_expired' || reason === 'approval_bruteforce') return 'approval';
  if (r.status === 'blocked') return 'agent'; // LLM unavailable, step limit, no proposal: stopped before a cart
  return null;
}

/** Pure mapping from a run to stage states. Stages after a block stay idle: nothing downstream happened. */
export function pipelineOf(r: RunView | null): Pipeline {
  const p = Object.fromEntries(STAGES.map((s) => [s.id, 'idle'])) as Pipeline;
  if (!r) return p;
  const stopAt = blockedStage(r);
  const held = r.payment !== null && /[1-9]/.test(r.payment.held); // money stays a string, never a float
  const decide: Record<StageId, () => StageState> = {
    mandate: () => 'done',
    agent: () => (r.cart || r.comparison.length ? 'done' : 'active'),
    checks: () => (r.policy ? 'done' : r.cart || r.steps.some((s) => s.kind === 'firewall') ? 'active' : 'idle'),
    approval: () => {
      if (!r.policy) return 'idle';
      if (r.policy.decision === 'allow') return 'skipped';
      if (r.approval?.status === 'approved') return 'done';
      return r.status === 'awaiting_approval' ? 'active' : 'idle';
    },
    hold: () => (held || r.status === 'paid_hold' || r.status === 'completed' ? 'done' : r.status === 'paying' || r.status === 'pending_bank' ? 'active' : 'idle'),
    settle: () => (r.status === 'completed' ? 'done' : r.status === 'paid_hold' ? 'active' : 'idle'),
  };
  let stopped = false;
  for (const { id } of STAGES) {
    if (stopped) break;
    if (id === stopAt) {
      p[id] = 'blocked';
      stopped = true;
    } else {
      p[id] = decide[id]();
    }
  }
  if (r.status === 'awaiting_owner') p.agent = 'active';
  return p;
}

/** The stage the run is at now (for the mascot), or null when idle. */
export function currentStage(p: Pipeline): StageId | null {
  const order = STAGES.map((s) => s.id);
  const pick = (state: StageState) => order.find((id) => p[id] === state);
  const last = [...order].reverse().find((id) => p[id] === 'done' || p[id] === 'skipped');
  return pick('blocked') ?? pick('active') ?? last ?? null;
}
