# SDN Controller Apps: Learning Switch, Shortest-Path & Congestion-Aware Routing

Ryu/OpenFlow controller applications exploring switch behavior and routing
strategies on a software-defined network, benchmarked with Mininet + iperf.

## What's here

**`p1_hub.py`** — Hub Controller. Floods all traffic on a switch to every port
except the one it arrived on (no learning, no flow rules beyond flooding).

**`p1_learning.py`** — Learning Switch. Learns MAC-to-port mappings from
incoming traffic and installs flow rules accordingly, avoiding unnecessary
flooding.

Both were benchmarked head-to-head:
- `pingall` across the topology, comparing installed flow rules
- `iperf` throughput test between two hosts, comparing achieved throughput
  under flooding vs. learned forwarding

**`p3_spr.py`** — Shortest-path routing. A controller app that computes and
installs shortest paths across the topology (L2, MAC-based) with link weights
derived from link capacity, replacing purely reactive learning-switch behavior
with proactive path computation.

**`p4_ca_spr.py`** — Congestion-aware shortest-path routing. Extends the static
shortest-path approach to react to real-time link utilization: routes are
recomputed based on observed congestion rather than fixed weights. Validated
by deliberately inducing congestion on the shortest path and confirming the
controller reroutes traffic to maintain throughput.

**`p1_topo.py` / `p3_topo.py`** — Mininet topology definitions used for testing.

## Experiments (`experiment/`)

- Installed flow-rule screenshots: hub vs. learning switch
- iperf throughput comparisons across all four controller variants
- Ryu controller logs for shortest-path and congestion-aware routing
- Script used to induce congestion on the shortest path, and the resulting
  throughput behavior under the congestion-aware controller

Full write-up — approach, assumptions (e.g. flow-level vs. packet-level
routing decisions), and results — in `report.pdf`.

## Stack

Python · Ryu SDN framework · OpenFlow · Mininet

## Run

Requires Ryu and Mininet installed. Example (adjust topology/controller pairing
as needed):

```bash
# Start a controller (in one terminal)
ryu-manager p1_learning.py

# Start the topology (in another terminal, as root)
sudo python3 p1_topo.py
```

Then run `pingall` and `iperfhost1 host5` from the Mininet CLI, or the
equivalent for the shortest-path / congestion-aware controllers with `p3_topo.py`.