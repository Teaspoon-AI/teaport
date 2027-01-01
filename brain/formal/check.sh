#!/usr/bin/env bash
# Run every model in this directory. Needs Java 11+ and tla2tools.jar:
#   TLA_TOOLS=/path/to/tla2tools.jar ./check.sh          # the default run (CI)
#   TLA_TOOLS=/path/to/tla2tools.jar ./check.sh --full   # plus the long rows (by hand)
#
# --full adds the rows too large for the default run: today six SttCommit rows (the
# carry, the missed stop, the repaired final and the reset in their full environments) whose state
# spaces are tens of millions, and SttSlice's three-word rows, its peek with frozen
# bounds, its peek at the owed-peek row's bounds, and its early settle with lossy
# previews, with the peek too, and at three words (formal/README.md). The default run
# does not guard every shipped fix: the peek's owed flag (_Peek.owed) is guarded only by
# SttSlice's two --full peek rows.
# Nothing runs it automatically (CI runs the default on push and pull request): it is a
# manual gate, to run before merging any change to SttCommit.tla or SttSlice.tla or to the
# paths they model (stt.py's commits, the hold, the backstop, the carry; the slicing).
# About an hour.
#
# Each row prints the design checked and its verdict, and is GATED against the
# expectation in the last column: this script exits nonzero if any row misses it --
# an "expected: holds" design that is violated; an "expected: FAILS <Prop>" design
# that holds (a lost counterexample), or that now fails on a DIFFERENT invariant than
# the one it names (e.g. a broken TypeOK masking the real counterexample); or a row
# with no verdict at all. The FAILING rows are intentional: the designs we rejected,
# kept so their counterexamples stay reproducible.
#
# A FAILS row MUST name the single property it is kept to demonstrate, and the gate
# insists the named one is what fell (a nameless FAILS row is a bad expectation). Its
# cfg may also list guard invariants (TypeOK, ...) the design does not break -- but not
# a second one it does: a rejected design often violates several, and TLC reports
# whichever its search reaches first, which varies with the seed, so a row listing two
# falling properties would name a different one run to run.
#
# Each row runs under a time limit (#189: a TLC run can freeze with every thread asleep,
# and would hang the job with no verdict for the rows after it). A row past its limit is
# killed and reported as "<-- TIMED OUT", a failure of its own, distinct from NO VERDICT:
#   TLC_ROW_TIMEOUT       seconds per default row (default 600; the slowest default rows,
#                         sc_verdict and ss_shipped_freeze, take ~2 min on CI's runner,
#                         and past 5 min on a desktop busy with other TLC runs)
#   TLC_FULL_ROW_TIMEOUT  seconds per --full row (default 3600; the largest known,
#                         ss_peek_freeze, takes ~18 min on the desktop)
#   TLC_MIN_FREE_MB       a row is not started below this much free disk (default 400)
#
# Each run works in a private temp dir (mktemp under $TMPDIR, else /tmp), removed on any
# exit -- success, failure, timeout, Ctrl-C or TERM: TLC's state pools go to a -metadir
# there (emptied after every row), and its standard-module extraction to a
# -Djava.io.tmpdir there. Leftover pools once filled the disk, and two runs sharing
# /tmp's extracted Naturals.tla gave "Fatal errors while parsing" (#189), so two runs at
# once, in one checkout or two, do not touch each other's files.
set -u
fails=0            # rows whose verdict did not match the expectation they declare
case "${1:-}" in
  --full) FULL=1 ;;
  "")     FULL=0 ;;
  *)      echo "usage: $0 [--full]" >&2; exit 2 ;;
esac
JAR="${TLA_TOOLS:-tla2tools.jar}"
[ -f "$JAR" ] || { echo "tla2tools.jar not found; set TLA_TOOLS=/path/to/tla2tools.jar" >&2; exit 2; }
JAR=$(cd "$(dirname "$JAR")" && pwd)/$(basename "$JAR")   # absolute: the cd below
ROW_TIMEOUT="${TLC_ROW_TIMEOUT:-600}"
FULL_ROW_TIMEOUT="${TLC_FULL_ROW_TIMEOUT:-3600}"
MIN_FREE_MB="${TLC_MIN_FREE_MB:-400}"
for v in ROW_TIMEOUT FULL_ROW_TIMEOUT MIN_FREE_MB; do
  # Digits only, and above zero by value: "00" is zero too, and to timeout(1) zero means
  # no limit at all -- the unbounded row this check exists to stop.
  case "${!v}" in
    ''|*[!0-9]*) echo "TLC_$v must be a positive whole number, got '${!v}'" >&2; exit 2 ;;
  esac
  if [ "$((10#${!v}))" -le 0 ]; then
    echo "TLC_$v must be a positive whole number, got '${!v}'" >&2; exit 2
  fi
done
command -v timeout >/dev/null || { echo "check.sh needs timeout(1) (GNU coreutils)" >&2; exit 2; }
cd "$(dirname "$0")"

RUN_DIR=$(mktemp -d "${TMPDIR:-/tmp}/teaport-formal.XXXXXX") || exit 2
mkdir -p "$RUN_DIR/tmp"
child=             # the running row's timeout(1) pid, killed if the run is stopped
cleanup() {
  if [ -n "$child" ]; then kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; fi
  rm -rf "$RUN_DIR"
}
trap cleanup EXIT
trap 'echo; echo "interrupted" >&2; exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
limit=$ROW_TIMEOUT # the current row's limit; the --full blocks raise it

run() {  # run <module> <config> <expectation>
  printf '  %-12s %-32s %-26s ' "$1" "$2" "$3"
  local free start rc
  verdict=
  free=$(df -Pk "$RUN_DIR" | awk 'NR == 2 { print int($4 / 1024) }')
  if [ "${free:-0}" -lt "$MIN_FREE_MB" ]; then
    out=; verdict=lowdisk; label="not run: ${free:-?} MB free under $RUN_DIR (TLC_MIN_FREE_MB=$MIN_FREE_MB)"
  else
    # -deadlock: a state with no successor is not a finding here. The bounds every model
    # carries (stops, faults, the engine's closes) make terminal states ordinary, and
    # the properties are invariants over the states reached -- except Owed.tla's liveness
    # rows, whose fair spec reads a terminal state as stuttering, which is what they mean.
    # In the background so a trapped signal runs at once (bash defers traps until a
    # foreground child exits) and cleanup can kill it; -k: KILL a JVM that ignores TERM.
    timeout -k 10 "$limit" java -Djava.io.tmpdir="$RUN_DIR/tmp" -XX:+UseParallelGC \
        -cp "$JAR" tlc2.TLC -nowarning -deadlock -workers auto \
        -metadir "$RUN_DIR/states" -config "$2.cfg" "$1" >"$RUN_DIR/out" 2>&1 &
    child=$!; start=$SECONDS
    wait "$child"; rc=$?
    child=
    out=$(cat "$RUN_DIR/out")
    rm -rf "$RUN_DIR/states"   # this row's pools: a finished row's are no use to the next
    # 124: timeout sent TERM; 137 at the limit: and then KILL (-k), TERM ignored (137
    # before it is a KILL from elsewhere, the OOM killer say: NO VERDICT, below).
    if [ "$rc" -eq 124 ] || { [ "$rc" -eq 137 ] && [ $((SECONDS - start)) -ge "$limit" ]; }; then
      verdict=timeout; label="timed out after ${limit}s"
    fi
  fi

  # The verdict TLC actually produced, and a human label for it.
  if [ "$verdict" = timeout ] || [ "$verdict" = lowdisk ]; then
    :
  elif grep -qi "no error has been found" <<<"$out"; then
    verdict=holds; label=holds
  elif grep -q "Temporal properties were violated" <<<"$out"; then
    # TLC does not name the temporal property that fell. A liveness row checks exactly
    # one PROPERTY, so that is the one; a cfg with two cannot name it and the gate below
    # reports the row as WRONG PROPERTY.
    verdict=fails
    props=$(sed -En 's/^[[:space:]]*PROPERTY[[:space:]]+([A-Za-z][A-Za-z0-9_]*).*/\1/p' "$2.cfg")
    if [ "$(wc -w <<<"$props")" -eq 1 ]; then label="Property $props is violated"
    else label="a temporal property is violated"; fi
  elif grep -qE "is violated|were violated" <<<"$out"; then
    verdict=fails
    label=$(grep -oE "(Invariant|Property) [A-Za-z0-9_]+ is violated" <<<"$out" | head -1)
    [ -n "$label" ] || label="a property is violated"
  else
    verdict=error; label="ERROR (not a verdict): $(grep -m1 -E "Error|error|Exception" <<<"$out")"
  fi
  printf '%s' "$label"

  # What the row declares it expects. A FAILS row must also name the property it is
  # kept to demonstrate (the token after FAILS); a holds row names nothing.
  case "$3" in
    *FAILS*) expect=fails
             want=$(sed -En 's/.*FAILS[[:space:]]+([A-Za-z][A-Za-z0-9_]*).*/\1/p' <<<"$3") ;;
    *holds*) expect=holds; want= ;;
    *)       expect=bad;   want= ;;
  esac
  # The invariant TLC actually reported (empty if it was not an invariant violation).
  got=$(sed -En 's/.*(Invariant|Property)[[:space:]]+([A-Za-z][A-Za-z0-9_]*)[[:space:]]+is violated.*/\2/p' <<<"$label")

  # Gate: verdict direction first, then -- for a named FAILS row -- property identity.
  if [ "$expect" = bad ]; then
    printf '   <-- BAD EXPECTATION (needs holds/FAILS)\n'; fails=$((fails + 1))
  elif [ "$expect" = fails ] && [ -z "$want" ]; then
    printf '   <-- BAD EXPECTATION (FAILS must name its property)\n'; fails=$((fails + 1))
  elif [ "$verdict" = timeout ]; then
    printf '   <-- TIMED OUT\n'; fails=$((fails + 1))
  elif [ "$verdict" = error ] || [ "$verdict" = lowdisk ]; then
    printf '   <-- NO VERDICT\n'; fails=$((fails + 1))
  elif [ "$verdict" != "$expect" ]; then
    printf '   <-- MISMATCH (expected %s)\n' "$expect"; fails=$((fails + 1))
  elif [ "$expect" = fails ] && [ "$got" != "$want" ]; then
    printf '   <-- WRONG PROPERTY (expected %s, got %s)\n' "$want" "${got:-<none>}"; fails=$((fails + 1))
  else
    printf '\n'
  fi
}

