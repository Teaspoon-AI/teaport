#
# teaport — the OpenRouter key this box's OpenClaw reads (#281, #546): one key, one balance.
#
# The brain keeps its key in its own file (LLM_API_KEY's, ~/.config/teaport/llm_key).
# OpenClaw reads one file beside it, its view of that key: VIEW_NAME, through the file
# SecretRef alias ALIAS ({source: file, provider: ALIAS, id: "value"}). The installer
# (install.sh openclaw_key_refs) points OpenClaw's three uses of an OpenRouter key at it:
# its model calls (models.providers.openrouter.apiKey), memory search's embeddings
# (memory.search.remote.apiKey) and web search's Perplexity key. The file's existence is
# the whole switch: this box's OpenClaw reads Teaport's key. The installer makes it only
# for an OpenClaw on this host that reads this host's files; a gateway elsewhere
# (gateway.mode remote) or a NemoClaw sandbox gets none, and nothing here acts there.
#
# What it holds (write_view, the one writer, the installer's too: `python -m
# teaport_brain.agent_key write`): the brain's key where the brain's endpoint is
# OpenRouter's, else PLACEHOLDER. Never empty: OpenClaw 2026.10.5 will not start a gateway
# whose referenced file is empty ("required secrets are unavailable"), and a missing file
# does not take a key back on reload (the gateway keeps the one it had). Mode 600, the run
# user's, no link: OpenClaw's readSecureFile refuses anything else.
#
# When the key changes (ai_account.save_key: the config page, the setup page, adopt), the
# file follows (follow_soon) and the gateway reads its references again, `openclaw secrets
# reload`, which needs no restart (OpenClaw 2026.10.5). A reload that fails is tried again
# (RELOAD_RETRIES, recorded in STATE_FILE, so the setup-mode unit's are the brain's to
# finish); after the last, a gateway that answered owes a restart, made once nobody is
# talking (Restarter); one that never answered reads the file when it starts. The
# Restarter also brings the file in step while nobody is talking, so a key or endpoint
# changed while the brain was down, or by another process, follows too. Where the
# installer set memory search up before the box had a key (a factory box), its index is
# owed (`owe-index`): OpenClaw pauses vector search until an explicit build, so the
# Restarter runs `openclaw memory index --force` once the file holds a key, while nobody
# is talking. A later key change needs none: the key is not part of the index's identity.
#
# An owner who gives OpenClaw a key of its own (`openclaw models auth paste-api-key`)
# replaces the model reference; memory and web search stay on the device key. Status
# says which (look: `openclaw config get models.providers.openrouter.apiKey`, once per
# brain and after each save, while nobody is talking).
#
# Nothing here reads, logs or returns a key: the file is written, never shown.
# No Pipecat import: the setup-mode unit runs this too.
#
import argparse
import asyncio
import contextlib
import fcntl
import json
import os
import re
import sys
import tempfile
import time
import weakref
from dataclasses import dataclass

from loguru import logger

from teaport_brain import agent_backend, openclaw_client
from teaport_brain.settings import ROWS, parse_env, secret_file, setting, state_dir, write_secret
from teaport_brain.tasks import cancel_and_wait, wait_ended

