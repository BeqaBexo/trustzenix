/** API types (control_plane/api). Money is always a decimal string — never a JS number. */

export type Money = string;
export type RunStatus =
  | 'running'
  | 'awaiting_owner'
  | 'awaiting_approval'
  | 'paying'
  | 'paid_hold'
  | 'pending_bank'
  | 'completed'
  | 'blocked'
  | 'cancelled'
  | 'payment_failed';

export interface Names {
  ka: string;
  en: string;
}

export interface Budget {
  spent: Money;
  cap: Money;
  remaining: Money;
  today_card: Money;
}

export interface Limits {
  currency: 'GEL';
  monthly_cap: Money;
  per_order_cap: Money;
  approval_threshold: Money;
  bank_tx_cap: Money;
  bank_daily_cap: Money;
}

export interface MandateTerms {
  source_text: string;
  limits: Limits;
  allowed_categories: string[];
  allowed_merchants: string[];
  constraints: { max_delivery_days: number; min_quality_score: number; no_night_purchases: boolean };
  weights: { price: number; delivery: number; quality: number; trust: number };
  mode: string;
  valid_from: string;
  valid_until: string;
  rails?: { allowed: ('tbc' | 'solana')[]; budget_usdc: Money } | null;
}

export interface MandateSummary {
  pk: number;
  id: string;
  version: number;
  status: string;
  card_mask: string | null;
  body_hash: string;
  key_id: string;
  terms: MandateTerms;
  principal: { business: string; person: string; role: string };
  activated_at: string | null;
}

export interface DiffNote {
  field: string;
  code: string;
  values?: string[];
}

export interface Step {
  t: string;
  kind: string;
  name: string;
  merchant: string | null;
  result: string;
}

export interface ComparisonRow {
  index: number;
  merchants: Names[];
  total: Money;
  delivery_days: number;
  score: number;
  eligible: boolean;
  chosen: boolean;
  risk_flags: string[];
}

export interface CartLine {
  sku: string;
  title: string;
  category: string;
  qty: number;
  unit_price: Money;
  quality: number;
  delivery_days: number;
}

export interface Binding {
  status: 'bound' | 'drift' | 'violated';
  recomputed_score: number;
  agent_score: number;
  rank: number;
  best_index: number | null;
  best_score: number;
  gap: number;
  reasons: string[];
}

export interface CheckResult {
  id: string;
  status: 'pass' | 'needs_approval' | 'fail';
  code: string;
  detail: string;
  params: Record<string, string | number>;
}

export interface ApprovalCard {
  id: string;
  status: 'pending' | 'approved' | 'rejected' | 'expired';
  expires_at: string;
  run_id: string;
  merchant: { id: string; name_ka: string; name_en: string };
  lines: CartLine[];
  total: Money;
  why_approval: CheckResult[];
  rationale: string;
  agent_score: number;
  binding: Binding;
  risk_score: number | null;
  budget_after: Money;
  budget_before: Money;
  otp_required: boolean;
  ciba?: CibaState | null;
  fx: FxTerms | null;
  rail?: RailChip;
}

/** How the cart is paid — chosen by code, signed into the cart (spec-solana §2.4). */
export type RailChip =
  | { kind: 'tbc'; card_mask: string | null }
  | { kind: 'solana'; cluster: string; asset: 'USDC'; amount: Money; to: string };

export interface SolanaMethod {
  id: string;
  rail: 'solana';
  mode: 'managed' | 'delegate';
  display: string;
  address: string;
  status: 'pending' | 'active' | 'revoked';
  delegated_usdc: Money | null;
  explorer: string | null;
  created_at: string;
  last_used_at: string | null;
}

export interface PaymentSettings {
  preferred_rail: 'tbc' | 'solana';
  card: { mask: string | null; bound: boolean } | null;
  flitt: { mask: string | null; bound: boolean; simulated: boolean; can_bind: boolean } | null;
  mandate_rails: string[];
  budget_usdc: Money | null;
  spent_usdc: Money;
  solana: {
    cluster: string;
    simulated: boolean;
    halted: boolean;
    halt_reason: string | null;
    balance_usdc: Money | null;
    methods: SolanaMethod[];
  } | null;
}

export interface SolanaHealth {
  ok: boolean;
  escrow_base: number;
  open_holds_base: number;
  cluster: string;
  fee_payer: string;
  escrow: string;
  fee_payer_sol: string;
  fee_payer_low: boolean;
  checked_at: string;
  halted: boolean;
  halt_reason: string | null;
}

