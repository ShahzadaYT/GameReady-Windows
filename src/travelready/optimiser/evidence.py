"""evidence.py — how well a recommendation's evidence fits the device in hand.

A recommendation is evidence about one or more specific devices. ROG Ally Life
says it tests its ROG Ally posts on the Z1 Extreme Ally and the Ally X; a
profile someone recorded by hand names the device it was recorded for. Neither
says anything about a Ryzen Z1 Ally, which has a third of the GPU, or about an
Xbox Ally built on a different chip.

So every profile is matched against the device TravelReady is running on, and
the match has one of four tiers:

``same_device``   the evidence covers this exact device class
``same_apu``      a sibling with the same APU but different memory or battery
                  (Z1 Extreme Ally <-> Ally X)
``same_family``   the same product line on a different APU
                  (Ally X <-> Ryzen Z1 Ally; Xbox Ally X <-> Xbox Ally)
``other``         anything else, including a device TravelReady did not recognise

The tier decides the evidence status shown to the user and the safety class
the device dimension contributes. Only ``same_device`` can ever be SAFE. A
sibling is CAUTION — shown, never applied — and everything further away is
MANUAL: reference only. There is no percentage and no "close enough".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union

from .model import (
    CAUTION, DEVICE_ROG_ALLY, DEVICE_ROG_ALLY_X, DEVICE_ROG_ALLY_Z1,
    DEVICE_ROG_XBOX_ALLY, DEVICE_ROG_XBOX_ALLY_X, DEVICE_UNKNOWN, KNOWN_DEVICES,
    MANUAL, RESEARCH_REQUIRED, SAFE, device_name,
)

# --------------------------------------------------------------------------
# what the devices are
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class DeviceFacts:
    """Published specifications used to explain a mismatch.

    From ASUS's specification pages, except the Ryzen Z1 Ally, whose figures
    come from secondary sources. Used only in explanations, never in a
    calculation.
    """

    apu: str
    ram_gb: int
    battery_wh: int


DEVICE_FACTS: Dict[str, DeviceFacts] = {
    DEVICE_ROG_ALLY: DeviceFacts("Ryzen Z1 Extreme", 16, 40),
    DEVICE_ROG_ALLY_Z1: DeviceFacts("Ryzen Z1", 16, 40),
    DEVICE_ROG_ALLY_X: DeviceFacts("Ryzen Z1 Extreme", 24, 80),
    DEVICE_ROG_XBOX_ALLY: DeviceFacts("Ryzen Z2 A", 16, 60),
    DEVICE_ROG_XBOX_ALLY_X: DeviceFacts("Ryzen AI Z2 Extreme", 24, 80),
}

#: Product lines. Two devices share a tier above ``other`` only inside one
#: line: a Legion Go also has a Z1 Extreme, but a different screen, cooling
#: and power design, so it is not treated as a sibling of the Ally X.
FAMILIES: Tuple[Tuple[str, ...], ...] = (
    (DEVICE_ROG_ALLY, DEVICE_ROG_ALLY_Z1, DEVICE_ROG_ALLY_X),
    (DEVICE_ROG_XBOX_ALLY, DEVICE_ROG_XBOX_ALLY_X),
)


def _family_of(device: str) -> Tuple[str, ...]:
    for family in FAMILIES:
        if device in family:
            return family
    return ()


def same_apu(a: str, b: str) -> bool:
    """Siblings: same product line and the same APU."""
    if a == b or not _family_of(a) or _family_of(a) != _family_of(b):
        return False
    fa, fb = DEVICE_FACTS.get(a), DEVICE_FACTS.get(b)
    return bool(fa and fb and fa.apu == fb.apu)


def same_family(a: str, b: str) -> bool:
    return a != b and bool(_family_of(a)) and _family_of(a) == _family_of(b)


# --------------------------------------------------------------------------
# tiers and statuses
# --------------------------------------------------------------------------

TIER_SAME_DEVICE = "same_device"
TIER_SAME_APU = "same_apu"
TIER_SAME_FAMILY = "same_family"
TIER_OTHER = "other"
TIER_NOT_STATED = "not_stated"

#: Evidence statuses, in the order evidence strengthens. Verified needs a
#: measurement on the device, which arrives with the benchmark harness; until
#: then nothing is labelled Verified.
STATUS_VERIFIED = "Verified"
STATUS_COMMUNITY_TESTED = "Community Tested"
STATUS_COMPATIBLE_ESTIMATE = "Compatible Estimate"
STATUS_UNVERIFIED = "Unverified"

_TIER_STATUS = {
    TIER_SAME_DEVICE: STATUS_COMMUNITY_TESTED,
    TIER_SAME_APU: STATUS_COMPATIBLE_ESTIMATE,
    TIER_SAME_FAMILY: STATUS_UNVERIFIED,
    TIER_OTHER: STATUS_UNVERIFIED,
    TIER_NOT_STATED: STATUS_UNVERIFIED,
}

_TIER_SAFETY = {
    TIER_SAME_DEVICE: SAFE,
    TIER_SAME_APU: CAUTION,
    TIER_SAME_FAMILY: MANUAL,
    TIER_OTHER: MANUAL,
    TIER_NOT_STATED: RESEARCH_REQUIRED,
}


@dataclass(frozen=True)
class DeviceMatch:
    """How a profile's evidence relates to the device it would be applied on."""

    tier: str
    target: str
    evidenced_on: Tuple[str, ...]
    reason: str

    @property
    def status(self) -> str:
        return _TIER_STATUS[self.tier]

    @property
    def safety(self) -> str:
        return _TIER_SAFETY[self.tier]

    @property
    def exact(self) -> bool:
        return self.tier == TIER_SAME_DEVICE

    def tested_on(self) -> str:
        """``"ROG Ally (Ryzen Z1 Extreme) and ROG Ally X"`` — for one line of UI."""
        return _names(self.evidenced_on) or "an unstated device"

    def badge(self, source: str = "") -> str:
        """One plain sentence for the review screen. No percentages."""
        if self.tier == TIER_SAME_DEVICE:
            by = f"by {source} " if source else ""
            return f"Tested {by}on {device_name(self.target)}"
        if self.tier == TIER_SAME_APU:
            return "Tested on similar hardware — check the result"
        if self.tier == TIER_NOT_STATED:
            return "The source does not say which device it tested on"
        return "Not tested on your hardware — shown for reference"

    def to_dict(self) -> dict:
        return {
            "tier": self.tier,
            "status": self.status,
            "safety": self.safety,
            "target": self.target,
            "evidenced_on": list(self.evidenced_on),
            "reason": self.reason,
        }


