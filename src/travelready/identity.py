"""identity.py — one game, several installations.

The library stores a flat list of :class:`~travelready.library.GameEntry`, and
each entry conflates things that are not the same:

* the **game** — *Clair Obscur: Expedition 33*
* the **installation** — the Xbox copy in ``C:\\XboxGames``
* the **launch target** — ``shell:AppsFolder\\…``
* the **verification target** — ``SandFall-WinGDK-Shipping.exe``

That conflation has consequences. The supplied library holds the same game
twice — once launchable, once verifiable — and, before this, one game owned by
two launchers meant two unrelated rows looking up two unrelated
recommendations. A ROG Ally Life profile is about the *game*, not about which
store it came from.

So this module groups the flat list into :class:`GameIdentity` objects, each
owning one or more :class:`Installation` records. It is a **view**: the
``GameEntry`` list remains the stored form, nothing is rewritten on disk, and
every existing code path keeps working. What changes is that code which cares
about the game (recommendations, coverage, reporting) can ask about the game,
while code which cares about a copy on disk (launching, verifying) still asks
about the installation.

Launch capability and verification capability stay separate throughout — the
distinction the Xbox regression collapsed.
"""

from __future__ import annotations

import ntpath

from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .library import is_pseudo_path, GameEntry, effective_launch_method, identity_key
from .textnorm import fold


@dataclass
class Installation:
    """One copy of a game, from one launcher.

    Wraps the stored :class:`GameEntry` rather than replacing it, so nothing is
    lost and nothing needs migrating.
    """

    entry: GameEntry

    # -- identity of the copy, not of the game ----------------------------

    @property
    def launcher(self) -> str:
        return self.entry.launcher

    @property
    def install_dir(self) -> str:
        return self.entry.install_dir or self.entry.working_dir

    @property
    def executable(self) -> str:
        return self.entry.exe_path

    @property
    def version(self) -> str:
        return self.entry.game_version

    @property
    def version_source(self) -> str:
        return self.entry.version_source

    @property
    def package_full_name(self) -> str:
        return self.entry.package_full_name

    @property
    def launch_method(self) -> str:
        return effective_launch_method(self.entry)

    @property
    def launch_target(self) -> str:
        """What the OS is handed to start this copy."""
        return self.entry.launch_target or self.entry.exe_path

    @property
    def verification_targets(self) -> List[str]:
        """The process names that mean *this copy is running*.

        Deliberately distinct from :attr:`launch_target`: an Xbox game is
        launched through ``shell:AppsFolder\\…`` and verified by its
        executable. Collapsing the two is what made Xbox unverifiable.
        """
        return self.entry.process_names()

    @property
    def adapter(self):
        from .launchers import adapter_for

        return adapter_for(self.launcher)

    def verification_signal(self):
        return self.adapter.verification_signal(self.entry)

    @property
    def can_verify(self) -> bool:
        return self.verification_signal().usable

    def __repr__(self) -> str:                         # pragma: no cover
        return f"<Installation {self.entry.name!r} [{self.launcher}]>"


@dataclass
class GameIdentity:
    """One game, however many launchers it is installed from."""

    key: str
    canonical_title: str
    installations: List[Installation] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)

    # -- convenience -------------------------------------------------------

    @property
    def launchers(self) -> List[str]:
        seen, out = set(), []
        for installation in self.installations:
            if installation.launcher not in seen:
                seen.add(installation.launcher)
                out.append(installation.launcher)
        return out

    @property
    def entries(self) -> List[GameEntry]:
        return [i.entry for i in self.installations]

    @property
    def installed(self) -> bool:
        return bool(self.installations)

    def best_installation(self) -> Optional[Installation]:
        """The copy TravelReady should prefer.

        Verifiability first — a copy TravelReady can confirm started is worth
        more than one it can only launch — then a real launcher over a
        filesystem find, then a stable order so the choice is reproducible.
        """
        if not self.installations:
            return None
        # Of the entries for one program, only the most store-like may start it.
        ranks: Dict[str, int] = {}
        for i in self.installations:
            program = _program(i.entry)
            ranks[program] = max(ranks.get(program, 0), _store_rank(i.entry))
        ranks.pop("", None)
        order = {"steam": 0, "xbox": 1, "epic": 2, "ea": 3, "ubisoft": 4,
                 "gog": 5, "battlenet": 6, "other": 9}
        return sorted(
            self.installations,
            key=lambda i: (_store_rank(i.entry) < ranks.get(_program(i.entry), 0),
                           0 if i.can_verify else 1,
                           order.get(i.launcher, 8),
                           i.entry.name.lower()),
        )[0]

    def installation_for(self, launcher: str) -> Optional[Installation]:
        for installation in self.installations:
            if installation.launcher == launcher:
                return installation
        return None

    def add_alias(self, title: str) -> None:
        """Record another spelling this game is known by.

        Deduplicated on the *raw* string, not the folded one: ``Clair Obscur-
        Expedition 33`` and ``Clair Obscur: Expedition 33`` fold to the same
        key, which is why they group — but they are different strings a user
        might type or see, so both are kept for lookup and display.
        """
        text = str(title or "").strip()
        if not text or text.lower() == self.canonical_title.strip().lower():
            return
        if text.lower() in {a.strip().lower() for a in self.aliases}:
            return
        self.aliases.append(text)

    def __repr__(self) -> str:                         # pragma: no cover
        return (f"<GameIdentity {self.canonical_title!r} "
                f"x{len(self.installations)} {self.launchers}>")


