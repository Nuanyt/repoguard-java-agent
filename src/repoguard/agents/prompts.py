"""Prompt 模板加载与可复现的 Prompt hash（T3-1）。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[3]
PROMPTS_DIR = PROJECT_ROOT / "prompts"
SCHEMAS_DIR = PROJECT_ROOT / "schemas"

PLANNER_PROMPT_NAME = "planner_v1.md"


def normalize_prompt_text(text: str) -> str:
    """统一换行并去除首尾空白，保证 Windows/Linux 上 hash 可复现。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return normalized + "\n"


def compute_prompt_hash(text: str) -> str:
    """返回 ``sha256:<hex>`` 格式的 Prompt 文本 hash（基于规范化文本）。"""
    payload = normalize_prompt_text(text).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True)
class PromptTemplate:
    name: str
    version: str
    text: str
    hash: str

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "version": self.version,
            "hash": self.hash,
        }


def serialize_untrusted_payload(payload: Any) -> str:
    """Serialize untrusted JSON for prompt embedding without closing-tag breakout.

    ``json.dumps`` deliberately leaves ``<``/``>`` literal. Escaping them as
    JSON unicode escapes keeps the payload semantically identical after parsing
    while ensuring code/comments containing ``</untrusted_data>`` cannot break
    out of the data boundary in the prompt.
    """
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return (
        encoded.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
    )


def wrap_untrusted_data(payload: Any) -> str:
    """Wrap serialized untrusted data in explicit data-only delimiters."""
    return "<untrusted_data>\n" + serialize_untrusted_payload(payload) + "\n</untrusted_data>"


def load_prompt_template(
    name: str = PLANNER_PROMPT_NAME,
    *,
    prompts_dir: str | Path | None = None,
) -> PromptTemplate:
    """加载 ``prompts/`` 下的 Markdown 模板并计算稳定 hash。"""
    filename = Path(name)
    if filename.name != name or filename.suffix != ".md":
        raise ValueError("prompt name must be a Markdown filename inside prompts/")
    base_dir = (Path(prompts_dir) if prompts_dir is not None else PROMPTS_DIR).resolve()
    path = (base_dir / filename).resolve()
    if path.parent != base_dir:
        raise ValueError("prompt path must stay inside prompts directory")
    if not path.is_file():
        raise FileNotFoundError(f"prompt template not found: {filename}")
    text = normalize_prompt_text(path.read_text(encoding="utf-8"))
    stem = path.stem
    version = stem.rsplit("_", 1)[-1] if "_" in stem else "v1"
    return PromptTemplate(
        name=stem,
        version=version,
        text=text,
        hash=compute_prompt_hash(text),
    )


def load_schema(name: str, *, schemas_dir: str | Path | None = None) -> dict:
    """加载 ``schemas/`` 下的 JSON Schema 文件。"""
    filename = Path(name)
    if filename.name != name or filename.suffix != ".json":
        raise ValueError("schema name must be a JSON filename inside schemas/")
    base_dir = (Path(schemas_dir) if schemas_dir is not None else SCHEMAS_DIR).resolve()
    path = (base_dir / filename).resolve()
    if path.parent != base_dir:
        raise ValueError("schema path must stay inside schemas directory")
    if not path.is_file():
        raise FileNotFoundError(f"schema file not found: {filename}")
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("schema file must contain a JSON object")
    return data
