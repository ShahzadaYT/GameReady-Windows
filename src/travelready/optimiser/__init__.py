"""Game-settings presets.

``catalog``      one JSON file per game, three presets, the choice of source
``deckverified`` fetching and reading Deck Verified reports
``model``        value types for proposed changes
``configio``     comment/order/encoding-preserving configuration editing
``safety``       safety classification and protected-target refusal
``evidence``     which device a recommendation's evidence covers
``transaction``  the ONLY component permitted to write
"""

from .model import (  # noqa: F401
    BLOCKED, CAUTION, MANUAL, RESEARCH_REQUIRED, SAFE, SAFETY_CLASSES,
    ChangePlan, GameProfile, ProposedChange, Recommendation, SettingValue,
)
