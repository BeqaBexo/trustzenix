import { Confirm } from './confirm';
import { statusTone } from './status';

describe('Confirm', () => {
  it('resolves true on confirm and false on cancel', async () => {
    const c = new Confirm();
    const yes = c.ask({ title: 't', body: 'b', confirm: 'ok' });
    c.close(true);
    expect(await yes).toBe(true);
    const no = c.ask({ title: 't', body: 'b', confirm: 'ok' });
    c.close(false);
    expect(await no).toBe(false);
    expect(c.current()).toBeNull();
  });

  it('a second request cancels the first (one dialog at a time)', async () => {
    const c = new Confirm();
    const first = c.ask({ title: '1', body: '', confirm: 'ok' });
    void c.ask({ title: '2', body: '', confirm: 'ok' });
    expect(await first).toBe(false);
    expect(c.current()?.title).toBe('2');
  });
});

describe('statusTone', () => {
  it('maps outcomes to one palette', () => {
    expect(statusTone('completed')).toContain('text-ok');
    expect(statusTone('blocked')).toContain('text-danger');
    expect(statusTone('running')).toContain('text-gold-dark');
  });
});
