"""Tolerant JSON extraction from model output."""
from __future__ import annotations

import json
import re

from planner.errors import BadModelOutput


def extract_json(text: str, model_id: str = "?") -> dict:
    t = text.strip()
    t = re.sub(r"^<think>.*?</think>", "", t, flags=re.S).strip()  # reasoning models
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        start = t.find("{")
        end = t.rfind("}")
        if start < 0 or end <= start:
            raise BadModelOutput(model_id, f"no JSON object in output: {text[:120]!r}")
        snippet = t[start:end + 1]
        snippet = re.sub(r",\s*([}\]])", r"\1", snippet)  # trailing commas
        try:
            obj = json.loads(snippet)
        except json.JSONDecodeError as e:
            raise BadModelOutput(model_id, f"invalid JSON ({e}); output starts {text[:120]!r}")
    if not isinstance(obj, dict):
        raise BadModelOutput(model_id, "JSON output is not an object")
    return obj
