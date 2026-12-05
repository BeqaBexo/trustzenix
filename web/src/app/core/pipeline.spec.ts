import { describe, expect, it } from 'vitest';

import { RunView } from './models';
import { currentStage, pipelineOf } from './pipeline';

const base: RunView = {
  run_id: 'run_1',
  status: 'running',
  blocked_reason: null,
  request: 'cups',
  lang: 'en',
  attack: null,
  question: null,
  unavailable_merchants: [],
  created_at: '2026-12-03T10:00:00Z',
  steps: [],
  comparison: [],
  cart: null,
  policy: null,
  approval: null,
  payment: null,
  budget: { spent: '0.00', cap: '900.00', remaining: '900.00', today_card: '0.00' },
};
const cart = { binding: { status: 'bound' } } as unknown as RunView['cart'];
const firewallStep = [{ t: '', kind: 'firewall', name: 'quarantine', merchant: null, result: '0' }];

describe('trust pipeline (pure mapping run → stages)', () => {
  it('a replayed token is stopped at the payment step', () => {
    const p = pipelineOf({ ...base, status: 'blocked', blocked_reason: 'policy:token', cart, policy: { decision: 'allow', checks: [], risk_score: 5 } });
    expect(p.hold).toBe('blocked');
  });

  it('is idle without a run', () => {
    const p = pipelineOf(null);
    expect(Object.values(p).every((s) => s === 'idle')).toBe(true);
    expect(currentStage(p)).toBeNull();
  });

  it('waits for the owner after the policy asks for approval', () => {
    const p = pipelineOf({
      ...base,
      status: 'awaiting_approval',
      steps: firewallStep,
      cart,
      policy: { decision: 'needs_approval', checks: [], risk_score: 20 },
    });
    expect([p.agent, p.checks]).toEqual(['done', 'done']);
    expect(p.approval).toBe('active');
    expect(p.hold).toBe('idle');
    expect(currentStage(p)).toBe('approval');
  });

  it('marks the safety step red and leaves everything after it untouched', () => {
    const p = pipelineOf({
      ...base,
      status: 'blocked',
      blocked_reason: 'policy:decision_binding',
      steps: firewallStep,
      cart,
      policy: { decision: 'deny', checks: [], risk_score: 90 },
    });
    expect(p.checks).toBe('blocked');
    expect([p.approval, p.hold, p.settle]).toEqual(['idle', 'idle', 'idle']);
    expect(currentStage(p)).toBe('checks');
  });

  it('skips approval under the threshold and finishes at settle', () => {
    const p = pipelineOf({
      ...base,
      status: 'completed',
      steps: firewallStep,
      cart,
      policy: { decision: 'allow', checks: [], risk_score: 5 },
      payment: { held: '8.50' } as RunView['payment'],
    });
    expect(p.approval).toBe('skipped');
    expect([p.hold, p.settle]).toEqual(['done', 'done']);
  });
});
