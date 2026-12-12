"""Versioned Markdown prompts in prompts/*.md. First line: `# version: x.y`."""
import re
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).resolve().parents[1] / "prompts"


@lru_cache
def load_prompt(name: str) -> tuple[str, str]:
    """Returns (version, template). Fill placeholders with render()."""
    text = (_DIR / f"{name}.md").read_text(encoding="utf8")
    m = re.match(r"#\s*version:\s*(\S+)", text)
    if not m:
        raise ValueError(f"prompts/{name}.md has no '# version:' header")
    return m.group(1), text


def load_part(name: str, part: str) -> str:
    """One `<!-- part:NAME -->` section of a multi-part prompt file."""
    _, text = load_prompt(name)
    m = re.search(rf"<!-- part:{re.escape(part)} -->\n(.*?)(?=<!-- part:|\Z)", text, re.DOTALL)
    if not m:
        raise ValueError(f"prompts/{name}.md has no part {part!r}")
    return m.group(1)


def render(template: str, **values: object) -> str:
    """Replace {name} placeholders only (JSON braces in prompts are left alone)."""
    for k, v in values.items():
        template = template.replace("{" + k + "}", str(v))
    return template
