"""Turns the tools file into the tools that agents can get."""

from collections.abc import Mapping

from consuly.adapters.tools.code import Code
from consuly.adapters.tools.config import Mode, ToolsFile
from consuly.adapters.tools.email import Email
from consuly.adapters.tools.packages import Downloads, Packages
from consuly.adapters.tools.screenshot import Screenshot
from consuly.adapters.tools.web import Fetch, Ping, Sites
from consuly.application.ports import Tool


class ToolConfigError(Exception):
    """The tools file and the environment do not match."""


def build_tools(file: ToolsFile, env: Mapping[str, str]) -> list[Tool]:
    """Only the modules that are switched on. The others do not exist for the application."""
    sites = Sites()
    tools: list[Tool] = []
    if file.ping.mode is not Mode.OFF:
        tools.append(Ping(file.ping, sites))
    if file.fetch.mode is not Mode.OFF:
        tools.append(Fetch(file.fetch, sites))
    if file.email.mode is not Mode.OFF:
        name = file.email.password_env
        if name and not env.get(name):
            raise ToolConfigError(f"the email tool needs the variable {name}")
        tools.append(Email(file.email, env[name] if name else None))
    if file.code.mode is not Mode.OFF:
        packages = file.packages.mode is not Mode.OFF
        downloads = Downloads(file.packages.socket) if packages else None
        code = Code(file.code, downloads)
        tools.append(code)
        if downloads:  # Without `code`, nothing could use them.
            tools.append(Packages(file.packages, downloads))
        if file.screenshot.mode is not Mode.OFF:  # Only `code` can store a page.
            tools.append(Screenshot(file.screenshot, code.sandbox))
    return tools
