"""Per-turn file checkpoints with conflict-checked rewind.

Every accepted write (or auto-accepted edit in accept-edits mode) is recorded
against the chat request that produced it. ``rewind`` restores the files a
checkpoint touched to their pre-turn bytes.

Rewind refuses when a file no longer matches what the checkpoint left behind,
because that means something else changed it after the turn (the user, another
tool, or a later checkpoint). Pass ``force=True`` to override that check.

Checkpoints live in memory for the life of the serve process. They restore
files only; the conversation transcript is not rewound.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path

from app.write_review import ChangedFile


DEFAULT_MAX_CHECKPOINTS = 50


@dataclass
class CheckpointEntry:
    path: Path
    before: bytes | None  # None: the file did not exist before the turn
    after: bytes | None   # None: the file does not exist after the turn

    def current_matches_after(self) -> bool:
        if self.after is None:
            return not self.path.is_file()
        return self.path.is_file() and self.path.read_bytes() == self.after


@dataclass
class Checkpoint:
    checkpoint_id: str
    label: str
    created_at: float
    entries: list[CheckpointEntry] = field(default_factory=list)
    rewound: bool = False

    @property
    def paths(self) -> list[str]:
        return [str(entry.path) for entry in self.entries]

    def summary(self) -> dict[str, object]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "label": self.label,
            "created_at": self.created_at,
            "paths": self.paths,
            "file_count": len(self.entries),
            "rewound": self.rewound,
        }


@dataclass
class RewindResult:
    checkpoint_id: str
    restored: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and not self.conflicts


class CheckpointStore:
    def __init__(self, max_checkpoints: int = DEFAULT_MAX_CHECKPOINTS) -> None:
        self._max = max(1, int(max_checkpoints))
        self._checkpoints: list[Checkpoint] = []

    def __len__(self) -> int:
        return len(self._checkpoints)

    def record(self, checkpoint_id: str, label: str, changes: list[ChangedFile]) -> Checkpoint | None:
        """Add the changes from one accepted write to the checkpoint for ``checkpoint_id``.

        Several writes in the same request merge into one checkpoint. For each
        path, the earliest ``before`` and the latest ``after`` are kept.
        """
        if not changes or not checkpoint_id:
            return None
        checkpoint = self._get(checkpoint_id)
        if checkpoint is None:
            checkpoint = Checkpoint(checkpoint_id=checkpoint_id, label=label, created_at=time.time())
            self._checkpoints.append(checkpoint)
            self._trim()
        for change in changes:
            existing = next((e for e in checkpoint.entries if e.path == change.path), None)
            if existing is None:
                checkpoint.entries.append(CheckpointEntry(path=change.path, before=change.before, after=change.after))
            else:
                existing.after = change.after
        checkpoint.rewound = False
        return checkpoint

    def list(self) -> list[dict[str, object]]:
        return [checkpoint.summary() for checkpoint in reversed(self._checkpoints)]

    def last_checkpoint_id(self) -> str:
        for checkpoint in reversed(self._checkpoints):
            if not checkpoint.rewound:
                return checkpoint.checkpoint_id
        return ""

    def rewind(self, checkpoint_id: str, *, force: bool = False) -> RewindResult:
        """Restore the pre-turn bytes for every path in the checkpoint."""
        target = checkpoint_id.strip() or self.last_checkpoint_id()
        result = RewindResult(checkpoint_id=target)
        checkpoint = self._get(target)
        if checkpoint is None:
            result.error = f"No checkpoint '{target}'" if target else "No checkpoints to rewind"
            return result
        if checkpoint.rewound:
            result.error = f"Checkpoint '{target}' is already rewound"
            return result

        if not force:
            result.conflicts = [
                str(entry.path) for entry in checkpoint.entries if not entry.current_matches_after()
            ]
            if result.conflicts:
                result.error = "Files changed after this checkpoint; rewind with force to overwrite"
                return result

        for entry in checkpoint.entries:
            if entry.before is None:
                if entry.path.exists():
                    entry.path.unlink()
            else:
                entry.path.parent.mkdir(parents=True, exist_ok=True)
                entry.path.write_bytes(entry.before)
            result.restored.append(str(entry.path))
        checkpoint.rewound = True
        return result

    def _get(self, checkpoint_id: str) -> Checkpoint | None:
        for checkpoint in self._checkpoints:
            if checkpoint.checkpoint_id == checkpoint_id:
                return checkpoint
        return None

    def _trim(self) -> None:
        while len(self._checkpoints) > self._max:
            self._checkpoints.pop(0)