echo "Followup.tla — retiring a one-shot order at the first text of the completion that read it (ClientNotes' reaction; the consult follow-up's until #203)"
run Followup.tla fu_asWritten_loss    "(expected: FAILS NoSilentLoss)"
run Followup.tla fu_asWritten_repeat  "(expected: FAILS NoRepeatRecital)"
run Followup.tla fu_gateOnOwn_repeat  "(expected: FAILS NoRepeatRecital)"
run Followup.tla fu_retireOnRead      "(expected: holds — AS SHIPPED: retired at the first text; an unanswered order goes only by expiry or a newer order)"
run Followup.tla fu_retireOnStart_loss "(expected: FAILS NoSilentLoss — a mutant of the retirement point: retired at the response start frame, before the request carries it)"
run Followup.tla fu_speechWindow_loss  "(expected: FAILS NoSilentLoss — a mutant of the window: posted while only nobody speaks; the shipped trigger fires on any completion's first text, so an older completion's text spends the newer order)"
echo
echo "Followup.tla — PR #13: releasing the LLM latch on a tool call (LATCH)"
run Followup.tla fu_clearedOnToolCall_existing "(expected: holds — blind)"
run Followup.tla fu_held_interject             "(expected: FAILS NoInterjectMidTurn — the commit-claim race every design before #203 had: an order posted behind a turn committed but not started)"
run Followup.tla fu_clearedOnToolCall_interject "(expected: FAILS NoInterjectMidTurn — that race, and PR #13's own: an order posted between a bare tool call and its answering completion)"
run Followup.tla fu_held_deadair               "(expected: FAILS NoDeadAirDuringTool — historical: the narrator skips its line while a call is out since #230)"
run Followup.tla fu_clearedOnToolCall_deadair  "(expected: holds — historical, as above)"
run Followup.tla fu_turnAware_interject        "(expected: holds — a turn committed but not started shuts the window too (TurnCommitMark))"
run Followup.tla fu_turnAware_deadair          "(expected: holds — historical, as above)"
run Followup.tla fu_turnAware_all              "(expected: holds)"
echo
echo "Owed.tla — owed until heard (#203): the record, the note rendered per request, closed on evidence"
echo "  (written before the code; owed.py, the render hook and the gate's door implement it)"
run Owed.tla ow_design            "(expected: holds — the design as the model corrected it (anyMiss, about), runs that tell part or nothing, every safety property)"
run Owed.tla ow_design_live       "(expected: holds — OwedResolvesOrWaits under FairSpec: heard, the session ends, the one re-offer is spent, or the caller asked to wait, or stopped its telling, and has not spoken since)"
run Owed.tla ow_hold_unconditional "(expected: FAILS OwedResolves — the liveness claimed before the held turn was modelled, \"without assuming the caller ever speaks\": after \"Okay, wait.\" (held: nothing asked, the re-offer disarmed) an owed record stays untold until they speak)"
run Owed.tla ow_holdArmed         "(expected: FAILS QuietWhileWaiting — the hold leaves the re-offer armed (before 5aaf9a28; and until the 2026-11-19 audit for a cut sync answer's record, made after the hold): re-offered into the wait the caller asked for)"
run Owed.tla ow_holdLandRuns      "(expected: FAILS QuietWhileWaiting — a consult that lands while the caller's wait stands asks its run (the code before the 2026-11-19 audit): quiet if it landed inside the held turn, spoken a moment after)"
run Owed.tla ow_stopWaits         "(expected: FAILS UntoldAfterStop — a bare \"Stop.\" taken as a \"wait\" (the code before 2026-12-31): a consult that lands after it asks no run and arms nothing, and one that landed before it, its run dropped at the door by the stop's own turn, is disarmed: untold until they speak)"
run Owed.tla ow_stopWaits_live    "(expected: FAILS OwedResolvesOrWaits — the same under FairSpec: an owed record whose telling nobody stopped is never told while the caller is silent)"
run Owed.tla ow_stopReoffers      "(expected: FAILS CutStaysQuiet — the telling a \"Stop.\" cut stays armed (a sync answer's record is made when its verdicts land, after the hold): re-offered ten seconds after they told it to stop)"
run Owed.tla ow_stopCounted       "(expected: FAILS CutStaysQuiet — only our own run, or a cut telling that counts (cuts), is one a \"Stop.\" cut: a caller's reply telling it, stopped before any of it was charted heard, is re-offered ten seconds later)"
run Owed.tla ow_asWritten_closed  "(expected: FAILS ClosedOnEvidence — DESIGN §3 as written: an uncut run closes, and a run that told one item of two played through)"
run Owed.tla ow_asWritten_live    "(expected: FAILS OwedResolvesOrWaits — DESIGN §4 as written: a run with no audio (or dropped at the hold cap) arms no re-offer, owed for good)"
run Owed.tla ow_fraction          "(expected: FAILS ClosedOnEvidence — today's >= 1/3 of the words: a run cut before its items closes (#203))"
run Owed.tla ow_countSettle       "(expected: FAILS ClosedOnEvidence — two uncut noted replies close, neither with every item (X2-Igone))"
run Owed.tla ow_singleWord        "(expected: FAILS ClosedOnEvidence — no common-word list: \"Sure, take your time.\" closes)"
run Owed.tla ow_oneItem           "(expected: FAILS ClosedOnEvidence — one item's terms close a two-item outcome)"
run Owed.tla ow_ledgerMax         "(expected: FAILS ClosedOnEvidence — the ledger's heard_text as it is (the longer of the pts prefix and an estimate): a cut reads as more than played)"
run Owed.tla ow_storeNote         "(expected: FAILS NoStoredNote — the note stored at landing: rendered to the turn after it was heard)"
run Owed.tla ow_renderInGet       "(expected: FAILS NoteWhileOwed — the hook in get_chat_completions: the speculative reply goes out bare)"
run Owed.tla ow_runAfterCut       "(expected: FAILS OneReoffer — no bound on runs after a cut or a turn (today's 3-attempt loop, §4 (c)))"
run Owed.tla ow_lagSettle         "(expected: FAILS NoRunAfterHeard — the lull reads the record before the settle feed: a re-offer after a full telling)"
run Owed.tla ow_lagSettle_repeat  "(expected: FAILS NoRepeatRecital — the same: the re-offer recites what the caller just heard (08-26 08:17))"
run Owed.tla ow_askOnly           "(expected: FAILS NoRunAfterHeard — the run validated only at gate.ask: a post-tool answer ahead of it told it)"
run Owed.tla ow_oneSlot           "(expected: FAILS HoldNoLoss — the hold's single slot: a held run and a held post-tool answer, the newer displaces the older)"
run Owed.tla ow_turnLevel         "(expected: FAILS NoRunUnderSpeech — a turn-level window: the run goes into speech whose words have not come (#197))"
run Owed.tla ow_vadLevel          "(expected: FAILS NoRunMidTurn — a VAD-level window: the run goes between a tool call and its answer)"
run Owed.tla ow_endClearsTool     "(expected: FAILS NoRunMidTurn — the gate's turn ends at a completion's End with its call still out (\"Let me check.\" + a tool): the run goes before the answer)"
run Owed.tla ow_staleFlag          "(expected: FAILS OwedResolvesOrWaits — the gate's tool round as one flag: a cancelled call's uninterruptible in-progress frame sets it after the barge-in, no completion clears it, the door and the lull stay shut)"
run Owed.tla ow_adoptDropsKeys     "(expected: FAILS NoRepeatRecital — the commit adopting a speculation does not register the keys its note carried: a full telling is no evidence, and the lull tells it again)"
run Owed.tla ow_failure           "(expected: holds — a failure record (one item, told whole) under the design (judge, vague replies included): every safety property)"
run Owed.tla ow_failure_live      "(expected: holds — a failure record: OwedResolvesOrWaits under FairSpec)"
run Owed.tla ow_rewriteOnce       "(expected: FAILS NoStaleResult — the landing rewrites the tool result once (before #386): a consult that fails before its placeholder is in the context finds nothing, and the placeholder that comes in after says it is still running)"
run Owed.tla ow_noRenderPlace     "(expected: FAILS NoStaleResult — the held landing placed only by the placeholder's on_context_updated task, not by the render: the landing run renders before that task has run and reads the placeholder)"
run Owed.tla ow_failure_aboutVague "(expected: FAILS ClosedOnEvidence — a failure closed by a reply ABOUT it by its words (before #380): a vague \"I don't have it yet\" that names the request is heard to its end and closes it unheard)"
run Owed.tla ow_failure_judgeWrong "(expected: FAILS ClosedOnEvidence — the failure judge answers HEARD on a vague reply (the measured residual: 0/30 on the eval's cases, 7/37 on the model's own tellings): the record closes unheard)"
run Owed.tla ow_failure_noBackstop "(expected: FAILS RetellOnce — a failure's reply with no verdict counts for nothing (the code before the 2026-11-19 audit): with the failure judge down, a failure heard in the caller's turn stays owed and every turn after tells it again)"
run Owed.tla ow_failure_nvCutFree  "(expected: FAILS BoundedTellings — only a reply played through with no verdict counts, not one cut (the audit's first draft): told and cut on every turn with the judge down, a failure stays owed)"
run Owed.tla ow_failure_splitCount "(expected: FAILS RetellOnce — a failure's unjudged replies played through counted apart from its cut tellings, as an answer's are: one played through, one cut, and a third telling begins)"
run Owed.tla ow_failure_noVerdict  "(expected: FAILS ClosedOnEvidence — NOVERDICT on a failure, the residual: the failure judge gives no verdict in time, and the second telling nobody could confirm closes the record on a reply that told nothing of it)"
run Owed.tla ow_failure_noVerdict_rest "(expected: holds — NOVERDICT on a failure: RetellOnce and BoundedTellings by the one count, and every property but ClosedOnEvidence and the ones a missing verdict leaves stale meanwhile (NoStaleNote, NoRunAfterHeard, NoRepeatRecital: heard and still owed until the second; NoNoteAfterDecline: a cut reply nobody judged has no words read))"
run Owed.tla ow_failure_ptOwes     "(expected: FAILS RetellOnce — PTOWES on a failure, the residual (0/22 and 0/84 measured): an explicit OWED on a full telling is believed, no backstop bounds it, and every turn after tells it again)"
run Owed.tla ow_failure_ptOwes_rest "(expected: holds — PTOWES on a failure: what a false OWED cannot break (ClosedOnEvidence, the note, the door, OneReoffer, DeclinedOnEvidence); RetellOnce, BoundedTellings and the stale-note properties fall, and NoNoteAfterDecline with them; CutStaysQuiet is not claimed: a telling the judge took for none is re-offered after a Stop)"
run Owed.tla ow_failure_runOnly   "(expected: FAILS NoRepeatRecital — a failure closed only by an uncut run: heard to its end on any other path, it is re-offered)"
run Owed.tla ow_failNotAbout      "(expected: FAILS NoStaleNote — a failure record with no terms (before the formal audit's C1): a telling in its own words, by any reply but its run, is not about it, never closes it, and the note says NOT heard)"
run Owed.tla ow_flaky             "(expected: FAILS NoRedundantLookup — FLAKY (measured 1/20 in round 1): a re-lookup with the note in view)"
run Owed.tla ow_flaky_rest        "(expected: holds — FLAKY: every other property; a re-lookup costs time, never a lost or repeated answer)"
run Owed.tla ow_judgeWrong        "(expected: FAILS ClosedOnEvidence — the cut judge answers HEARD when the rest held part of the answer (the residual, 1/145 measured): the record closes unheard)"
run Owed.tla ow_prefixLexical     "(expected: FAILS ClosedOnEvidence — a cut decided by the lexical rule on the heard prefix (a8fa2ba): two content words of each item close it before its facts are out)"
run Owed.tla ow_judgeOwes         "(expected: FAILS NoRunAfterHeard — OWES, the residual: the judge answers OWED (or not in time) though all was heard (14/96 measured, at the trailing edge); the record stays owed and the lull re-offers it)"
run Owed.tla ow_judgeOwes_rest    "(expected: holds — OWES: every property, RetellOnce included, but NoRunAfterHeard (the re-offer's repeat of what was heard) and NoStaleNote (the note says unheard meanwhile; 10 steps))"
run Owed.tla ow_gist_lexical      "(expected: FAILS RetellOnce — CLOSE lexical with LEXMISS, as shipped in #204: a one-fact answer told in the caller's words reads as not covering, and every noted turn re-tells it (2026-10-23 14:06))"
run Owed.tla ow_gist_noBackstop   "(expected: FAILS RetellOnce — the gist judge with no backstop: a judge that answers OWED on full tellings (PTOWES) re-tells a heard answer on every turn)"
run Owed.tla ow_gist_oneReply     "(expected: FAILS RetellOnce — the judges read the one reply, not what was heard of the record: a re-telling cut before its facts is OWED though the telling before it was heard)"
run Owed.tla ow_gist_ptOwes       "(expected: FAILS NoStaleNote — PTOWES, the residual (2-4/29 measured): a full telling judged OWED, the next request still says NOT heard)"
run Owed.tla ow_gist_ptOwes_rest  "(expected: holds — PTOWES on an answer: every property but the one re-telling and its stale note; RetellOnce by the backstop, which an answer has and a failure's OWED does not (ow_failure_ptOwes))"
run Owed.tla ow_gist_noVerdict    "(expected: FAILS ClosedOnEvidence — NOVERDICT, the user's choice: no verdict on a reply about the record played through closes it, a mention with no answer included)"
run Owed.tla ow_gist_noVerdict_rest "(expected: holds — NOVERDICT: every other property)"
run Owed.tla ow_gist_wrong        "(expected: FAILS ClosedOnEvidence — the gist judge answers HEARD on a part or a mention (0/25 by majority measured))"
run Owed.tla ow_gist_twice        "(expected: FAILS ClosedOnEvidence — TWICE: two about-replies with no answer in a row, and the backstop closes it unheard)"
run Owed.tla ow_noDecline         "(expected: FAILS NoNoteAfterDecline — before #231: the words that cut a telling are not read; after \"that's all I needed\" every request still carries the note)"
run Owed.tla ow_declineAfter      "(expected: FAILS NoNoteAfterDecline — the decline check beside the render, not before it: the reply to the dismissal itself carries the note)"
run Owed.tla ow_declineMiss       "(expected: FAILS NoNoteAfterDecline — DECMISS, the residual (35/660 measured): the check answers WANTED on a dismissal; the record stays owed until it is heard, cut twice or re-offered)"
run Owed.tla ow_declineMiss_rest  "(expected: holds — DECMISS: every other property; a missed dismissal costs at most the tellings BoundedTellings allows)"
run Owed.tla ow_declineWrong      "(expected: FAILS DeclinedOnEvidence — the check answers DECLINED on words that wanted the rest (10/770 measured): the record ends unheard)"
run Owed.tla ow_cutsUncounted     "(expected: FAILS BoundedTellings — before #231: a cut telling counts toward nothing, and a record told and cut on every turn stays owed (10-25: five tellings in five minutes))"
run Owed.tla ow_cutRecord         "(expected: holds — ORIGIN cut: a sync answer's record made at the cut of its first telling (the issue's own cases), every safety property)"
run Owed.tla ow_cutRecord_live    "(expected: holds — ORIGIN cut: OwedResolvesOrWaits under FairSpec)"
run Owed.tla ow_cutRecordUnread   "(expected: FAILS NoNoteAfterDecline — the record made at a cut has nothing due (the first fix's gap, found in review): \"that's all I needed\" cuts a web_search answer and the next request carries its note)"
echo
echo "OwedAnswers.tla — how a sync tool's answer becomes owed (#204): position, one more reply, the narrow re-lookup"
run OwedAnswers.tla oa_design          "(expected: holds — position only: an answer's first reply settles it if it says something of its own, one more if it did not; a caller turn in words of their own ends it; a round is a record's re-lookup only in the turn right after its cut)"
run OwedAnswers.tla oa_lose            "(expected: holds — LOSE: the caller moves on before the answer was settled; every property but NoRedundantLookup still holds)"
run OwedAnswers.tla oa_lose_lookup     "(expected: FAILS NoRedundantLookup — LOSE, what remains of before #204: an answer the caller moved on from is history, and the B0 shape may look it up again)"
run OwedAnswers.tla oa_lose_aside      "(expected: FAILS RecordIsOwn — ASIDE, the one case left: a caller turn in words of their own drops the post-tool request and is answered with something else, taken for the telling)"
run OwedAnswers.tla oa_fillerSettles   "(expected: FAILS RecordIsOwn — a reply with no terms of its own settles it (74c3509): \"Sure, take your time.\" cut is a record)"
run OwedAnswers.tla oa_ownWordsKeep    "(expected: FAILS RecordIsOwn — a caller turn in words of their own leaves an older answer open (74c3509): another question's answer, cut, is its record)"
run OwedAnswers.tla oa_streamCut_rest  "(expected: holds — STREAMCUT: a telling cut mid-stream spends a reply; every other property)"
run OwedAnswers.tla oa_streamCut       "(expected: FAILS NoRedundantLookup — STREAMCUT, the residual: both replies cut mid-stream (or unheard, then cut mid-stream), no record, the B0 shape)"
run OwedAnswers.tla oa_late            "(expected: holds — LATE: the readers' bounded wait runs out before a cut telling's settle, which re-reads the live book; every property)"
run OwedAnswers.tla oa_noCutRecord     "(expected: FAILS NoRedundantLookup — no record from a cut sync answer (before #204's sync extension: W-goahead 20/20 re-fetch))"
run OwedAnswers.tla oa_postOnly        "(expected: FAILS NoRedundantLookup — only the post-tool request carries the answer: the caller's turn that dropped it tells it, is cut, no record)"
run OwedAnswers.tla oa_noSecondChance  "(expected: FAILS NoRedundantLookup — the first reply only: the post-tool reply unheard, the telling after it cut, no record)"
run OwedAnswers.tla oa_partialRecord   "(expected: FAILS RecordIsOwn — a record from a telling cut mid-stream: a fragment)"
run OwedAnswers.tla oa_callRecords     "(expected: FAILS RecordIsOwn — a reply that calls again settles: its line before the call, cut, a record)"
run OwedAnswers.tla oa_actionOwed      "(expected: FAILS NoConfirmationOwed — an action's cut confirmation made a record)"
run OwedAnswers.tla oa_keepOpen        "(expected: FAILS NoLaterRoundFiling — a new round leaves an older answer open: the newer round's post-tool reply files it (the third review's cases A, C))"
run OwedAnswers.tla oa_relookAll       "(expected: FAILS NoRedundantLookup — every round started while a record is owed is its re-lookup: a new question's cut telling, no record)"
run OwedAnswers.tla oa_vagueConsent    "(expected: FAILS NoRedundantLookup — a round whose words carry no terms is a re-lookup whenever a record is owed (9b602f8; the fourth review's trace): \"Sure, go ahead.\" swallowed)"
run OwedAnswers.tla oa_lateReplace     "(expected: FAILS OwedUnheard — the late settle makes its record whatever the book holds: after a full telling)"
run OwedAnswers.tla oa_lateNoEvidence  "(expected: FAILS OwedUnheard — a reply rendered with the open answer is no evidence for the record made of it since: told in full, still owed)"
run OwedAnswers.tla oa_prefixLexical   "(expected: FAILS ToldOnHearing — a sync cut judged by the lexical rule on the heard prefix (a8fa2ba): \"the developer kit at two hundred\" taken for heard, no record)"
echo
echo "UserTurn.tla — whether the user can interrupt the bot at all"
echo "  (the precondition Ledger/LedgerPlayout's Interrupt action takes for granted)"
run UserTurn.tla ut_asWritten_nostrandedturn    "(expected: FAILS NoStrandedTurn)"
run UserTurn.tla ut_asWritten_nomissedbargein         "(expected: FAILS NoMissedBargeIn)"
run UserTurn.tla ut_retryOnQuiet_nostrandedturn "(expected: holds)"
run UserTurn.tla ut_retryOnQuiet_nomissedbargein      "(expected: holds)"
echo
echo "UserTurn.tla — the speculative reply (SPEC): asked on the settled interim under the ceiling, adopted at the commit"
run UserTurn.tla ut_spec_byContext_nostrandedturn  "(expected: holds)"
run UserTurn.tla ut_spec_byContext_nomissedbargein "(expected: holds)"
run UserTurn.tla ut_spec_byContext_nostalereply    "(expected: holds)"
run UserTurn.tla ut_spec_byText_nostalereply       "(expected: FAILS NoStaleReply — a context written after the snapshot)"
run UserTurn.tla ut_spec_byHistory_nostalereply    "(expected: FAILS NoStaleReply — a final that differs from the interim)"
echo
echo "UserTurn.tla — the reply hold (HOLD, #85): a reply started over a caller who resumed"
run UserTurn.tla ut_hold_none_nostalereply           "(expected: FAILS NoStaleReply — before #85: the reply plays over the resumed caller)"
run UserTurn.tla ut_hold_none_nosplitturn            "(expected: FAILS NoSplitTurn — before #85: a reply dropped unplayed leaves fragment + continuation)"
run UserTurn.tla ut_hold_gateNoMerge_nosplitturn     "(expected: FAILS NoSplitTurn — the hold without TurnMerge)"
run UserTurn.tla ut_hold_gateNoResume_nosilencedbot  "(expected: FAILS NoSilencedBot — first cut: a drop left the queue paused)"
run UserTurn.tla ut_hold_gateEndWaits_noendbehindhold "(expected: FAILS NoEndBehindHold — first cut: the End waited behind the hold)"
run UserTurn.tla ut_hold_gateNoEnding_noendbehindhold "(expected: FAILS NoEndBehindHold — no _ending: a hold started behind the End)"
run UserTurn.tla ut_hold_gateKeepsTool_nolatetool    "(expected: FAILS NoLateToolRound — before 2026-10-15: a dropped hold's tool-call frames (Uninterruptible) land after the turn that dropped it)"
run UserTurn.tla ut_hold_gateDropsResult_noorphancall "(expected: FAILS NoOrphanCall — c1c329f: a drop dropped a held result whose IN_PROGRESS had passed: the call never settled)"
run UserTurn.tla ut_hold_gateNoFoldCancelled_nosplitturn "(expected: FAILS NoSplitTurn — before 2026-10-15: the merge refused across the tool round the drop cancelled)"
run UserTurn.tla ut_hold_gate_all                    "(expected: holds — as shipped, ASSUMING the words arrive before the release timer / cap)"
run UserTurn.tla ut_hold_gate_timed_nostalereply     "(expected: FAILS NoStaleReply — the timers as they are: the ACCEPTED RESIDUAL, words later than the release)"
run UserTurn.tla ut_hold_gate_timed_rest             "(expected: holds — the timers as they are: every other property)"
echo
echo "UserTurn.tla — the barge-in pause (PAUSE, #86): pause on speech, cancel on words, resume on none"
run UserTurn.tla ut_pause_asWritten_nolostanswer      "(expected: FAILS NoLostAnswer — first cut: a one-word answer over the reply's end, dropped)"
run UserTurn.tla ut_pause_aOnly_nolostanswer          "(expected: FAILS NoLostAnswer — the near-end rule alone: an answer 0.5-1 s before the end, dropped)"
run UserTurn.tla ut_pause_tailAtPause_nolostanswer    "(expected: FAILS NoLostAnswer — round 1: synthesis completing DURING the pause leaves no tail)"
run UserTurn.tla ut_pause_shipped_reach_band          "(expected: FAILS NoPauseInTailBand — witness: a pause in the 0.5-1 s band is reachable as shipped)"
run UserTurn.tla ut_pause_shipped_reach_elapsed       "(expected: FAILS NoTailElapsed — witness: a held-back tail that would have ended is reachable as shipped)"
run UserTurn.tla ut_pause_noStopWord_nomissedbargein  "(expected: FAILS NoMissedBargeIn — no stop word: told stop, the paused bot resumes)"
run UserTurn.tla ut_pause_pausedStopOnly_nomissedbargein "(expected: FAILS NoMissedBargeIn — before #216: a stop word the pause missed, the bot talks on)"
run UserTurn.tla ut_pause_keepOnInterrupt_nostuckpause "(expected: FAILS NoStuckPause — a transport that keeps its pause through the interruption)"
run UserTurn.tla ut_pause_shipped_all                 "(expected: holds — barge_pause.py as shipped, with the reply hold and every other property)"
run UserTurn.tla ut_pause_shipped_timed               "(expected: holds — the shipped pause with the reply hold's timers as they are: everything but the accepted NoStaleReply residual)"
run UserTurn.tla ut_judge_noHold_resumeover           "(expected: FAILS NoResumeOverWords — the judge's gate without hold_resume: the pause resumes over a question still being judged)"
run UserTurn.tla ut_judge_noReask_nomissedbargein     "(expected: FAILS NoMissedBargeIn — a CONTINUE on stale words drops the stop said while it was judged)"
run UserTurn.tla ut_judge_quietWindow_nounjudged     "(expected: FAILS NoUnjudgedWords — the pause resumes on its quiet window before the engine returns the caller's word, which then cuts the playing reply unjudged, #275 -- and, with the judge on, the default configuration until A2: it asked for no report)"
run UserTurn.tla ut_judge_noReport_nounjudged      "(expected: FAILS NoUnjudgedWords — BEFORE AUDIT A2: the shipped gate in a session that asked for no transcription report (the judge on, segment turn text, no speculative reply): watch_heard declines, the pause resumes on its window, a late word cuts the playing reply unjudged)"
run UserTurn.tla ut_judge_unpausedCuts_nounaskedcut "(expected: FAILS NoUnaskedCut — BEFORE THE 2026-12-31 AUDIT (UNPAUSED): nothing paused the reply for the caller's speech -- stood down after word-less pauses, or no start detected -- and one word cuts it, the judge not asked)"
run UserTurn.tla ut_judge_fillerUnjudged_nounaskedtoolcancel "(expected: FAILS NoUnaskedToolCancel — BEFORE THE 2026-12-31 AUDIT (FILLER): the judge had no text for the line said while a tool runs; an acknowledgement of it started the turn that cancels the tool)"
run UserTurn.tla ut_judge_fillerNearEnd_nounaskedtoolcancel "(expected: FAILS NoUnaskedToolCancel — dbf8fca2: the tool's line judged by a reply's rules: an acknowledgement in its last half second, or once it would be over, cancels the tool unasked)"
run UserTurn.tla ut_judge_lateContinue_nolostanswer "(expected: FAILS NoLostAnswer — BEFORE 2026-12-31: a CONTINUE that comes once the reply would be over drops the caller's answer to it)"
run UserTurn.tla ut_judge_shipped_reach               "(expected: FAILS NoJudging — witness: words held for a verdict are reachable as shipped)"
run UserTurn.tla ut_judge_shipped_all                 "(expected: holds — the barge-in judge's gate as shipped, on the shipped pause, with every property)"
run UserTurn.tla ut_judge_shipped_timed               "(expected: holds — the same with the reply hold's timers and the heard-out bound as they are, the pause cap left out: everything but the accepted NoStaleReply residual)"
run UserTurn.tla ut_judge_pauseCap_resumeover         "(expected: FAILS NoResumeOverWords — the pause cap: it resumes the reply whatever holds it and the gate lets the held words on, the ACCEPTED RESIDUAL (the code's alternative, _past_pause, is on feat/judge-single-words))"
run UserTurn.tla ut_judge_pauseCap_rest               "(expected: holds — the pause cap in: every other property ut_judge_shipped_timed checks)"
echo
echo "UserTurn.tla — the cut and the commit (FENCE, CutReplyFence) and the refused finalize's second commit (EARLY_FINAL)"
run UserTurn.tla ut_fence_none_nocutaftercommit       "(expected: FAILS NoCutAfterCommit — before 2026-10-13: the late-start barge-in's commit overtakes its cut)"
run UserTurn.tla ut_fence_none_nostalereply           "(expected: FAILS NoStaleReply — before 2026-10-13: the false TurnMerge disarms the gate under the turn's own reply)"
run UserTurn.tla ut_fence_none_nosplitturn            "(expected: FAILS NoSplitTurn — before 2026-10-13: the merge for an unplayed reply lands on the turn after)"
run UserTurn.tla ut_fence_commitOnly_nocutaftercommit "(expected: FAILS NoCutAfterCommit — 228298e: the speculation's snapshot spends the cut before the reply lands)"
run UserTurn.tla ut_fence_timed_nocutaftercommit      "(expected: FAILS NoCutAfterCommit — the fence's 0.5 s bound as it is: the ACCEPTED RESIDUAL)"
run UserTurn.tla ut_fence_timed_nosplitturn           "(expected: FAILS NoSplitTurn — the same bound as shipped: a commit past it, a continuation's included, is not merged: the ACCEPTED RESIDUAL)"
run UserTurn.tla ut_retryOnQuiet_early_nosplitturn    "(expected: FAILS NoSplitTurn — before 2026-10-15: words finalized before the retry's VAD stop are a second commit, the held reply still plays)"
run UserTurn.tla ut_retryMergesAtEnd_nolostgoodbye    "(expected: FAILS NoLostGoodbye — e62e67a: the session-end commit continued too, dropping the reply the End was behind)"
echo
echo "UserTurn.tla — a tool call overtaken by its own cancel (CALLS, #185)"
run UserTurn.tla ut_calls_asWritten_noorphancall      "(expected: FAILS NoOrphanCall — pipecat's aggregator as written: the late InProgress lands IN_PROGRESS for good)"
run UserTurn.tla ut_calls_dropAbove_noorphancall      "(expected: FAILS NoOrphanCall — a drop in a processor above the aggregator: a cancel that overtakes inside the aggregator's own queue gets past it)"
run UserTurn.tla ut_calls_settleAtCommit_nounsettledread "(expected: FAILS NoUnsettledRead — settling at the next commit: a sync tool's result asks the LLM before it)"
echo
echo "UserTurn.tla — the answer after the tool (POSTTOOL, #17): asked while the caller talks, played before their words"
run UserTurn.tla ut_post_asWritten_talk_noanswerunderspeech "(expected: FAILS NoAnswerUnderSpeech — pipecat's push, gated on the turn: Talk and the room)"
run UserTurn.tla ut_post_asWritten_sip_noanswerunderspeech  "(expected: FAILS NoAnswerUnderSpeech — the same on SIP: the filler disarmed the reply gate, the pause cannot hold an answer not yet asked)"
run UserTurn.tla ut_post_vadDrop_nolosttoolanswer           "(expected: FAILS NoLostToolAnswer — the issue's VAD filter: dropped under a cough, no turn ever reads the result)"
run UserTurn.tla ut_post_capDiscard_noanswerunderspeech     "(expected: FAILS NoAnswerUnderSpeech — discarding at the TTS hold's cap: the hold ends at the VAD stop, before the words)"
run UserTurn.tla ut_post_lullAtStop_noanswerunderspeech     "(expected: FAILS NoAnswerUnderSpeech — a queue that delivers at the VAD stop: the words come after it)"
run UserTurn.tla ut_post_gateNoCommit_noholdoncommittedspeech "(expected: FAILS NoHoldOnCommittedSpeech — the gate as first written: a turn of two segments, its words committed, still held for a release window with nobody talking)"
run UserTurn.tla ut_post_gateById_noanswerunderspeech "(expected: FAILS NoAnswerUnderSpeech — 0db54f6: a commit made while the caller still talked emptied the gate, and the rest of their words came after the answer)"
run UserTurn.tla ut_post_gateOwedBlind_noanswerunderspeech "(expected: FAILS NoAnswerUnderSpeech — ff033c9: the re-applied stop's commit, made before that stop's flush lands, emptied the gate)"
run UserTurn.tla ut_post_gate_talk_all                      "(expected: holds — FollowupGate holds the answer while speech is pending, drops it at the turn: Talk)"
run UserTurn.tla ut_post_gate_sip_all                       "(expected: holds — the same on SIP as shipped, with every property ut_shipped_all checks)"
run UserTurn.tla ut_post_gate_timed_noanswerunderspeech     "(expected: FAILS NoAnswerUnderSpeech — the timers as they are: the ACCEPTED RESIDUAL, words later than the release or speech past both caps)"
run UserTurn.tla ut_post_gate_timed_rest                    "(expected: holds — the timers as they are: every other property, NoLostToolAnswer included)"
run UserTurn.tla ut_post_asWritten_noskippedanswer          "(expected: FAILS NoSkippedAnswer — pipecat's skip for an open turn whose commit already ran: a result nothing answers (#196, not #17's fix))"
run UserTurn.tla ut_shipped_all                      "(expected: holds — SIP as shipped but with the judge off, speculation on, early finals, tool rounds: every property; a commit with the gate armed drops the unplayed reply and merges)"
run UserTurn.tla ut_shipped_timed                     "(expected: holds — the same with the hold's timers as they are (release, cap): everything but the accepted NoStaleReply residual)"
run UserTurn.tla ut_shipped_judge_all                 "(expected: holds — SIP AS SHIPPED, with every optional machine on (speculation, early finals): ut_shipped_all with the barge-in judge, on by default: the gate on the shipped commit machinery, NoResumeOverWords and NoUnjudgedWords too)"
run UserTurn.tla ut_talk_pause_reach                  "(expected: FAILS NoPauseInTailBand — witness: with TEAPORT_BARGE_PAUSE_TALK or _ROOM, Talk or the room pauses too, without the reply hold)"
run UserTurn.tla ut_talk_judge_reach                  "(expected: FAILS NoJudging — witness: words held for a verdict are reachable on Talk with the pause on)"
run UserTurn.tla ut_talk_shipped_all                  "(expected: holds — Talk or the room with the pause (TEAPORT_BARGE_PAUSE_TALK or _ROOM) and the judge off: no reply hold; every property but the two only the hold gives)"
run UserTurn.tla ut_talk_shipped_judge_all            "(expected: holds — TALK AND THE ROOM AS SHIPPED, with every optional machine on (speculation, early finals): ut_talk_shipped_all with the barge-in judge, on by default: the same, with NoResumeOverWords and NoUnjudgedWords)"
run UserTurn.tla ut_talk_judge_all                    "(expected: holds — the barge-in judge on Talk with the pause on, the pause rows' smaller environment: the same, with NoResumeOverWords)"
run UserTurn.tla ut_talk_fillerUnjudged_nounaskedtoolcancel "(expected: FAILS NoUnaskedToolCancel — the same on Talk and the room, BEFORE THE 2026-12-31 AUDIT: an acknowledgement of the line said while a tool runs cancels the tool, the judge not asked)"
run UserTurn.tla ut_talk_judge_tools_all              "(expected: holds — Talk and the room as shipped, the judge on, with tool rounds and early finals, the speculation off: words over the tool's line are judged)"
run UserTurn.tla ut_talk_shipped_nostalereply         "(expected: FAILS NoStaleReply — Talk has no reply hold (TEAPORT_REPLY_HOLD_TALK off): the reply plays over the resumed user, with the pause on as without)"
run UserTurn.tla ut_talk_shipped_nosplitturn          "(expected: FAILS NoSplitTurn — the same: nothing drops the unplayed reply, so the continuation is a second message)"
echo
echo "ReplyWait.tla — the reply's wait and the bare stop (#22, barge_pause.py): a wait only for a reply still to come, a stop held only for a turn that cut something"
run ReplyWait.tla rw_shipped          "(expected: holds — AS SHIPPED where the reply hold is (SIP): the wait ends with whatever answers the turn's last asked commit; a stop is held only as the first words a turn has the model asked on, or for a reply the fence dropped)"
run ReplyWait.tla rw_shipped_talk     "(expected: holds — AS SHIPPED without the fence's drop (Talk, the room): two replies of one turn may both stay)"
run ReplyWait.tla rw_waitAtStop       "(expected: FAILS WaitOnlyInFlight — BEFORE THE 2026-11-19 AUDIT: awaited from every stop with words; a refused finalize re-applied after the reply began, or ended unspoken, opens the wait for a reply that is not coming)"
run ReplyWait.tla rw_waitAtStop_held  "(expected: FAILS NoHeldWithNothingCut — the same, its cost: a turn begun in that wait reads as one that cut something, and a stop said to the finished reply is held, nothing asked)"
run ReplyWait.tla rw_holdAnyCommit    "(expected: FAILS NoHeldWithNothingCut — BEFORE THE 2026-11-19 AUDIT: any commit of a turn that cut something may be held; a stop after words the model was already asked on, in one turn, is discarded and that reply plays on)"
run ReplyWait.tla rw_noWait           "(expected: FAILS TailJoins — BEFORE #22: no wait; words nobody spoke cut the reply before a word of it plays)"
echo
echo "PlayoutClock.tla — a held reply's playout times at the transport's clock (#85; the voice clock since #255)"
run PlayoutClock.tla pc_release_words      "(expected: FAILS CommittedIsPlayed — first cut: only the words' pts moved, the End overtook them)"
run PlayoutClock.tla pc_release_firstFrame "(expected: FAILS WordsOnTime — round 1: the shift fixed on the TTSStartedFrame, LAT too far)"
run PlayoutClock.tla pc_release_all        "(expected: holds — every pts moved by the first held audio's wait)"
run PlayoutClock.tla pc_second_asWritten   "(expected: FAILS SecondOnTime — BEFORE THIS FIX: a context queued behind the held reply is anchored off its real start)"
run PlayoutClock.tla pc_second_realClock   "(expected: FAILS SecondOnTime — the fix but anchored on the real clock: a context that starts after the held reply's pre-hold end is late)"
run PlayoutClock.tla pc_second_fix2        "(expected: holds — AS SHIPPED: anchor on the frozen schedule, move by the hold since the first audio, one shift for the held queue)"
echo
echo "PlayoutPause.tla — heard accounting across playout pauses, and the TTS's freeze (#86)"
run PlayoutPause.tla pp_unaware_heard "(expected: FAILS HeardIsPlayed — the ledger before #86: its layout runs on through a pause)"
run PlayoutPause.tla pp_noShift_heard "(expected: FAILS HeardIsPlayed — layout frozen, but the words' pts read as scheduled)"
run PlayoutPause.tla pp_shipped_heard "(expected: holds — frozen, re-anchored, pts cut moved; two pauses in one reply. The layout half is as shipped; the pts shift is the design before #255, the voice clock now: vc_voice)"
run PlayoutPause.tla pp_single_anchor "(expected: FAILS AnchorMovesByStop — one freeze slot shared by the hold and the pause)"
run PlayoutPause.tla pp_set_anchor    "(expected: holds — one freeze per source: frozen while stopped, the anchor moved by exactly the stop. Before #255 the pause was a source; since, only the hold is)"
run PlayoutPause.tla pp_late_ahead_heard   "(expected: FAILS HeardIsPlayed — BEFORE THIS FIX: a pause in an underrun, the next clause after it: its words carry the pause twice)"
run PlayoutPause.tla pp_late_moved_heard   "(expected: holds — 2026-10-15 to #255: _freeze_playout always moves _play_end by the stop; since #255 the voice clock stands still instead: vc_voice)"
run PlayoutPause.tla pp_hold_anchor        "(expected: FAILS AnchorMovesByStop — BEFORE THIS FIX: a hold from before the reply's first audio moved its end by the whole hold)"
run PlayoutPause.tla pp_hold_anchor_fixed  "(expected: holds — AS SHIPPED: move it by the hold since its first audio, as _ctx_held_ns does)"
echo
echo "VoiceClock.tla — one clock for when the words play, across a pause and a hold (#255)"
run VoiceClock.tla vc_wall_nopause "(expected: holds — the pipeline clock with no pause: the model of the shipped stamps is right where nothing stops)"
run VoiceClock.tla vc_wall         "(expected: FAILS WordsOnVoice — BEFORE #255: the transport releases on the pipeline clock; a word stamped before a pause comes out the pause early)"
run VoiceClock.tla vc_holdWall     "(expected: FAILS WordsOnVoice — the voice clock, but the gate measuring its hold on the pipeline clock: a pause during the hold counts twice)"
run VoiceClock.tla vc_stampWall    "(expected: FAILS WordsOnVoice — the voice clock, but a clause after a gap placed at the pipeline clock's now: a stamp the voice clock missed)"
run VoiceClock.tla vc_voice        "(expected: holds — AS SHIPPED: stamped, measured, cut and released on the voice clock; a hold, two pauses, a late clause, a context behind)"
run VoiceClock.tla vc_voice_nohold "(expected: holds — AS SHIPPED, no hold: the same with R let through at once)"
echo
echo "SttCommit.tla — when the STT closes the engine's transcript segment (#43)"
run SttCommit.tla sc_vadStop_split "(expected: FAILS NoSplitOnIncomplete — the commit at the raw VAD stop: before #43, and the no-verdict fallback's cost)"
run SttCommit.tla sc_vadStop_sound "(expected: holds — what that design did right, and what the fallback keeps)"
run SttCommit.tla sc_verdict_silentStop "(expected: FAILS NoOrphanedHold — the first cut: nothing reported when the turn is closed under the ceiling)"
run SttCommit.tla sc_verdict       "(expected: holds — as shipped: a lost verdict, a missed stop and a turn closed under the ceiling, the VAD one edge ahead)"
run SttCommit.tla sc_verdict_stale "(expected: FAILS NoSplitOnIncomplete — BEFORE NUMBERING (shipped until 2026-10-15), the strategy three edges behind: a verdict for the stop before closes the held one)"
run SttCommit.tla sc_verdict_numbered "(expected: holds — AS SHIPPED, the strategy three edges behind: the verdict names its stop and the STT ignores another's)"
echo
echo "SttCommit.tla — the caller's voice (#140): no commit drawn over words the VAD has not started on"
run SttCommit.tla sc_voice_blind "(expected: FAILS NoCutVoice — before #140: the verdict commits over the resumed voice)"
run SttCommit.tla sc_voice       "(expected: holds — as shipped: held for the pause, a VAD start or the bound)"
run SttCommit.tla sc_voice_reach "(expected: FAILS HeldOnlyForVerdict — witness: the wait is reached, a hold no verdict ends)"
run SttCommit.tla sc_voice_reach_pause  "(expected: FAILS NoPauseExit — witness: a wait ends on the caller's pause)"
run SttCommit.tla sc_voice_reach_resume "(expected: FAILS NoResumeExit — witness: a wait ends on a VAD start)"
run SttCommit.tla sc_voice_cap   "(expected: FAILS NoCapCut — the ACCEPTED RESIDUAL: the bound commits over voice that never paused)"
run SttCommit.tla sc_voice_catchup "(expected: FAILS NoCatchupCut — the ACCEPTED RESIDUAL: the catch-up bound commits over voice not yet heard)"
run SttCommit.tla sc_voice_final "(expected: holds — the final's protocol as shipped (receipts), under the wait, on the marked engine)"
echo
echo "SttCommit.tla — the carry (#154): the segment after a commit the caller was quiet for is fed"
run SttCommit.tla sc_carry_off   "(expected: holds — control: without a carry, no interim for a segment with no words)"
run SttCommit.tla sc_carry_reach "(expected: FAILS NoWordlessInterim — witness: a carry's audio streams an interim, the backstop behind it)"
echo
echo "SttCommit.tla — the final (PR #49): whose utterance a late final is, and when the turn may end on it"
run SttCommit.tla sc_final_clock         "(expected: FAILS NoStaleTurnEnd — the first cut: finals placed by clock)"
run SttCommit.tla sc_final_clock_marked  "(expected: FAILS NoStaleTurnEnd — the clock rule falls even on a marked wire)"
run SttCommit.tla sc_final_stop          "(expected: FAILS NoStaleTurnEnd — BEFORE RECEIPTS, on an engine before teagram-engine#36: the pairing residual, and THE ORDER's)"
run SttCommit.tla sc_final_stop_marked   "(expected: FAILS NoStaleTurnEnd — BEFORE RECEIPTS (shipped until 2026-10-15): an engine cut stamped as a stop the strategy has just counted)"
run SttCommit.tla sc_final_stop_stranded "(expected: FAILS NoStrandedTurn — BEFORE RECEIPTS: a stop's close lands before the strategy counts the stop, and the debt is never paid)"
run SttCommit.tla sc_final_receipts      "(expected: holds — AS SHIPPED: receipts for closes that come early, no stamp on an unasked final)"
run SttCommit.tla sc_final_receipts_backstop "(expected: holds — as shipped: the same, with the backstop's half in place of the engine's cut)"
run SttCommit.tla sc_final_receipts_lost "(expected: holds — as shipped: the same, with a verdict lost in place of the engine's cut: the hold's expiry answers the stop)"
run SttCommit.tla sc_final_stop_residual "(expected: holds — as shipped, on an engine before teagram-engine#36: every stale end is a mispairing)"
run SttCommit.tla sc_reset_owed          "(expected: FAILS NoStrandedTurn — BEFORE 2026-10-15: a lost engine session takes a stop's close, and the strategy still owes it)"
run SttCommit.tla sc_reset_pays          "(expected: holds — AS SHIPPED: the reset is the close of every stop the STT had seen)"
if [ "$FULL" = 1 ]; then
  echo "  --full: the environments too large for the default run"
  limit=$FULL_ROW_TIMEOUT
  run SttCommit.tla sc_vadStop_sound_carry "(expected: holds — the fallback's rows, with the carry)"
  run SttCommit.tla sc_voice_carry         "(expected: holds — the caller's voice, with the carry)"
  run SttCommit.tla sc_voice_missed        "(expected: holds — the caller's voice, with a missed VAD stop too)"
  run SttCommit.tla sc_voice_final_carry   "(expected: holds — the final under the wait, as shipped, with the carry and a lost verdict)"
  run SttCommit.tla sc_final_receipts_full "(expected: holds — the shipped final with the backstop, a lost verdict, the engine's cut and the carry)"
  run SttCommit.tla sc_reset_pays_closes   "(expected: holds — the shipped reset, with the engine's own close)"
  limit=$ROW_TIMEOUT
