"""Remember which notices the owner has hidden."""

import hashlib
import json
import threading

from rbs import state as st
from rbs.sender import web_ui as ui

BACKS = ("/", "/files")
MAX_HIDDEN = 200
DAY = 86400
FIRST_SHOWN = "first-shown:"


class Store:
    def __init__(self, directory):
        self.path = directory / "web" / "hidden-notices.json"
        self.lock = threading.Lock()
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.entries = {
            key: value
            for key, value in (saved.items() if isinstance(saved, dict) else ())
            if isinstance(value, dict)
            and type(value.get("hidden")) in (int, float)
            and isinstance(value.get("label"), str)
        }

    def _save(self, entries):
        overflow = len(entries) - MAX_HIDDEN
        if overflow > 0:
            hidden = [key for key in entries if not key.startswith(FIRST_SHOWN)]
            hidden.sort(key=lambda key: entries[key]["hidden"])
            for oldest in hidden[:overflow]:
                del entries[oldest]
        st.write_atomic(self.path, json.dumps(entries) + "\n")
        self.entries = entries

    def hide(self, key, label, now):
        with self.lock:
            self._save({**self.entries, key: {"hidden": now, "label": label}})

    def show_all(self):
        with self.lock:
            self._save(
                {key: value for key, value in self.entries.items() if key.startswith(FIRST_SHOWN)}
            )

    def page(self, csrf, back, now, *, checking=False):
        with self.lock:
            return Page(csrf, back, now, self, self.entries, checking)

    def first_shown(self, key, label, now):
        with self.lock:
            if key not in self.entries:
                entries = {k: v for k, v in self.entries.items() if not k.startswith(FIRST_SHOWN)}
                entries[key] = {"hidden": now, "label": label}
                self._save(entries)


class Page:
    def __init__(self, csrf, back, now=0, store=None, entries=None, checking=False):
        self.csrf = csrf
        self.back = back
        self.now = now
        self.store = store
        self.entries = entries or {}
        self.checking = checking
        self.visible = {}
        self.hidden = set()

    def message(self, kind, text, category, details, label, *, action=None, finished=False):
        data = json.dumps([category, details]).encode()
        key = hashlib.sha256(data).hexdigest()[:16]
        marker = FIRST_SHOWN + key
        first = self.entries.get(marker, {}).get("hidden")
        if finished and first is not None and self.now - first >= DAY:
            return ""
        if key in self.entries:
            self.hidden.add(key)
            return ""
        self.visible[key] = label
        if finished and first is None and self.store and not self.checking:
            try:
                self.store.first_shown(marker, label, self.now)
            except OSError:
                pass  # The notice is still useful if its timer cannot be saved.
        hide = (key, self.csrf, self.back) if self.csrf else None
        return ui.message(kind, text, action=action, hide=hide)

    def summary(self):
        count = len(self.hidden)
        if not count:
            return ""
        text = "1 notice is hidden." if count == 1 else f"{count} notices are hidden."
        button = ui.button(
            "Show them again",
            kind="quiet",
            form={
                "action": "/notices/show-all",
                "csrf": self.csrf,
                "hidden": {"back": self.back},
            },
        )
        return ui.HTML(f'<div class="small ui-notice-summary"><span>{text}</span> {button}</div>')
