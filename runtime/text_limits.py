"""One request profile for fresh B development runs. No global mutation of legacy caps."""
from contextlib import contextmanager
from contextvars import ContextVar

_expanded = ContextVar("b_expanded_text", default=False)
expanded = _expanded.get

# First item is an input guard in UTF-8 bytes. Second is requested output TOKENS.
# SkillOpt at 0d4e5f1 uses 16384 for patch reflection and meta_skill.
DEV_CAPS = {
    "extract": (65536, 4096),
    "manager": (131072, 8192),
    "proposal": (131072, 4096),
    "reflect": (393216, 16384),  # 384 KiB for the combined evidence, including history
    "edit": (262144, 16384),
    "meta": (262144, 16384),
    "embed": (8192, 0),
}


@contextmanager
def development():
    token = _expanded.set(True)
    try:
        yield
    finally:
        _expanded.reset(token)


def envelope(stage, legacy):
    return DEV_CAPS.get(stage, legacy) if expanded() else legacy


def input_bytes(request):
    if "messages" in request:
        return sum(len(m["content"].encode("utf-8")) + 16 for m in request["messages"])
    return len(request["text"].encode("utf-8"))
