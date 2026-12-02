# SPDX-License-Identifier: AGPL-3.0-only
"""The decision hook.

Every transcript passes through a Decider before it goes to your agent:

  * `source == "turn"`     a question after the wake word, the button or the touch pad;
  * `source == "ambient"`  a speech segment heard while ambient listening is on for that device
                           (opt-in per device, see README "Ambient listening").

The open server ships two deciders:

  passthrough  (default) forwards everything. For ambient listening this means every transcribed segment goes
               to your agent. That is a legitimate choice for a small team that has agreed to it; it is a
               heavy one for a shared office.
  keywords     a trivial rule example: ambient segments are forwarded only when they contain one of
               SARANDIP_DECIDER_KEYWORDS (comma-separated, case-insensitive). Questions are always forwarded.

Deciding what is company business and what to drop is the job of Sarandip's per-company relevance model, which
is part of the hosted service and not of this repository. To plug in your own logic, write a class with
`decide(utterance) -> Decision` and set SARANDIP_DECIDER="your_package.module:YourClass"
(the class may take `Settings` as its only constructor argument, or nothing).
"""

from __future__ import annotations

import importlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Utterance:
    text: str
    device_id: str
    language: str
    turn_id: str
    source: str = "turn"  # "turn" | "ambient"


@dataclass(frozen=True)
class Decision:
    forward: bool
    reason: str = ""  # short code; for ambient it is echoed to the device as reason_code (never text)


class Decider:
    def decide(self, utterance: Utterance) -> Decision:
        raise NotImplementedError


class PassThroughDecider(Decider):
    """Forward everything. This is the default and the whole of the open decision logic."""

    def decide(self, utterance: Utterance) -> Decision:
        return Decision(True, "passthrough")


class KeywordDecider(Decider):
    """Example rule: ambient speech is forwarded only if it mentions a configured keyword."""

    def __init__(self, keywords: list[str]) -> None:
        self.keywords = [k.casefold() for k in keywords if k.strip()]
        if not self.keywords:
            raise RuntimeError("SARANDIP_DECIDER=keywords needs SARANDIP_DECIDER_KEYWORDS")

    def decide(self, utterance: Utterance) -> Decision:
        if utterance.source != "ambient":
            return Decision(True, "question")
        text = utterance.text.casefold()
        if any(k in text for k in self.keywords):
            return Decision(True, "keyword")
        return Decision(False, "no_keyword")


def safe_reason(reason: str) -> str:
    """A decider's reason becomes a device-visible code: keep it short and non-textual."""
    return reason if re.fullmatch(r"[a-z0-9_]{1,32}", reason or "") else "decider"


def load_decider(spec: str, settings=None) -> Decider:
    if spec in ("", "passthrough"):
        return PassThroughDecider()
    if spec == "keywords":
        return KeywordDecider(list(getattr(settings, "decider_keywords", []) or []))
    module, _, attr = spec.partition(":")
    try:
        obj = getattr(importlib.import_module(module), attr)
    except (ImportError, AttributeError, ValueError) as exc:
        raise RuntimeError(f"cannot load decider {spec!r}") from exc
    if not isinstance(obj, type):
        return obj
    try:
        return obj(settings)
    except TypeError:
        return obj()
