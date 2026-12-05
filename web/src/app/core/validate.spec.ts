import { adultBirthDate, email, gePhone, idCode, newPassword, passwordEntered, secondFactor, sixDigits } from './validate';

describe('field checks', () => {
  it('email: missing and malformed are told apart', () => {
    expect(email('')).toBe('val.emailRequired');
    expect(email('nino@')).toBe('val.emailFormat');
    expect(email(' nino@kalaki.ge ')).toBeNull();
  });

  it('passwords: sign-in needs one; a new one needs 12–128 characters', () => {
    expect(passwordEntered('')).toBe('val.passwordRequired');
    expect(passwordEntered('short')).toBeNull();
    expect(newPassword('elevenchars')).toBe('val.passwordShort');
    expect(newPassword('twelve chars')).toBeNull();
    expect(newPassword('x'.repeat(129))).toBe('val.passwordLong');
  });

  it('codes: six digits, or a backup code on the second step', () => {
    expect(sixDigits('')).toBe('val.codeRequired');
    expect(sixDigits('12345')).toBe('val.codeSix');
    expect(sixDigits('123 456')).toBeNull();
    expect(secondFactor('abcde-fghij')).toBeNull();
    expect(secondFactor('12ab')).toBe('val.codeSecond');
  });

  it('phone, company ID and age', () => {
    expect(gePhone('555 12-34-56')).toBeNull();
    expect(gePhone('+995555123456')).toBeNull();
    expect(gePhone('12345')).toBe('val.phoneFormat');
    expect(idCode('llc')('404123456')).toBeNull();
    expect(idCode('ie')('404123456')).toBe('val.idEleven');
    const today = new Date('2026-12-05T12:00:00');
    expect(adultBirthDate(today)('2008-12-05')).toBeNull();
    expect(adultBirthDate(today)('2008-12-06')).toBe('val.underAge');
  });
});
