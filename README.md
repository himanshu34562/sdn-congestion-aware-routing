# SDN Controller Apps: Learning Switch & Congestion-Aware Routing

Ryu/OpenFlow controller applications comparing hub vs. learning-switch behavior,
and implementing static and congestion-aware shortest-path routing.

## Contents

- `p1_hub.py` / `p1_learning.py` — Hub Controller vs. Learning Switch, compared
  via installed flow rules and iperf throughput between hosts.
- `p3_spr.py` — Shortest-path L2 routing with link weights set by capacity.
- `p4_ca_spr.py` — Congestion-aware shortest-path routing: dynamically re-routes
  based on observed link utilization rather than static weights.
- `experiment/` — Screenshots and plots: installed rules, iperf throughput
  comparisons, Ryu logs, congestion-injection scripts and their effect on
  routing decisions.
- `report.pdf` — Full write-up: approach, assumptions, and results.

## Stack

Python, Ryu SDN framework, OpenFlow, Mininet.