VIEW_NAME = "openclaw-openrouter-key"       # install.sh OPENROUTER_KEY_NAME
ALIAS = "teaport-openrouter-key"            # install.sh OPENROUTER_KEY_SECRET
PLACEHOLDER = "teaport-openrouter-not-shared"   # not a key: OpenRouter refuses it
STATE_FILE = "openclaw_key.json"
RELOAD_TIMEOUT_SECS = 30.0    # `openclaw secrets reload`: an RPC to the gateway
LOOK_TIMEOUT_SECS = 60.0      # `openclaw config get`: a cold CLI
LOOK_RETRY_SECS = 600.0       # a look that could not tell, tried again: doubling, to
LOOK_RETRY_MAX_SECS = 3600.0  # hourly at most
INDEX_TIMEOUT_SECS = 900.0    # `openclaw memory index --force`: install.sh's bound
INDEX_BACKOFF_SECS = (600.0, 1800.0, 3600.0)   # after a failed build: then hourly, for good
BUILD_POLL_SECS = 5.0         # how often a running build is checked (a conversation stops it)
MEMORY_BASE_URL = "https://openrouter.ai/api/v1"   # install.sh MEMORY_EMBED_BASE_URL
WAITING_INDEX = "memory search is waiting to build its index"
RESTART_TIMEOUT_SECS = 60.0   # a cold CLI, a 5 s metadata refresh and the 10 s RPC
RELOAD_RETRIES = 5
RELOAD_RETRY_SECS = 60.0      # between tries of an owed reload, while nobody is talking
IDLE_SECS = 30.0              # nobody talking for this long before a CLI runs
POLL_SECS = 30.0
RETRY_SECS = 600.0            # after a failed restart
ERROR_BACKOFF_SECS = 60.0

# What status() says (/health "agent_key"; `teaport status` words them).
OFF, ABSENT, OTHER, NONE, OWN, SHARED, RELOAD, RESTART = (
    "off", "absent", "other", "none", "own", "shared", "reload", "restart")
KEY, NO_KEY, NOT_OPENROUTER = "key", "none", "other"   # what the file holds (write_view)
_NO_GATEWAY = ("Couldn't connect to OpenClaw", "ECONNREFUSED")
_UNSET = "Config path is valid but unset"


def view_path() -> str:
    return os.path.join(os.path.dirname(os.path.expanduser(ROWS["LLM_API_KEY"]["file"])), VIEW_NAME)


def cli_installed() -> bool:
    return os.access(openclaw_client.OPENCLAW_BIN, os.X_OK)


def target(etc: str | None = None, base_url: str | None = None) -> tuple[str | None, bool]:
    """The brain's key and whether its endpoint is OpenRouter's, as brain.env has them now
    (the config page's reading: brain.env's value, else this process's), never only this
    process's, which changes only when it restarts. `base_url`: the endpoint the caller
    knows better (the installer, before it writes brain.env)."""
    from teaport_brain.ai_account import is_openrouter   # it imports this module
    if etc is None:
        cu = sys.modules.get("teaport_brain.config_ui")   # its ETC_DIR where it is loaded
        etc = getattr(cu, "ETC_DIR", "/etc/teaport")
    try:
        with open(os.path.join(etc, "brain.env"), encoding="utf-8") as f:
            env = parse_env(f.read())
    except (OSError, ValueError):
        env = {}
    key = ((env.get("LLM_API_KEY") or "").strip() or setting("LLM_API_KEY")
           or secret_file("LLM_API_KEY"))
    return key or None, is_openrouter(base_url or env.get("LLM_BASE_URL") or os.getenv("LLM_BASE_URL"))


def holds(key: str | None, openrouter: bool) -> str:
    return NOT_OPENROUTER if not openrouter else KEY if key else NO_KEY


def memory_setup(search, model: str, base: str = MEMORY_BASE_URL) -> str:
    """Whose OpenClaw memory.search (as `config get memory.search --json` prints it) is:
    "none" (no provider), "current" (the installer's, as it writes it for `model` on
    `base`), "ours" (the installer's by its key reference, another model or address) or
    "theirs <provider>". The one check, the installer's too (install.sh
    memory_search_setup runs `memory-setup`)."""
    s = search if isinstance(search, dict) else {}
    if not s.get("provider"):
        return "none"
    r = s.get("remote")
    r = r if isinstance(r, dict) else {}
    k = r.get("apiKey")
    if s["provider"] == "openai-compatible" and isinstance(k, dict) and k.get("provider") == ALIAS:
        return "current" if s.get("model") == model and r.get("baseUrl") == base else "ours"
    return f"theirs {s['provider']}"