export interface ChainTx {
  kind: 'hold' | 'settle' | 'refund' | 'approve' | 'revoke';
  status: string;
  signature: string;
  slot: number | null;
  amount_usdc: Money;
  refund_usdc: Money;
  explorer: string | null;
  at?: string;
}

export interface ChainProof {
  rail: 'tbc' | 'solana';
  cluster?: string;
  simulated?: boolean;
  amount_usdc?: Money;
  to?: string;
  custodial_escrow?: boolean;
  transactions: ChainTx[];
}

export interface BuiltTx {
  challenge_id: string;
  transaction: string;
  message_sha256: string;
  budget_usdc: Money;
}

/** The signed NBG conversion of a foreign-currency quote (ADR-0014). */
export interface FxTerms {
  currency: string;
  total_original: Money;
  rate: string;
  quantity: number;
  rate_date: string;
  source: string;
}

export interface PaymentView {
  id: string;
  status: string;
  provider: string;
  held: Money;
  captured: Money;
  returned: Money;
  order_id: string | null;
  hold_deadline: string | null;
  statement_extra: string | null;
}

export interface RunView {
  run_id: string;
  status: RunStatus;
  blocked_reason: string | null;
  request: string;
  lang: string;
  attack: string | null;
  mode?: 'hp' | 'hnp';
  question: string | null;
  unavailable_merchants: string[];
  created_at: string;
  steps: Step[];
  comparison: ComparisonRow[];
  cart: {
    id: string;
    merchant_id: string;
    merchant: Names | null;
    total: Money;
    lines: CartLine[];
    rationale: string;
    agent_score: number;
    binding: Binding;
    delivery_days: number;
    cart_hash: string;
  } | null;
  policy: { decision: 'allow' | 'needs_approval' | 'deny'; checks: CheckResult[]; risk_score: number } | null;
  approval: ApprovalCard | null;
  payment: PaymentView | null;
  budget: Budget;
}

export interface RunListItem {
  run_id: string;
  status: RunStatus;
  request: string;
  attack: string | null;
  mode?: 'hp' | 'hnp';
  created_at: string;
  blocked_reason: string | null;
}

export interface AuditItem {
  seq: number;
  t: string;
  actor: string;
  event: string;
  run_id: string | null;
  payload: Record<string, unknown>;
  hash: string;
}

export interface AuditVerify {
  valid: boolean;
  length: number;
  broken_at: number | null;
}

export interface AttackResult {
  scenario: string;
  id: string;
  run_id: string;
  blocked: boolean;
  blocked_by: string | null;
  expected_layer: string;
  detail: Record<string, unknown> | null;
  audit_seq: number | null;
  captured_amount: number;
  run_status: string | null;
}

export interface AttackScenario {
  scenario: string;
  expected: string;
  id: string;
  last: AttackResult | null;
}

export interface Receipt {
  run_id: string;
  status: RunStatus;
  request: string;
  mandate: { id: string; version: number; source_text: string; body_hash: string; card: string | null } | null;
  intent: { id: string; hash: string; parent_hash: string } | null;
  cart: {
    id: string;
    merchant_id: string;
    lines: CartLine[];
    total: Money;
    cart_hash: string;
    rationale: string;
    agent_score: number;
    binding: Binding;
    weights: { price: number; delivery: number; quality: number; trust: number } | null;
  } | null;
  policy: { decision: string; checks: CheckResult[]; risk_score: number } | null;
  approval: { status: string; channel: string; signed_hash: string | null; decided_at: string | null } | null;
  payment: {
    rail?: 'tbc' | 'solana';
    solana?: {
      asset: 'USDC';
      cluster: string | null;
      custodial_escrow: boolean;
      held_usdc: Money;
      merchant_wallet: string | null;
      buyer_wallet: string | null;
      transactions: ChainTx[];
    } | null;
    id: string;
    status: string;
    provider: string;
    held: Money;
    captured: Money;
    returned: Money;
    statement_extra: string | null;
    order_id: string | null;
  } | null;
  delivery: { verdict: string; delivered: { sku: string; qty: number }[]; expected: { sku: string; qty: number }[] } | null;
  audit: { run_events: number; chain: AuditVerify };
}

export interface Problem {
  status: number;
  code: string;
  detail: string;
}

export interface NotificationSettings {
  phone: string | null;
  phone_verified: boolean;
  quiet_hours: { from?: string; to?: string; tz?: string };
  events: Record<string, string[]>;
  plan: { id: string; limits: Record<string, unknown> } | null;
  sms_enabled: boolean;
  telegram: { configured: boolean; chat: string | null };
}