fi
echo
echo "SttSlice.tla — sliced turn text: a turn is the words of one continuous transcript that end before its commit"
run SttSlice.tla ss_shipped         "(expected: holds — AS SHIPPED, the preview at the verdict: sliced by end, a word the cut falls inside vouched for, final on both bounds)"
run SttSlice.tla ss_peek            "(expected: holds — AS SHIPPED, the preview at the VAD stop (THE PEEK): dropped when the caller resumes, adopted by the turn's close)"
run SttSlice.tla ss_shipped_freeze  "(expected: holds — AS SHIPPED, the bounds held back (03e4223) and previews lossy or cut short: the final's timeout)"
run SttSlice.tla ss_shipped_late    "(expected: FAILS NoLateWord — witness: a final has words that came after its preview)"
run SttSlice.tla ss_shipped_empty   "(expected: FAILS NoEmptyProvisional — witness: an empty provisional's final has words)"
run SttSlice.tla ss_shipped_across  "(expected: FAILS NoWordAcrossCut — witness: a word the cut falls inside, vouched for, is its turn's)"
run SttSlice.tla ss_shipped_timeout "(expected: FAILS NoTimedOut — witness: a final settled by its timeout)"
run SttSlice.tla ss_peek_adopted    "(expected: FAILS NoAdoptedPeek — witness: a turn closes on a peek)"
run SttSlice.tla ss_peek_dropped    "(expected: FAILS NoDroppedPeek — witness: the caller talks past a peek)"
run SttSlice.tla ss_arrival         "(expected: FAILS RightTurn — a turn as the words received by its preview: its last word, sent after the commit, lands in the next turn)"
run SttSlice.tla ss_endMargin       "(expected: FAILS RightTurn — every word ending within the margin is the turn's, vouched or not: the caller's next word taken back)"
run SttSlice.tla ss_decoded         "(expected: FAILS FinalComplete — final on decoded_through_ms: a word the engine still holds comes after)"
run SttSlice.tla ss_noStartWait     "(expected: FAILS FinalComplete — vouched by start, final on the end bound alone: the word the cut falls inside comes after)"
run SttSlice.tla ss_noVouch         "(expected: FAILS NoDropAtCut — BEFORE 2026-10-27: sliced by end_ms alone, the turn's last word goes to the next turn)"
run SttSlice.tla ss_endOnly         "(expected: FAILS NoDropAtCut — the first fix: vouched by end_ms alone, a word the cut falls inside goes to the next turn)"
run SttSlice.tla ss_interimAll      "(expected: FAILS NoLateInterim — every delta an interim: a committed turn's own late word would open a turn over its reply)"
run SttSlice.tla ss_peekAsTurn      "(expected: FAILS NoSplitOnResume — the turn closed at the stop, as a commit there would: the caller resumes, the sentence is two turns)"
run SttSlice.tla ss_noDrop          "(expected: FAILS NoSplitOnResume — the peek not dropped when the caller resumes: a close adopts a stop they talked past)"
run SttSlice.tla ss_noTimeout       "(expected: FAILS NoStuckFinal — a final waits for the bound however long: the bound froze)"
run SttSlice.tla ss_noTrim          "(expected: FAILS NoDoubleDeliver — a later preview's words the turn before still expects, asked again)"
run SttSlice.tla ss_noOrder         "(expected: FAILS NoDoubleDeliver — a turn after one that put nothing with words on goes on at its preview: its words delivered twice, out of order)"
run SttSlice.tla ss_noPeekOwed      "(expected: FAILS NoDoubleDeliver — a peek adopted after the turn that owed words settled goes on at its preview, taken while they were owed; the shipped design at these bounds is --full's ss_peekOwed_shipped)"
run SttSlice.tla ss_heard           "(expected: holds — AS SHIPPED, the heard-out watch (#275): answered once both bounds are the margin past the voice end, no word of the speech comes after)"
run SttSlice.tla ss_heard_reach     "(expected: FAILS HeardAllSent — witness: the watch is answered with the caller's later words still to come)"
run SttSlice.tla ss_heard_endOnly   "(expected: FAILS NoWordAfterHeard — the end bound alone, as before 3a46b6c (its smaller margin not shown): a word the voice end falls inside comes after the answer)"
run SttSlice.tla ss_heard_final     "(expected: FAILS NoWordAfterHeard — a proposal, rejected 2026-11-06: a turn's final past the voice end answers the watch; a word stamped at the commit, inside the margin, is the next turn's and still to come)"
run SttSlice.tla ss_early_shipped   "(expected: FAILS NoDoubleDeliver — BEFORE AUDIT A3: a turn settled early (the backstop, the pause's cap) forgets the words its provisional delivered; late, they go to the open turn and the next preview asks them again)"
run SttSlice.tla ss_early_kept      "(expected: holds — AS SHIPPED (A3): a turn settled early keeps its stretch's late words and its vouching for the trim until the bounds pass it, then settles its final; a late word below a settled turn is the oldest turn's at the front of whose vouched words it is; NoDoubleDeliver and NoDeliveredOpen; ~4.8M states)"
run SttSlice.tla ss_early_first     "(expected: FAILS NoDeliveredOpen — BEFORE AUDIT S1: a late word below a settled turn is asked only of the first turn that vouches for anything; three commits, a lossy preview: that turn waits on another word, the third delivered this one, and the open turn takes it)"
run SttSlice.tla ss_early_waitSpend "(expected: FAILS NoDeliveredOpen — BEFORE AUDIT S1: a word a kept turn takes that its preview lacked is not spent from the later turn that vouched for it; that turn's next word, late, finds the front taken)"
run SttSlice.tla ss_early_kept_three "(expected: holds — AS SHIPPED (S1) at ss_early_first's bounds, three commits and lossy previews: ~1.4M states)"
run SttSlice.tla ss_early_kept_peek "(expected: holds — AS SHIPPED with the preview at the VAD stop (S3), at ss_peek's bounds: ~3.7M states)"
if [ "$FULL" = 1 ]; then
  limit=$FULL_ROW_TIMEOUT
  run SttSlice.tla ss_shipped_full  "(expected: holds — as shipped, three words: ~20M states)"
  run SttSlice.tla ss_peek_full     "(expected: holds — the peek, three words: ~16M states)"
  run SttSlice.tla ss_peek_freeze   "(expected: holds — the peek, the bounds held back and previews lossy or cut short)"
  run SttSlice.tla ss_early_kept_lossy "(expected: holds — the A3 fix with lossy previews: ~20M states)"
  run SttSlice.tla ss_early_kept_peek_lossy "(expected: holds — the early settle with the peek and lossy previews: ~12.5M states)"
  run SttSlice.tla ss_early_kept_spend "(expected: holds — the early settle at ss_early_waitSpend's three words and three commits, the channel two deep: ~12M states)"
  run SttSlice.tla ss_peekOwed_shipped "(expected: holds — the peek as shipped at ss_noPeekOwed's bounds: the owed flag keeps the adopted peek waiting, ~31M states)"
  limit=$ROW_TIMEOUT
