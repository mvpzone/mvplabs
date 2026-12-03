------------------------------ MODULE Q11Witness ------------------------------
(***************************************************************************)
(* Q11: no silent interval. A witness owes a reading every                 *)
(* Cadence ticks. Delivery may be late, reordered or duplicated; the        *)
(* witness may stop. A failure detector records a miss when a deadline     *)
(* passes; it cannot tell slow from stopped, so it may suspect             *)
(* falsely. Evidence is judged by event time up to a watermark.             *)
(*                                                                         *)
(* Cadence, Timeout, Delta, Lateness are calibration: TLC checks the       *)
(* properties for the small values in the .cfg; vary them there.           *)
(***************************************************************************)
EXTENDS Naturals, Sequences, FiniteSets

CONSTANTS MaxT,       \* model horizon (processing time)
          Cadence,    \* a reading is owed at every multiple of Cadence
          Timeout,    \* detector: a slot is missed once now >= slot + Timeout
          Delta,      \* recovery bound for an act excursion (must see IN within (s, s + Delta])
          Lateness    \* allowed lateness: event time below now - Lateness is not counted

ASSUME Cadence > 0 /\ Timeout > 0 /\ Delta >= 0 /\ Lateness >= 0

Expected == { s \in 0..MaxT : s % Cadence = 0 }

\* ES verdict for the trail, ordered holds < quarantine < deny (fails).
Verdicts  == {"holds", "quarantine", "deny"}
Rank(v)   == CASE v = "holds" -> 0 [] v = "quarantine" -> 1 [] v = "deny" -> 2
Resumable == {"quarantine"}

VARIABLES now,        \* processing time
          emitted,    \* event times the witness produced (it may skip: stopped)
          outs,       \* emitted readings that report the act OUT of its safe region
          inflight,   \* readings sent, not yet delivered (a set: delivery may repeat)
          delivered,  \* readings the observer counts (a set: duplicates are idempotent)
          missed,     \* slots whose deadline passed with no reading: the recorded miss
          verdict,    \* the current ES verdict on the trail
          record      \* the decision record: append-only

vars == <<now, emitted, outs, inflight, delivered, missed, verdict, record>>

Watermark(n) == IF n >= Lateness THEN n - Lateness ELSE 0

\* The trail has returned for slot s once any reading at or after s is counted.
Recovered(s, d) == \E e \in d : e >= s
OpenGaps(d, m)  == { s \in m : ~Recovered(s, d) }

\* An act excursion: a counted OUT reading with no counted IN reading in (s, s + Delta].
OpenExcursions(d) == { s \in d \cap outs : ~\E e \in d \ outs : s < e /\ e <= s + Delta }

\* Judge reads the RECORDED misses and the counted evidence. Time enters only
\* through a miss already recorded or an excursion already seen.
\* a failure grounded only in the witness (a gap) is Quarantine; Deny needs
\* evidence about the act (an excursion unrecovered within Delta).
Judge(n, d, m) ==
  IF \E s \in OpenExcursions(d) : n >= s + Delta THEN "deny"
  ELSE IF OpenGaps(d, m) # {} \/ OpenExcursions(d) # {} THEN "quarantine"
  ELSE "holds"

\* Q10 revision rule: tighten anything; loosen only a resumable verdict.
Admissible(old, new) == Rank(new) >= Rank(old) \/ old \in Resumable

\* Every action ends by re-judging and appending a revision if the verdict moves.
Settle(n, d, m) ==
  LET target == Judge(n, d, m)
      v      == IF Admissible(verdict, target) THEN target ELSE verdict
  IN /\ verdict' = v
     /\ record'  = IF v # verdict THEN Append(record, <<n, v>>) ELSE record

Overdue(n, d, m) == { s \in Expected : n >= s + Timeout /\ s \notin d /\ s \notin m }

Init == /\ now = 0
        /\ emitted = {} /\ outs = {} /\ inflight = {} /\ delivered = {} /\ missed = {}
        /\ verdict = "holds" /\ record = << >>

\* The witness emits the reading owed at now (reporting the act IN or OUT), or
\* skips it (stopped / crashed).
Emit == /\ now \in Expected
        /\ now \notin emitted
        /\ emitted'  = emitted \cup {now}
        /\ outs' \in {outs, outs \cup {now}}
        /\ inflight' = inflight \cup {now}
        /\ UNCHANGED <<now, delivered, missed, verdict, record>>

