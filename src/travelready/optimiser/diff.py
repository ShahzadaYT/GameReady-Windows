"""diff.py — compare a profile's recommendations with the game's current settings.

Read-only. Produces a :class:`~travelready.optimiser.model.ChangePlan` in which
every entry carries an explicit safety classification and the reason for it, so
the UI can always show exactly what would change and exactly why anything is
being withheld.
"""

from __future__ import annotations

from typing import List, Optional, Sequence

from ..library import GameEntry
from .inspector import Inspection, inspect_game
from .evidence import match_device
from .model import (
    BLOCKED, CATEGORY_DEVICE, CAUTION, MANUAL, RESEARCH_REQUIRED, SAFE,
    ChangePlan, GameProfile, ProposedChange, SettingValue, category_of,
    device_name,
)
from .profiles import ProfileStore
from .rogallylife.capability import SCOPE_GAME, capability_for
from .safety import classify_target


def resolve_target(target_device: Optional[str]) -> str:
    """The device a plan is for. ``None`` means the device GameReady is
    running on — detected, or chosen by the user — never a fixed model."""
    if target_device:
        return str(target_device)
    from ..device import current_device_class

    return current_device_class()


def build_plan(entry: GameEntry, profile: Optional[GameProfile],
               inspection: Optional[Inspection] = None,
               target_device: Optional[str] = None) -> ChangePlan:
    """Compare ``profile`` with the game's current settings.

    Never writes, never launches anything, and never returns a SAFE change for
    a setting whose file, key or device it could not fully vet.
    """
    target_device = resolve_target(target_device)
    plan = ChangePlan(game_name=entry.name, profile=profile, target_device=target_device)
    if profile is None:
        plan.warnings.append(
            "No ROG Ally Life profile is installed for this game, so there is "
            "nothing to compare against.")
        return plan

    inspection = inspection if inspection is not None else inspect_game(entry)
    plan.config_files = [f.path for f in inspection.files if f.readable]
    plan.warnings.extend(inspection.warnings)

    plan.device_match = match_device(profile.evidence_devices, target_device)
    if not plan.device_match.exact:
        plan.warnings.append(plan.device_match.reason)

    for rec in profile.recommendations:
        current = inspection.current(rec.key)
        holder = inspection.file_for(rec.key)
        file_path = holder.path if holder else ""
        section = config_key = ""
        if holder is not None and holder.schema is not None:
            mapping = holder.schema.mapping_for(rec.key)
            if mapping is not None:
                section, config_key = mapping.section, mapping.config_key

        capability = capability_for(rec.key)
        if rec.category == CATEGORY_DEVICE:
            safety, reason = MANUAL, (
                rec.note or
                "Device-wide setting. TravelReady shows it so you can apply it "
                "yourself; it does not change TDP, fan, VRAM, Armoury Crate, "
                "Adrenalin or Windows power settings.")
        elif capability is not None and not capability.automatable:
            # The capability registry is the authority on whether TravelReady
            # knows how to write a setting at all. A source may recommend it and
            # the file may be perfectly safe to edit, and it is still manual
            # until there is a validated mapping for the key.
            safety, reason = MANUAL, (
                capability.note or
                f"TravelReady has no validated way to change '{rec.key}' "
                f"automatically. Apply it in the game.")
        elif not file_path:
            safety, reason = RESEARCH_REQUIRED, (
                "This game's configuration file for this setting was not found, "
                "so the current value cannot be read or changed.")
        else:
            verdict = classify_target(rec.key, rec.value, file_path,
                                      profile.evidence_devices, target_device,
                                      must_exist=True, check_content=True)
            safety, reason = verdict.safety, verdict.reason
            if safety == SAFE and not config_key:
                safety, reason = RESEARCH_REQUIRED, (
                    "The configuration key for this setting is not known in this "
                    "file's format.")

        plan.changes.append(ProposedChange(
            key=rec.key,
            current=current,
            recommended=rec.value,
            safety=safety,
            reason=reason,
            category=rec.category,
            file_path=file_path,
            section=section,
            config_key=config_key,
            note=rec.note,
        ))
    return plan


def plan_for_game(entry: GameEntry, store: Optional[ProfileStore] = None,
                  target_device: Optional[str] = None,
                  resolver=None, *, mode: Optional[str] = None) -> ChangePlan:
    """Look up the profile for ``entry`` and build its plan. Read-only.

    A locally imported profile wins over the cached ROG Ally Life data, so a
    profile the user curated by hand is not overwritten by a sync. Otherwise
    ``resolver`` (a
    :class:`travelready.optimiser.rogallylife.bridge.SourceResolver`) supplies
    the profile, and the match and selection reasoning is carried onto the plan
    so the UI can explain both.

    ``target_device`` defaults to the resolver's device, else the device
    GameReady is running on.
    """
    if not target_device and resolver is not None:
        target_device = getattr(resolver, "target_device", None)
    target_device = resolve_target(target_device)
    store = store or ProfileStore.load()
    profile = store.find(entry.name, target_device, entry.launcher)
    if profile is not None:
        return build_plan(entry, profile, target_device=target_device)

    if resolver is None:
        return build_plan(entry, None, target_device=target_device)

    resolution = resolver.resolve(entry, mode=mode)
    plan = build_plan(entry, resolution.profile, target_device=target_device)
    plan.resolution = resolution
    if resolution.profile is None:
        plan.warnings = [w for w in plan.warnings if "No ROG Ally Life profile" not in w]
        if resolution.needs_review:
            plan.warnings.append(
                f"A possible ROG Ally Life match was found but is below the automatic "
                f"threshold: '{resolution.match.matched_title}' "
                f"(confidence {resolution.match.confidence:.2f} — "
                f"{resolution.match.reason}). Review it before using it.")
        elif resolution.status == "no_profiles_published":
            plan.warnings.append(
                f"ROG Ally Life has a page for '{resolution.match.matched_title}' but "
                f"no usable settings profile could be read from it.")
        else:
            plan.warnings.append(
                "NO PROFILE FOUND — ROG Ally Life has no recommendation for this game. "
                "TravelReady does not substitute settings from anywhere else.")
    return plan


