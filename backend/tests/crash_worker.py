"""Starts a run and dies in the middle of it: crash_worker.py URL [repeatable|once]

Without the second argument it dies during the second worker's model call, and otherwise
while a tool runs.
"""

import asyncio
import os
import sys
from typing import Any

from consuly.application.ports import ToolOutput, ToolRequest
from consuly.application.run import Plan, PlannedTask, WorkResult
from crew import ScriptedModels, crew_team, default_script
from tools import FakeTool


async def die_on_b(model: str, answer: type, context: dict[str, Any]) -> object:
    if context.get("your_task", {}).get("title") == "B":
        os._exit(42)
    return await default_script(model, answer, context)


async def use_a_tool(model: str, answer: type, context: dict[str, Any]) -> object:
    if answer is Plan:
        return Plan((PlannedTask("A", "do A"),))
    if answer is WorkResult:
        return ToolRequest("note", {"text": "one"})
    return await default_script(model, answer, context)


async def die(_: str) -> ToolOutput:
    os._exit(42)


async def main() -> None:
    script, tools = die_on_b, []
    if len(sys.argv) > 2:
        script = use_a_tool
        tools = [FakeTool(act=die, repeatable=sys.argv[2] == "repeatable")]
    async with crew_team(sys.argv[1], ScriptedModels(script), tools=tools) as team:
        print(team.objective.id, flush=True)
        await team.start()
        await asyncio.sleep(20)


asyncio.run(main())