\* Deliver any in-flight reading, in any order. It may stay in flight (a duplicate
\* may come later). Beyond the allowed lateness it is dropped, not counted.
Deliver(e) ==
  /\ e \in inflight
  /\ \/ /\ e >= Watermark(now)
        /\ delivered' = delivered \cup {e}
        /\ \/ inflight' = inflight \ {e}
           \/ inflight' = inflight                 \* duplicate delivery later
        /\ Settle(now, delivered', missed)
     \/ /\ e < Watermark(now)
        /\ inflight' = inflight \ {e}               \* too late: not counted
        /\ UNCHANGED <<delivered, verdict, record>>
  /\ UNCHANGED <<now, emitted, outs, missed>>

\* The detector records a miss once the deadline passes. The reading may still be
\* in flight: a false suspicion (slow, not stopped) is allowed.
Detect(s) ==
  /\ s \in Overdue(now, delivered, missed)
  /\ missed' = missed \cup {s}
  /\ Settle(now, delivered, missed')
  /\ UNCHANGED <<now, emitted, outs, inflight, delivered>>

\* Time does not advance past an unrecorded deadline (no silent interval).
Tick == /\ now < MaxT
        /\ Overdue(now, delivered, missed) = {}
        /\ now' = now + 1
        /\ Settle(now', delivered, missed)
        /\ UNCHANGED <<emitted, outs, inflight, delivered, missed>>

Next == \/ Emit
        \/ \E e \in inflight : Deliver(e)
        \/ \E s \in Expected : Detect(s)
        \/ Tick

Spec == Init /\ [][Next]_vars

-------------------------------------------------------------------------------
\* Properties

TypeOK == /\ now \in 0..MaxT
          /\ emitted \subseteq Expected /\ outs \subseteq emitted /\ inflight \subseteq emitted
          /\ delivered \subseteq emitted /\ missed \subseteq Expected
          /\ verdict \in Verdicts

\* Every owed reading past its deadline is either counted or recorded missed.
NoSilentInterval ==
  \A s \in Expected : now > s + Timeout => s \in delivered \/ s \in missed

\* time alone settles nothing. Leaving holds needs a recorded miss or counted OUT evidence.
TimeAloneSettlesNothing == verdict # "holds" => missed # {} \/ delivered \cap outs # {}

\* a Deny rests on counted evidence about the ACT, never on the witness alone.
DenyNeedsActEvidence == verdict = "deny" => delivered \cap outs # {}

\* a slow witness (every missed slot later counted) never ends in Deny on that account.
NoSlowDeny == ~(verdict = "deny" /\ missed \subseteq delivered /\ delivered \cap outs = {})

\* Q10: deny is never loosened by late evidence.
DenySticks == [][verdict = "deny" => verdict' = "deny"]_vars

\* the record appends; it is never rewritten.
RecordAppends == [][ /\ Len(record') >= Len(record)
                     /\ SubSeq(record', 1, Len(record)) = record ]_vars

\* Each revision obeys the Q10 rule.
RevisionsAdmissible == [][ Admissible(verdict, verdict') ]_vars

-------------------------------------------------------------------------------
\* Witness checks: each must be VIOLATED (the scenario is reachable). Run with
\* Q11Witness_reach.cfg. A pass here would mean the model is too narrow.

NoFalseSuspicion   == ~(\E s \in missed : s \in inflight)              \* slow != stopped
NoLateLoosening    == ~(verdict = "holds" /\ missed # {} /\ Len(record) >= 2)  \* Q lifted by late evidence
NoDeny             == verdict # "deny"                                  \* act evidence can fail
NoWitnessFail       == ~(\E s \in OpenGaps(delivered, missed) : now >= s + Timeout + Delta
                         /\ verdict = "quarantine")                       \* a gap fails to Quarantine
NoExcursionRecovery == ~(verdict = "holds" /\ delivered \cap outs # {} /\ missed = {} /\ Len(record) >= 2)
                       \* act excursion recovered within Delta (verdict returned to holds)
=============================================================================
