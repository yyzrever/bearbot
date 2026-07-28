import asyncio
import contextlib
import threading
from collections import OrderedDict
from concurrent.futures import Future
from typing import Any, Callable, Coroutine

from utils.helpers import log

SEEN_LIMIT = 512

Handler = Callable[[str, dict], Coroutine[Any, Any, None]]

_handler: Handler | None = None
_loop: asyncio.AbstractEventLoop | None = None
_seen: OrderedDict[str, None] = OrderedDict()
_lock = threading.Lock()


def register(handler: Handler, loop: asyncio.AbstractEventLoop) -> None:
    global _handler, _loop
    _handler, _loop = handler, loop


def clear() -> None:
    global _handler, _loop
    _handler, _loop = None, None


def ready() -> bool:
    return _handler is not None and _loop is not None


def already_seen(message_id: str) -> bool:
    if not message_id:
        return False
    with _lock:
        if message_id in _seen:
            return True
        _seen[message_id] = None
        while len(_seen) > SEEN_LIMIT:
            _seen.popitem(last=False)
    return False


def _report(future: Future) -> object:
    with contextlib.suppress(asyncio.CancelledError):
        error = future.exception()
        if error:
            log.error(f"Kick webhook handler raised: {error}")
    return None


def dispatch(event_type: str, payload: dict) -> bool:
    handler, loop = _handler, _loop
    if handler is None or loop is None:
        log.warning(f"Kick webhook {event_type} dropped: no handler registered")
        return False
    try:
        future = asyncio.run_coroutine_threadsafe(handler(event_type, payload), loop)
    except RuntimeError as error:
        log.error(f"Kick webhook {event_type} dropped: {error}")
        return False
    future.add_done_callback(_report)
    return True
