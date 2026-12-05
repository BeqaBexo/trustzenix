import { ReceiptFilter, ReceiptKind, ReceiptStatement, ReceiptSummary } from './models';

export const RECEIPT_KINDS: readonly ReceiptKind[] = ['payment', 'refund', 'verification'];
const ISO_DAY = /^\d{4}-\d{2}-\d{2}$/;

/** Receipt filters from untrusted query params: anything malformed is dropped, never sent on. */
export function filterFrom(q: Record<string, string | undefined>): ReceiptFilter {
  const f: ReceiptFilter = {};
  if (q['kind'] && (RECEIPT_KINDS as readonly string[]).includes(q['kind'])) f.kind = q['kind'] as ReceiptKind;
  if (q['from'] && ISO_DAY.test(q['from'])) f.from = q['from'];
  if (q['to'] && ISO_DAY.test(q['to'])) f.to = q['to'];
  if (q['seller'] && /^[a-z0-9_]{1,64}$/.test(q['seller'])) f.seller = q['seller'];
  if (q['card'] && /^[•*0-9 ]{4,24}$/.test(q['card'])) f.card = q['card'];
  return f;
}

export function signed(item: Pick<ReceiptSummary, 'sign' | 'amount'>): string {
  return (item.sign > 0 ? '+' : item.sign < 0 ? '−' : '') + item.amount;
}

/**
 * Statement as CSV for accounting (UTF-8 with BOM so Excel reads Georgian). Cells that a spreadsheet would run
 * as a formula (= + - @ tab CR; plain numbers excepted) are prefixed with an apostrophe: CSV injection guard (OWASP).
 */
export function statementCsv(st: ReceiptStatement, head: string[], row: (i: ReceiptStatement['items'][number]) => string[]): string {
  const cell = (v: string) => {
    const plainNumber = /^[-+]?\d+(\.\d+)?$/.test(v);
    const safe = !plainNumber && /^[=+\-@\t\r]/.test(v) ? `'${v}` : v;
    return /[",;\n]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe;
  };
  const lines = [head, ...st.items.map(row)].map((r) => r.map(cell).join(','));
  return '\uFEFF' + lines.join('\r\n') + '\r\n';
}

export function saveFile(name: string, text: string, type = 'text/csv;charset=utf-8'): void {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = Object.assign(document.createElement('a'), { href: url, download: name, rel: 'noopener' });
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Print the page as a PDF; the document title becomes the browser's default PDF file name. */
export function printAs(fileTitle: string): void {
  const previous = document.title;
  document.title = fileTitle;
  window.addEventListener('afterprint', () => (document.title = previous), { once: true });
  window.print();
}
