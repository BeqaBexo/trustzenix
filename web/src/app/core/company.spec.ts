import { TestBed } from '@angular/core/testing';

import { AuthState, Me } from './auth';
import { CompanyState } from './company';

const me = (slug: string): Me => ({
  authenticated: true,
  stage: 'full',
  demo_mode: true,
  payment_provider: 'mock',
  user: {
    email: 'n@x.example',
    first_name: 'N',
    last_name: 'B',
    lang: 'ka',
    is_demo: false,
    has_password: true,
    totp: true,
    password_changed_at: null,
    company: { slug, name: slug, name_ka: slug, kind: 'company', verified: true, is_demo: false, expires_at: null, current: true },
    companies: [],
  },
});

describe('CompanyState.link', () => {
  it('puts every app path inside the company of the URL', () => {
    const company = TestBed.inject(CompanyState);
    company.slug.set('kalaki-1a2b');
    expect(company.link('/purchase')).toEqual(['/c', 'kalaki-1a2b', 'purchase']);
    expect(company.link(['/receipts', 'R-7'])).toEqual(['/c', 'kalaki-1a2b', 'receipts', 'R-7']);
    expect(company.link('/receipts/statement')).toEqual(['/c', 'kalaki-1a2b', 'receipts', 'statement']);
    expect(company.link('/')).toEqual(['/c', 'kalaki-1a2b']);
  });

  it('falls back to the last company used when no URL company is set yet', () => {
    TestBed.inject(AuthState).set(me('sadarbazo'));
    expect(TestBed.inject(CompanyState).link('/mandate')).toEqual(['/c', 'sadarbazo', 'mandate']);
  });
});
