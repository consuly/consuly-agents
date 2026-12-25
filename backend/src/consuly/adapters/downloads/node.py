"""Reads what npm resolved: which archive belongs in which folder of `node_modules`.

npm only resolves versions, into a lockfile. We download the archives ourselves, so npm never opens
one, and nothing can run an install script.
"""

import base64
import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from consuly.adapters.tools.packages import NODE_FOLDER

REGISTRY = "https://registry.npmjs.org"
_PLATFORM = {"os": "linux", "cpu": "x64", "libc": "glibc"}
"""Of the VM."""


class NotUsable(Exception):
    """The message is written for the agent."""


@dataclass(frozen=True, slots=True)
class Item:
    folder: str
    name: str
    version: str
    sha512: bytes

    @property
    def package(self) -> str:
        return f"{self.name}@{self.version}"


def url(registry: str, package: str) -> str:
    """Where the registry keeps an archive, for example of @scope/name@1.0.0."""
    name, _, version = package.rpartition("@")
    return f"{registry}/{name}/-/{name.rpartition('/')[2]}-{version}.tgz"


def items(lock: Mapping[str, Any], registry: str) -> list[Item]:
    found = []
    for folder, entry in lock["packages"].items():
        if not folder or entry.get("inBundle"):  # The project itself, or inside another archive.
            continue
        name = entry.get("name") or folder.rpartition("node_modules/")[2]
        package = f"{name}@{entry.get('version')}"
        if not all(_fits(entry.get(key), here) for key, here in _PLATFORM.items()):
            if entry.get("optional"):
                continue
            raise NotUsable(f"{package} does not work on this Linux")
        algorithm, _, digest = str(entry.get("integrity")).partition("-")
        if (
            not re.fullmatch(NODE_FOLDER, folder)
            or entry.get("resolved") != url(registry, package)
            or algorithm != "sha512"
        ):
            raise NotUsable(f"{package} is not an ordinary package of the registry")
        found.append(Item(folder, name, entry["version"], base64.b64decode(digest)))
    return found


def is_intact(item: Item, content: bytes) -> bool:
    return hashlib.sha512(content).digest() == item.sha512


def _fits(allowed: list[str] | None, here: str) -> bool:
    """`allowed` lists values, or with "!" the ones that do not work."""
    if not allowed:
        return True
    wanted = [value for value in allowed if not value.startswith("!")]
    return f"!{here}" not in allowed and (not wanted or here in wanted)
