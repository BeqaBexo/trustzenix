import { RunStatus } from './models';

/** Chip colours for a run status: one place, so every list reads the same. */
export function statusTone(s: RunStatus | string | undefined): string {
  if (s === 'completed' || s === 'paid_hold') return 'bg-ok-soft text-ok';
  if (s === 'blocked' || s === 'payment_failed') return 'bg-danger-soft text-danger';
  if (s === 'cancelled') return 'bg-paper text-muted';
  return 'bg-gold-soft text-gold-dark';
}

/** A run that will not change any more (polling slows down). */
export const SETTLED = new Set(['completed', 'blocked', 'cancelled', 'payment_failed', 'awaiting_owner']);