def render_plan(plan: ChangePlan) -> str:
    """The human-readable summary shown before anything is applied."""
    lines: List[str] = []
    lines.append("-" * 51)
    lines.append("GAME")
    lines.append("-" * 51)
    lines.append("")
    lines.append(plan.game_name)
    lines.append("")
    if plan.profile is None:
        lines.append("ROG Ally Life profile:")
        lines.append("NOT FOUND")
        lines.append("")
        for warning in plan.warnings:
            lines.append(f"! {warning}")
        return "\n".join(lines)

    lines.append(f"{plan.profile.source} profile:")
    lines.append("FOUND ✓")
    lines.append("")
    lines.append(f"Source:             {plan.profile.source}")
    lines.append(f"URL:                {plan.profile.source_url}")
    if plan.profile.source_date:
        lines.append(f"Source updated:     {plan.profile.source_date}")
    if plan.profile.source_version:
        lines.append(f"Parser version:     {plan.profile.source_version}")

    # Which hardware the evidence is about, and how that fits this device.
    # One status word and one sentence; the full reason only when they differ.
    match = plan.device_match
    if match is not None:
        lines.append(f"Tested on:          {match.tested_on()}")
        lines.append(f"Your device:        {device_name(plan.target_device)}")
        lines.append(f"Evidence:           {match.status} — "
                     f"{match.badge(plan.profile.source)}")
    else:
        lines.append(f"Device:             {device_name(plan.profile.device)}")

    # When the profile came from an external source, show how it was found and
    # why this particular performance profile was chosen — a recommendation the
    # user cannot trace is one they cannot judge.
    resolution = getattr(plan, "resolution", None)
    found_match = getattr(resolution, "match", None)
    if found_match is not None:
        lines.append("")
        lines.append(f"Matched:            {found_match.matched_title}")
        lines.append(f"Confidence:         {found_match.confidence:.2f} "
                     f"({found_match.reason})")
    selection = getattr(resolution, "selection", None)
    if selection is not None and selection.profile is not None:
        lines.append("")
        lines.append(f"Profile:            {selection.profile.label}")
        lines.append(f"Operating mode:     {selection.mode}")
        lines.append(f"Chosen because:     {selection.reason}")
        if selection.alternatives:
            lines.append(f"Also published:     {', '.join(selection.alternatives)}")
    lines.append("")

    # A count per outcome, before the detail. The question a user actually
    # arrives with is "how much of this can TravelReady do for me, and how
    # much is mine to do?", and that should not require counting rows.
    lines.append("-" * 51)
    lines.append("SUMMARY")
    lines.append("-" * 51)
    lines.append("")
    total = len(plan.changes) + len(plan.already_correct)
    lines.append(f"Settings in this profile:   {total}")
    lines.append(f"Already correct:            {len(plan.already_correct)}")
    lines.append(f"Safe to apply here:         {len(plan.safe)}")
    if plan.caution:
        lines.append(f"Needs your review:          {len(plan.caution)}")
    lines.append(f"You must change in-game:    {len(plan.manual)}")
    if plan.research:
        lines.append(f"Not enough information:     {len(plan.research)}")
    if plan.blocked:
        lines.append(f"Protected, never touched:   {len(plan.blocked)}")
    lines.append("")

    def section(title: str, rows: Sequence[ProposedChange], marker: str) -> None:
        lines.append("-" * 51)
        lines.append(title)
        lines.append("-" * 51)
        lines.append("")
        if not rows:
            lines.append(f"{marker} None")
        for change in rows:
            lines.append(f"{marker} {change.key:<18} "
                         f"{change.current.display()} → {change.recommended}")
            if change.safety != SAFE:
                lines.append(f"{'':<3}{change.reason}")
        lines.append("")

    section("SAFE CHANGES", plan.safe, "✓")
    section("NEEDS REVIEW", plan.caution, "△")
    section("MANUAL", plan.manual, "○")
    section("RESEARCH REQUIRED", plan.research, "?")
    section("PROTECTED", plan.blocked, "\U0001f512")

    if plan.already_correct:
        lines.append(f"Already matching the profile: "
                     f"{', '.join(c.key for c in plan.already_correct)}")
        lines.append("")
    for warning in plan.warnings:
        lines.append(f"! {warning}")
    return "\n".join(lines)
