"""Fixed public K1 replay catalog and deterministic, non-mastery replay rules.

P1 does not call any model, does not score free-text semantics for real and never
grants independent mastery. Direction is checked by program from frozen task
conditions; the semantic reason item is explicitly recorded as unclear.
"""

import math
from typing import Any

from .hashing import request_fingerprint

KNOWLEDGE_VERSION = "training-loop-k1@1"
RUBRIC_VERSION = "K1@1"
SKILL = "K1"
REPLAY_MODE = "replay"

_K1_RAW = [
    {
        "key": "k1-replay-a",
        "target": "待核实",
        "before": 0.20,
        "after": 0.40,
        "prompt": (
            "示意语料中，目标词为「待核实」。两次预测中它都没排第一，"
            "但模型给它的概率从 20% 变成 40%。损失怎样变化？写下方向和理由。"
        ),
    },
    {
        "key": "k1-replay-b",
        "target": "到账",
        "before": 0.15,
        "after": 0.55,
        "prompt": "退款记录中，目标词为「到账」。它的概率从 15% 升到 55%。损失怎样变化？写下你的理由。",
    },
    {
        "key": "k1-replay-c",
        "target": "已取消",
        "before": 0.70,
        "after": 0.30,
        "prompt": "同一语境下，目标词「已取消」的概率从 70% 降到 30%。损失怎样变化？写下方向和理由。",
    },
    {
        "key": "k1-replay-d",
        "target": "加急",
        "before": 0.50,
        "after": 0.10,
        "prompt": "工单备注里，目标词「加急」的概率从 50% 降到 10%。损失怎样变化？写下方向和理由。",
    },
    {
        "key": "k1-replay-e",
        "target": "已完成",
        "before": 0.30,
        "after": 0.60,
        "prompt": "工单分类语境中，目标词「已完成」的概率从 30% 升到 60%。损失怎样变化？写下你的理由。",
    },
]

CONTROLS = ["direction", "text", "help", "submit"]

HELP_CONTENT = {
    "hint": (
        "提示：交叉熵损失写作 L = -ln(p)，其中 p 是模型分给目标词本身的概率。"
        "先核对题目给的是不是目标词的概率，再比较这个 p 前后的高低；请自己算出方向。"
    ),
    "example": (
        "示例参照：损失由 -ln(p) 给出，例如 p 等于 0.5 时 -ln(0.5) 约为 0.693。"
        "你可以把 0.693 当作中间参照点，再代入当前题面自己的概率变化。"
    ),
    "review": (
        "回顾：损失衡量模型给正确目标词分配的概率偏差，不等于「目标词有没有排第一」。"
        "命中概率最高的词没变时，目标词概率的变化仍可能改变损失。"
    ),
}

ASK_REPLAY_MESSAGE = (
    "（回放说明）分析这类问题时，先确认题目给的是目标词本身的概率还是其他候选词的概率，"
    "再对照目标概率与损失的关系推理。当前为 P1 固定回放，不调用真实模型，也不授予掌握结论。"
)


def expected_direction(before: float, after: float) -> str:
    for value in (before, after):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("probability must be a finite number")
        if not math.isfinite(value) or not 0 < value < 1:
            raise ValueError("probability out of range")
    if before == after:
        raise ValueError("before and after must differ")
    return "up" if after < before else "down"


def condition_fingerprint(entry: dict[str, Any]) -> str:
    return request_fingerprint(
        {
            "skill": SKILL,
            "template": "k1-loss-replay-v1",
            "target": entry["target"],
            "before": entry["before"],
            "after": entry["after"],
            "prompt": entry["prompt"],
        }
    )


def build_catalog() -> list[dict[str, Any]]:
    items = []
    for raw in _K1_RAW:
        direction = expected_direction(raw["before"], raw["after"])
        item = {
            "key": raw["key"],
            "skill": SKILL,
            "kind": "assessment",
            "rubric_version": RUBRIC_VERSION,
            "knowledge_version": KNOWLEDGE_VERSION,
            "prompt": raw["prompt"],
            "controls": list(CONTROLS),
            "condition_fingerprint": condition_fingerprint(raw),
            "private_spec": {
                "target": raw["target"],
                "before": raw["before"],
                "after": raw["after"],
                "expected_direction": direction,
                "rubric": RUBRIC_VERSION,
                "items": ["direction", "reason"],
                "mode": REPLAY_MODE,
            },
        }
        items.append(item)
    return items


