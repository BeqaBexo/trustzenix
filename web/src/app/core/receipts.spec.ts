import { filterFrom, statementCsv } from './receipts';
import { ReceiptStatement } from './models';

describe('receipt helpers', () => {
  it('drops malformed filter params', () => {
    expect(filterFrom({ kind: 'payment', from: '2026-12-01', seller: "x' or 1=1", card: '•••• 4417', to: 'yesterday' })).toEqual({
      kind: 'payment',
      from: '2026-12-01',
      card: '•••• 4417',
    });
  });

  it('neutralises spreadsheet formulas and quotes separators in CSV', () => {
    const st = { items: [{ number: 'TZ-1', amount: '1.00' }] } as unknown as ReceiptStatement;
    const csv = statementCsv(st, ['n', 'v'], () => ['=HYPERLINK("x")', 'a,b']);
    expect(csv.startsWith('\uFEFFn,v\r\n')).toBe(true);
    expect(csv).toContain(`"'=HYPERLINK(""x"")","a,b"`);
  });
});
