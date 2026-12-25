# Security policy

## Report a vulnerability

Use **Report a vulnerability** in this repository's *Security* tab. Do not open a public issue.

If you cannot use GitHub, write to [info@consuly.ai](mailto:info@consuly.ai) to ask for a private
channel. Do not put details of the vulnerability in that email.

Include the version, the steps to reproduce it, and the impact. We aim to reply within
seven days. That is a goal and not a guarantee. We will
agree on a disclosure date with you and credit you unless you prefer otherwise.

## Supported versions

Only the latest release gets security fixes.

## Scope

Especially useful reports show a way to:

- change or remove ledger events without `verify_chain` noticing, beyond the
  [limits we document](docs/adr/0004-ledger.md);
- make a secret reach the ledger, the logs or a model prompt;
- give an agent a tool or permission that it was not granted;
- send prompts to a server other than the configured one.

A model producing wrong or offensive text is not a vulnerability in itself. The current
limits are in the [threat model](docs/threat-model.md).

## Using Consuly for security work

Test only systems that you own or have written permission to test. The operator is
responsible for what their agents do.
