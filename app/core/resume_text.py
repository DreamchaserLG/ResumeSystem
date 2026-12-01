"""Restore text for reading while keeping evidence fragments and offsets intact."""
import re

from app.parsing.paragraphs import SUBHEADING, paragraph_start

# Layout sometimes inserts spaces between adjacent CJK characters or punctuation.
_CJK = r"\u3400-\u9fff\uf900-\ufaff"
_LAYOUT_SPACE = re.compile(rf"(?<=[{_CJK}，。！？、；：]) (?=[{_CJK}，。！？、；：（）])")


def join_resume_text(parts):
    runs = []
    pending_break = False
    for part in parts:
        for line in part.splitlines():
            line = _LAYOUT_SPACE.sub("", re.sub(r"\s+", " ", line).strip())
            if not line:
                pending_break = bool(runs)
                continue
            if runs:
                previous = runs[-1]
                if pending_break or paragraph_start(line) or SUBHEADING.fullmatch(previous):
                    runs.append("\n")
                elif previous.endswith("\u00ad"):
                    runs[-1] = previous[:-1]
                elif (previous[-1:].isascii() and previous[-1:].isalnum()
                      and line[0].isascii() and line[0].isalnum()):
                    runs.append(" ")
                elif previous[-1:] in ".!?,;" and line[0].isascii() and line[0].isalpha():
                    runs.append(" ")
            runs.append(line)
            pending_break = False
    return "".join(runs)


def source_paragraph_text(value, paragraph_start):
    return "\n" + value if paragraph_start else value