export interface Account {
  business: { name_ka: string; name_en: string; person: string; role: string };
  /** The person signed in (null for an operator token); a demo visitor has no real name or e-mail. */
  user: {
    name: string | null;
    first_name: string | null;
    last_name: string | null;
    lang: string;
    since: string;
    email: string | null;
    job_title: string | null;
    demo: boolean;
  } | null;
  plan: { id: string; name: string; limits: Record<string, number | string[] | boolean | null> } | null;
  card: { mask: string; provider: string; bound_until: string; mandate_id: string; mandate_version: number } | null;
  session: { access_code_required: boolean };
}

/** ZenixBot (ADR-0009): read-only answers with their sources. */
export interface AssistantSource {
  id: string;
  source: string;
  route: string;
}
export interface AssistantAnswer {
  answer: string;
  sources: AssistantSource[];
  mode: 'knowledge' | 'ai';
}

/** Home read model (ADR-0010). */
export interface Overview {
  budget: Budget;
  agent_stopped: boolean;
  latest_run: RunView | null;
  alerts: HomeAlert[];
  pending_approvals: { approval_id: string; run_id: string; expires_at: string }[];
  month: PeriodStats;
  recent: RunListItem[];
}

export interface PeriodStats {
  purchases: number;
  completed: number;
  blocked: number;
  attacks_stopped: number;
}
export type StatsPeriod = 'month' | 'year' | 'range';

/** Ranked by the server (1 = act now, 2 = soon); `route` is the screen that resolves it. */
export interface HomeAlert {
  kind: 'agent_stopped' | 'approval' | 'payment_failed' | 'security_block' | 'delivery' | 'no_mandate' | 'mandate_expiring' | 'budget_low';
  severity: 1 | 2;
  count: number;
  route: string;
  at: string | null;
  days: number | null;
}

/** Receipt documents (ADR-0011). */
export type ReceiptKind = 'payment' | 'refund' | 'verification';
export interface ReceiptSummary {
  number: string;
  kind: ReceiptKind;
  amount: Money;
  sign: -1 | 0 | 1;
  operation_at: string;
  run_id: string | null;
  seller: { id: string | null; ka: string | null; en: string | null } | null;
  categories: string[];
}
export interface ReceiptTotals {
  count: number;
  charged: Money;
  refunded: Money;
  net: Money;
  currency: 'GEL';
}
export interface ReceiptFacets {
  sellers: { id: string; ka: string | null; en: string | null }[];
  cards: string[];
}
export interface ReceiptList {
  items: ReceiptSummary[];
  totals: ReceiptTotals;
  facets: ReceiptFacets;
}
/** The receipt filters; also the query string of the list and the statement (shareable, Back works). */
export interface ReceiptFilter {
  kind?: ReceiptKind;
  from?: string;
  to?: string;
  seller?: string;
  card?: string;
}
export interface ReceiptStatement {
  generated_at: string;
  period: { from: string | null; to: string | null };
  filters: { kind: ReceiptKind | null; seller: string | null; card: string | null };
  payer: { name_ka: string | null; name_en: string | null; representative: string | null };
  items: (ReceiptSummary & { hash: string; card: string | null })[];
  totals: ReceiptTotals;
  documents: ReceiptView[];
}
export interface ReceiptLine {
  sku: string;
  title: string;
  category: string;
  ordered: number;
  qty: number;
  unit_price: Money;
  sum: Money;
}
export interface ReceiptDoc {
  number: string;
  kind: ReceiptKind;
  operation_at: string;
  issued_at: string;
  payer: { name_ka: string | null; name_en: string | null; representative: string | null };
  seller: { id: string; name_ka: string | null; name_en: string | null; iban: string | null } | null;
  purpose: { categories?: string[]; request?: string | null; order_id?: string | null; reason?: string; original_receipt?: string | null; verification?: boolean };
  lines: ReceiptLine[];
  amounts: { currency: 'GEL'; held?: Money; charged?: Money; released?: Money; refunded?: Money; returned?: Money };
  method: { card?: string | null; rail: string; bank_ref: string | null; payment_ref?: string };
  authorization: { initiated_by: 'agent' | 'human'; mandate?: string | null; approved?: boolean; approval_channel?: string | null; approved_at?: string | null };
  delivery?: { verdict: string; confirmed_at: string } | null;
}
export interface ReceiptView {
  document: ReceiptDoc;
  run_id: string | null;
  integrity: { hash: string; valid: boolean; audit_seq: number | null };
  equivalents: { code: string; amount: Money; rate: string; quantity: number; rate_date: string; source: 'NBG' }[];
}

