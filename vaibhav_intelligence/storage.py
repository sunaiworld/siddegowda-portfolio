"""History-preserving JSON storage layer for the Vaibhav AI knowledge base."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from vaibhav_intelligence.config import (
    FEATURES_JSON,
    PROMPTS_JSON,
    STATE_JSON,
    TOOLS_JSON,
    VIDEOS_JSON,
    ensure_dirs,
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_list(path: str) -> list[dict[str, Any]]:
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, list):
        return data
    raise ValueError(f"Expected JSON list in {path}, got {type(data).__name__}")


def _load_dict(path: str) -> dict[str, Any]:
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        return data
    raise ValueError(f"Expected JSON object in {path}, got {type(data).__name__}")


def _atomic_write(path: str, payload: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


@dataclass
class KnowledgeBase:
    """In-memory view of the five persistent JSON files."""

    videos: list[dict[str, Any]] = field(default_factory=list)
    prompts: list[dict[str, Any]] = field(default_factory=list)
    features: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    state: dict[str, Any] = field(default_factory=dict)

    videos_path: str = VIDEOS_JSON
    prompts_path: str = PROMPTS_JSON
    features_path: str = FEATURES_JSON
    tools_path: str = TOOLS_JSON
    state_path: str = STATE_JSON

    @classmethod
    def load(cls, data_dir: str | None = None) -> "KnowledgeBase":
        if data_dir is None:
            ensure_dirs()
            vp, pp, fp, tp, sp = VIDEOS_JSON, PROMPTS_JSON, FEATURES_JSON, TOOLS_JSON, STATE_JSON
        else:
            os.makedirs(data_dir, exist_ok=True)
            vp = os.path.join(data_dir, "videos.json")
            pp = os.path.join(data_dir, "prompts.json")
            fp = os.path.join(data_dir, "features.json")
            tp = os.path.join(data_dir, "tools.json")
            sp = os.path.join(data_dir, "state.json")
        return cls(
            videos=_load_list(vp),
            prompts=_load_list(pp),
            features=_load_list(fp),
            tools=_load_list(tp),
            state=_load_dict(sp),
            videos_path=vp,
            prompts_path=pp,
            features_path=fp,
            tools_path=tp,
            state_path=sp,
        )

    def save(self) -> None:
        self.state["last_saved_utc"] = utc_now_iso()
        self.state["counts"] = {
            "videos": len(self.videos),
            "prompts": len(self.prompts),
            "features": len(self.features),
            "tools": len(self.tools),
        }
        _atomic_write(self.videos_path, self.videos)
        _atomic_write(self.prompts_path, self.prompts)
        _atomic_write(self.features_path, self.features)
        _atomic_write(self.tools_path, self.tools)
        _atomic_write(self.state_path, self.state)

    def video_ids(self) -> set[str]:
        return {str(v.get("video_id", "")).strip() for v in self.videos if v.get("video_id")}

    def next_prompt_id(self) -> str:
        max_num = 0
        for p in self.prompts:
            pid = str(p.get("prompt_id", ""))
            if pid.startswith("VS-P"):
                try:
                    max_num = max(max_num, int(pid[4:]))
                except ValueError:
                    pass
        return f"VS-P{max_num + 1:03d}"
