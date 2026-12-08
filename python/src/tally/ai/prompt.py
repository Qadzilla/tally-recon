"""Versioned prompt files.

Each prompt lives in ``tally/ai/prompts/<id>.md``: a small front-matter block with ``id``
and ``version``, then a ``# system`` section and a ``# user`` section. ``{name}``
placeholders in the user section are filled with :meth:`Prompt.render`. The id and
version travel with every output that used the prompt, so a stored brief or cached
category says which prompt produced it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from importlib import resources

_FRONT = re.compile(r"\A---\n(?P<head>.*?)\n---\n(?P<body>.*)\Z", re.DOTALL)
_SECTION = re.compile(r"^# (system|user)\s*$", re.MULTILINE)
_PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


class PromptError(ValueError):
    pass


@dataclass(frozen=True)
class Prompt:
    id: str
    version: str
    system: str
    user: str

    @property
    def ref(self) -> str:
        return f"{self.id}@{self.version}"

    def render(self, **values: str) -> str:
        """Fill every ``{name}`` placeholder; a missing or unused value is an error."""
        wanted = set(_PLACEHOLDER.findall(self.user))
        if wanted != set(values):
            raise PromptError(f"prompt {self.ref} needs {sorted(wanted)}, got {sorted(values)}")
        return _PLACEHOLDER.sub(lambda m: values[m.group(1)], self.user)


def parse_prompt(text: str) -> Prompt:
    m = _FRONT.match(text)
    if not m:
        raise PromptError("prompt file must start with a --- front-matter block")
    head: dict[str, str] = {}
    for line in m.group("head").splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            raise PromptError(f"bad front-matter line: {line!r}")
        head[key.strip()] = value.strip()
    if not head.get("id") or not head.get("version"):
        raise PromptError("front matter needs id and version")
    parts = _SECTION.split(m.group("body"))
    sections = dict(zip(parts[1::2], (p.strip() for p in parts[2::2]), strict=True))
    if set(sections) != {"system", "user"}:
        raise PromptError("prompt needs exactly one '# system' and one '# user' section")
    return Prompt(head["id"], head["version"], sections["system"], sections["user"])


@cache
def load_prompt(name: str) -> Prompt:
    if not re.fullmatch(r"[a-z_]+", name):
        raise PromptError(f"bad prompt name {name!r}")
    path = resources.files("tally.ai") / "prompts" / f"{name}.md"
    prompt = parse_prompt(path.read_text(encoding="utf-8"))
    if prompt.id != name:
        raise PromptError(f"{name}.md declares id {prompt.id!r}")
    return prompt