def _names(devices: Iterable[str]) -> str:
    names = [device_name(d) for d in devices]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _differences(evidence: str, target: str) -> str:
    """``"24 GB and an 80 Wh battery, against 16 GB and 40 Wh here"``."""
    fe, ft = DEVICE_FACTS.get(evidence), DEVICE_FACTS.get(target)
    if not fe or not ft:
        return ""
    parts = []
    if fe.ram_gb != ft.ram_gb:
        parts.append(f"{fe.ram_gb} GB of memory against {ft.ram_gb} GB here")
    if fe.battery_wh != ft.battery_wh:
        parts.append(f"an {fe.battery_wh} Wh battery against {ft.battery_wh} Wh here")
    return "; ".join(parts)


def match_device(evidence: Union[str, Sequence[str], None], target: str) -> DeviceMatch:
    """Match a profile's evidence against the device it would run on.

    ``evidence`` is the device class (or classes) the profile was evidenced on;
    ``target`` is the device TravelReady is running on, or ``unknown``.
    """
    if isinstance(evidence, str):
        devices = [evidence] if evidence.strip() else []
    else:
        devices = [str(d) for d in (evidence or []) if str(d).strip()]
    devices = [d.strip().lower() for d in devices]
    target = str(target or "").strip().lower() or DEVICE_UNKNOWN
    known = tuple(d for d in devices if d in KNOWN_DEVICES)

    if not devices:
        return DeviceMatch(TIER_NOT_STATED, target, (),
                           "Profile does not say which device it is for.")
    if not known:
        return DeviceMatch(TIER_NOT_STATED, target, tuple(devices),
                           f"Profile targets an unrecognised device "
                           f"('{', '.join(devices)}').")

    if target in known:
        others = [d for d in known if d != target]
        also = f" (also {_names(others)})" if others else ""
        return DeviceMatch(TIER_SAME_DEVICE, target, known,
                           f"The evidence covers {device_name(target)}, the device "
                           f"this is running on{also}.")

    sibling = next((d for d in known if same_apu(d, target)), None)
    if sibling is not None:
        apu = DEVICE_FACTS[target].apu
        diff = _differences(sibling, target)
        detail = f": {diff}" if diff else ""
        return DeviceMatch(TIER_SAME_APU, target, known,
                           f"Tested on {_names(known)}, which has the same {apu} as "
                           f"this {device_name(target)} but different hardware around "
                           f"it{detail}. Check the result before relying on it; it "
                           f"is not applied automatically.")

    relative = next((d for d in known if same_family(d, target)), None)
    if relative is not None:
        theirs = DEVICE_FACTS.get(relative)
        mine = DEVICE_FACTS.get(target)
        chips = (f" ({theirs.apu}, not this device's {mine.apu})"
                 if theirs and mine else "")
        return DeviceMatch(TIER_SAME_FAMILY, target, known,
                           f"Tested on {_names(known)}{chips}. A different chip "
                           f"needs its own testing, so this is shown for reference "
                           f"and not applied automatically.")

    if target == DEVICE_UNKNOWN:
        return DeviceMatch(TIER_OTHER, target, known,
                           f"Tested on {_names(known)}. This device was not "
                           f"recognised as one of those, so the profile is shown "
                           f"for reference only. If the device is wrong, choose it "
                           f"in Settings.")
    return DeviceMatch(TIER_OTHER, target, known,
                       f"Tested on {_names(known)}, not on {device_name(target)}. "
                       f"Similar hardware is not the same hardware, so this is not "
                       f"applied automatically.")
