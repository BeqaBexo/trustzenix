/**
 * Field checks shown next to the field (the server checks everything again). Each returns a locale key under
 * `val.` describing what is wrong, or null when the value is fine.
 */
export type Check = (value: string) => string | null;

const EMAIL = /^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$/;
const SIX_DIGITS = /^\d{6}$/;
const RECOVERY = /^[a-z0-9]{5}-[a-z0-9]{5}$/i;

export const required = (key: string): Check => (v) => (v.trim() ? null : key);

export const email: Check = (v) => {
  const value = v.trim();
  if (!value) return 'val.emailRequired';
  if (value.length > 254 || !EMAIL.test(value)) return 'val.emailFormat';
  return null;
};

/** Sign-in: only presence and the upper bound (the rules are checked when the password is chosen). */
export const passwordEntered: Check = (v) => {
  if (!v) return 'val.passwordRequired';
  return v.length > 128 ? 'val.passwordLong' : null;
};

/** A new password (NIST 800-63B): 12–128 characters, no composition rules. */
export const newPassword: Check = (v) => {
  if (!v) return 'val.passwordRequired';
  if (v.length < 12) return 'val.passwordShort';
  return v.length > 128 ? 'val.passwordLong' : null;
};

/** A 6-digit code (email, SMS, authenticator). */
export const sixDigits: Check = (v) => {
  const value = v.replace(/\s/g, '');
  if (!value) return 'val.codeRequired';
  return SIX_DIGITS.test(value) ? null : 'val.codeSix';
};

/** The second step: an authenticator code or a backup code (xxxxx-xxxxx). */
export const secondFactor: Check = (v) => {
  const value = v.replace(/\s/g, '');
  if (!value) return 'val.codeRequired';
  return SIX_DIGITS.test(value) || RECOVERY.test(value) ? null : 'val.codeSecond';
};

export const personName = (key: string): Check => (v) => {
  const value = v.trim();
  if (!value) return key;
  return value.length > 80 ? 'val.tooLong' : null;
};

/** Georgian mobile: 9 digits starting with 5 (spaces, dashes and +995 are tolerated). */
export const gePhone: Check = (v) => {
  const digits = v.replace(/[\s\-()]/g, '').replace(/^(\+?995|00995)/, '');
  if (!digits) return 'val.phoneRequired';
  return /^5\d{8}$/.test(digits) ? null : 'val.phoneFormat';
};

export const idCode = (legalForm: string): Check => (v) => {
  const value = v.trim();
  if (!value) return 'val.idRequired';
  const len = legalForm === 'ie' ? 11 : 9;
  return new RegExp(`^\\d{${len}}$`).test(value) ? null : legalForm === 'ie' ? 'val.idEleven' : 'val.idNine';
};

/** 18 or older on `today` (ISO date strings). */
export const adultBirthDate =
  (today: Date = new Date()): Check =>
  (v) => {
    if (!v) return 'val.birthRequired';
    const birth = new Date(v + 'T00:00:00');
    if (Number.isNaN(birth.getTime()) || birth > today) return 'val.birthFormat';
    const adult = new Date(birth.getFullYear() + 18, birth.getMonth(), birth.getDate());
    return adult <= today ? null : 'val.underAge';
  };

/** The first failing check of several. */
export function firstError(...results: (string | null)[]): string | null {
  return results.find((r) => r !== null) ?? null;
}
