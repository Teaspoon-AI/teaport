----------------------------- MODULE FailureLine -----------------------------
(***************************************************************************)
(* The spoken line for a model call that failed in passing (a timeout, a    *)
(* 5xx): llm_error_speaker.LLMErrorSpeaker._notice. One line per window     *)
(* keeps a failing endpoint from being announced over and over; but the     *)
(* line ends "Could you try again?", and a caller who did, inside the       *)
(* window, was met with silence (the 2026-12-31 audit).                     *)
(*                                                                          *)
(* Not here: an account failure (its short line is said on every failed     *)
(* turn already), the wording, and a session built with no model            *)
(* (_no_model_line, whose own window is a decision of #277's and #558's).   *)
(***************************************************************************)
EXTENDS Naturals

CONSTANTS
    MaxTurns,   \* the caller's turns
    MaxRounds,  \* tool rounds in one turn: its answer is a request of its own
    MaxOther,   \* requests that answer no caller: a notice's, an owed answer's run
    MaxErrors,  \* errors one request can raise
    RULE        \* "perRequest" as shipped: a line outside the window, or, once, for a
                \*              failed request that answers the caller (the error names it)
                \* "turnFlag"   the first draft: for whatever fails next, once the caller
                \*              has asked something and no line has been said
                \* "window"     before the audit: outside the window only
                \* "everyError" a mutant: a line for each error

VARIABLES
    turn, rounds, others, errors,
    req,        \* the latest request: "none" | "asked" | "failed" | "answered"
    byTurn,     \* it answers the caller (services._answers_caller)
    window,     \* a line was said less than the window ago (_said)
    flag,       \* turnFlag's: set by the caller's turn, cleared by a line
    told,       \* a line was said for the latest request (_told)
    stray       \* a line was said inside the window for a request that answers nobody

vars == <<turn, rounds, others, errors, req, byTurn, window, flag, told, stray>>

Init == /\ turn = 0 /\ rounds = 0 /\ others = 0 /\ errors = 0
        /\ req = "none" /\ byTurn = FALSE /\ window = FALSE
        /\ flag = FALSE /\ told = 0 /\ stray = FALSE

Ask(caller) == req' = "asked" /\ byTurn' = caller /\ errors' = 0 /\ told' = 0

\* The caller's turn reaches the model, whatever was in flight: it interrupts that.
TurnAsked ==
    /\ turn < MaxTurns /\ turn' = turn + 1 /\ rounds' = 0
    /\ Ask(TRUE) /\ flag' = TRUE
    /\ UNCHANGED <<others, window, stray>>

\* The request came back a tool call; its result asks for the turn's answer.
ToolRound ==
    /\ req = "asked" /\ byTurn /\ rounds < MaxRounds /\ rounds' = rounds + 1
    /\ Ask(TRUE)
    /\ UNCHANGED <<turn, others, window, flag, stray>>

OtherAsked ==
    /\ others < MaxOther /\ req # "asked" /\ others' = others + 1
    /\ Ask(FALSE)
    /\ UNCHANGED <<turn, rounds, window, flag, stray>>

Speaks == CASE RULE = "window"     -> ~window
            [] RULE = "perRequest" -> ~window \/ (byTurn /\ told = 0)
            [] RULE = "turnFlag"   -> ~window \/ flag
            [] RULE = "everyError" -> TRUE

Error ==
    /\ req \in {"asked", "failed"} /\ errors < MaxErrors
    /\ errors' = errors + 1 /\ req' = "failed"
    /\ IF Speaks
          THEN /\ window' = TRUE /\ flag' = FALSE /\ told' = told + 1
               /\ stray' = (stray \/ (window /\ ~byTurn))
          ELSE UNCHANGED <<window, flag, told, stray>>
    /\ UNCHANGED <<turn, rounds, others, byTurn>>

Answer == /\ req = "asked" /\ req' = "answered"
          /\ UNCHANGED <<turn, rounds, others, errors, byTurn, window, flag, told, stray>>

\* Never between two errors of one request: they come together.
WindowEnds == /\ window /\ req # "failed" /\ window' = FALSE
              /\ UNCHANGED <<turn, rounds, others, errors, req, byTurn, flag, told, stray>>

Next == TurnAsked \/ ToolRound \/ OtherAsked \/ Error \/ Answer \/ WindowEnds
Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
TypeOK == req \in {"none", "asked", "failed", "answered"} /\ told \in 0..MaxErrors

\* A caller whose request failed has had a line: never silence after they spoke.
NoSilentFailure == (req = "failed" /\ byTurn) => told > 0

\* ...and one is enough, however many errors the request raised.
OneLineARequest == told <= 1

\* Nobody asked for what a notice's or a run's request failed to say: inside the window
\* it adds no line, whatever the caller's last turn came to.
NoStrayLine == ~stray
=============================================================================
