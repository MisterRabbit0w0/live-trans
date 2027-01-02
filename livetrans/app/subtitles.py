"""Incremental subtitle data shared by the control center and overlay."""
from __future__ import annotations

DRAFT_ROW_ID = -1
_TRAILING_PUNCT = ".,!?;:。！？，、… "


def _extends_draft(previous: str, current: str) -> bool:
    prev = previous.strip().casefold().rstrip(_TRAILING_PUNCT)
    cur = current.strip().casefold()
    if not prev or not cur:
        return False
    if cur.startswith(prev) or prev.startswith(cur.rstrip(_TRAILING_PUNCT)):
        return True
    limit = min(len(prev), len(cur))
    prefix = 0
    while prefix < limit and prev[prefix] == cur[prefix]:
        prefix += 1
    return prefix >= max(3, limit // 2)


class SubtitleBuffer:
    """Bounded list of bilingual rows plus an optional live draft row."""

    def __init__(self, limit: int = 3, on_change=lambda: None, *, history_limit: int | None = None):
        self.on_change = on_change
        self._rows: list[dict] = []
        self._draft: dict | None = None
        self._limit = max(1, min(10, limit))
        self._history_limit = None if history_limit is None else max(1, int(history_limit))

    @property
    def _capacity(self) -> int:
        if self._history_limit is None:
            return self._limit
        return max(self._limit, self._history_limit)

    def set_draft(self, original: str, language: str = "", *, unstable: str = "") -> None:
        text = original.strip()
        unstable_text = (unstable or "").strip()
        if not text:
            self.clear_draft()
            return
        if (
            self._draft is not None
            and self._draft["original"] == text
            and self._draft["language"] == language
            and self._draft.get("unstable", "") == unstable_text
        ):
            return
        prev_translation = ""
        prev_streaming = False
        if self._draft is not None and self._draft.get("translation"):
            if _extends_draft(self._draft["original"], text):
                prev_translation = self._draft["translation"]
                prev_streaming = bool(self._draft.get("streaming", False))
        draft_row: dict = {
            "id": DRAFT_ROW_ID,
            "original": text,
            "language": language,
            "translation": prev_translation,
            "draft": True,
            "streaming": prev_streaming,
        }
        if unstable_text:
            draft_row["unstable"] = unstable_text
        self._draft = draft_row
        self.on_change()

    def set_draft_translation(self, translation: str) -> None:
        if self._draft is None:
            return
        text = (translation or "").strip()
        streaming = bool(text)
        if self._draft["translation"] == text and bool(self._draft.get("streaming")) == streaming:
            return
        self._draft["translation"] = text
        self._draft["streaming"] = streaming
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
        if self._draft is not None and self._draft.get("streaming"):
            self._draft["streaming"] = False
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
        if limit == self._limit and len(self._rows) <= self._capacity:
            return
        self._limit = limit
        self._evict()
        self.on_change()

    def _evict(self) -> None:
        del self._rows[: max(0, len(self._rows) - self._capacity)]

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
