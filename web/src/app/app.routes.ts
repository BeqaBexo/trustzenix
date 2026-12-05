import { Routes } from '@angular/router';

import { companyGuard, toCurrentCompany } from './core/company';

/** Spec §13 screens + Home (ADR-0010), each lazy-loaded. */
export const routes: Routes = [
  { path: 'login', title: 'login.title', loadComponent: () => import('./pages/login').then((m) => m.LoginPage) },
  { path: 'signup', title: 'signup.title', loadComponent: () => import('./pages/signup').then((m) => m.SignupPage) },
  { path: 'onboarding', title: 'ob.title', loadComponent: () => import('./pages/onboarding').then((m) => m.OnboardingPage) },
  { path: 'reset-password', title: 'reset.title', loadComponent: () => import('./pages/reset-password').then((m) => m.ResetPasswordPage) },
  { path: 'a/:code', title: 'link.title', loadComponent: () => import('./pages/approval-link').then((m) => m.ApprovalLinkPage) },
  {
    // Every app screen lives inside a company (ADR-0020 §3): /c/{slug}/...
    path: 'c/:slug',
    loadComponent: () => import('./shell/shell').then((m) => m.Shell),
    canActivate: [companyGuard],
    children: [
      { path: '', pathMatch: 'full', title: 'nav.overview', loadComponent: () => import('./pages/home').then((m) => m.HomePage) },
      { path: 'organization', title: 'nav.organization', loadComponent: () => import('./pages/organization').then((m) => m.OrganizationPage) },
      { path: 'mandate', title: 'nav.mandate', loadComponent: () => import('./pages/mandate').then((m) => m.MandatePage) },
      { path: 'merchants', title: 'nav.merchants', loadComponent: () => import('./pages/merchants').then((m) => m.MerchantsPage) },
      { path: 'purchase', title: 'nav.purchase', loadComponent: () => import('./pages/purchase').then((m) => m.PurchasePage) },
      { path: 'purchase/:id', title: 'purchase.detail', loadComponent: () => import('./pages/purchase').then((m) => m.PurchasePage) },
      { path: 'run/:id', redirectTo: 'purchase/:id' },
      { path: 'receipts', title: 'nav.receipt', loadComponent: () => import('./pages/receipts-list').then((m) => m.ReceiptsListPage) },
      { path: 'receipts/statement', title: 'stmt.title', loadComponent: () => import('./pages/receipt-statement').then((m) => m.ReceiptStatementPage) },
      { path: 'receipts/:id', title: 'nav.receipt', loadComponent: () => import('./pages/receipts').then((m) => m.ReceiptPage) },
      { path: 'security', title: 'nav.security', loadComponent: () => import('./pages/security').then((m) => m.SecurityPage) },
      { path: 'delivery', title: 'nav.delivery', loadComponent: () => import('./pages/delivery').then((m) => m.DeliveryPage) },
      { path: 'delivery/:id', title: 'nav.delivery', loadComponent: () => import('./pages/delivery').then((m) => m.DeliveryPage) },
      { path: 'payments', title: 'pay.title', loadComponent: () => import('./pages/payments').then((m) => m.PaymentsPage) },
      { path: 'account', title: 'account.title', loadComponent: () => import('./pages/account').then((m) => m.AccountPage) },
      { path: 'approve/:id', title: 'approve.title', loadComponent: () => import('./pages/approve').then((m) => m.ApprovePage) },
      { path: 'settings', title: 'nav.settings', loadComponent: () => import('./pages/settings').then((m) => m.SettingsPage) },
      { path: 'companies/new', title: 'co.addTitle', loadComponent: () => import('./pages/add-company').then((m) => m.AddCompanyPage) },
    ],
  },
  // Short and older links (/, /purchase, /approve/…) open inside the person's current company.
  { path: '**', canActivate: [toCurrentCompany], children: [] },
];
