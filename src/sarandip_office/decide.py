# SPDX-License-Identifier: AGPL-3.0-only
"""The decision hook.

Every transcript passes through a Decider before it goes to your agent. The open server ships only the
pass-through: everything a person says to the device after the wake word, the button or the touch pad is
forwarded.

Deciding what is company business and what to drop is the job of Sarandip's per-company model, which is not
part of this repository. To plug in your own logic, write a class with `decide(utterance) -> Decision` and set
SARANDIP_DECIDER="your_package.module:YourClass".
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass


@dataclass(frozen=True)
class Utterance:
    text: str
    device_id: str
    language: str
    turn_id: str


@dataclass(frozen=True)
class Decision:
    forward: bool
    reason: str = ""


class Decider:
    def decide(self, utterance: Utterance) -> Decision:
        raise NotImplementedError


class PassThroughDecider(Decider):
    """Forward everything. This is the default and the whole of the open decision logic."""

    def decide(self, utterance: Utterance) -> Decision:
        return Decision(True, "passthrough")


def load_decider(spec: str) -> Decider:
    if spec in ("", "passthrough"):
        return PassThroughDecider()
    module, _, attr = spec.partition(":")
    try:
        obj = getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError, ValueError) as exc:
        raise RuntimeError(f"cannot load decider {spec!r}") from exc
    return obj() if isinstance(obj, type) else obj
