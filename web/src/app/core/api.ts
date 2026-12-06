import { HttpClient, HttpErrorResponse, HttpHeaders } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { Observable, catchError, throwError } from 'rxjs';

import { Me, MeCompany, Organization } from './auth';
import { IndustryView,
  Account,
  DeviceSession,
  TotpSetup,
  ApprovalCard,
  AssistantAnswer,
  Overview,
  PeriodStats,
  ReceiptFilter,
  ReceiptList,
  ReceiptStatement,
  ReceiptView,
  StatsPeriod,
  AttackResult,
  AttackScenario,
  AuditItem,
  AuditVerify,
  Budget,
  DiffNote,
  MandateSummary,
  MandateTerms,
  ImportPreview,
  ImportRequest,
  MerchantList,
  NotificationSettings,
  PaymentView,
  Problem,
  Receipt,
  RunListItem,
  RunView,
  BuiltTx,
  ChainProof,
  PaymentSettings,
  SolanaHealth,
  SolanaMethod,
  RepeatOrder,
  CibaState,
  CompanyChoices,
  CompanyForm,
  OnboardingPath,
  OnboardingState,
  SignInStep,
} from './models';

export const API = '/api';

export function toProblem(err: unknown): Problem {
  if (err instanceof HttpErrorResponse && err.error && typeof err.error === 'object' && 'code' in err.error) {
    return err.error as Problem;
  }
  const status = err instanceof HttpErrorResponse ? err.status : 0;
  return { status, code: status === 0 ? 'network' : 'internal_error', detail: String((err as Error)?.message ?? err) };
}

const idem = (): HttpHeaders => new HttpHeaders({ 'Idempotency-Key': crypto.randomUUID() });

@Injectable({ providedIn: 'root' })
export class Api {
  private readonly http = inject(HttpClient);

  private get<T>(path: string): Observable<T> {
    return this.http.get<T>(API + path).pipe(catchError((e) => throwError(() => toProblem(e))));
  }

  private post<T>(path: string, body: unknown = {}, headers?: HttpHeaders): Observable<T> {
    return this.http.post<T>(API + path, body, { headers }).pipe(catchError((e) => throwError(() => toProblem(e))));
  }

  me() {
    return this.get<Me>('/auth/me');
  }
  login(email: string, password: string) {
    return this.post<SignInStep>('/auth/login', { email, password });
  }
  loginMfa(code: string) {
    return this.post<SignInStep & { recovery_used?: boolean }>('/auth/login/mfa', { code });
  }
  demoLogin(access_code: string, lang: string) {
    return this.post<SignInStep>('/auth/demo', { access_code, lang });
  }
  signup(body: { email: string; password: string; website: string; lang: string }) {
    return this.post<SignInStep>('/auth/signup', body);
  }
  signupVerify(email: string, code: string) {
    return this.post<SignInStep>('/auth/signup/verify', { email, code });
  }
  signupResend(email: string) {
    return this.post<{ ok: boolean }>('/auth/signup/resend', { email });
  }
  companies() {
    return this.get<{ companies: MeCompany[]; choices: CompanyChoices }>('/companies');
  }
  industry() {
    return this.get<IndustryView>('/industry');
  }
  saveIndustrySettings(changes: Record<string, unknown>) {
    return this.http
      .put<IndustryView>(API + '/industry/settings', { changes })
      .pipe(catchError((e) => throwError(() => toProblem(e))));
  }
  organization(slug: string) {
    return this.get<{ company: Organization }>(`/companies/${encodeURIComponent(slug)}`);
  }
  switchCompany(slug: string) {
    return this.post<{ ok: boolean; company: MeCompany }>('/companies/switch', { slug });
  }
  addCompany(body: CompanyForm) {
    return this.post<{ ok: boolean; company: MeCompany }>('/companies', body);
  }
  onboarding() {
    return this.get<OnboardingState>('/onboarding');
  }
  onboardingSave<T = { ok: boolean; step: number }>(path: OnboardingPath, body: unknown = {}) {
    return this.post<T>(`/onboarding/${path}`, body);
  }
  stepUp(body: { code?: string; password?: string }) {
    return this.post<{ ok: boolean }>('/auth/step-up', body);
  }
  totpBegin() {
    return this.post<TotpSetup>('/auth/totp/begin');
  }
  totpConfirm(code: string) {
    return this.post<{ recovery_codes: string[] }>('/auth/totp/confirm', { code });
  }
  totpDisable() {
    return this.post<{ ok: boolean }>('/auth/totp/disable');
  }
  newRecoveryCodes() {
    return this.post<{ recovery_codes: string[] }>('/auth/recovery-codes');
  }
  changePassword(password: string) {
    return this.post<{ ok: boolean; sessions_revoked: number }>('/auth/password', { password });
  }
  forgotPassword(email: string) {
    return this.post<{ ok: boolean }>('/auth/password/forgot', { email });
  }
  resetPassword(token: string, password: string) {
    return this.post<{ ok: boolean }>('/auth/password/reset', { token, password });
  }
  sessions() {
    return this.get<{ sessions: DeviceSession[] }>('/auth/sessions');
  }
  revokeSession(id: string) {
    return this.post<{ ok: boolean }>(`/auth/sessions/${encodeURIComponent(id)}/revoke`);
  }
  revokeOtherSessions() {
    return this.post<{ ok: boolean; revoked: number }>('/auth/sessions/revoke-others');
  }
  logout() {
    return this.post<{ ok: boolean }>('/auth/logout');
  }
  account() {
    return this.get<Account>('/account');
  }
  documents(f: ReceiptFilter = {}) {
    return this.get<ReceiptList>(`/documents?${query(f)}`);
  }
  statement(f: ReceiptFilter, full: boolean) {
    return this.get<ReceiptStatement>(`/documents/statement?${query({ ...f, full: full ? 'true' : undefined })}`);
  }
  document(number: string) {
    return this.get<ReceiptView>(`/documents/${encodeURIComponent(number)}`);
  }
  overview() {
    return this.get<Overview>('/overview');
  }
  stats(period: StatsPeriod, from?: string, to?: string) {
    const q = new URLSearchParams({ period, ...(from && to ? { from, to } : {}) });
    return this.get<PeriodStats & { from: string; to: string }>(`/overview/stats?${q}`);
  }
  ask(question: string, lang: string) {
    return this.post<AssistantAnswer>('/assistant/ask', { question, lang });
  }

