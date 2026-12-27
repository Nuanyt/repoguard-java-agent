"""P3 内置能力（skills）适配层。"""

from .loader import (
    BUILTIN_SKILLS_DIR,
    SKILL_SCHEMA_NAME,
    SKILLS_STATE_RELATIVE,
    SkillError,
    SkillRegistry,
)

__all__ = [
    "BUILTIN_SKILLS_DIR",
    "SKILL_SCHEMA_NAME",
    "SKILLS_STATE_RELATIVE",
    "SkillError",
    "SkillRegistry",
]
