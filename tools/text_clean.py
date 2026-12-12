"""Strip page furniture (nav bars, logos, cookie/footer lines) from scraped text before chunking.
Conservative: a line holding a digit or currency sign is never dropped."""
import re

_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_FURNITURE = re.compile(
    r"cookie|accept all|skip to (?:main )?content|all rights reserved|©|privacy policy|terms of (?:service|use)"
    r"|sign up|log ?in|subscribe|newsletter|follow us|back to top", re.IGNORECASE)


def clean_page_text(text: str) -> str:
    out: list[str] = []
    for raw in text.splitlines():
        line = _IMG.sub("", raw)
        n_links = len(_LINK.findall(line))
        stripped = _LINK.sub(r"\1", line).strip()
        if not stripped:
            if out and out[-1]:
                out.append("")
            continue
        has_num = re.search(r"\d|[$€£₹%]", re.sub(r"\b(?:19|20)\d{2}\b", "", stripped))  # a bare year is not a fact
        is_sentence = re.search(r"[a-z][^.!?]*[.!?]\s*$", stripped)
        if not has_num:
            if len(stripped) < 120 and _FURNITURE.search(stripped):
                continue  # cookie notice, footer, sign-up prompt (a notice is a sentence too)
            if not is_sentence and (n_links >= 3 or (n_links >= 1 and len(stripped.split()) <= 3
                                                     and not stripped.startswith("#"))):
                continue  # nav bar or lone link
        if out and out[-1] == stripped:
            continue
        out.append(stripped)
    return "\n".join(out).strip()
