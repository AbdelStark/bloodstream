------------------------------ MODULE Cluster ------------------------------
(* Elections among servers that hold several logs.

   All streams of a server share one term and one primary, but each stream is a log of its own. So
   the server that wins an election may have the longest log of one stream and not of another. It
   first adopts, for every stream, the best log among the servers that voted for it, and only then
   begins its term with a marker in every stream.

   "Best" is the rule of Raft: the later term of the last record, then the greater length.
   Records are numbers: the term that wrote them, and whether they are the marker of that term. *)
EXTENDS Naturals, Sequences, FiniteSets, TLC

CONSTANTS Nodes, Streams, MaxTerm, MaxWrites, MaxLosses

VARIABLES
  term, voted, joined,   \* on the disk of each server, with the logs
  log,                   \* log[n][s] is a sequence of [term, id]
  role,                  \* "follower", "candidate", "adopting", "primary"
  ballots,               \* ballots[c][v]: what v had when it voted for c in the term of c
  missing,               \* the streams that a server in "adopting" still has to adopt
  acks,                  \* acks[p][s][n]: how much of its log primary p knows to be on server n
  goals,                 \* goals[p][n]: what p had when n came to it with an empty disk
  committed,             \* committed[s]: everything that anybody was ever told. Not real state
  writes, losses         \* bounds of the model

vars == <<term, voted, joined, log, role, ballots, missing, acks, goals, committed, writes, losses>>

Nobody == "nobody"
None == [voted |-> FALSE]
NoGoal == [known |-> FALSE]
Majority(Q) == 2 * Cardinality(Q) > Cardinality(Nodes)
LastTerm(l) == IF l = <<>> THEN 0 ELSE l[Len(l)].term
Better(a, b) == \/ LastTerm(a) > LastTerm(b)
                \/ LastTerm(a) = LastTerm(b) /\ Len(a) >= Len(b)
IsPrefix(a, b) == Len(a) <= Len(b) /\ SubSeq(b, 1, Len(a)) = a
NoAcks == [s \in Streams |-> [n \in Nodes |-> 0]]
Votes(c) == {v \in Nodes : ballots[c][v].voted}

Init ==
  /\ term = [n \in Nodes |-> 0]
  /\ voted = [n \in Nodes |-> Nobody]
  /\ joined = [n \in Nodes |-> TRUE]
  /\ log = [n \in Nodes |-> [s \in Streams |-> <<>>]]
  /\ role = [n \in Nodes |-> "follower"]
  /\ ballots = [n \in Nodes |-> [v \in Nodes |-> None]]
  /\ missing = [n \in Nodes |-> {}]
  /\ acks = [n \in Nodes |-> NoAcks]
  /\ goals = [p \in Nodes |-> [n \in Nodes |-> NoGoal]]
  /\ committed = [s \in Streams |-> <<>>]
  /\ writes = 0
  /\ losses = 0

Forget(n) ==
  /\ ballots' = [ballots EXCEPT ![n] = [v \in Nodes |-> None]]
  /\ missing' = [missing EXCEPT ![n] = {}]
  /\ acks' = [acks EXCEPT ![n] = NoAcks]

(* A server that heard from no primary asks for votes. Its own vote is on its disk before. *)
Stand(c) ==
  /\ joined[c] /\ term[c] < MaxTerm
  /\ term' = [term EXCEPT ![c] = @ + 1]
  /\ voted' = [voted EXCEPT ![c] = c]
  /\ role' = [role EXCEPT ![c] = "candidate"]
  /\ ballots' = [ballots EXCEPT ![c] = [v \in Nodes |-> IF v = c THEN [voted |-> TRUE, logs |-> log[c]] ELSE None]]
  /\ missing' = [missing EXCEPT ![c] = {}]
  /\ acks' = [acks EXCEPT ![c] = NoAcks]
  /\ UNCHANGED <<joined, log, goals, committed, writes, losses>>

(* A vote says what the voter has. From then on the voter copies nothing from older primaries. *)
Grant(v, c) ==
  /\ v # c /\ joined[v] /\ role[c] = "candidate"
  /\ \/ term[v] < term[c]
     \/ term[v] = term[c] /\ voted[v] = Nobody
  /\ term' = [term EXCEPT ![v] = term[c]]
  /\ voted' = [voted EXCEPT ![v] = c]
  /\ role' = [role EXCEPT ![v] = "follower"]
  /\ ballots' = [ballots EXCEPT ![v] = [x \in Nodes |-> None], ![c][v] = [voted |-> TRUE, logs |-> log[v]]]
  /\ missing' = [missing EXCEPT ![v] = {}]
  /\ acks' = [acks EXCEPT ![v] = NoAcks]
  /\ UNCHANGED <<joined, log, goals, committed, writes, losses>>

