"""Turns the tools file into the tools that agents can get."""

from consuly.adapters.tools.config import Mode, ToolsFile
from consuly.adapters.tools.web import Fetch, Ping, Sites
from consuly.application.ports import Tool


def build_tools(file: ToolsFile) -> list[Tool]:
    """Only the modules that are switched on. The others do not exist for the application."""
    sites = Sites()
    tools: list[Tool] = []
    if file.ping.mode is not Mode.OFF:
        tools.append(Ping(file.ping, sites))
    if file.fetch.mode is not Mode.OFF:
        tools.append(Fetch(file.fetch, sites))
    return tools
