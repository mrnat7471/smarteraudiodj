# Security policy

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Report them privately through GitHub: on the repository page, open **Security → Report a vulnerability** (private vulnerability reporting).

Include what is affected, how to reproduce it, and the impact you expect. You will get an acknowledgement as soon as possible, and a fix or mitigation will be coordinated with you before anything is disclosed.

## Supported versions

Only the latest `main` is supported. Fixes are not backported.

## Running it safely

SMARTERaudiodj handles API keys and controls a live broadcast, so:

- generate fresh secrets for every value marked `change-me` in `.env.example`, and never commit `.env`;
- keep `DJANGO_DEBUG=0` and `ALLOW_LOCAL_LOGIN=0` outside local development;
- keep the Compose ports bound to `127.0.0.1` and publish only through a TLS reverse proxy;
- remove phpMyAdmin in production;
- OpenAI and ElevenLabs keys entered in the dashboard are encrypted with `CREDENTIAL_ENCRYPTION_KEY`; keep that key secret and backed up.

See *Production hardening* in the README.
