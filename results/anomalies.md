| Scenario | Isolation level | Result | What happened |
|---|---|---|---|
| dirty read | Read Committed | **prevented** | T1 set stock=0 (uncommitted); T2 read 50 |
| dirty read | Repeatable Read | **prevented** | T1 set stock=0 (uncommitted); T2 read 50 |
| dirty read | Serializable | **prevented** | T1 set stock=0 (uncommitted); T2 read 50 |
| non repeatable read | Read Committed | **ANOMALY** | T1 read 50, T2 sold one & committed, T1 re-read 49 |
| non repeatable read | Repeatable Read | **prevented** | T1 read 50, T2 sold one & committed, T1 re-read 50 |
| non repeatable read | Serializable | **prevented** | T1 read 50, T2 sold one & committed, T1 re-read 50 |
| phantom read | Read Committed | **ANOMALY** | T1 counted 0 orders, T2 inserted one, T1 re-counted 1 |
| phantom read | Repeatable Read | **prevented** | T1 counted 0 orders, T2 inserted one, T1 re-counted 0 |
| phantom read | Serializable | **prevented** | T1 counted 0 orders, T2 inserted one, T1 re-counted 0 |
| lost update | Read Committed | **ANOMALY** | both read 50, both sold a pair, final stock 49 (should be 48) |
| lost update | Repeatable Read | **prevented** | both read 50; T1 wrote 49; T2 aborted: could not serialize access due to concurrent update |
| lost update | Serializable | **prevented** | both read 50; T1 wrote 49; T2 aborted: could not serialize access due to concurrent update |
| write skew | Read Committed | **ANOMALY** | both saw 0 prior orders, both bought -> user holds 2 pairs (limit 1) |
| write skew | Repeatable Read | **ANOMALY** | both saw 0 prior orders, both bought -> user holds 2 pairs (limit 1) |
| write skew | Serializable | **prevented** | both saw 0 prior orders; T2 aborted: could not serialize access due to read/write dependencies among transactions; user holds 1 pair(s) |
| deadlock | Read Committed | **DEADLOCK** | T1 locks A->B, T2 locks B->A; PostgreSQL aborted T1 (DeadlockDetected) |
| deadlock | Repeatable Read | **DEADLOCK** | T1 locks A->B, T2 locks B->A; PostgreSQL aborted T1 (DeadlockDetected) |
| deadlock | Serializable | **DEADLOCK** | T1 locks A->B, T2 locks B->A; PostgreSQL aborted T1 (DeadlockDetected) |
