#
# llm_http2.py — HTTP/2 to the language model, with a cancelled stream reset.
#
# Our requests to the model are cancelled all the time: a speculative reply the caller's
# next words make wrong (speculate.py), a reply cut by a barge-in. Over HTTP/1.1 a
# response closed before its end closes its connection, so the next request pays a TCP
# and TLS handshake (65-100 ms from the box to openrouter.ai) and a DNS lookup (llm_dns),
# and a speculation and the real request need a connection each. Over HTTP/2 they all
# share one connection, and a cancelled request ends only its own stream (#201).
#
# httpcore's HTTP/2 (1.0.9, the latest release) does not end it, though: a response
# closed early is dropped on our side only (AsyncHTTP2Connection._response_closed), and
# the server is never told. Reproduced on a local h2 server, and live (#201):
#   * no RST_STREAM: the server goes on generating and sending a reply nobody reads --
#     on OpenRouter each cut reply ran on until the connection closed (13-265 tokens);
#   * the data it sends is never acknowledged, and drains the connection's flow-control
#     window: after ~16 MiB every stream on the connection crawls or stalls;
#   * h2 still counts the stream open: at the 101st cancel, "Max outbound streams is 100,
#     100 open" fails every request on the connection.
# Upstream: encode/httpcore#943 (closed unfixed), #1022 (open), PR #1098 (the reset,
# unmerged since 2026-07).
#
# So _response_closed is wrapped here. For a stream closed before its end it first
#   * acknowledges the data that arrived for it and was never read -- even when h2 has
#     already seen the stream end (a short reply sent in full, cut before it was read),
#     whose data would otherwise keep the connection's window short for good;
#   * resets it (RST_STREAM, CANCEL) while h2 still counts it open: h2 then counts it
#     closed, and itself acknowledges whatever the server sent before the reset reached
#     it (h2's closed-stream handling);
# and the frames go out from a task of their own -- not from inside the shielded
# teardown httpcore runs _response_closed in, where taking the write lock can deadlock
# against a request holding it (upstream #1098's reason for not flushing). The next
# request or read would send them anyway; the task makes it now, so the server stops
# generating when the caller's barge-in stopped the reply, not at their next turn. Live
# on OpenRouter, with it: cut replies stopped at 7-15 tokens, and 5 cuts and a request
# went over one connection.
#
# One more thing a cancel no longer does: over HTTP/1.1 it closed the connection, which
# also got the brain off a connection that had died without a word (a NAT entry reset,
# the box's Wi-Fi reconnecting). An HTTP/2 one outlives cancels, and httpcore marks it
# broken only when its own read timeout fires -- after pipecat's, whose retry then rides
# the same dead connection, as does every turn after. So handle_async_request -- the
# wait for a request's response headers -- is wrapped too: a request cancelled after
# NO_ANSWER_SECS without them (pipecat's timeout, the caller speaking into the silence, a
# speculation dropped) takes its connection out of reuse, with the flag httpcore's read
# timeout would have set. New requests, pipecat's retry first, open a new connection;
# streams already on the old one run on. OpenRouter sends the headers when the provider
# starts -- 0.25-0.5 s after the request, 3.7 s once (box, 2026-10-16) -- so a slow
# provider taken for a dead connection costs one reconnect (~0.1 s); a dead one kept
# costs every turn after it.
#
# The wrap reads httpcore's private HTTP/2 internals; httpcore is pinned exactly
# (pyproject) and enable() checks the parts it uses before patching. If they have moved,
# it logs an ERROR and the model client stays on HTTP/1.1 -- slower to reconnect, never
# broken. test_llm_http2 fails once httpcore resets streams itself: then delete this.
#
import asyncio
import inspect
from collections.abc import Callable, Coroutine
from typing import Any, cast

import h2.connection
import h2.errors
import h2.events
import h2.exceptions
import httpcore
from loguru import logger

try:
    from httpcore._async.http2 import AsyncHTTP2Connection
except ImportError:  # pragma: no cover -- enable() reports it
    AsyncHTTP2Connection = None

# The frames' write bound: the request that closed is gone, so this stands in for its
# timeouts (httpcore reads the write timeout from a request's extensions).
_FLUSH_REQUEST = httpcore.Request("POST", "https://flush.invalid/",
                                  extensions={"timeout": {"write": 5.0}})

# How long a request may wait for its response headers before a cancel takes its
# connection out of reuse (above) -- or 90% of the request's own read bound, if that is
# shorter: pipecat's timeout is the same setting (LLM_TIMEOUT_SECS, 1 s at the least), and
# must not always come first. (A caller who re-speaks sooner than this each time keeps a
# dead connection until one request is waited on this long -- the turn's own, which
# they wait on -- or pipecat's timeout.)
NO_ANSWER_SECS = 2.0

# The wrapped originals. Their shapes -- parameter lists included -- are _problem()'s
# assertion (the AsyncHTTP2Connection checks above), so only the returns are spelled
# here; the first parameter is the connection itself, which no annotation of ours can
# name better than httpcore's own conditional import (its `| None`).
_original: Callable[..., Coroutine[Any, Any, None]] | None = None
_original_handle: Callable[..., Coroutine[Any, Any, httpcore.Response]] | None = None
_enabled: bool | None = None  # enable()'s answer, once asked
_flushes: set[asyncio.Task] = set()   # the flush tasks running (a reference, so none is collected)


