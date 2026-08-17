#!/usr/bin/env python3
"""
caspr_simple.py
Simplified Congestion-Aware Shortest Path Routing Controller (Ryu, OF 1.3)
---------------------------------------------------------------------------
- Learns topology using ryu.topology.switches (--observe-links)
- Maintains a directed graph of switches with congestion-based weights
- Computes Dijkstra paths on-demand per destination MAC
- Updates edge weights via REST telemetry (bandwidth, delay, utilization)
---------------------------------------------------------------------------

Weight formula:
    cost(u->v) = delay_ms / max(bw_mbps - load_mbps, 0.001)

So:
 - Higher delay → higher cost
 - Higher load → higher cost
 - More free bandwidth → lower cost
"""

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types
from ryu.topology import event
from ryu.app.wsgi import WSGIApplication, ControllerBase, route
from webob import Response

import networkx as nx
from collections import defaultdict
import json


# =============================================================================
# Main Application
# =============================================================================
class CASPR(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]
    _REQUIRED_APP = 'ryu.topology.switches'
    _CONTEXTS = {'wsgi': WSGIApplication}

    def __init__(self, *args, **kwargs):
        wsgi = kwargs['wsgi']
        super(CASPR, self).__init__(*args, **kwargs)
        wsgi.register(CASPRRestAPI, {'app': self})

        # Switch and topology state
        self.switches = {}                 # dpid -> datapath
        self.mac_table = defaultdict(dict) # {dpid: {mac: port}}
        self.links = defaultdict(dict)     # {src_dpid: {dst_dpid: {'port': out_port, 'w': weight}}}
        self.graph = nx.DiGraph()

        # Link metric storage
        self.link_bw_delay = {}  # {(src, dst): {'bw': Mb/s, 'delay': ms}}
        self.link_load = {}      # {(src, dst): {'load': Mb/s}}

        self.logger.info("CASPR Controller initialized (Congestion-Aware Shortest Path Routing)")

    # =========================================================================
    # Utility Functions
    # =========================================================================
    def compute_weight(self, src, dst):
        """Compute link weight based on delay, bandwidth, and current load."""
        info = self.link_bw_delay.get((src, dst))
        if not info:
            return 1.0  # default weight until metrics received

        bw = info.get('bw', 1.0)
        delay = info.get('delay', 1.0)
        load = self.link_load.get((src, dst), {}).get('load', 0.0)

        avail = max(bw - load, 0.001)
        base_cost = delay / bw
        usage_ratio = bw / avail

        cost = base_cost * (1 + usage_ratio)
        return cost

    def update_graph(self):
        """Rebuilds topology graph with current edge weights."""
        self.graph.clear()
        for sw in self.switches:
            self.graph.add_node(sw)

        for u in self.links:
            for v, data in self.links[u].items():
                w = self.compute_weight(u, v)
                self.links[u][v]['w'] = w
                self.graph.add_edge(u, v, weight=w)

        # Debug print
        self.logger.info("=== Topology Updated ===")
        for u in self.links:
            for v, d in self.links[u].items():
                self.logger.info("  %s -> %s port=%s weight=%.4f", u, v, d['port'], d['w'])
        self.logger.info("========================")

    def add_flow(self, dp, priority, match, actions, buf=None, idle=0):
        """Install a flow on a switch."""
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]
        if buf is not None:
            mod = parser.OFPFlowMod(datapath=dp, buffer_id=buf,
                                    priority=priority, match=match,
                                    instructions=inst, idle_timeout=idle)
        else:
            mod = parser.OFPFlowMod(datapath=dp, priority=priority,
                                    match=match, instructions=inst,
                                    idle_timeout=idle)
        dp.send_msg(mod)

    def get_path(self, src, dst):
        """Compute shortest path from src->dst using current graph."""
        try:
            return nx.shortest_path(self.graph, src, dst, weight='weight')
        except nx.NetworkXNoPath:
            self.logger.warning("No path %s -> %s", src, dst)
            return None

    def install_path(self, path, dst_mac, buf=None):
        """Install forwarding rules along the computed path."""
        hops = []
        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            if u in self.links and v in self.links[u]:
                hops.append((u, self.links[u][v]['port']))

        last_sw = path[-1]
        if dst_mac in self.mac_table[last_sw]:
            hops.append((last_sw, self.mac_table[last_sw][dst_mac]))

        for i, (sw, out_port) in enumerate(hops):
            dp = self.switches.get(sw)
            if not dp:
                continue
            parser = dp.ofproto_parser
            match = parser.OFPMatch(eth_dst=dst_mac)
            actions = [parser.OFPActionOutput(out_port)]
            self.add_flow(dp, 10, match, actions, buf if i == 0 else None, idle=60)
            self.logger.info("Rule on s%s: dst %s -> port %s", sw, dst_mac, out_port)

    # =========================================================================
    # Ryu Event Handlers (All grouped together)
    # =========================================================================

    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def switch_features(self, ev):
        """When a switch connects, install LLDP and table-miss flows."""
        dp = ev.msg.datapath
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        dpid = dp.id

        self.switches[dpid] = dp
        self.mac_table.setdefault(dpid, {})

        # LLDP rule (for topology discovery)
        match_lldp = parser.OFPMatch(eth_type=0x88cc)
        actions_lldp = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        inst_lldp = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions_lldp)]
        dp.send_msg(parser.OFPFlowMod(datapath=dp, priority=65535, match=match_lldp, instructions=inst_lldp))
        self.logger.info("LLDP rule installed on switch %s", dpid)

        # Table miss rule
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self.add_flow(dp, 0, parser.OFPMatch(), actions)

    @set_ev_cls(event.EventSwitchEnter)
    def on_switch_enter(self, ev):
        sw = ev.switch.dp
        self.switches[sw.id] = sw
        self.logger.info("Switch added: %s", sw.id)
        self.update_graph()

    @set_ev_cls(event.EventSwitchLeave)
    def on_switch_leave(self, ev):
        sw = ev.switch.dp
        if sw.id in self.switches:
            del self.switches[sw.id]
        self.logger.info("Switch removed: %s", sw.id)
        self.update_graph()

    @set_ev_cls(event.EventLinkAdd)
    def on_link_add(self, ev):
        link = ev.link
        u, v = link.src.dpid, link.dst.dpid
        port = link.src.port_no
        self.links[u][v] = {'port': port, 'w': self.compute_weight(u, v)}
        self.logger.info("Link discovered: %s -> %s", u, v)
        self.update_graph()

    @set_ev_cls(event.EventLinkDelete)
    def on_link_del(self, ev):
        link = ev.link
        u, v = link.src.dpid, link.dst.dpid
        if v in self.links.get(u, {}):
            del self.links[u][v]
        self.logger.info("Link removed: %s -> %s", u, v)
        self.update_graph()

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def on_packet_in(self, ev):
        """Handle new packets: learn MAC, find dst, run Dijkstra, install path."""
        msg = ev.msg
        dp = msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        in_port = msg.match['in_port']

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        src, dst = eth.src, eth.dst
        dpid = dp.id

        self.mac_table[dpid][src] = in_port

        # Flood for broadcast/multicast
        if dst.lower() == "ff:ff:ff:ff:ff:ff" or (int(dst.split(":")[0], 16) & 1):
            actions = [parser.OFPActionOutput(ofp.OFPP_FLOOD)]
            match = parser.OFPMatch(eth_dst=dst)
            self.add_flow(dp, 5, match, actions, idle=10)
            dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                            in_port=in_port, actions=actions, data=msg.data))
            self.logger.info("Flooded broadcast from %s", src)
            return

        # Find destination switch
        dst_sw, dst_port = None, None
        for sw, macs in self.mac_table.items():
            if dst in macs:
                dst_sw, dst_port = sw, macs[dst]
                break

        if not dst_sw:
            # Unknown destination MAC: flood
            dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                            in_port=in_port, actions=[parser.OFPActionOutput(ofp.OFPP_FLOOD)],
                                            data=msg.data))
            self.logger.info("Flooding unknown dst %s", dst)
            return

        # Compute congestion-aware shortest path
        path = self.get_path(dpid, dst_sw)
        self.logger.info("Path %s -> %s : %s", dpid, dst_sw, path)

        if not path:
            actions = [parser.OFPActionOutput(ofp.OFPP_FLOOD)]
        else:
            if len(path) == 1:
                out_port = dst_port
            else:
                next_hop = path[1]
                out_port = self.links[dpid][next_hop]['port']
            self.install_path(path, dst, msg.buffer_id)
            actions = [parser.OFPActionOutput(out_port)]

        dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                        in_port=in_port, actions=actions, data=msg.data))
        self.logger.info("Forwarded %s -> %s via s%s port %s", src, dst, dpid, actions[0].port)


