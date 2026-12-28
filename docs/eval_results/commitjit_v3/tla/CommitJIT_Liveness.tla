------------------------ MODULE CommitJIT_Liveness ------------------------
(*
  CommitJIT.tla (md5 0de869d5b5a33982573a196e21e23c40) extended with
    * a bounded adversary: at most MaxCrashes crashes and MaxExpiries early
      (zombie-causing) lease expiries per run;
    * a TTL-elapsed action for leases whose holder is dead;
    * fairness on every progress action (not on Crash or early expiry);
    * safety invariants TypeOK, Safety, FenceInv, and action property MonotonicFence;
    * liveness: every record that gets claimed ends COMMITTED or parked as
      HELD_UNCERTAIN, and stays there.
  Action bodies are copied from CommitJIT.tla except where marked [CHANGED].
  Side conditions for liveness: MaxCrashes < Cardinality(Workers) (one worker
  never crashes) and MaxFence >= MaxCrashes + MaxExpiries + 2 (each claim after
  the first follows either an early expiry or the death of a holder).
*)
EXTENDS Naturals, FiniteSets

CONSTANTS Workers, MaxFence, MaxCrashes, MaxExpiries

VARIABLES leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired,
          pc, myFence, dbWrites, visible, reportedDone, crashes, expiries

vars == <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired,
          pc, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

Init ==
    /\ leaseState = "FREE"
    /\ leaseHolder = "NONE"
    /\ leaseFence = 0
    /\ leaseUncertain = FALSE
    /\ leaseExpired = FALSE
    /\ pc = [w \in Workers |-> "IDLE"]
    /\ myFence = [w \in Workers |-> 0]
    /\ dbWrites = 0
    /\ visible = FALSE
    /\ reportedDone = FALSE
    /\ crashes = 0
    /\ expiries = 0

Claim(w) ==
    /\ pc[w] = "IDLE"
    /\ leaseFence < MaxFence
    /\ (leaseState = "FREE" \/ (leaseState = "PENDING" /\ leaseExpired /\ ~leaseUncertain))
    /\ leaseState' = "PENDING"
    /\ leaseHolder' = w
    /\ leaseFence' = leaseFence + 1
    /\ leaseExpired' = FALSE
    /\ myFence' = [myFence EXCEPT ![w] = leaseFence + 1]
    /\ pc' = [pc EXCEPT ![w] = "CLAIMED"]
    /\ UNCHANGED <<leaseUncertain, dbWrites, visible, reportedDone, crashes, expiries>>

ReserveBeforeSubmit(w) ==
    /\ pc[w] = "CLAIMED"
    /\ leaseState = "PENDING"
    /\ leaseHolder = w
    /\ myFence[w] = leaseFence
    /\ ~leaseUncertain
    /\ leaseUncertain' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "RESERVED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseExpired, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

ZombieFencedOut(w) ==
    /\ pc[w] = "CLAIMED"
    /\ ~(leaseState = "PENDING" /\ leaseHolder = w /\ myFence[w] = leaseFence /\ ~leaseUncertain)
    /\ pc' = [pc EXCEPT ![w] = "IDLE"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

SubmitCommits(w) ==
    /\ pc[w] = "RESERVED"
    /\ dbWrites' = dbWrites + 1
    /\ pc' = [pc EXCEPT ![w] = "SUBMITTED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, visible, reportedDone, crashes, expiries>>

SubmitDroppedPreBackend(w) ==
    /\ pc[w] = "RESERVED"
    /\ pc' = [pc EXCEPT ![w] = "SUBMITTED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

BecomeVisible ==
    /\ dbWrites > 0
    /\ ~visible
    /\ visible' = TRUE
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, pc, myFence, dbWrites, reportedDone, crashes, expiries>>

VerifyAndCommit(w) ==
    /\ pc[w] = "SUBMITTED"
    /\ visible
    /\ leaseState' = "COMMITTED"
    /\ reportedDone' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "VERIFIED"]
    /\ UNCHANGED <<leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, crashes, expiries>>

EscalateUncertain(w) ==
    /\ pc[w] = "SUBMITTED"
    /\ ~visible
    /\ pc' = [pc EXCEPT ![w] = "ESCALATED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

(* [CHANGED] bounded: at most MaxCrashes crashes per run *)
Crash(w) ==
    /\ crashes < MaxCrashes
    /\ pc[w] \in {"CLAIMED", "RESERVED", "SUBMITTED"}
    /\ pc' = [pc EXCEPT ![w] = "CRASHED"]
    /\ crashes' = crashes + 1
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone, expiries>>

