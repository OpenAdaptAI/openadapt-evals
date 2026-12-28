---------------------------- MODULE TraceCommitJIT ----------------------------
(*
  Trace validation of CommitJIT.tla (unmodified, md5 0de869d5b5a33982573a196e21e23c40).
  Trace is a sequence of records, one per observed step:
     [action |-> "Claim", w |-> "w1", <full abstract state AFTER the step>, ...]
  TLC must be able to walk the real trace from Init using only CommitJIT's own actions:
  the labelled action must be enabled and its successor state must equal the recorded state.
  A trace that does not conform has no successor at some index, which TLC reports as a
  deadlock (deadlock checking stays ON). Safety is checked as an invariant at every step.
*)
EXTENDS CommitJIT, Sequences, Naturals

CONSTANT Trace
VARIABLE i

tvars == <<vars, i>>

Step(e) ==
    \/ e.action = "ExpireLease"   /\ ExpireLease
    \/ e.action = "BecomeVisible" /\ BecomeVisible
    \/ \E w \in Workers : e.w = w /\
        \/ e.action = "Claim"                   /\ Claim(w)
        \/ e.action = "ReserveBeforeSubmit"     /\ ReserveBeforeSubmit(w)
        \/ e.action = "ZombieFencedOut"         /\ ZombieFencedOut(w)
        \/ e.action = "SubmitCommits"           /\ SubmitCommits(w)
        \/ e.action = "SubmitDroppedPreBackend" /\ SubmitDroppedPreBackend(w)
        \/ e.action = "VerifyAndCommit"         /\ VerifyAndCommit(w)
        \/ e.action = "EscalateUncertain"       /\ EscalateUncertain(w)
        \/ e.action = "Crash"                   /\ Crash(w)
        \/ e.action = "ReconcileUncertain"      /\ ReconcileUncertain(w)

Post(e) ==
    /\ leaseState'     = e.leaseState
    /\ leaseHolder'    = e.leaseHolder
    /\ leaseFence'     = e.leaseFence
    /\ leaseUncertain' = e.leaseUncertain
    /\ leaseExpired'   = e.leaseExpired
    /\ pc'             = e.pc
    /\ myFence'        = e.myFence
    /\ dbWrites'       = e.dbWrites
    /\ visible'        = e.visible
    /\ reportedDone'   = e.reportedDone

TInit == Init /\ i = 0

TNext ==
    \/ /\ i < Len(Trace)
       /\ Step(Trace[i + 1])
       /\ Post(Trace[i + 1])
       /\ i' = i + 1
    \/ /\ i = Len(Trace)
       /\ UNCHANGED tvars

TSpec == TInit /\ [][TNext]_tvars
=============================================================================