Win(c) ==
  /\ role[c] = "candidate" /\ Majority(Votes(c))
  /\ role' = [role EXCEPT ![c] = "adopting"]
  /\ missing' = [missing EXCEPT ![c] = Streams]
  /\ UNCHANGED <<term, voted, joined, log, ballots, acks, goals, committed, writes, losses>>

(* One step of copying towards `want`: drop a record that is not in it, or take the next one. *)
Toward(have, want) ==
  IF IsPrefix(have, want) THEN SubSeq(want, 1, Len(have) + 1) ELSE SubSeq(have, 1, Len(have) - 1)

(* The source must still be in the term of its vote. If it is not, the election failed. *)
Adopt(c, s) ==
  /\ role[c] = "adopting" /\ s \in missing[c]
  /\ \E v \in Votes(c) :
       LET want == ballots[c][v].logs[s] IN
       /\ \A w \in Votes(c) : Better(want, ballots[c][w].logs[s])
       /\ IF log[c][s] = want
          THEN missing' = [missing EXCEPT ![c] = @ \ {s}] /\ UNCHANGED log
          ELSE /\ term[v] = term[c]
               /\ log' = [log EXCEPT ![c][s] = Toward(@, want)]
               /\ UNCHANGED missing
  /\ UNCHANGED <<term, voted, joined, role, ballots, acks, goals, committed, writes, losses>>

Begin(c) ==
  /\ role[c] = "adopting" /\ missing[c] = {}
  /\ log' = [log EXCEPT ![c] = [s \in Streams |-> Append(@[s], [term |-> term[c], id |-> 0])]]
  /\ role' = [role EXCEPT ![c] = "primary"]
  /\ acks' = [acks EXCEPT ![c] = [s \in Streams |-> [n \in Nodes |-> 0]]]
  /\ ballots' = [ballots EXCEPT ![c] = [v \in Nodes |-> None]]
  /\ UNCHANGED <<term, voted, joined, missing, goals, committed, writes, losses>>

Write(p, s) ==
  /\ role[p] = "primary" /\ writes < MaxWrites
  /\ writes' = writes + 1
  /\ log' = [log EXCEPT ![p][s] = Append(@, [term |-> term[p], id |-> writes + 1])]
  /\ UNCHANGED <<term, voted, joined, role, ballots, missing, acks, goals, committed, losses>>

(* The others can copy a record before the disk of the primary is done with it. The primary counts
   itself only from here on. A primary that does anything but lead has flushed before. *)
Flush(p, s) ==
  /\ role[p] = "primary" /\ acks[p][s][p] # Len(log[p][s])
  /\ acks' = [acks EXCEPT ![p][s][p] = Len(log[p][s])]
  /\ UNCHANGED <<term, voted, joined, log, role, ballots, missing, goals, committed, writes, losses>>

(* A follower copies from the primary of its term. It learns of a later term from the primary. *)
Copy(n, p, s) ==
  /\ n # p /\ role[p] = "primary" /\ term[n] <= term[p]
  /\ log[n][s] # log[p][s]
  /\ log' = [log EXCEPT ![n][s] = Toward(@, log[p][s])]
  /\ term' = [term EXCEPT ![n] = term[p]]
  /\ voted' = [voted EXCEPT ![n] = IF term[n] < term[p] THEN Nobody ELSE @]
  /\ role' = [role EXCEPT ![n] = "follower"]
  /\ ballots' = [ballots EXCEPT ![n] = [v \in Nodes |-> None]]
  /\ missing' = [missing EXCEPT ![n] = {}]
  /\ acks' = [acks EXCEPT ![n] = NoAcks]
  /\ UNCHANGED <<joined, goals, committed, writes, losses>>

(* The question for more is the acknowledgement. It counts only if the logs agree up to there, and
   only from a server that has joined: one that lost its disk may have voted for a later primary
   and not remember it. *)
Ack(n, p, s) ==
  /\ n # p /\ role[p] = "primary" /\ term[n] = term[p] /\ joined[n]
  /\ IsPrefix(log[n][s], log[p][s]) /\ acks[p][s][n] # Len(log[n][s])
  /\ acks' = [acks EXCEPT ![p][s][n] = Len(log[n][s])]
  /\ UNCHANGED <<term, voted, joined, log, role, ballots, missing, goals, committed, writes, losses>>

(* The primary tells clients of what a majority has, but of nothing before its marker is there too.
   An old primary that does not know of its successor can still try this. *)
Confirm(p, s) ==
  /\ role[p] = "primary"
  /\ \E k \in 1..Len(log[p][s]) :
       /\ log[p][s][k].term = term[p]
       /\ Majority({n \in Nodes : acks[p][s][n] >= k})
       /\ ~IsPrefix(SubSeq(log[p][s], 1, k), committed[s])
       /\ committed' = [committed EXCEPT ![s] = SubSeq(log[p][s], 1, k)]
  /\ UNCHANGED <<term, voted, joined, log, role, ballots, missing, acks, goals, writes, losses>>