  activeMandate() {
    return this.get<{ mandate: MandateSummary | null; budget: Budget }>('/mandates/active');
  }
  parseMandate(text: string, lang: string) {
    return this.post<{ terms: MandateTerms; diff: DiffNote[] }>('/mandates/parse', { text, lang });
  }
  createMandate(terms: MandateTerms) {
    return this.post<{ mandate: MandateSummary; approval_url: string | null }>('/mandates', { terms });
  }
  refreshBinding(pk: number) {
    return this.post<{ mandate: MandateSummary }>(`/mandates/${pk}/binding/refresh`);
  }
  revokeMandate(pk: number, reason: string) {
    return this.post<{ mandate: MandateSummary }>(`/mandates/${pk}/revoke`, { reason });
  }

  startRun(request: string, lang: string) {
    return this.post<{ run_id: string }>('/runs', { request, lang });
  }
  run(id: string) {
    return this.get<RunView>(`/runs/${id}`);
  }
  runs(limit = 20) {
    return this.get<{ runs: RunListItem[] }>(`/runs?limit=${limit}`);
  }

  approve(id: string, otp: string | null = null) {
    return this.post<{ status: string; payment: { status: string } }>(`/approvals/${id}/approve`, otp ? { otp } : {}, idem());
  }
  /** SMS link (§13.3): opens the card only, never approves. */
  openLink(code: string) {
    return this.get<{ approval_id: string; next: string }>(`/a/${encodeURIComponent(code)}`);
  }
  reject(id: string, reason: string) {
    return this.post<{ status: string }>(`/approvals/${id}/reject`, { reason });
  }
  approval(id: string) {
    return this.get<ApprovalCard>(`/approvals/${id}`);
  }

  payment(id: string) {
    return this.get<PaymentView & { run_id: string; lines: { sku: string; title: string; qty: number; unit_price: string }[] }>(
      `/payments/${id}`,
    );
  }
  simulateDelivery(id: string, mode: 'full' | 'partial' | 'none') {
    return this.post<{ delivered_lines: { sku: string; qty: number }[] }>(`/payments/${id}/simulate-delivery`, { mode });
  }
  confirmDelivery(id: string, delivered: { sku: string; qty: number }[], evidence: string) {
    return this.post<{ verdict: string; captured_minor: number; returned_minor: number }>(
      `/payments/${id}/delivery`,
      { delivered, evidence: evidence || null },
      idem(),
    );
  }
  refund(id: string, amount: string, reason: string) {
    return this.post<{ refund_id: string; status: string }>(`/payments/${id}/refund`, { amount, reason }, idem());
  }

  audit(limit = 30, runId?: string) {
    return this.get<{ items: AuditItem[] }>(`/audit?limit=${limit}${runId ? `&run_id=${runId}` : ''}`);
  }
  verifyAudit() {
    return this.get<AuditVerify>('/audit/verify');
  }
  receipt(runId: string) {
    return this.get<Receipt>(`/receipts/${runId}`);
  }

  attacks() {
    return this.get<{ scenarios: AttackScenario[] }>('/attacks');
  }
  runAttack(scenario: string, lang: string) {
    return this.post<AttackResult>(`/attacks/${scenario}/run?lang=${lang}`);
  }