def write_view(key: str | None, openrouter: bool, create: bool = False) -> bool:
    """The view file as it should be (the module note); only a file the installer made,
    unless `create`. Whether it was written."""
    path = view_path()
    if not create and not os.path.isfile(path):
        return False
    want = key.strip() if key and holds(key, openrouter) == KEY else PLACEHOLDER
    with contextlib.suppress(OSError):
        if not os.path.islink(path):
            with open(path, encoding="utf-8") as f:
                if f.read().strip() == want and os.stat(path).st_mode & 0o077 == 0:
                    return False
    if os.path.islink(path):
        os.unlink(path)   # write_secret replaces it with a file of its own all the same
    write_secret(path, want)
    return True


# ------------------------------------------------------------------ the state file

def _path() -> str:
    return os.path.join(state_dir(), STATE_FILE)


def load() -> dict:
    try:
        with open(_path(), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def update(**values) -> dict:
    """Set `values` in the state, under a flock (the brain and the setup unit both write)."""
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    fd = os.open(_path() + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        data = load()
        data.update(values, at=time.time())
        tfd, tmp = tempfile.mkstemp(dir=state_dir(), prefix=STATE_FILE + ".")
        try:
            with os.fdopen(tfd, "w", encoding="utf-8") as f:
                json.dump(data, f)
            os.replace(tmp, _path())
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        return data
    finally:
        os.close(fd)


# ------------------------------------------------------------------ the CLI

@dataclass(frozen=True)
class Ran:
    rc: int | None            # None: it did not run to the end
    out: bytes = b""
    err: bytes = b""
    detail: str = ""

    @property
    def text(self) -> str:
        return (self.out + b"\n" + self.err).decode("utf-8", "replace")

    def why(self) -> str:
        from teaport_brain.ai_account import redact   # it imports this module
        lines = [ln.strip() for ln in self.err.decode("utf-8", "replace").splitlines() if ln.strip()]
        return self.detail or (redact(lines[-1])[:200] if lines else f"rc {self.rc}")


async def _cli(args: list[str], timeout: float) -> Ran:
    """One `openclaw` run; its failures to start or finish as a Ran. Replaced in tests."""
    try:
        rc, out, err = await openclaw_client._run_openclaw(args, timeout=timeout, capture=True)
    except asyncio.TimeoutError:
        return Ran(None, detail="the openclaw command took too long")
    except OSError as e:
        return Ran(None, detail=f"the openclaw command did not start ({type(e).__name__})")
    return Ran(rc, out, err)


# ------------------------------------------------------------------ following the key

_LOCKS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


async def follow(retry: bool = True) -> None:
    """The view file brought in step with the brain's key (target), and, when it changed
    or a reload is owed, `openclaw secrets reload` (the module note). `retry` False: an
    owed reload waits (the Restarter while someone is talking); a changed file is reloaded
    at once all the same. One at a time in this process, so an older key never lands last."""
    if not agent_backend.HAS_AGENT or not os.path.isfile(view_path()):
        return
    lock = _LOCKS.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    async with lock:
        changed = await asyncio.to_thread(lambda: write_view(*target()))
        owed = load().get("reload") or 0
        if not changed and not (owed and retry):
            return
        if changed:
            logger.info("agent key: OpenClaw's key file follows the brain's key")
        if not cli_installed():
            await asyncio.to_thread(update, reload=None)
            return
        tries = owed if owed and not changed else RELOAD_RETRIES
        await asyncio.to_thread(update, reload=tries)   # first: one cut short stays owed
        ran = await _cli(["secrets", "reload"], RELOAD_TIMEOUT_SECS)
        if ran.rc == 0:
            await asyncio.to_thread(update, reload=None)
            logger.info("agent key: OpenClaw reads the key again")
            return
        left = tries - 1
        if any(s in ran.text for s in _NO_GATEWAY):
            await asyncio.to_thread(update, reload=None)
            logger.info("agent key: no OpenClaw gateway answers; it reads the key when it starts")
        elif left > 0:
            await asyncio.to_thread(update, reload=left)
            logger.info(f"agent key: OpenClaw did not reload its key ({ran.why()}); tried again later")
        else:
            await asyncio.to_thread(update, reload=None, restart=True)
            logger.warning(f"agent key: OpenClaw did not reload its key ({ran.why()}): it "
                           "restarts to use it once nobody is talking")
            RESTARTER.poke()


_FOLLOWS: set = set()


def follow_soon() -> None:
    """follow() in a task of its own, after a save (the save never waits on a CLI), and a
    fresh look at whose model key OpenClaw uses."""
    RESTARTER.look_again()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    task = loop.create_task(_follow_logged())
    _FOLLOWS.add(task)
    task.add_done_callback(_FOLLOWS.discard)


async def _follow_logged() -> None:
    try:
        await follow()
    except Exception as e:  # noqa: BLE001 -- the Restarter's next pass tries again
        logger.warning(f"agent key: OpenClaw's key file could not follow the key ({e!r})")


async def settle() -> None:
    """Wait for follow_soon's tasks and stopped CLIs (a caller about to end its loop)."""
    while _FOLLOWS:
        await asyncio.gather(*list(_FOLLOWS), return_exceptions=True)
    await openclaw_client.settle()


async def look() -> str | None:
    """Whose key OpenClaw's model calls use: "ours" (the reference to ALIAS), "theirs"
    (anything else, the owner's paste included) or "unset"; recorded. None: not known."""
    ran = await _cli(["config", "get", "models.providers.openrouter.apiKey", "--json"],
                     LOOK_TIMEOUT_SECS)
    if ran.rc == 1 and _UNSET in ran.text:
        seen = "unset"
    elif ran.rc != 0:
        return None
    else:
        ref = openclaw_client.cli_json(ran.out, lambda d: "source" in d)
        seen = "ours" if ref and ref.get("provider") == ALIAS else "theirs"
    await asyncio.to_thread(update, model=seen)
    return seen


# ------------------------------------------------------------------ status

def status(key: str | None, openrouter: bool) -> dict:
    """/health "agent_key": whether OpenClaw is on the device key."""
    if not agent_backend.HAS_AGENT:
        return {"state": OFF, "reason": "this device has no OpenClaw agent"}
    if not os.path.isfile(view_path()):
        return {"state": ABSENT, "reason": "OpenClaw keeps its own keys here (it runs on another "
                "device, or was set up without Teaport's installer)"}
    if not openrouter:
        return {"state": OTHER, "reason": "this device's AI service is not OpenRouter"}
    if not key:
        return {"state": NONE, "reason": "no AI key is set on this device yet"}
    data = load()
    out = _status(data)
    debt = data.get("index")
    if isinstance(debt, dict):   # a factory box's memory index, owed until it is built
        out["memory_index"] = WAITING_INDEX + (
            f" (the last try failed: {debt['error']}; it tries again later)" if debt.get("error") else "")
    return out


def _status(data: dict) -> dict:
    if data.get("restart"):
        return {"state": RESTART, "reason": "OpenClaw restarts to use the key once nobody is "
                "talking", "since": data.get("at"), "last_error": data.get("restart_error")}
    if data.get("reload"):
        return {"state": RELOAD, "reason": "OpenClaw has not read the new key yet; it tries again "
                "when nobody is talking", "since": data.get("at")}
    if data.get("model") in ("theirs", "unset"):
        return {"state": OWN, "reason": "OpenClaw answers with a key of its own; its web and "
                "memory search use the device key"}
    return {"state": SHARED, "reason": "OpenClaw uses the device key"
            + ("" if data.get("model") else " for web and memory search (its answers not checked yet)")}


def plain_failure(ran: "Ran") -> str:
    """A failed CLI run in an owner's words (status shows it; the journal keeps OpenClaw's
    own, redacted)."""
    text = ran.text.lower()
    if ran.rc is None:
        return "it took too long" if "too long" in ran.detail else "the agent could not be started"

    # a status counts only where it is said to be one: after HTTP, status, code or error
    # (JSON fields too), so a line number, a port, a pid or a count is never taken for it
    said = set(re.findall(r'(?:\bhttp(?:/[\d.]+)?|\bstatus(?:code)?|\bcode|\berror(?:_code)?)'
                          r'["\'\s:=_-]{0,4}\(?(\d{3})\b', text))

    def http(*codes: str) -> bool:
        return bool(said.intersection(codes))

    # first: a rate limit is not an empty account (OpenRouter's free-model 429 mentions credits)
    if http("429") or any(w in text for w in ("rate limit", "rate_limit", "rate-limit",
                                               "too many requests")):
        return "the AI service is busy"
    # OpenRouter says a spent key's limit with a 403 (the 10-17 outage)
    if http("402") or any(w in text for w in ("key limit", "insufficient credit",
                                               "out of credit", "payment required")):
        return "the AI account is out of credit"
    if http("401", "403") or any(w in text for w in ("unauthorized", "forbidden",
                                                      "invalid api key")):
        return "the AI service refused the key"
    if http("502", "503", "504") or any(w in text for w in (
            "econnrefused", "enotfound", "etimedout", "timeout", "timed out", "fetch failed",
            "network", "service unavailable", "bad gateway")):
        return "the AI service could not be reached"
    return "the agent reported an error"


# ------------------------------------------------------------------ the Restarter

class Restarter:
    """Beside the sessions (gateway_server's lifespan), one per brain. While nobody has
    talked for IDLE_SECS: brings the view file in step (a key or endpoint changed while the
    brain was down, or by the setup unit), retries an owed reload (not more often than
    RELOAD_RETRY_SECS), takes the look, and makes an owed restart (`openclaw gateway
    restart --safe`, checked idle again right before)."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_live = clock()
        self._reload_at = self._retry_at = self._index_at = 0.0
        self._look = True
        self._look_at, self._look_fails = 0.0, 0
        self._build: asyncio.Task | None = None

    def poke(self) -> None:
        """Something happened (the arbiter's holder changed, a save): counts as activity,
        and the Restarter looks again. Safe from any thread."""
        self._last_live = self._clock()
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):   # its loop has closed
                loop.call_soon_threadsafe(wake.set)

    def look_again(self) -> None:
        self._look, self._look_at, self._look_fails = True, 0.0, 0
        self.poke()

    async def _restart(self) -> tuple[bool, str]:
        ran = await _cli(["gateway", "restart", "--safe"], RESTART_TIMEOUT_SECS)
        if ran.rc == 0:
            return True, ""
        if any(s in ran.text for s in _NO_GATEWAY):
            return True, "not running"   # it reads the key when it starts
        logger.warning(f"agent key: `openclaw gateway restart` failed: {ran.why()}")
        return False, plain_failure(ran)

    async def _owe_index(self, debt: dict, live) -> None:
        """The memory index the installer owed (it set memory search up on the placeholder:
        OpenClaw 2026.10.5 pauses vector search after a provider change until an explicit
        build, and a build on the placeholder fails). Called only while nothing else is
        owed: `openclaw memory index` resolves the key through the running gateway, so a
        gateway that has not read the key yet would build on the placeholder. Built where
        memory search is still the installer's, as it set it up (memory_setup "current");
        anything else (the owner's provider, none, another model) drops the debt. A check
        that fails otherwise is not known, and keeps it. The build runs in a task of its
        own (_build_index), which a conversation that starts cancels."""
        ran = await _cli(["config", "get", "memory.search", "--json"], LOOK_TIMEOUT_SECS)
        if ran.rc == 1 and _UNSET in ran.text:
            setup = "none"
        elif ran.rc != 0:
            self._index_at = self._clock() + INDEX_BACKOFF_SECS[0]
            logger.info(f"agent key: memory search's setting could not be read ({ran.why()}); "
                        "its index is built later")
            return
        else:
            setup = memory_setup(openclaw_client.cli_json(ran.out), debt.get("model") or "",
                                 debt.get("base") or MEMORY_BASE_URL)
        if setup != "current":
            await asyncio.to_thread(update, index=None)
            logger.info(f"agent key: memory search is not the installer's as it set it up "
                        f"({setup}); no index built")
            return
        if live():
            return   # a conversation started meanwhile: the next quiet pass
        self._build = asyncio.get_running_loop().create_task(self._build_index(debt))

    async def _build_index(self, debt: dict) -> None:
        # Backed off before anything else: a build that ends with any error (its state
        # write failing on a full disk, say) is not started again at once.
        self._index_at = self._clock() + INDEX_BACKOFF_SECS[0]
        try:
            ran = await _cli(["memory", "index", "--force"], INDEX_TIMEOUT_SECS)
        except asyncio.CancelledError:
            self._index_at = 0.0   # stopped for a conversation: no try, no wait
            logger.info("agent key: the memory index build stopped for a conversation; it "
                        "runs again once nobody is talking")
            raise
        if ran.rc == 0:
            await asyncio.to_thread(update, index=None)
            logger.info("agent key: OpenClaw's memory index is built on the device key")
            return
        fails = int(debt.get("fails") or 0) + 1
        wait = INDEX_BACKOFF_SECS[min(fails, len(INDEX_BACKOFF_SECS)) - 1]
        self._index_at = self._clock() + wait
        await asyncio.to_thread(update, index=dict(debt, fails=fails, error=plain_failure(ran)))
        logger.warning(f"agent key: OpenClaw's memory index was not built ({ran.why()}); "
                       f"trying again in {wait:.0f} s")

    async def _pass(self, live) -> float:
        now_live = live()
        if now_live or self._was_live:
            self._last_live = self._clock()
        self._was_live = now_live
        if self._build is not None:
            # A build under way holds the pass: a conversation stops it at once (not a
            # try); else it is looked at again shortly. Nothing else is owed while it runs
            # (it started only then), and a key saved meanwhile is followed by the save.
            if not self._build.done():
                if not live():
                    return BUILD_POLL_SECS
                err = await cancel_and_wait(self._build)   # a cancel of this pass propagates
            else:
                err = await wait_ended(self._build)
            self._build = None
            if err is not None:
                logger.warning(f"agent key: the memory index build ended with {err!r}")
            return 0.0
        quiet = self._clock() - self._last_live
        idle = quiet >= IDLE_SECS and not live()
        if idle:   # a save follows the key itself; this is the catching up
            retry = self._clock() >= self._reload_at
            if retry and load().get("reload"):
                self._reload_at = self._clock() + RELOAD_RETRY_SECS
            await follow(retry=retry)
        if not os.path.isfile(view_path()) or not cli_installed():
            return POLL_SECS
        idle = idle and not live()   # again: the follow can take seconds
        if self._look and idle and self._clock() >= self._look_at:
            # the next try is set first: a look that raises (its state write on a full disk)
            # waits like one that could not tell, never the pass error's minute
            self._look_fails += 1
            self._look_at = self._clock() + min(LOOK_RETRY_SECS * 2 ** (self._look_fails - 1),
                                                LOOK_RETRY_MAX_SECS)
            if await look() is not None:
                self._look, self._look_fails = False, 0
            return 0.0
        if load().get("restart") and idle and self._clock() >= self._retry_at and not live():
            ok, why = await self._restart()
            if ok:
                await asyncio.to_thread(update, restart=False, restart_error=None)
                logger.info("agent key: OpenClaw restarted to use the key" if not why else
                            "agent key: OpenClaw is not running; it reads the key when it starts")
            else:
                self._retry_at = self._clock() + RETRY_SECS
                await asyncio.to_thread(update, restart_error=why)
                logger.warning(f"agent key: restarting OpenClaw failed ({why}); trying again "
                               f"in {RETRY_SECS:.0f} s")
            return 0.0
        owed = load()
        debt = owed.get("index")
        if debt is not None and not isinstance(debt, dict):
            await asyncio.to_thread(update, index=None)   # a shape this code never wrote
            debt = None
        if (debt and idle and not owed.get("reload") and not owed.get("restart")
                and self._clock() >= self._index_at and holds(*target()) == KEY and not live()):
            await self._owe_index(debt, live)
            return 0.0
        if (self._look or load().get("restart") or load().get("index")) and quiet < IDLE_SECS:
            return min(POLL_SECS, IDLE_SECS - quiet + 0.1)
        return POLL_SECS

    async def run(self, live, listeners: list | None = None) -> None:
        """`live()`: is a conversation live anywhere? `listeners`: the session arbiter's."""
        self._loop, self._wake = asyncio.get_running_loop(), asyncio.Event()
        wake, self._was_live = self._wake, False
        if listeners is not None:
            listeners.append(self.poke)
        self._last_live = self._clock()
        try:
            while True:
                try:
                    timeout = await self._pass(live)
                except Exception as e:  # noqa: BLE001 -- the loop must outlive a bad pass
                    logger.warning(f"agent key: the Restarter's pass failed: {e!r}")
                    timeout = ERROR_BACKOFF_SECS
                if timeout > 0:
                    with contextlib.suppress(asyncio.TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout)
                    wake.clear()
        finally:
            if self._build is not None:
                build, self._build = self._build, None
                err = await cancel_and_wait(build)
                if err is not None:
                    logger.warning(f"agent key: the memory index build ended with {err!r}")
            if listeners is not None and self.poke in listeners:
                listeners.remove(self.poke)
            self._loop = self._wake = None


RESTARTER = Restarter()


def main(argv=None) -> int:
    """The installer's calls (install.sh), as the run user. `write --etc DIR [--base-url
    URL] [--create]`: the view file (openclaw_key_refs), for the endpoint the installer is
    about to write (brain.env may not be there yet); prints what it holds (KEY, NO_KEY or
    NOT_OPENROUTER) and, on the next line, its path, never the key. `owe-index --model M
    [--base-url B]`: memory search was set up on the placeholder, so the Restarter builds
    its index once there is a key (openclaw_memory_embeddings). `memory-setup --model M
    [--base-url B]`: memory_setup for memory.search's JSON on stdin (memory_search_setup)."""
    ap = argparse.ArgumentParser(prog="python -m teaport_brain.agent_key")
    ap.add_argument("cmd", choices=["write", "owe-index", "memory-setup"])
    ap.add_argument("--etc", default="/etc/teaport")
    ap.add_argument("--base-url")
    ap.add_argument("--model", default="")
    ap.add_argument("--create", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "memory-setup":   # `config get memory.search --json`'s output on stdin
        # The same parser as the Restarter's (cli_json: plugin and proxy banners before the
        # JSON are skipped). Output that holds no object is no setting at all.
        search = openclaw_client.cli_json(sys.stdin.buffer.read())
        print(memory_setup(search, args.model, args.base_url or MEMORY_BASE_URL))
        return 0
    if args.cmd == "owe-index":
        update(index={"model": args.model, "base": args.base_url or MEMORY_BASE_URL, "fails": 0})
        return 0
    key, openrouter = target(args.etc, args.base_url)
    try:
        write_view(key, openrouter, create=args.create)
    except OSError as e:
        print(f"error: {e.strerror or e}", file=sys.stderr)
        return 1
    print(holds(key, openrouter))
    print(view_path())
    return 0


if __name__ == "__main__":
    sys.exit(main())
