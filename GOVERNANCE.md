# Governance

## Now: one maintainer

[@philcelavi](https://github.com/philcelavi) decides what is merged and released.
Decisions that shape the project are recorded as [ADRs](docs/adr/).

The maintainer follows the same rules as everyone: a pull request, passing checks,
no direct push to `main`, and no bypass. GitHub does not let authors approve their own
pull requests, so approval is not required while there is only one maintainer. That is
a known weakness: nobody else has to review the maintainer's changes.

## Consuly's role

[Consuly](https://consuly.ai) (Consuly Pte. Ltd.) sponsors this project and sells services around it.

- Work paid for by a client follows the same public review and rules as any other contribution.
- Paying Consuly does not buy a merge. A change must be useful to the project.
- Client names, data and requirements never appear in issues, code or commits without permission.

## When a second maintainer joins

On the same day, change `.github/rulesets/main.json` and the GitHub setting to require:

- one approval from someone other than the author;
- a code owner's review;
- a new approval after new commits.

## Becoming a maintainer

A contributor with several good changes and helpful reviews can be invited by the current
maintainers. Maintainers must use two-factor authentication with a passkey or security key.
Access is removed after six months without activity and can be restored on request.

## Releases

Versions follow [SemVer](https://semver.org/). Before 1.0, a minor version may break
compatibility, and its notes will say so.

1. In a pull request, set the version in `backend/pyproject.toml`, `backend/src/consuly/api/app.py`
   and `frontend/package.json`, then run `make generate`.
2. After the merge, tag that commit `vX.Y.Z` and push the tag.
3. The release workflow publishes the image and drafts the notes. Review and publish them.