(* [CHANGED] early expiry of a live holder's lease (pause, GC, clock skew): adversarial, bounded, unfair *)
ExpireLease ==
    /\ expiries < MaxExpiries
    /\ leaseState = "PENDING"
    /\ ~leaseExpired
    /\ leaseExpired' = TRUE
    /\ expiries' = expiries + 1
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, pc, myFence, dbWrites, visible, reportedDone, crashes>>

(* [NEW] a dead holder stops renewing, so its TTL does elapse; fair, not budgeted *)
TTLElapsed ==
    /\ leaseState = "PENDING"
    /\ ~leaseExpired
    /\ pc[leaseHolder] = "CRASHED"
    /\ leaseExpired' = TRUE
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, pc, myFence, dbWrites, visible, reportedDone, crashes, expiries>>

ReconcileUncertain(w) ==
    /\ pc[w] = "IDLE"
    /\ leaseState = "PENDING"
    /\ leaseUncertain
    /\ visible
    /\ leaseState' = "COMMITTED"
    /\ reportedDone' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "VERIFIED"]
    /\ UNCHANGED <<leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, crashes, expiries>>

Committed == leaseState = "COMMITTED"
\* Parked for a person: submit outcome unknown, nobody mid-submit, nobody can take over.
HeldUncertain ==
    /\ leaseState = "PENDING"
    /\ leaseUncertain
    /\ \A w \in Workers : pc[w] \notin {"RESERVED", "SUBMITTED"}
Terminal == Committed \/ HeldUncertain

(* [NEW] explicit stutter once the record is settled, so TLC's deadlock check only fires on NON-terminal dead ends *)
Settled ==
    /\ Terminal
    /\ UNCHANGED vars

Next ==
    \/ Settled
    \/ ExpireLease
    \/ TTLElapsed
    \/ BecomeVisible
    \/ \E w \in Workers :
        \/ Claim(w)
        \/ ReserveBeforeSubmit(w)
        \/ ZombieFencedOut(w)
        \/ SubmitCommits(w)
        \/ SubmitDroppedPreBackend(w)
        \/ VerifyAndCommit(w)
        \/ EscalateUncertain(w)
        \/ Crash(w)
        \/ ReconcileUncertain(w)

(* Weak fairness on progress actions only. Crash and ExpireLease are adversarial. *)
Fairness ==
    /\ WF_vars(BecomeVisible)
    /\ WF_vars(TTLElapsed)
    /\ \A w \in Workers :
        /\ WF_vars(Claim(w))
        /\ WF_vars(ReserveBeforeSubmit(w))
        /\ WF_vars(ZombieFencedOut(w))
        /\ WF_vars(SubmitCommits(w) \/ SubmitDroppedPreBackend(w))
        /\ WF_vars(VerifyAndCommit(w))
        /\ WF_vars(EscalateUncertain(w))
        /\ WF_vars(ReconcileUncertain(w))

Spec == Init /\ [][Next]_vars /\ Fairness

\* ---------------------------- safety ----------------------------------
TypeOK ==
    /\ leaseState \in {"FREE", "PENDING", "COMMITTED"}
    /\ leaseHolder \in Workers \cup {"NONE"}
    /\ leaseFence \in 0..MaxFence
    /\ leaseUncertain \in BOOLEAN
    /\ leaseExpired \in BOOLEAN
    /\ pc \in [Workers -> {"IDLE", "CLAIMED", "RESERVED", "SUBMITTED", "VERIFIED", "CRASHED", "ESCALATED"}]
    /\ myFence \in [Workers -> 0..MaxFence]
    /\ dbWrites \in Nat
    /\ visible \in BOOLEAN
    /\ reportedDone \in BOOLEAN
    /\ crashes \in 0..MaxCrashes
    /\ expiries \in 0..MaxExpiries

NoDuplicateWrite == dbWrites <= 1
NoSilentError == reportedDone => (dbWrites = 1)
Safety == NoDuplicateWrite /\ NoSilentError

\* state invariant: no worker holds a fence above the lease's current fence
FenceInv == \A w \in Workers : myFence[w] <= leaseFence

\* action property: the global fence never goes down; a claim raises it by exactly 1
MonotonicFence ==
    [][ /\ leaseFence' >= leaseFence
        /\ leaseFence' \in {leaseFence, leaseFence + 1} ]_vars

\* ---------------------------- liveness --------------------------------
\* Once the record is claimed it ends COMMITTED or HELD_UNCERTAIN, and stays there.
Liveness == <>[]Terminal
ClaimedLeadsToTerminal == (leaseState = "PENDING") ~> Terminal
EventuallyClaimed == <>(leaseState # "FREE")
=============================================================================
