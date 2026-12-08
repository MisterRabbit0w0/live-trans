"""Incremental subtitle data shared by the control center and overlay."""
from __future__ import annotations

DRAFT_ROW_ID = -1


class SubtitleBuffer:
    """Bounded list of bilingual rows plus an optional live draft row."""

    def __init__(self, limit: int = 3, on_change=lambda: None):
        self.on_change = on_change
        self._rows: list[dict] = []
        self._draft: dict | None = None
        self._limit = max(1, min(10, limit))

    def set_draft(self, original: str, language: str = "") -> None:
        text = original.strip()
        if not text:
            self.clear_draft()
            return
        if (
            self._draft is not None
            and self._draft["original"] == text
            and self._draft["language"] == language
        ):
            return
        self._draft = {
            "id": DRAFT_ROW_ID,
            "original": text,
            "language": language,
            "translation": "",
            "draft": True,
            "streaming": False,
        }
        self.on_change()

    def clear_draft(self) -> None:
        if self._draft is not None:
            self._draft = None
            self.on_change()

    def add(self, entry_id, original: str, language: str) -> None:
        self._draft = None
        self._rows.append({
            "id": entry_id,
            "original": original,
            "language": language,
            "translation": "",
            "draft": False,
            "streaming": False,
        })
        self._evict()
        self.on_change()

    def translate_partial(self, entry_id, translation: str) -> None:
        for entry in self._rows:
            if entry["id"] == entry_id:
                if not translation:
                    if entry["translation"] or entry.get("streaming"):
                        entry["translation"] = ""
                        entry["streaming"] = False
                        self.on_change()
                    break
                if entry["translation"] == translation and entry.get("streaming"):
                    return
                entry["translation"] = translation
                entry["streaming"] = True
                self.on_change()
                break

    def clear_streaming(self) -> None:
        changed = False
        for entry in self._rows:
            if entry.get("streaming"):
                entry["streaming"] = False
                changed = True
        if changed:
            self.on_change()

    def translate(self, entry_id, translation: str) -> None:
        for entry in self._rows:
            if entry["id"] == entry_id:
                entry["translation"] = translation
                entry["streaming"] = False
                self.on_change()
                break

    def set_limit(self, limit: int) -> None:
        limit = max(1, min(10, limit))
        if limit == self._limit and len(self._rows) <= limit:
            return
        self._limit = limit
        self._evict()
        self.on_change()

    def _evict(self) -> None:
        del self._rows[: max(0, len(self._rows) - self._limit)]

    def clear(self) -> None:
        if self._rows or self._draft is not None:
            self._rows.clear()
            self._draft = None
            self.on_change()

    def rows(self) -> list[dict]:
        items = [dict(row) for row in self._rows]
        if self._draft is not None:
            items.append(dict(self._draft))
        return items
