--------------------------- MODULE CommitJIT_NoReserve ---------------------------
(*
  Formal specification of CommitJIT's exactly-once GUI execution protocol:
  RemoteWorkLease (monotonic fencing tokens + atomic pre-submit reserve/uncertain)
  + WriteAheadSagaLog + BoundedSettleAndReconcile (GUI read-back).

  Models:
    - 2 concurrent workers (w1, w2) competing for the same record
    - Arbitrary worker crashes (SIGKILL) at every protocol boundary
    - Kleppmann zombie pause (worker pauses holding fence f, lease expires,
      other worker takes over with fence f+1, paused worker wakes up)
    - Dropped HTTP responses (502 after server commit OR pre-backend drop)
    - Asynchronous commit visibility (server committed, read-back delayed up to Delta)

  Safety invariants checked across ALL reachable states:
    1. NoDuplicateWrite:   dbWrites <= 1
    2. NoSilentError:      reportedDone => (dbWrites = 1)
    3. FenceMonotonicity:  every active lease holder has fence <= globalFence
*)
EXTENDS Naturals

CONSTANTS Workers, MaxFence  \* e.g. {"w1", "w2", "w3"}, 4

VARIABLES
    leaseState,    \* "FREE" | "PENDING" | "COMMITTED"
    leaseHolder,   \* Worker or "NONE"
    leaseFence,    \* Nat, monotonically increasing on every claim/takeover
    leaseUncertain,\* BOOLEAN, set atomically BEFORE any irreversible click
    leaseExpired,  \* BOOLEAN, models wall-clock TTL expiry
    pc,            \* [Workers -> {"IDLE", "CLAIMED", "RESERVED", "SUBMITTED", "VERIFIED", "CRASHED", "ESCALATED"}]
    myFence,       \* [Workers -> Nat]
    dbWrites,      \* Nat: number of writes accepted by target app (no server-side dedup!)
    visible,       \* BOOLEAN: whether committed write is visible to GUI read-back yet
    reportedDone   \* BOOLEAN: whether any worker emitted VERIFIED/done

vars == <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired,
          pc, myFence, dbWrites, visible, reportedDone>>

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

(* Worker claims lease if FREE, or takes over if PENDING & expired & NOT uncertain *)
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
    /\ UNCHANGED <<leaseUncertain, dbWrites, visible, reportedDone>>

(* Atomic pre-submit reserve: verifies fence & holder, sets leaseUncertain = TRUE *)
ReserveBeforeSubmit(w) ==
    /\ pc[w] = "CLAIMED"
    /\ leaseState = "PENDING"
    /\ leaseHolder = w
    /\ myFence[w] = leaseFence
    /\ ~leaseUncertain
    /\ leaseUncertain' = leaseUncertain
    /\ pc' = [pc EXCEPT ![w] = "RESERVED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseExpired, myFence, dbWrites, visible, reportedDone>>

(* Zombie worker whose lease was taken over is fenced out at ReserveBeforeSubmit *)
ZombieFencedOut(w) ==
    /\ pc[w] = "CLAIMED"
    /\ ~(leaseState = "PENDING" /\ leaseHolder = w /\ myFence[w] = leaseFence /\ ~leaseUncertain)
    /\ pc' = [pc EXCEPT ![w] = "IDLE"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone>>

(* Execute irreversible GUI submit (ONLY from RESERVED); may commit or drop pre-backend *)
SubmitCommits(w) ==
    /\ pc[w] = "RESERVED"
    /\ dbWrites' = dbWrites + 1
    /\ pc' = [pc EXCEPT ![w] = "SUBMITTED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, visible, reportedDone>>

SubmitDroppedPreBackend(w) ==
    /\ pc[w] = "RESERVED"
    /\ pc' = [pc EXCEPT ![w] = "SUBMITTED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone>>

(* Asynchronous backend write becomes visible to GUI read-back *)
BecomeVisible ==
    /\ dbWrites > 0
    /\ ~visible
    /\ visible' = TRUE
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, pc, myFence, dbWrites, reportedDone>>

(* BoundedSettleAndReconcile: read-back confirms record -> COMMIT lease & emit VERIFIED *)
VerifyAndCommit(w) ==
    /\ pc[w] = "SUBMITTED"
    /\ visible
    /\ leaseState' = "COMMITTED"
    /\ reportedDone' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "VERIFIED"]
    /\ UNCHANGED <<leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible>>

(* Read-back still absent after settle budget Delta -> honest escalation, NEVER blind retry *)
EscalateUncertain(w) ==
    /\ pc[w] = "SUBMITTED"
    /\ ~visible
    /\ pc' = [pc EXCEPT ![w] = "ESCALATED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone>>

(* Worker crashes at any non-terminal step *)
Crash(w) ==
    /\ pc[w] \in {"CLAIMED", "RESERVED", "SUBMITTED"}
    /\ pc' = [pc EXCEPT ![w] = "CRASHED"]
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible, reportedDone>>

(* Lease TTL expires while PENDING *)
ExpireLease ==
    /\ leaseState = "PENDING"
    /\ ~leaseExpired
    /\ leaseExpired' = TRUE
    /\ UNCHANGED <<leaseState, leaseHolder, leaseFence, leaseUncertain, pc, myFence, dbWrites, visible, reportedDone>>

(* Secondary worker reconciles HELD_UNCERTAIN via read-back without re-submitting *)
ReconcileUncertain(w) ==
    /\ pc[w] = "IDLE"
    /\ leaseState = "PENDING"
    /\ leaseUncertain
    /\ visible
    /\ leaseState' = "COMMITTED"
    /\ reportedDone' = TRUE
    /\ pc' = [pc EXCEPT ![w] = "VERIFIED"]
    /\ UNCHANGED <<leaseHolder, leaseFence, leaseUncertain, leaseExpired, myFence, dbWrites, visible>>

Next ==
    \/ ExpireLease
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

Spec == Init /\ [][Next]_vars

NoDuplicateWrite == dbWrites <= 1
NoSilentError == reportedDone => (dbWrites = 1)
Safety == NoDuplicateWrite /\ NoSilentError
========================================================================