# --------------------------------------------------------------------------
# building the view
# --------------------------------------------------------------------------

def _canonical_title(entries: Sequence[GameEntry]) -> str:
    """The most presentable title among several spellings of one game.

    Prefers the one with punctuation — ``Clair Obscur: Expedition 33`` over the
    Xbox folder's ``Clair Obscur- Expedition 33`` — then the longest, because a
    truncated slug is never the better name.
    """
    def score(entry: GameEntry) -> tuple:
        name = entry.name
        return (-(":" in name), -len(name), name.lower())

    return sorted(entries, key=score)[0].name


#: ``source`` values meaning a store's own list of installed games named it.
CATALOGUE_SOURCES = frozenset({"steam", "epic", "gog", "ea", "ubisoft", "battlenet", "xbox"})


def _program(entry: GameEntry) -> str:
    """The program an entry starts, comparably; "" when it names none."""
    path = str(entry.exe_path or "").strip()
    if not path or is_pseudo_path(path):
        return ""
    return ntpath.normcase(ntpath.normpath(path))      # Windows rules on any host


def _store_rank(entry: GameEntry) -> int:
    """How much an entry is the store's own, by what it can do, not its ``launcher``:
    a folder scan files its finds under the store's name too.

    2: it starts through the store (a store URI or app ID). 1: a store's list
    named it but it starts its program (EA, GOG, Ubisoft). 0: found on disk.
    """
    target = str(entry.launch_target or "").strip()
    if entry.app_user_model_id or (target and is_pseudo_path(target)):
        return 2
    return int(str(entry.source or "").strip().lower() in CATALOGUE_SOURCES)


def _join_same_program(grouped: Dict[str, List[GameEntry]], order: List[str]):
    """Join groups that start the same program. Returns the joined keys.

    Two store entries with different launch targets may share one starter, so
    such a program joins nothing: a game must never vanish into another.
    """
    holders: Dict[str, List[str]] = {}
    targets: Dict[str, set] = {}
    for key in order:
        for entry in grouped[key]:
            program = _program(entry)
            if program:
                holders.setdefault(program, []).append(key)
                if _store_rank(entry) == 2:      # only store routes can conflict
                    targets.setdefault(program, set()).add(entry.launch_target.lower())
    joined, moved = set(), {}
    for program, keys in holders.items():
        if len(targets.get(program, ())) > 1:
            continue
        keys = list(dict.fromkeys(moved.get(k, k) for k in keys))
        if len(keys) < 2:
            if len([e for e in grouped[keys[0]] if _program(e) == program]) > 1:
                joined.add(keys[0])
            continue
        # The store entry's key survives, so what is filed under it still fits.
        keys.sort(key=lambda k: -max(map(_store_rank, grouped[k])))
        keep = keys[0]
        for key in keys[1:]:
            grouped[keep] += grouped.pop(key)
            order.remove(key)
            joined.discard(key)
            moved = {k: (keep if v == key else v) for k, v in moved.items()}
            moved[key] = keep
        joined.add(keep)
    return joined