fi
echo
echo "TurnText.tla — a sliced turn's final, from the STT through run control / the judge and the aggregator to the context"
run TurnText.tla tt_shipped         "(expected: holds — AS SHIPPED: delivered, stamped, decided once, applied, decided paused)"
run TurnText.tla tt_noNewWords      "(expected: FAILS NoLostWords — an empty provisional's final words dropped)"
run TurnText.tla tt_emptyCloses     "(expected: FAILS BargeStamped — BEFORE 2026-10-27: over the bot an empty preview closes the turn wordless, its words new words after the pause)"
run TurnText.tla tt_echoCloses      "(expected: FAILS BargeStamped — the first fix: over the bot a provisional of the bot's own words still closes wordless)"
run TurnText.tla tt_repush          "(expected: FAILS DecidedOnce — BEFORE 2026-10-27: a correction placed nowhere pushed back, words taken or judged reach the model)"
run TurnText.tla tt_overtake        "(expected: FAILS CorrectionApplied — BEFORE 2026-10-27: the holder holds the words, not their correction, which overtakes them)"
run TurnText.tla tt_byFrame         "(expected: FAILS CorrectionApplied — BEFORE 2026-10-27: commits recorded by their context frame, which trails the correction)"
run TurnText.tla tt_noHold          "(expected: FAILS BargePaused — before the re-review: the pause ends while a barge-in turn waits on its final)"
echo
echo "SttSlot.tla — the engine's single STT slot: has the engine let go when the brain thinks so"
run SttSlot.tla  stt_fixedSettle     "(expected: FAILS NoFalseBusy — two arbiters, before #58 step 2: one connect attempt)"
run SttSlot.tla  stt_retryWhileBusy  "(expected: holds — two arbiters, with the connect retry)"
run SttSlot.tla  stt_one_fixedSettle "(expected: FAILS NoFalseBusy — the one arbiter without the retry: a release frees the arbiter first)"
run SttSlot.tla  stt_one             "(expected: holds — as shipped: one arbiter, the retry, a holder that lets go within END_WAIT_SECS)"
run SttSlot.tla  stt_one_endTimeout  "(expected: FAILS NoGrantedBusy — AS SHIPPED without that fact: the arbiter grants past a holder still tearing down)"
echo
echo "SipCall.tla — the SIP per-call lifecycle (teardown, the blocked reader, the call's claim)"
run SipCall.tla  sipwt_asWritten       "(expected: FAILS NoWrongTeardown — 2026-08: a stale disconnected tears down the next call)"
run SipCall.tla  sipwt_callIdChecked   "(expected: holds — 2026-08: teardown guarded by call_id)"
run SipCall.tla  sip_asWritten         "(expected: FAILS NoBlockedWithPendingControl — 2026-08: the bring-up blocks the reader)"
run SipCall.tla  sip_shipped           "(expected: holds — as shipped, auto_answer=false: no wrong teardown, no bring-up on the reader, no dead line, no stranded ring; every claim its call's own, let go before the next is taken)"
run SipCall.tla  sip_shipped_auto      "(expected: holds — the same behind a gateway that answers by itself)"
run SipCall.tla  sip_shipped_teardown  "(expected: FAILS NoBlockedWithPendingControl — the ACCEPTED RESIDUAL: the inline teardown, bounded by 5 s + 0.3 s)"
run SipCall.tla  sip_heldClaim_unclaimed "(expected: FAILS NoUnclaimedCall — before the claim fix: a teardown task's presence.end() released the NEXT call's claim)"
run SipCall.tla  sip_heldClaim_replaced  "(expected: FAILS NoReplacedCall — before the claim fix: the next call asked while the last call's claim was held)"
run SipCall.tla  sip_ownClaim_replaced   "(expected: FAILS NoReplacedCall — the claim fix's identity check alone: no finally, no wait for the teardown tasks)"
echo
echo "SessionArbiter.tla — one conversation at a time: the ask, the hold, the resume (#58, #111)"
run SessionArbiter.tla sa_shipped          "(expected: holds — as shipped, under the SIP front-end's contract (SipCall's SequentialClaims, which sip_shipped holds): Talk + room + two calls, answered mid-question)"
run SessionArbiter.tla sa_unaskable        "(expected: holds — answer_phone_call off: a call ends Talk, an awake room refuses it)"
run SessionArbiter.tla sa_overlap_refused  "(expected: FAILS NoEngineRefusal — before the SIP claim fix, with the overlap SipCall found: REPLACED resumes the held Talk, the call overwrites it)"
run SessionArbiter.tla sa_overlap_redecide "(expected: holds — an arbiter-side alternative, NOT taken: the SIP fix removes the overlap instead)"
run SessionArbiter.tla sa_roomWakes        "(expected: FAILS NoSilentLiveEnd — the ACCEPTED RESIDUAL: the room wakes between decide() and its end, one loop tick)"
run SessionArbiter.tla sa_roomAwake        "(expected: holds — the room stays awake, so no wake race: a hold that fails ends it as HOLD_FAILED, told, never silently. Before 2026-11-05 this failed NoSilentLiveEnd)"
echo
echo "Ledger.tla — the transcript ledger's bot-turn state machine, as written at PR #13 (asWritten)"
echo "  (the rejected design: every row fails, pinning the review's counterexamples)"
run Ledger.tla   ledger_phantom      "(expected: FAILS NoPhantomFullHeard)"
run Ledger.tla   ledger_ownStart     "(expected: FAILS AudioStartIsOwn)"
run Ledger.tla   ledger_unheard      "(expected: FAILS NoUnheardWhenPlayed)"
run Ledger.tla   ledger_untagged     "(expected: FAILS NoUnheardWhenPlayed)"
run Ledger.tla   ledger_split        "(expected: FAILS NoPrematureFullChart)"
run Ledger.tla   ledger_fillerSet    "(expected: FAILS FillerCtxRemembered)"
run Ledger.tla   ledger_once         "(expected: FAILS ChartedAtMostOnce — new)"
run Ledger.tla   ledger_wrongText    "(expected: FAILS ChartedTextMatchesContext)"
echo
echo "Ledger.tla — windowHead: the first fix (3a51294 on PR #13's branch, squash-merged as f23503b), itself superseded by LedgerPlayout.tla"
run Ledger.tla   ledgerfix_phantom   "(expected: holds)"
run Ledger.tla   ledgerfix_ownStart  "(expected: holds)"
run Ledger.tla   ledgerfix_unheard   "(expected: holds)"
run Ledger.tla   ledgerfix_untagged  "(expected: holds)"
run Ledger.tla   ledgerfix_fillerSet "(expected: holds)"
run Ledger.tla   ledgerfix_once      "(expected: holds)"
run Ledger.tla   ledgerfix_wrongText "(expected: holds)"
run Ledger.tla   ledgerfix_split     "(expected: FAILS NoPrematureFullChart — :236 still open)"
echo
echo "LedgerPlayout.tla — the playout design (transcript_ledger.py after the review): turns on"
echo "  the TTS's frames only, the transport's queue laid out, a stop frame per context, the End"
echo "  frame's post-drain re-push"
run LedgerPlayout.tla lp_phantom       "(expected: holds — strict: PLAYED, not queued)"
run LedgerPlayout.tla lp_unheard       "(expected: holds — read live: a reply charted unheard never plays after)"
run LedgerPlayout.tla lp_once          "(expected: holds)"
run LedgerPlayout.tla lp_wrongText     "(expected: holds — two replies)"
run LedgerPlayout.tla lp_premature     "(expected: holds — stalls, timeouts)"
run LedgerPlayout.tla lp_playedCharted "(expected: holds)"
run LedgerPlayout.tla lp_fillerSet     "(expected: holds)"
run LedgerPlayout.tla lp_all           "(expected: holds — every property, two replies and a filler)"
run LedgerPlayout.tla lp_resume        "(expected: FAILS NoPrematureFullChart — a context resumed after the stop-frame timeout: the ACCEPTED RESIDUAL)"
run LedgerPlayout.tla lp_unspeakable                   "(expected: holds — AS SHIPPED, every property: every response with text is queued; one with no audio and nothing synthesizable closes charting nothing)"
run LedgerPlayout.tla lp_wrongText_unspeakable "(expected: FAILS ChartedTextMatchesContext — first-cut premise (no context for unspeakable text), no has_speech)"
run LedgerPlayout.tla lp_wrongText_unspeakable_checked "(expected: holds — the same premise, has_speech at the queue: why it shipped)"
run LedgerPlayout.tla lp_wrongText_unspeakable_opens   "(expected: FAILS ChartedTextMatchesContext — BEFORE THIS FIX (has_speech at the queue), pipecat as it is: the unspeakable reply's context opens and claims the next reply)"
run LedgerPlayout.tla lp_unheard_unspeakable_opens     "(expected: FAILS NoUnheardWhenPlayed — BEFORE THIS FIX, the same: the next reply charted never-played, then heard in full)"
run LedgerPlayout.tla lp_unspeakable_charted           "(expected: FAILS NoUnheardAheadOfPlayed — the first proposal: queued AND charted heard-nothing, ahead of a reply that played; the corrector deletes that one)"
run LedgerPlayout.tla lp_unspeakable_noOpen            "(expected: FAILS ChartedTextMatchesContext — the fix rests on pipecat opening the context (test_tts_stop_frame.py pins it); without that, the first cut's bug returns)"
run LedgerPlayout.tla lp_endings                       "(expected: FAILS NoSweepAfterEnd — BEFORE THIS FIX, pipecat's close: a reply ending in \"!!\" (a last piece with no audio) holds its context, and the TTS, to the 15 s stop-frame timeout)"
run LedgerPlayout.tla lp_endings_closed                "(expected: holds — AS SHIPPED, every property: EngineTTSService closes each context at its End whatever its last run_tts yielded)"
run LedgerPlayout.tla lp_failed_charted                "(expected: FAILS NoUnheardAheadOfPlayed — a reply the engine fails on every clause, charted heard 0, ahead of one that played: the positional corrector's premise does not hold)"
run LedgerPlayout.tla lp_failed_position               "(expected: FAILS NoPlayedReplyDeleted — BEFORE THIS FIX (positional corrector): the failed reply's cut deletes the reply the caller heard)"
run LedgerPlayout.tla lp_position                      "(expected: FAILS NoPlayedReplyDeleted — BEFORE THIS FIX, no failure: a barge-in before a queued reply's first audio deletes the reply that played before it)"
run LedgerPlayout.tla lp_guarded                       "(expected: FAILS HeardPrefixOnOwn — the first fix (guarded, still the newest message, cut by cut): a reply cut partway with a queued reply committed after it keeps its full text)"
run LedgerPlayout.tla lp_unspeakable_tail              "(expected: FAILS HeardPrefixOnOwn — BEFORE THE EMOJI FIX (seqTail): an emoji reply, charted nothing but committed, after a reply cut partway takes its heard prefix)"
run LedgerPlayout.tla lp_failed                        "(expected: holds — AS SHIPPED (seq corrector: each cut on its own message), every property but NoUnheardAheadOfPlayed)"
run LedgerPlayout.tla lp_failed_heardPts               "(expected: FAILS UnheardSaidIsCorrected — BEFORE THE 2026-11-19 AUDIT (heard text by the pts alone): a failed reply's force-completed text is stamped in the past, so the reply nobody heard a sound of is kept in the context as said)"
run LedgerPlayout.tla lp_said_synth                    "(expected: FAILS NoPlayedReplyDeleted — BEFORE THE 2026-11-19 AUDIT (committed = its synthesis is over): a reply synthesized whole behind the one playing commits nothing at a barge-in, and its cut deletes the played reply's message)"
run LedgerPlayout.tla lp_said_played                   "(expected: FAILS HeardPrefixOnOwn — committed by the audio alone, not what shipped: the caption lead lets a queued reply's first words out while the reply ahead still plays, and that reply's heard prefix lands on them)"
run LedgerPlayout.tla lph_phantom      "(expected: holds — hermetic wiring)"
run LedgerPlayout.tla lph_once         "(expected: holds — hermetic wiring, two replies)"
run LedgerPlayout.tla lph_wrongText    "(expected: holds — hermetic wiring, two replies)"
run LedgerPlayout.tla lph_premature    "(expected: FAILS NoPrematureFullChart — hermetic wiring takes ended as synthesized)"

