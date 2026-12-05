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
      { path: 'journal', title: 'nav.journal', loadComponent: () => import('./pages/journal').then((m) => m.JournalPage) },
      { path: 'journal/import', title: 'im.title', loadComponent: () => import('./pages/journal-import').then((m) => m.JournalImportPage) },
      { path: 'journal/new', title: 'jr.newTitle', loadComponent: () => import('./pages/journal-form').then((m) => m.JournalFormPage) },
      { path: 'journal/:id/edit', title: 'jr.editTitle', loadComponent: () => import('./pages/journal-form').then((m) => m.JournalFormPage) },
      { path: 'journal/:id', title: 'nav.journal', loadComponent: () => import('./pages/journal-detail').then((m) => m.JournalDetailPage) },
      { path: 'transactions', title: 'nav.transactions', loadComponent: () => import('./pages/transactions').then((m) => m.TransactionsPage) },
      { path: 'transactions/:id', title: 'nav.transactions', loadComponent: () => import('./pages/transaction').then((m) => m.TransactionPage) },
      { path: 'industry', title: 'nav.industry', loadComponent: () => import('./pages/industry').then((m) => m.IndustryPage) },
      { path: 'organization', title: 'nav.organization', loadComponent: () => import('./pages/organization').then((m) => m.OrganizationPage) },
      { path: 'mandate', title: 'nav.mandate', loadComponent: () => import('./pages/mandate').then((m) => m.MandatePage) },
      { path: 'merchants', title: 'nav.merchants', loadComponent: () => import('./pages/merchants').then((m) => m.MerchantsPage) },
      { path: 'purchase', title: 'nav.purchase', loadComponent: () => import('./pages/purchase').then((m) => m.PurchasePage) },
      { path: 'purchase/:id', title: 'purchase.detail', loadComponent: () => import('./pages/purchase').then((m) => m.PurchasePage) },
      { path: 'run/:id', redirectTo: 'purchase/:id' },
      { path: 'receipts', title: 'nav.receipt', loadComponent: () => import('./pages/receipts-list').then((m) => m.ReceiptsListPage) },
      { path: 'receipts/statement', title: 'stmt.title', loadComponent: () => import('./pages/receipt-statement').then((m) => m.ReceiptStatementPage) },
      { path: 'receipts/:id', title: 'nav.receipt', loadComponent: () => import('./pages/receipts').then((m) => m.ReceiptPage) },
      { path: 'story', title: 'nav.story', loadComponent: () => import('./pages/story').then((m) => m.StoryPage) },
      { path: 'security', title: 'nav.security', loadComponent: () => import('./pages/security').then((m) => m.SecurityPage) },
      { path: 'delivery', title: 'nav.delivery', loadComponent: () => import('./pages/delivery').then((m) => m.DeliveryPage) },
      { path: 'delivery/:id', title: 'nav.delivery', loadComponent: () => import('./pages/delivery').then((m) => m.DeliveryPage) },
      { path: 'payments', title: 'pay.title', loadComponent: () => import('./pages/payments').then((m) => m.PaymentsPage) },
      { path: 'account', title: 'account.title', loadComponent: () => import('./pages/account').then((m) => m.AccountPage) },
      { path: 'approve/:id', title: 'approve.title', loadComponent: () => import('./pages/approve').then((m) => m.ApprovePage) },
      {
        // The settings hub (ADR-0027): a side menu from the database; each section reuses the screen that does the job.
        path: 'settings',
        title: 'nav.settings',
        loadComponent: () => import('./pages/settings-hub').then((m) => m.SettingsHubPage),
        children: [
          { path: '', pathMatch: 'full', loadComponent: () => import('./pages/settings-overview').then((m) => m.SettingsOverviewPage) },
          { path: 'limits', loadComponent: () => import('./pages/mandate').then((m) => m.MandatePage) },
          {
            path: 'automation',
            data: { sections: ['intensity', 'ranking', 'behaviour', 'approval'] },
            loadComponent: () => import('./ui/industry-agent').then((m) => m.IndustryAgent),
          },
          { path: 'sources', data: { sections: ['sources'] }, loadComponent: () => import('./ui/industry-agent').then((m) => m.IndustryAgent) },
          { path: 'payments', loadComponent: () => import('./pages/payments').then((m) => m.PaymentsPage) },
          { path: 'company', loadComponent: () => import('./pages/settings-company').then((m) => m.SettingsCompanyPage) },
          { path: 'notifications', loadComponent: () => import('./pages/notification-rules').then((m) => m.NotificationRulesPage) },
          { path: 'templates', loadComponent: () => import('./pages/notification-templates').then((m) => m.NotificationTemplatesPage) },
          { path: 'recipients', loadComponent: () => import('./pages/settings-recipients').then((m) => m.SettingsRecipientsPage) },
          { path: 'log', loadComponent: () => import('./pages/notification-log').then((m) => m.NotificationLogPage) },
        ],
      },
      { path: 'companies/new', title: 'co.addTitle', loadComponent: () => import('./pages/add-company').then((m) => m.AddCompanyPage) },
    ],
  },
  // Short and older links (/, /purchase, /approve/…) open inside the person's current company.
  { path: '**', canActivate: [toCurrentCompany], children: [] },
];
