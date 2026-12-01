"""Starting the voice conversation over, to save tokens (scripts/context.py).

The state in `data/context.json` exists only while a clear is being applied:

- no state: the next Claude process uses `--continue`, as usual;
- requested (no `session_id` yet): the next process starts a new, empty conversation;
- pinned (`session_id` set): the new conversation exists and is resumed by id.

The state is dropped after a turn in the new conversation once no process of the
old one is alive. Until then `--continue` could pick the old conversation again:
a task left running after a hang-up keeps writing to it. Old transcripts are
never deleted.
"""

from __future__ import annotations

import uuid

from . import store


def get() -> dict | None:
    items = store.load(store.CONTEXT)
    return items[0] if items else None


def request_clear() -> None:
    # A new id each time, so a clear requested during a fresh conversation counts again.
    store.replace(store.CONTEXT, [{"id": uuid.uuid4().hex}])


def cancel() -> bool:
    """Drop a clear that has not been applied yet."""
    state = get()
    if not state or state.get("session_id"):
        return False
    store.remove(store.CONTEXT, state["id"])
    return True


def started(clear_id: str, session_id: str, keep_pin: bool) -> None:
    """The new conversation for request `clear_id` has completed a turn."""
    # update/remove match by id, so a newer request is never overwritten.
    if keep_pin:
        store.update(store.CONTEXT, clear_id, session_id=session_id)
    else:
        store.remove(store.CONTEXT, clear_id)
