----------------------------- MODULE HeardPrefix -----------------------------
(***************************************************************************)
(* What the model is left remembering of a reply the caller cut:           *)
(* heard_context._clean_prefix, applied by HeardContextCorrector._truncate  *)
(* to the heard text the ledger charted. LedgerPlayout.tla checks WHICH     *)
(* message is corrected (HeardPrefixOnOwn); this checks what is written     *)
(* there.                                                                   *)
(*                                                                          *)
(* There is no concurrency here: the rule is a function of the reply and of *)
(* how many of its words were heard, so each initial state is one case and  *)
(* TLC checks them all up to MaxWords. A word is only what ends it:         *)
(*   "w"  nothing     "c"  , ; :     "p"  a full stop or !     "q"  ?       *)
(***************************************************************************)
EXTENDS Naturals, Sequences

CONSTANTS
    MaxWords,   \* the longest reply
    MaxDrop,    \* heard_context._MAX_ITEM_WORDS: the most heard words rounding drops
    RULE        \* "listItem"      as shipped: only a list's short unfinished item goes,
                \*                 and not when the sentence is a question
                \* "anyList"       the first draft: a question's too
                \* "lastDelimiter" before the 2026-12-31 audit: back to the last , . ; :
                \* "none"          a mutant: nothing is rounded

VARIABLES reply, n     \* the reply's words; how many of them were heard

vars == <<reply, n>>

Max(S) == CHOOSE x \in S : \A y \in S : y <= x
Last(S) == IF S = {} THEN 0 ELSE Max(S)

\* Of the heard words, the last that ends a sentence, and the commas since.
SentenceEnd == Last({i \in 1..n : reply[i] \in {"p", "q"}})
Commas      == {i \in 1..n : i > SentenceEnd /\ reply[i] = "c"}
Item        == n - Last(Commas)          \* words of the item not finished

\* The sentence that was cut ends in a question mark.
Question ==
    LET ends == {i \in (n + 1)..Len(reply) : reply[i] \in {"p", "q"}}
    IN  ends # {} /\ reply[CHOOSE i \in ends : \A j \in ends : i <= j] = "q"

\* Two commas in the sentence so far: a list. One is as often "Okay, do you want ...".
InList == Commas # {} /\ \E i, j \in Commas : i # j

Kept ==
    CASE RULE = "none" -> n
      [] RULE = "lastDelimiter" ->
           LET d == Last({i \in 1..n : reply[i] \in {"c", "p"}})
           IN  IF d = 0 THEN n ELSE d
      [] RULE \in {"listItem", "anyList"} ->
           IF /\ n < Len(reply) /\ InList
              /\ RULE = "listItem" => ~Question
              /\ Item \in 1..MaxDrop
           THEN n - Item ELSE n

Init == /\ reply \in UNION {[1..k -> {"w", "c", "p", "q"}] : k \in 1..MaxWords}
        /\ n \in 1..Len(reply)
Next == UNCHANGED vars
Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
TypeOK == Kept \in 0..n

\* The model remembers what the caller heard, less a few words of one item at most: a
\* "yes" to a question cut before its last word still has the question before it.
KeepsWhatWasHeard == n - Kept <= MaxDrop

\* A sentence heard to its end is never dropped...
HeardSentencesKept == Kept >= SentenceEnd

\* ...nor is any of a reply heard to its last word.
WholeReplyKept == n = Len(reply) => Kept = n

\* A question cut before its end stays as far as it was heard: the words that cut it are
\* as likely its answer.
QuestionKept == (n < Len(reply) /\ Question) => Kept = n

\* What the rounding is for: "fresh basil, aged parmesan, cold-pressed" is answered from
\* its last whole item, not from half of one. It takes the rule's own reading of a list,
\* so it pins the rounding rather than testing that reading (README, the limits).
NoHalfItem ==
    (n < Len(reply) /\ InList /\ ~Question /\ Item \in 1..MaxDrop) => Kept = Last(Commas)
=============================================================================