Restart(n) ==
  /\ role[n] # "follower"
  /\ role' = [role EXCEPT ![n] = "follower"]
  /\ Forget(n)
  /\ UNCHANGED <<term, voted, joined, log, goals, committed, writes, losses>>

(* A primary loses power, and with it what it had not flushed. Of the record that it began its term
   with nothing is left either, if that was not flushed. *)
PowerCut(p) ==
  /\ role[p] = "primary" /\ \E s \in Streams : acks[p][s][p] < Len(log[p][s])
  /\ log' = [log EXCEPT ![p] = [s \in Streams |->
       IF acks[p][s][p] = 0 THEN SubSeq(@[s], 1, Cardinality({k \in 1..Len(@[s]) : @[s][k].term < term[p]}))
       ELSE SubSeq(@[s], 1, acks[p][s][p])]]
  /\ role' = [role EXCEPT ![p] = "follower"]
  /\ Forget(p)
  /\ UNCHANGED <<term, voted, joined, goals, committed, writes, losses>>

(* A server comes back with an empty disk. It does not know what it once voted for. *)
Lose(n) ==
  /\ losses < MaxLosses
  /\ losses' = losses + 1
  /\ term' = [term EXCEPT ![n] = 0]
  /\ voted' = [voted EXCEPT ![n] = Nobody]
  /\ joined' = [joined EXCEPT ![n] = FALSE]
  /\ log' = [log EXCEPT ![n] = [s \in Streams |-> <<>>]]
  /\ role' = [role EXCEPT ![n] = "follower"]
  /\ Forget(n)
  /\ goals' = [p \in Nodes |-> [goals[p] EXCEPT ![n] = NoGoal]]
  /\ UNCHANGED <<committed, writes>>

(* The primary notes what it has when such a server comes to it. A server tells each of its lives
   apart, so a goal from before another loss does not count. *)
Contact(n, p) ==
  /\ ~joined[n] /\ role[p] = "primary" /\ term[n] = term[p] /\ ~goals[p][n].known
  /\ goals' = [goals EXCEPT ![p][n] = [known |-> TRUE, in |-> term[p], lens |-> [s \in Streams |-> Len(log[p][s])]]]
  /\ UNCHANGED <<term, voted, joined, log, role, ballots, missing, acks, committed, writes, losses>>

(* It may vote again once it has all that, and a majority that does not need its voice says that
   this primary is still the primary. *)
Join(n, p) ==
  /\ ~joined[n] /\ role[p] = "primary" /\ term[n] = term[p]
  /\ goals[p][n].known /\ goals[p][n].in = term[p]
  /\ \A s \in Streams : IsPrefix(log[n][s], log[p][s]) /\ Len(log[n][s]) >= goals[p][n].lens[s]
  /\ Majority({m \in Nodes : joined[m] /\ m # n /\ term[m] = term[p]})
  /\ joined' = [joined EXCEPT ![n] = TRUE]
  /\ voted' = [voted EXCEPT ![n] = p]
  /\ UNCHANGED <<term, log, role, ballots, missing, acks, goals, committed, writes, losses>>

Next ==
  \/ \E n \in Nodes : Stand(n) \/ Win(n) \/ Begin(n) \/ Restart(n) \/ PowerCut(n) \/ Lose(n)
  \/ \E n, m \in Nodes : Grant(n, m) \/ Contact(n, m) \/ Join(n, m)
  \/ \E n \in Nodes, s \in Streams : Adopt(n, s) \/ Write(n, s) \/ Flush(n, s) \/ Confirm(n, s)
  \/ \E n, m \in Nodes, s \in Streams : Copy(n, m, s) \/ Ack(n, m, s)

Spec == Init /\ [][Next]_vars

-----------------------------------------------------------------------------
(* Nothing that anybody was told is ever taken back or replaced. *)
Durable == [][\A s \in Streams : IsPrefix(committed[s], committed'[s])]_vars

(* A primary has everything that was confirmed by earlier ones. *)
Complete ==
  \A p \in Nodes, s \in Streams :
    role[p] = "primary" /\ (\A q \in Nodes : term[q] <= term[p]) => IsPrefix(committed[s], log[p][s])

OnePrimary ==
  \A p, q \in Nodes :
    role[p] \in {"adopting", "primary"} /\ role[q] \in {"adopting", "primary"} /\ term[p] = term[q] => p = q

(* Two logs with a record of the same term at the same position are the same up to there. This is
   what lets a follower find where its log leaves that of the primary. *)
Matching ==
  \A a, b \in Nodes, s \in Streams :
    \A k \in 1..(IF Len(log[a][s]) < Len(log[b][s]) THEN Len(log[a][s]) ELSE Len(log[b][s])) :
      log[a][s][k].term = log[b][s][k].term => SubSeq(log[a][s], 1, k) = SubSeq(log[b][s], 1, k)

Symmetry == Permutations(Nodes)
=============================================================================
