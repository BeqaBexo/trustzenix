"""Identity: sign-up, sign-in, second factor, onboarding and demo (ADR-0021).

Layers, dependencies pointing inwards only:
- `domain`: concepts and rules, no framework and no database;
- `use_cases`: one class per action, written against `ports`;
- `ports`: what the use cases need from the outside world (Protocols);
- `infrastructure`: PostgreSQL, Argon2id, pyotp, mail, SMS and the FastAPI routes.
"""
