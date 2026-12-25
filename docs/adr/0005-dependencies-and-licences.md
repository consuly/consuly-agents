# 0005: Dependency and licence policy

Status: accepted, 2026-12-25

## Decision

**Licences.** Anyone must be able to use Consuly commercially without buying a licence.

- Allowed: MIT, BSD, Apache-2.0, ISC, 0BSD, CC0, PSF/Python, BlueOak, Zlib, Unlicense.
- Allowed when unmodified: MPL-2.0. `certifi` ships in the image; `pathspec`, `lightningcss` and
  similar are used only for building or checking.
- One exception: `psycopg` (LGPL-3.0), used unmodified as a separate, replaceable library. The image
  must keep its licence text.
- Refused: GPL, AGPL, SSPL, BUSL, Elastic License, and anything "source available" or non-commercial.

This is an engineering policy, not legal advice.

**Adding a dependency.** A runtime dependency needs an ADR that covers its licence, maintenance,
security history and why the standard library is not enough.

**Supply chain.**

- Lockfiles are committed, and CI installs exactly what they contain.
- Releases younger than seven days are ignored. Most malicious packages are found within hours.
- pnpm does not run dependency install scripts.
- Actions are pinned to a commit and images to a digest.
- An urgent security fix may skip the cooldown for that one package. Explain it in the PR.

**Refused packages.** LiteLLM ([0002](0002-model-providers.md)) is denied in CI. Arize Phoenix uses the
Elastic License. Langfuse keeps some self-hosted features behind a paid licence. Operators can still
send traces to either one, but Consuly will not depend on them.

## Consequences

Updates arrive a week late, and a malicious release that stays hidden longer still gets through.
