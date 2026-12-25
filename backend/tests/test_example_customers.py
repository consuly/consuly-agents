"""Runs examples/customers against a real server, with models replaced by simple rules."""

import csv
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import uvicorn

from consuly.api.app import create_app
from consuly.application.run import (
    Lesson,
    Plan,
    PlannedTask,
    ReviewResult,
    Verdict,
    WorkResult,
)
from consuly.settings import Settings
from crew import Script, ScriptedModels

FOLDER = Path(__file__).parents[2] / "examples" / "customers"
PASSWORD = "p" * 40
LESSON = "Some customers share an office phone"


def load_example() -> Any:
    spec = importlib.util.spec_from_file_location("customers_example", FOLDER / "run.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


example = load_example()


def records(goal: str) -> list[dict[str, str]]:
    """Reads the data from the prompt, as a model would have to."""
    rows = []
    for part in re.split(r"\w+\.csv\n", goal)[1:]:
        rows += list(csv.DictReader(part.strip().splitlines()))
    return rows


def name_parts(name: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return set(re.findall(r"[a-z]{2,}", plain.lower().replace("'", "")))


def reconcile(goal: str, *, compare_names: bool) -> str:
    groups: list[list[dict[str, str]]] = []
    for row in records(goal):

        def same(other: dict[str, str], row: dict[str, str] = row) -> bool:
            phones = [re.sub(r"\D", "", r["phone"]) for r in (row, other)]
            contact = row["email"].lower() == other["email"].lower() or (
                phones[0] == phones[1] != ""
            )
            named = bool(name_parts(row["name"]) & name_parts(other["name"]))
            return contact and (named or not compare_names)

        matches = [g for g in groups if any(same(other) for other in g)]
        groups = [g for g in groups if g not in matches]
        groups.append([*(r for g in matches for r in g), row])
    return json.dumps(
        {
            "customers": [[r["id"] for r in g] for g in groups],
            "city_conflicts": [
                [r["id"] for r in g] for g in groups if len({r["city"] for r in g}) > 1
            ],
        }
    )


async def learning_crew(model: str, answer: type, context: dict[str, Any]) -> object:
    """The first answer trusts phone numbers. The review finds out, and the next one is right."""
    learned = LESSON in context["confirmed_findings"]
    if answer is Plan:
        return Plan((PlannedTask("Reconcile", "Group the records and give the JSON"),))
    if answer is WorkResult:
        text = reconcile(context["objective"]["goal"], compare_names=learned)
        lessons = () if learned else (Lesson(LESSON, ("C5 and B4 have the same phone",)),)
        return WorkResult(True, text, lessons)
    if learned:
        return ReviewResult(True, "complete")
    return ReviewResult(False, "C5 and B4 are different people", (Verdict(0, True),))


async def careless_crew(model: str, answer: type, context: dict[str, Any]) -> object:
    """A reviewer that approves a wrong answer."""
    if answer is ReviewResult:
        return ReviewResult(True, "looks good")
    return await learning_crew(model, answer, context)


@contextmanager
def server(database_url: str, script: Script) -> Iterator[str]:
    app = create_app(Settings(database_url, PASSWORD), {}, ScriptedModels(script))
    running = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
    thread = threading.Thread(target=running.run)
    thread.start()
    try:
        deadline = time.monotonic() + 15
        while not (running.started and app.state.services.runner):
            assert time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        yield f"http://127.0.0.1:{running.servers[0].sockets[0].getsockname()[1]}"
    finally:
        running.should_exit = True
        thread.join(timeout=20)


@pytest.mark.db
@pytest.mark.parametrize(("script", "correct"), [(learning_crew, True), (careless_crew, False)])
def test_the_example_checks_the_crews_answer(
    database_urls: tuple[str, str],
    script: Script,
    correct: bool,
) -> None:
    with server(database_urls[1], script) as url:
        models = ["--planner", "plan-model", "--workers", "model-1", "--reviewer", "review-model"]
        finished = subprocess.run(  # noqa: S603
            [sys.executable, str(FOLDER / "run.py"), "--url", url, "--name", "ana", *models],
            env={**os.environ, "CONSULY_PASSWORD": PASSWORD, "PYTHONIOENCODING": "utf-8"},
            capture_output=True,
            encoding="utf-8",
            timeout=40,
            check=False,
        )
    status, output = finished.returncode, finished.stdout
    assert not finished.stderr
    assert "The agents ended with: criteria_met" in output
    assert "Record: verified" in output
    if correct:
        assert status == 0
        assert "Answer: correct" in output
        assert output.count("objective.reviewed") == 2
    else:
        assert status == 1
        assert "customers: wrong ['B4', 'C5', 'S3', 'S5']" in output


def test_the_expected_answer_covers_every_record_once() -> None:
    expected = json.loads((FOLDER / "expected.json").read_text("utf-8"))
    ids = [r["id"] for r in records(example.objective("1", 1)["goal"])]
    assert len(ids) == 16
    assert sorted(id for group in expected["customers"] for id in group) == sorted(ids)
    assert example.differences(expected) == []


def test_the_check_is_strict_about_content_but_not_about_order() -> None:
    expected = json.loads((FOLDER / "expected.json").read_text("utf-8"))
    shuffled = {name: [g[::-1] for g in groups[::-1]] for name, groups in expected.items()}
    assert example.differences(shuffled) == []
    merged, repeated = deepcopy(expected), deepcopy(expected)
    merged["customers"][0] += merged["customers"].pop(3)
    repeated["customers"].append(["S4"])
    for wrong in (merged, repeated, {"customers": 5}, {"customers": [[1, "a"]]}, None):
        assert example.differences(wrong)


def test_the_newest_well_formed_result_is_the_answer() -> None:
    def report(kind: str, summary: str) -> dict[str, str]:
        return {"kind": kind, "summary": summary}

    reports = [
        report("result", '{"customers": [["old"]]}'),
        report("result", '```json\n{"customers": [["new"]]}\n```'),
        report("result", "all done"),
        report("failure", '{"customers": []}'),
    ]
    assert example.answer(reports) == {"customers": [["new"]]}
    assert example.answer(reports[2:]) is None
