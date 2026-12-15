"""Store local material cards and compact case links."""
from __future__ import annotations

import re
from pathlib import Path

from gui.cases import atomic_json

from .profiles import Profile

PROFILE_ID = r"^[0-9a-f]{32}$"


class ProfileStore:
    def __init__(self, root: Path):
        self.directory = root / "plugin" / "data" / "thermal_registry" / "profiles"
        self.legacy = root / ".plugin-state" / "thermal_registry" / "profiles"

    def ids(self) -> set[str]:
        return {path.stem for directory in (self.directory, self.legacy)
                for path in directory.glob("*.json") if re.fullmatch(PROFILE_ID, path.stem)}

    def get(self, profile_id: str) -> Profile:
        if not re.fullmatch(PROFILE_ID, profile_id):
            raise ValueError("Invalid thermal profile ID.")
        path = self.directory / f"{profile_id}.json"
        try:
            payload = path.read_bytes()
            migrate = False
        except FileNotFoundError:
            payload = (self.legacy / path.name).read_bytes()
            migrate = True
        profile = Profile.model_validate_json(payload)
        if profile.id != profile_id:
            raise ValueError("Thermal profile ID does not match its file.")
        if migrate:
            self.save(profile)
        return profile

    def save(self, profile: Profile) -> None:
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_json(self.directory / f"{profile.id}.json", profile.model_dump(mode="json"))

    def compact_legacy_assignments(self, raw: dict) -> None:
        plugins = raw.get("plugins")
        registry = plugins.get("thermal_registry") if isinstance(plugins, dict) else None
        links = registry.get("profiles") if isinstance(registry, dict) else None
        if not isinstance(links, dict):
            return
        for part, entry in links.items():
            embedded = entry.get("profile") if isinstance(entry, dict) else None
            if not isinstance(embedded, dict):
                continue
            old = Profile.model_validate(embedded)
            try:
                profile = self.get(old.id)
            except FileNotFoundError:
                self.save(old)
                profile = old
            if profile != old:
                raise ValueError(f"Local thermal profile {old.id} differs from the case copy.")
            links[part] = {key: value for key, value in entry.items() if key != "profile"} | {
                "profile_id": profile.id, "name": profile.name,
                "varies_with_temperature": profile.varies_with_temperature,
            }

    def archived(self) -> set[str]:
        import json
        try:
            data = json.loads((self.directory.parent / "archive.json").read_bytes())
        except FileNotFoundError:
            return set()
        if not isinstance(data, list) or not all(isinstance(i, str) and re.fullmatch(PROFILE_ID, i) for i in data):
            raise ValueError("The material archive index is invalid.")
        return set(data)