  killSwitch() {
    return this.get<{ engaged: boolean; reason: string | null }>('/kill-switch');
  }
  setKillSwitch(engaged: boolean, reason: string) {
    return this.post<{ engaged: boolean; effects: { holds_cancelled?: number; tokens_revoked?: number; agent_purchases_stopped?: number } }>(
      '/kill-switch',
      { engaged, reason },
    );
  }

  merchants() {
    return this.get<MerchantList>('/merchants');
  }

  // ── US-17 approval in the bank app (TBC ID CIBA) ──
  sendToBankApp(approvalId: string) {
    return this.post<CibaState>(`/approvals/${approvalId}/ciba`);
  }
  bankAppStatus(approvalId: string) {
    return this.get<CibaState>(`/approvals/${approvalId}/ciba`);
  }

  // ── US-16 repeat orders (Human-Not-Present) ──
  repeatOrders() {
    return this.get<{ orders: RepeatOrder[] }>('/repeat-orders');
  }
  createRepeatOrder(body: { request: string; lang: string; weekdays: number[]; at_time: string; max_total: string }) {
    return this.post<RepeatOrder>('/repeat-orders', body);
  }
  setRepeatActive(id: string, active: boolean) {
    return this.post<RepeatOrder>(`/repeat-orders/${id}/active`, { active });
  }
  deleteRepeatOrder(id: string) {
    return this.http.delete<{ deleted: string }>(`${API}/repeat-orders/${id}`).pipe(catchError((e) => throwError(() => toProblem(e))));
  }
  runRepeatNow(id: string) {
    return this.post<{ run_id: string }>(`/repeat-orders/${id}/run`);
  }

  // ── changing the card, binding a Flitt card (ADR-0031) ──
  changeCard() {
    return this.post<{ approval_url: string }>('/mandates/card/change');
  }
  bindFlittCard() {
    return this.post<{ approval_url: string }>('/mandates/card/flitt');
  }
  refreshFlittCard() {
    return this.post<{ state: 'bound' | 'failed' | 'pending' | 'none' }>('/mandates/card/flitt/refresh');
  }
  // ── payment methods & the Solana rail (ADR-0016) ──
  paymentSettings() {
    return this.get<PaymentSettings>('/settings/payments');
  }
  setPreferredRail(rail: 'tbc' | 'solana') {
    return this.post<{ preferred_rail: string }>('/settings/payments/preferred', { rail });
  }
  linkManagedWallet() {
    return this.post<SolanaMethod>('/wallet/solana/managed', {}, idem());
  }
  removeMethod(id: string) {
    return this.http.delete<{ status: string }>(`${API}/wallet/solana/methods/${id}`).pipe(catchError((e) => throwError(() => toProblem(e))));
  }
  walletChallenge(address: string) {
    return this.post<{ challenge_id: string; message: string }>('/wallet/solana/challenge', { address });
  }
  walletVerify(challenge_id: string, signature: string) {
    return this.post<SolanaMethod>('/wallet/solana/verify', { challenge_id, signature });
  }
  buildDelegateTx(kind: 'approve' | 'revoke', method_id: string) {
    return this.post<BuiltTx>(`/wallet/solana/${kind}/build`, { method_id });
  }
  submitDelegateTx(kind: 'approve' | 'revoke', method_id: string, challenge_id: string, transaction: string) {
    return this.post<SolanaMethod>(`/wallet/solana/${kind}/submit`, { method_id, challenge_id, transaction }, idem());
  }
  walletFaucet() {
    return this.post<{ usdc: string; signature: string }>('/wallet/solana/faucet', {}, idem());
  }
  solanaHealth() {
    return this.get<SolanaHealth>('/admin/solana/health');
  }
  setSolanaHalt(halted: boolean) {
    return this.post<{ halted: boolean }>('/admin/solana/halt', { halted });
  }
  paymentChain(paymentId: string) {
    return this.get<ChainProof>(`/payments/${paymentId}/chain`);
  }
  importMerchant(body: ImportRequest) {
    return this.post<ImportPreview>('/merchants/import', body);
  }
  notifications() {
    return this.get<NotificationSettings>('/settings/notifications');
  }
  saveNotifications(events: Record<string, string[]>, quiet_hours: Record<string, string>) {
    return this.http
      .put<NotificationSettings>(API + '/settings/notifications', { events, quiet_hours })
      .pipe(catchError((e) => throwError(() => toProblem(e))));
  }
  sendPhoneCode(phone: string) {
    return this.post<{ sent: boolean; to: string }>('/settings/notifications/phone', { phone });
  }
  verifyPhone(code: string) {
    return this.post<{ verified: boolean }>('/settings/notifications/verify', { code });
  }
  resetDemo() {
    return this.post<{ status: string }>('/demo/reset');
  }
}

/** Query string from defined values only (URLSearchParams encodes them). */
function query(params: object): string {
  return new URLSearchParams(Object.entries(params).filter((e): e is [string, string] => typeof e[1] === 'string' && e[1] !== '')).toString();
}
