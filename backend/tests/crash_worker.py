"""Starts a run and dies in the middle of the second worker's call: crash_worker.py URL"""

import asyncio
import os
import sys
from typing import Any

from crew import ScriptedModels, crew_team, default_script


async def die_on_b(model: str, answer: type, context: dict[str, Any]) -> object:
    if context.get("your_task", {}).get("title") == "B":
        os._exit(42)
    return await default_script(model, answer, context)


async def main() -> None:
    async with crew_team(sys.argv[1], ScriptedModels(die_on_b)) as team:
        print(team.objective.id, flush=True)
        await team.start()
        await asyncio.sleep(20)


asyncio.run(main())
