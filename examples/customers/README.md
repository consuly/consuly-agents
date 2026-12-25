# Reconcile customers from three systems

Sixteen invented records from a CRM, a billing system and a support desk describe eight customers. The
agents must group the records and list the customers whose systems disagree about the city.

The data has traps: two different people called Maria Santos, two customers who share an office phone, a
nickname, and names written in different ways.

Start Consuly with at least one model ([how](../../README.md#give-agents-an-objective)), then:

```sh
export CONSULY_PASSWORD=...   # from .env
python3 examples/customers/run.py --name "your-name" \
  --planner deepseek --workers deepseek haiku --reviewer haiku --max-tokens 150000
```

These aliases come from `config/models.openrouter.example.toml`. The second worker takes over if the first
fails. This calls your providers and costs
money: `--max-cost` (1 USD by default) and `--max-tokens` limit it. A model without a known price is
limited by tokens only.

The script follows the events, then does two checks that do not depend on any model:

- the answer is compared with [expected.json](expected.json), because a reviewer can be wrong too;
- the ledger and the records are verified.

It ends with status 0 only if both succeed.
