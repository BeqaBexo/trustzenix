import { describe, expect, it } from 'vitest';

import { StageDef, currentStage, pipelineOf } from './pipeline';

const stage = (code: string, extra: Partial<StageDef> = {}): StageDef => ({
  code,
  icon: 'x',
  actor: 'guard',
  name: {},
  desc: {},
  active_on: [],
  blocked_by: [],
  optional: false,
  ...extra,
});
// The shape seeded in the database (content/data/home.json); the test owns its own copy.
const STAGES = [
  stage('request'),
  stage('agent'),
  stage('checks', { blocked_by: ['lot_closed'] }),
  stage('limits', { active_on: [120] }),
  stage('approval', { active_on: [110], blocked_by: ['rejected_by_user'], optional: true }),
  stage('pay', { active_on: [-1] }),
];

describe('trust pipeline (steps from the database, state from the latest Guard transaction)', () => {
  it('is idle without a purchase', () => {
    const p = pipelineOf(null, STAGES);
    expect(Object.values(p).every((s) => s === 'idle')).toBe(true);
    expect(currentStage(p, STAGES)).toBeNull();
  });

  it('paid within the limits: every step done, the optional approval skipped', () => {
    const p = pipelineOf({ status: 0, reason: null }, STAGES);
    expect(p).toEqual({
      request: 'done',
      agent: 'done',
      checks: 'done',
      limits: 'done',
      approval: 'skipped',
      pay: 'done',
    });
    expect(currentStage(p, STAGES)).toBe('pay');
  });

  it('a waiting status lights the step that owns it', () => {
    expect(pipelineOf({ status: 110, reason: null }, STAGES)['approval']).toBe('active');
    const waiting = pipelineOf({ status: 120, reason: null }, STAGES);
    expect([waiting['limits'], waiting['approval'], waiting['pay']]).toEqual(['active', 'idle', 'idle']);
  });

  it('313 turns the step named by its reason red; an unlisted reason stops at the last step', () => {
    const sold = pipelineOf({ status: 313, reason: 'lot_closed' }, STAGES);
    expect([sold['checks'], sold['limits'], sold['pay']]).toEqual(['blocked', 'idle', 'idle']);
    expect(pipelineOf({ status: 313, reason: 'rejected_by_user' }, STAGES)['approval']).toBe(
      'blocked',
    );
    const bank = pipelineOf({ status: 313, reason: 'payment_declined' }, STAGES);
    expect([bank['approval'], bank['pay']]).toEqual(['skipped', 'blocked']);
  });

  it('an unknown status lights nothing (fail closed)', () => {
    expect(
      Object.values(pipelineOf({ status: 999, reason: null }, STAGES)).every((s) => s === 'idle'),
    ).toBe(true);
  });
});
