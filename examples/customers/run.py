"""Ask a crew to reconcile customers, then check its answer. See README.md."""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
SYSTEMS = ("crm", "billing", "support")
FORM = '{"customers": [["C1", "B1"], ["S4"]], "city_conflicts": [["C1", "B1"]]}'


def objective(max_cost: str, max_tokens: int) -> dict[str, Any]:
    data = "\n".join(f"{s}.csv\n{(HERE / f'{s}.csv').read_text('utf-8')}" for s in SYSTEMS)
    return {
        "goal": "Find which records from three systems describe the same customer.\n\n" + data,
        "success_criteria": [
            "Every record identifier appears in exactly one group, also if it is alone.",
            "Records are grouped only if they describe the same person. A shared name or a shared "
            "phone number alone is not enough.",
            "'city_conflicts' lists exactly the groups whose records name different cities.",
            "The last task's summary holds the complete answer, as JSON and nothing else, in this "
            f"form: {FORM}",
        ],
        "constraints": ["Use only the records given here. Do not invent identifiers."],
        "budget": {
            "max_cost_usd": max_cost,
            "max_tokens": max_tokens,
            "max_seconds": 1800,
        },
    }


def answer(reports: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest result that has the requested form."""
    for report in reversed(reports):
        text = report["summary"].strip().removeprefix("```json").removesuffix("```")
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if report["kind"] == "result" and isinstance(value, dict) and "customers" in value:
            return value
    return None


def differences(found: dict[str, Any] | None) -> list[str]:
    """What is wrong with an answer. The order of groups and records does not matter."""
    if found is None:
        return ["no result has the requested form"]
    expected = json.loads((HERE / "expected.json").read_text("utf-8"))
    problems = []
    for name, groups in expected.items():
        try:
            given = sorted(sorted(group) for group in found[name])
        except (KeyError, TypeError):
            problems.append(f"{name}: not in the requested form")
            continue
        wanted = sorted(sorted(group) for group in groups)
        problems += [f"{name}: missing {g}" for g in wanted if g not in given]
        problems += [f"{name}: wrong {g}" for g in given if g not in wanted]
        if len(given) != len({tuple(g) for g in given}):
            problems.append(f"{name}: a group is repeated")
    return problems


class Api:
    def __init__(self, url: str, name: str, password: str) -> None:
        self._url = url.rstrip("/") + "/api"
        login = base64.b64encode(f"{name}:{password}".encode()).decode()
        self._headers = {
            "Authorization": f"Basic {login}",
            "Content-Type": "application/json",
        }

    def __call__(self, path: str, body: dict[str, Any] | None = None) -> Any:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self._url + path, data, self._headers)  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            sys.exit(f"{path}: {error.code} {error.read().decode()}")
        except urllib.error.URLError as error:
            sys.exit(f"cannot reach {self._url}: {error.reason}")


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--name", required=True, help="recorded as the person who started this")
    parser.add_argument("--planner", required=True, metavar="MODEL")
    parser.add_argument("--workers", required=True, metavar="MODEL", nargs="+")
    parser.add_argument("--reviewer", required=True, metavar="MODEL")
    parser.add_argument("--max-cost", default="1", help="in USD")
    parser.add_argument("--max-tokens", type=int, default=300_000)
    options = parser.parse_args(arguments)
    password = os.environ.get("CONSULY_PASSWORD") or sys.exit("set CONSULY_PASSWORD")
    api = Api(options.url, options.name, password)

    def agent(role: str, model: str) -> str:
        name = f"customers {role}"
        return str(api("/agents", {"name": name, "role": role, "model": model})["id"])

    crew = {
        "planner": agent("planner", options.planner),
        "workers": [agent("worker", model) for model in options.workers],
        "reviewer": agent("reviewer", options.reviewer),
    }
    path = (
        f"/objectives/{api('/objectives', objective(options.max_cost, options.max_tokens))['id']}"
    )
    print(f"{path}\nTo stop it: POST /api/controls (see README.md)")
    api(f"{path}/run", crew)

    seen, last = 0, ""
    while last != "run.ended":
        for event in api(f"{path}/events?after={seen}"):
            seen, last = event["seq"], event["type"]
            print(f"{seen:4} {event['actor_kind']:6} {last} {event['payload'].get('error', '')}")
        time.sleep(0.5)

    details = api(path)
    spent = details["spent"]
    known = "" if spent["cost_is_complete"] else " or more: a price is unknown"
    print(f"\nThe agents ended with: {details['status']}")
    print(f"Used: {spent['tokens']} tokens, {spent['cost_usd']} USD{known}")
    problems = differences(answer(details["history"]["reports"]))
    print("Answer: " + ("correct" if not problems else "\n  ".join(["WRONG", *problems])))
    verification = api(f"{path}/verification")
    print("Record: " + ("verified" if verification["valid"] else str(verification["problems"])))
    return 0 if not problems and verification["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
