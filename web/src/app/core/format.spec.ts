import { describe, expect, it } from 'vitest';

import { gel, minorToGel } from './format';

describe('money formatting (strings only, never floats)', () => {
  it('pads and groups GEL amounts', () => {
    expect(gel('340')).toBe('340.00');
    expect(gel('1500.5')).toBe('1,500.50');
    expect(gel(null)).toBe('—');
  });
  it('converts tetri exactly', () => {
    expect(minorToGel(31120)).toBe('311.20');
    expect(minorToGel(5)).toBe('0.05');
  });
});