/** Merchants registry and CSV → MCP import (ADR-0013). */
export interface MerchantRow {
  id: string;
  name_ka: string;
  name_en: string;
  trust: number;
  active: boolean;
  currency: string;
  hosted: boolean;
  version: number | null;
  products: number | null;
  categories: string[] | null;
  imported_at: string | null;
  allowed: boolean;
  online: boolean;
}

export interface MerchantEntitlement {
  csv_import: boolean;
  limit: number | null;
  count: number;
  room: boolean;
}

export interface MerchantList {
  merchants: MerchantRow[];
  entitlement: MerchantEntitlement;
}

export interface ImportIssue {
  row: number;
  field: string;
  code: string;
}

export interface ImportWarning {
  row: number;
  sku: string;
  field: string;
  flags: string[];
}

export interface ImportPreview {
  ok: boolean;
  merchant_id: string;
  products: number;
  categories: string[];
  errors: ImportIssue[];
  warnings: ImportWarning[];
  sha256: string;
  currency: string;
  sample: { sku: string; title_ka: string; title_en: string; category: string; price: string; stock: number }[];
  version?: number;
  hosted?: boolean;
}

export interface ImportRequest {
  csv: string;
  name_ka: string;
  name_en: string;
  payee: string;
  dry_run: boolean;
}

/** Accounts (ADR-0015). */
export interface TotpSetup {
  secret: string;
  uri: string;
  qr_data_uri: string;
}

export interface DeviceSession {
  id: string;
  current: boolean;
  created_at: string;
  last_seen_at: string;
  ip: string | null;
  user_agent: string | null;
}

/** US-16 Human-Not-Present repeat order. */
export interface RepeatOrder {
  id: string;
  request: string;
  lang: 'ka' | 'en';
  weekdays: number[];
  at_time: string;
  max_total: Money;
  active: boolean;
  next_run_at: string | null;
  last_run_id: string | null;
  last_run_at: string | null;
  last_status: string | null;
}

/** US-17 TBC ID CIBA: the approval waiting in the (simulated) bank app. */
export interface CibaState {
  approval_id: string;
  status: string;
  sent: boolean;
  expires_at: string | null;
  code?: string;
  app_url?: string;
}

/** Where a sign-in step leads (ADR-0021 §2). */
export type SignInNext = 'verify_email' | 'mfa' | 'onboarding' | 'app';

export interface SignInStep {
  ok: boolean;
  next: SignInNext | null;
  step?: number;
}

export type OnboardingPath =
  | 'profile'
  | 'account-type'
  | 'company'
  | 'individual'
  | 'phone'
  | 'phone/verify'
  | 'consents'
  | 'authenticator/begin'
  | 'authenticator/confirm'
  | 'authenticator/stored'
  | 'team/skip'
  | 'finish';

export interface OnboardingCompany {
  name: string | null;
  id_code: string | null;
  legal_form: string | null;
  legal_address: string | null;
  industry: string | null;
  size_band: string | null;
}

/** GET /onboarding: where the person stopped and what they already entered. */
export interface OnboardingState {
  step: number;
  total: number;
  email: string;
  profile: { first_name: string | null; last_name: string | null; lang: string };
  account_type: 'company' | 'individual' | null;
  company: OnboardingCompany | null;
  birth_date: string | null;
  phone: string | null;
  consents: Record<'terms' | 'privacy' | 'marketing', boolean>;
  consent_version: string;
  totp: boolean;
  choices: CompanyChoices;
}

/** The KYB questions for a company (onboarding step 3 and "add a company"). */
export interface CompanyForm {
  id_code: string;
  name: string;
  legal_form: string;
  legal_address: string;
  job_title: string;
  industry: string;
  size_band: string;
  representative: boolean;
}

export interface CompanyChoices {
  legal_forms: string[];
  job_titles: string[];
  industries: string[];
  size_bands: string[];
}

/** GET /industry (spec v2.1 §4): the current company's industry profile and its template, all data. */
export interface IndustryField {
  key: string;
  type: 'money' | 'percent' | 'int' | 'number' | 'list' | 'labels' | 'label' | 'bool' | 'text';
  value: string | number | boolean | string[];
  primary: boolean;
  unit?: string;
  locked?: boolean;
  editable?: boolean;
  options?: string[];
  label?: Record<string, string>; // names from the database (agent settings); otherwise the locale files
  hint?: Record<string, string>;
  section?: string;
}

export interface IndustryView {
  company: { slug: string; name: string; name_ka: string };
  profile: { code: string; name_ka: string; name_en: string; lifecycle: string; version: number };
  base_currency: string;
  active: boolean;
  template: { limit_24h_minor: number; source: string; fields: IndustryField[] };
}