CATALOG = build_catalog()


def pick_catalog_entry(exclude_fingerprints: set[str] | None = None, avoid_fingerprint: str | None = None) -> dict[str, Any]:
    exclude = set(exclude_fingerprints or set())
    if avoid_fingerprint:
        exclude.add(avoid_fingerprint)
    for item in CATALOG:
        if item["condition_fingerprint"] not in exclude:
            return item
    for item in CATALOG:
        if item["condition_fingerprint"] != avoid_fingerprint:
            return item
    return CATALOG[0]


def help_content(kind: str) -> str:
    if kind not in HELP_CONTENT:
        raise ValueError("unsupported help kind")
    return HELP_CONTENT[kind]


def compute_help_state(exposures: list[dict[str, Any]], declared_help: str | None = None) -> str:
    declared = declared_help or "none"
    if declared in ("external", "external_help"):
        return "external"
    active = [
        e for e in exposures if e.get("delivery_status") in ("delivered", "unknown", "requested")
    ]
    if declared == "unknown" or any(e.get("delivery_status") in ("unknown", "requested") for e in active):
        return "unknown"
    delivered_kinds = {e["kind"] for e in active if e.get("delivery_status") == "delivered"}
    if delivered_kinds:
        if len(delivered_kinds) == 1:
            return next(iter(delivered_kinds))
        return "mixed"
    if declared in ("hint", "example", "review"):
        return declared
    return "none"


def compute_replay_assessment(attempt: dict[str, Any], private_spec: dict[str, Any]) -> dict[str, Any]:
    before = private_spec["before"]
    after = private_spec["after"]
    expected = expected_direction(before, after)
    if expected != private_spec.get("expected_direction"):
        direction_ok = None
    else:
        direction_ok = attempt["direction"] == expected
    direction_item = "met" if direction_ok else "unmet"
    items = [
        {"id": "direction", "result": direction_item},
        {"id": "reason", "result": "unclear"},
    ]
    help_state = attempt.get("help_state", "none")
    declared = attempt.get("declared_help", "none")
    withdrawn = bool(attempt.get("withdrawn", False))
    guessed = bool(attempt.get("guessed", False)) or declared == "guessed"
    novel = bool(attempt.get("novel", True))
    if withdrawn or guessed or help_state == "unknown" or not novel:
        classification = "review"
    elif direction_ok is False:
        classification = "partial"
    else:
        classification = "pending"
    if classification not in ("pending", "partial", "review"):
        classification = "pending"
    return {
        "mode": REPLAY_MODE,
        "rubric": RUBRIC_VERSION,
        "items": items,
        "classification": classification,
        "uncertainty": "p1_replay_unscored_reason",
    }


def submit_feedback_message(assessment: dict[str, Any], attempt: dict[str, Any]) -> str:
    direction_result = assessment["items"][0]["result"]
    classification = assessment["classification"]
    if attempt.get("withdrawn"):
        return "（回放）该作答已按更正撤回相关推断，请完成当前复核题。"
    help_state = attempt.get("help_state", "none")
    prefix = "（回放评分替身，非真实模型评分，不授予掌握）"
    if direction_result == "met":
        base = "程序核对：损失方向判断一致"
    else:
        base = "程序核对：损失方向判断不一致"
    if help_state != "none":
        return f"{prefix}{base}。本题有已记录的帮助或声明，建议在新题上验证。"
    if classification == "review":
        return f"{prefix}{base}。本次依据按规则标记为复核，请换题再试。"
    if classification == "partial":
        return f"{prefix}{base}。P1 回放不做真实理由评分，请核对目标概率与损失的关系。"
    return f"{prefix}{base}。理由项在 P1 回放中暂缓判定，暂不授予掌握结论。"