def _problem() -> str | None:
    """What of httpcore's HTTP/2 internals the wrap needs is missing, if anything."""
    if AsyncHTTP2Connection is None:
        return "httpcore._async.http2.AsyncHTTP2Connection is gone"
    for name, params in (("_response_closed", ["self", "stream_id"]),
                         ("_write_outgoing_data", ["self", "request"]),
                         ("handle_async_request", ["self", "request"])):
        fn = getattr(AsyncHTTP2Connection, name, None)
        if not inspect.iscoroutinefunction(fn):
            return f"AsyncHTTP2Connection.{name} is not a coroutine function"
        if list(inspect.signature(fn).parameters) != params:
            return f"AsyncHTTP2Connection.{name} takes {list(inspect.signature(fn).parameters)}"
    conn = AsyncHTTP2Connection(origin=httpcore.Origin(b"https", b"check.invalid", 443),
                                # The probe never reads the connection's stream, and
                                # AsyncHTTP2Connection.__init__ only stores it (httpcore
                                # is pinned; the header above) -- None stands in for the
                                # request that would own it.
                                stream=cast("httpcore.AsyncNetworkStream", None))
    if not isinstance(getattr(conn, "_h2_state", None), h2.connection.H2Connection):
        return "AsyncHTTP2Connection._h2_state is not an h2 H2Connection"
    if not isinstance(getattr(conn, "_events", None), dict):
        return "AsyncHTTP2Connection._events is not a dict"
    if getattr(conn, "_connection_error", None) is not False or not conn.is_available():
        return "AsyncHTTP2Connection._connection_error is not the flag is_available reads"
    conn._connection_error = True
    if conn.is_available():
        return "AsyncHTTP2Connection.is_available ignores _connection_error"
    for name in ("streams", "reset_stream", "acknowledge_received_data"):
        if not hasattr(conn._h2_state, name):
            return f"h2's H2Connection has no {name}"
    return None


def enable() -> bool:
    """Wrap httpcore's HTTP/2 stream close and request (once). True when the model client may use
    HTTP/2; False -- logged -- when httpcore has moved, and HTTP/1.1 is used instead."""
    global _original, _original_handle, _enabled
    if _enabled is None:
        problem = _problem()
        if problem is not None:
            logger.error(f"llm_http2: {problem}; the model's connection stays on HTTP/1.1 "
                         f"(a cancelled reply closes it, the next request reconnects)")
            _enabled = False
        else:
            # The class itself is _problem()'s first question, so the import fallback's
            # None cannot be the value here; the guard below narrows it anyway.
            if AsyncHTTP2Connection is not None:
                _original = AsyncHTTP2Connection._response_closed
                _original_handle = AsyncHTTP2Connection.handle_async_request
                AsyncHTTP2Connection._response_closed = _response_closed
                AsyncHTTP2Connection.handle_async_request = _handle_async_request
            _enabled = True
    return _enabled


async def _handle_async_request(self, request):
    started = asyncio.get_running_loop().time()
    try:
        # _original_handle rides the enable() that installed this wrapper as the method:
        # never None on a call that reaches here.
        return await cast("Callable[..., Coroutine[Any, Any, httpcore.Response]]",
                          _original_handle)(self, request)
    except asyncio.CancelledError:
        waited = asyncio.get_running_loop().time() - started
        read = (request.extensions.get("timeout") or {}).get("read")
        limit = NO_ANSWER_SECS if read is None else min(NO_ANSWER_SECS, 0.9 * read)
        if waited >= limit and not self._connection_error:
            # Out of reuse: the pool sends no new request on it; streams on it run on.
            self._connection_error = True
            logger.info(f"llm_http2: no answer from {request.url.host.decode('ascii', 'replace')} "
                        f"in {waited:.1f}s before the request was cancelled; the next "
                        f"request opens a new connection")
        raise


async def _response_closed(self, stream_id: int) -> None:
    try:
        unread = [e for e in self._events.get(stream_id, ())
                  if isinstance(e, h2.events.DataReceived)]
        stream = self._h2_state.streams.get(stream_id)
        reset = stream is not None and not stream.closed
        if unread or reset:
            for event in unread:
                self._h2_state.acknowledge_received_data(event.flow_controlled_length,
                                                         stream_id)
            if reset:
                self._h2_state.reset_stream(stream_id, h2.errors.ErrorCodes.CANCEL)
            task = asyncio.get_running_loop().create_task(_flush(self))
            _flushes.add(task)
            task.add_done_callback(_flushes.discard)
    except h2.exceptions.ProtocolError:
        pass            # the connection itself is closing: nothing left to tell it
    finally:
        # httpcore's own bookkeeping -- the stream's slot, its events -- whatever the above
        # did. _original rides the enable() that installed this wrapper: never None here.
        await cast("Callable[..., Coroutine[Any, Any, None]]",
                   _original)(self, stream_id)


async def _flush(conn) -> None:
    try:
        await conn._write_outgoing_data(_FLUSH_REQUEST)
    except Exception as e:  # noqa: BLE001 -- the connection's own error marks it unusable
        logger.debug(f"llm_http2: stream reset not sent ({type(e).__name__}: {e})")