def _share_results(group: Sequence[GameEntry], keep: GameEntry) -> None:
    """Copy onto ``keep`` what the other entries of the same program proved."""
    def newest(field: str) -> GameEntry:
        return max(group, key=lambda e: getattr(e, field))      # ISO stamps sort

    if not keep.last_result:
        other = newest("last_ready")
        other = other if other.last_result else next((e for e in group if e.last_result), keep)
        keep.last_result, keep.last_ready = other.last_result, other.last_ready
    online = newest("online_launch_at")
    if online.online_launch_at > keep.online_launch_at:
        keep.online_launch_at, keep.windows_build = online.online_launch_at, online.windows_build
    proven = newest("offline_verified_at")
    if proven.offline_verified_at > keep.offline_verified_at:
        keep.offline_verified_at = proven.offline_verified_at
        keep.offline_verified_build = proven.offline_verified_build
    keep.offline_failed_at = newest("offline_failed_at").offline_failed_at
    if keep.offline_verified_at > keep.offline_failed_at:
        keep.offline_failed_at = ""
    keep.ownership = keep.ownership or next((e.ownership for e in group if e.ownership), "")


def build_identities(entries: Sequence[GameEntry],
                     *, include_infrastructure: bool = False,
                     fold_dlc: bool = False) -> List[GameIdentity]:
    """Group a flat library into per-game identities.

    Grouping uses :func:`travelready.library.identity_key`, the conservative
    normaliser — the same rule that decides whether two entries are the same
    game for merging. It must not over-reach: joining two different games would
    make one of them silently inherit the other's recommendation.
    """
    from .classification import classify_entry

    excluded = set()
    if not include_infrastructure:
        excluded = {id(e) for e in entries if not classify_entry(e).is_game}

    grouped: Dict[str, List[GameEntry]] = {}
    order: List[str] = []
    for entry in entries:
        if id(entry) in excluded:
            continue
        key = entry.identity or fold(entry.name).replace(" ", "")
        if not key:
            key = f"\x00{id(entry)}"
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(entry)

    joined = _join_same_program(grouped, order)
    identities: List[GameIdentity] = []
    for key in order:
        group = grouped[key]
        top = max(map(_store_rank, group))
        stored = [e for e in group if _store_rank(e) == top] if key in joined and top else []
        canonical = _canonical_title(stored or group)
        identity = GameIdentity(
            key=key,
            canonical_title=canonical,
            installations=[Installation(entry=e) for e in group],
        )
        for entry in group:
            identity.add_alias(entry.name)
        if key in joined:
            _share_results(group, identity.best_installation().entry)
        identities.append(identity)

    return _fold_dlc_identities(identities) if fold_dlc else identities


def _fold_dlc_identities(identities: List[GameIdentity]) -> List[GameIdentity]:
    """Fold DLC/expansion/modkit cards under their parent GameIdentity when present."""
    by_norm: Dict[str, GameIdentity] = {
        fold(i.canonical_title): i for i in identities if fold(i.canonical_title)
    }
    absorbed: set[int] = set()
    for ident in identities:
        raw = ident.canonical_title.strip()
        parent_candidate = ""
        if ":" in raw:
            parent_candidate = raw.split(":", 1)[0].strip()
        else:
            for suffix in (" redmod", " modkit", " dlc", " soundtrack", " artbook", " expansion"):
                if raw.lower().endswith(suffix):
                    parent_candidate = raw[: -len(suffix)].strip()
                    break
        if not parent_candidate:
            continue
        parent = by_norm.get(fold(parent_candidate))
        if parent is None or parent is ident:
            continue
        parent.installations.extend(ident.installations)
        parent.add_alias(ident.canonical_title)
        for al in ident.aliases:
            parent.add_alias(al)
        absorbed.add(id(ident))

    return [i for i in identities if id(i) not in absorbed]


def find_identity(identities: Sequence[GameIdentity], name: str) -> Optional[GameIdentity]:
    """The identity matching ``name`` exactly or by identity key."""
    target = str(name or "").strip().lower()
    for identity in identities:
        if identity.canonical_title.strip().lower() == target:
            return identity
    key = identity_key(name)
    for identity in identities:
        if identity.key == key:
            return identity
    for identity in identities:
        if any(a.strip().lower() == target for a in identity.aliases):
            return identity
    return None


def summarise(identities: Sequence[GameIdentity]) -> dict:
    """Counts for the dashboard: games, installations, multi-launcher games."""
    multi = [i for i in identities if len(i.launchers) > 1]
    per_launcher: Dict[str, int] = {}
    for identity in identities:
        for launcher in identity.launchers:
            per_launcher[launcher] = per_launcher.get(launcher, 0) + 1
    return {
        "games": len(identities),
        "installations": sum(len(i.installations) for i in identities),
        "multi_launcher": len(multi),
        "verifiable": sum(1 for i in identities
                          if i.best_installation() and i.best_installation().can_verify),
        "per_launcher": dict(sorted(per_launcher.items())),
    }