echo
echo "HeardPrefix.tla — what the model is left remembering of a cut reply (heard_context._clean_prefix)"
run HeardPrefix.tla hp_shipped              "(expected: holds — AS SHIPPED: the words heard, less a list's short unfinished item, never a question's)"
run HeardPrefix.tla hp_lastDelimiter        "(expected: FAILS KeepsWhatWasHeard — BEFORE THE 2026-12-31 AUDIT: back to the last , . ; : however far, so a cut question left only its first word)"
run HeardPrefix.tla hp_lastDelimiter_whole  "(expected: FAILS WholeReplyKept — the same: a reply heard to its last word was still trimmed, a ? being no ending)"
run HeardPrefix.tla hp_anyList              "(expected: FAILS QuestionKept — the first draft: 'Got it, Ana, shall I book' lost the question)"
run HeardPrefix.tla hp_none                 "(expected: FAILS NoHalfItem — a mutant: nothing rounded, half a list item stands)"
echo
echo "FailureLine.tla — the spoken line for a model call that failed in passing (llm_error_speaker)"
run FailureLine.tla fl_shipped     "(expected: holds — AS SHIPPED: one line a window, and one for each failed request inside it that answers the caller)"
run FailureLine.tla fl_window      "(expected: FAILS NoSilentFailure — BEFORE THE 2026-12-31 AUDIT, the window alone: a caller who tried again as asked heard nothing)"
run FailureLine.tla fl_turnFlag    "(expected: FAILS NoStrayLine — the first draft: a flag the caller's turn sets is still up after its answer, and the next notice that fails speaks)"
run FailureLine.tla fl_everyError  "(expected: FAILS OneLineARequest — a mutant: a line for each error)"
echo
if [ "$fails" -eq 0 ]; then
  echo "OK -- every row met its declared expectation."
else
  echo "FAIL -- $fails row(s) did not meet expectation (see the <-- markers above)."
  exit 1
fi
