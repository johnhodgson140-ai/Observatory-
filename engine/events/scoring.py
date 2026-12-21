"""How exciting is an event? Plain sums, no language model, always with reasons."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import numpy as np

from engine.config import Scoring


@dataclass(frozen=True)
class Relevance:
    value: float
    reason: str


def scale(value: float, points: Sequence[tuple[float, float]]) -> float:
    """Straight lines between (value, strength) points, flat beyond the ends."""
    return float(np.interp(value, [p[0] for p in points], [p[1] for p in points]))


def rarity(
    strength: float,
    history: Sequence[tuple[datetime, float]],
    at: datetime,
    kind: str,
    needed: int,
) -> tuple[float, str]:
    """Compared with earlier events of the same type in this engine's own log."""
    if len(history) < needed:
        return strength, (
            f"rarity from fixed thresholds until the log has {needed} earlier events of this type "
            f"(now {len(history)})"
        )
    weaker = sum(old < strength for _, old in history) / len(history)
    as_strong = [when for when, old in history if old >= strength]
    since = max(as_strong) if as_strong else min(when for when, _ in history)
    days = (at - since).days
    if days >= 2:
        return weaker, f"strongest {kind} in {days} days"
    return weaker, f"stronger than {weaker:.0%} of the {len(history)} earlier ones in the log"


def excitement(
    strength: float,
    strength_reason: str,
    rare: tuple[float, str],
    relevance: Relevance | None,
    status: str,
    weights: Scoring,
) -> tuple[float, list[str]]:
    parts = [(weights.strength, strength), (weights.rarity, rare[0])]
    reasons = [strength_reason, rare[1]]
    if relevance:
        parts.append((weights.relevance, relevance.value))
        reasons.append(relevance.reason)
    score = sum(w * v for w, v in parts) / sum(w for w, _ in parts)
    if status == "candidate":
        score *= weights.candidate_factor
        reasons.append("scored lower because it is not confirmed")
    elif status == "retracted":
        return 0.0, ["withdrawn by its source"]
    return round(min(max(score, 0), 1), 2), reasons
