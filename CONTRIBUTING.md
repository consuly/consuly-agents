# Contributing

Thank you for helping. By taking part you agree to the [Code of Conduct](CODE_OF_CONDUCT.md).
Report vulnerabilities [privately](SECURITY.md), never in an issue.

## Workflow

1. For anything larger than a small fix, open an issue first so we can agree on the approach.
2. Branch from `main`. Keep the change to one purpose.
3. Run `make setup` once, then `make check` and `make test` before you push.
   For UI or container changes, also run `make up` and `make e2e`. Set `PLAYWRIGHT_CHANNEL=chrome`
   to use an installed Chrome, or run `pnpm --dir frontend exec playwright install chromium`.
4. Open a pull request. Every change goes through one, including the maintainer's.
5. Once the checks pass, it is squash-merged. The PR title becomes the commit message.

## Rules

**PR titles** follow [Conventional Commits](https://www.conventionalcommits.org/):
`type(optional-scope): summary`. Types: `feat`, `fix`, `docs`, `refactor`, `perf`, `test`,
`build`, `ci`, `chore`, `revert`. Mark a breaking change with `!`, as in `feat!: ...`.

**Sign off every commit** with `git commit -s`. This certifies the
[Developer Certificate of Origin](https://developercertificate.org/): you have the right to
submit the work under Apache-2.0. The name and email become public. GitHub offers a
[noreply address](https://docs.github.com/account-and-profile/reference/email-addresses-reference)
if you want to keep yours private.

**Tests and docs** change together with the behaviour they describe. A bug fix includes a
test that fails without it.

**Write an [ADR](docs/adr/)** when you:

- add a runtime dependency;
- change the ledger, its hash format or its database permissions;
- change what agents are permitted to do;
- change the layers or the direction of their imports.

**Dependencies** follow [ADR 0005](docs/adr/0005-dependencies-and-licences.md). Commit the
lockfile. Releases younger than seven days are ignored on purpose.

**Database migrations** only go forward. Never edit one that was released.

**API changes**: run `make generate` and commit the result.

## Using AI tools

AI-assisted contributions are welcome. Say so in the PR. You are the author: you must
understand the change, be able to explain it, and have tested it. Unreviewed generated
pull requests are closed. Rules for coding agents are in [AGENTS.md](AGENTS.md).

Never paste keys, private data or a vulnerability that is not public yet into an AI service.