# =============================================================================
# REST API (for telemetry updates)
# =============================================================================
class CASPRRestAPI(ControllerBase):
    def __init__(self, req, link, data, **config):
        super(CASPRRestAPI, self).__init__(req, link, data, **config)
        self.app = data['app']

    @route('metric', '/link_metric', methods=['POST'])
    def set_metric(self, req, **kwargs):
        """Register static link metrics (bw, delay)."""
        body = req.json if req.body else {}
        try:
            src, dst = int(body['src']), int(body['dst'])
            bw, delay = float(body['bw']), float(body['delay_ms'])
        except Exception as e:
            return Response(status=400, body=str(e))

        self.app.link_bw_delay[(src, dst)] = {'bw': bw, 'delay': delay}
        self.app.logger.info("Metric %s->%s bw=%.2f delay=%.2f", src, dst, bw, delay)
        self.app.update_graph()
        return Response(status=200, body=json.dumps({"ok": True}))

    @route('util', '/link_util', methods=['POST'])
    def set_util(self, req, **kwargs):
        """Register dynamic link utilization (load)."""
        body = req.json if req.body else {}
        try:
            src, dst = int(body['src']), int(body['dst'])
            load = float(body['load_mbps'])
        except Exception as e:
            return Response(status=400, body=str(e))

        self.app.link_load[(src, dst)] = {'load': load}
        self.app.logger.info("Util %s->%s load=%.2f", src, dst, load)
        self.app.update_graph()
        return Response(status=200, body=json.dumps({"ok": True}))
