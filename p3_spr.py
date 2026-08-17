#!/usr/bin/env python3
"""
simple_shortest_path.py

Clean Shortest Path Routing Controller (Dijkstra-based)

- Discovers network topology dynamically via LLDP.
- Receives link metrics (bandwidth, delay) via REST API.
- Computes shortest paths using Dijkstra’s algorithm.
- Installs optimal flow rules along the computed paths.

Usage:
    ryu-manager simple_shortest_path.py --observe-links
"""

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types
from ryu.topology import event
from ryu.app.wsgi import WSGIApplication, ControllerBase, route
from webob import Response
from collections import defaultdict
import networkx as nx
import json


# =============================================================================
# Main Controller
# =============================================================================
class SimpleShortestPath(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]
    _REQUIRED_APP = 'ryu.topology.switches'
    _CONTEXTS = {'wsgi': WSGIApplication}

    def __init__(self, *args, **kwargs):
        wsgi = kwargs['wsgi']
        super(SimpleShortestPath, self).__init__(*args, **kwargs)

        # Core data structures
        self.switches = {}                # dpid -> datapath
        self.links = defaultdict(dict)    # {src: {dst: {'port': out_port, 'w': weight}}}
        self.mac_table = defaultdict(dict)
        self.graph = nx.DiGraph()

        # Link metrics: (src, dst) → {bw, delay_ms}
        self.link_metrics = {}

        # Register REST interface
        wsgi.register(LinkMetricAPI, {'app': self})

        self.logger.info("Simple Shortest Path Controller initialized")

    # -------------------------------------------------------------------------
    # Utility Functions
    # -------------------------------------------------------------------------
    def _compute_weight(self, src, dst):
        """Return cost = delay_ms / bw for directed link."""
        info = self.link_metrics.get((src, dst))
        if not info:
            return 1.0
        bw = info.get('bw', 1.0)
        delay = info.get('delay_ms', 1.0)
        if bw <= 0:
            return float('inf')
        return delay / bw

    def _add_flow(self, dp, priority, match, actions, buf=None, idle=0):
        """Install a flow on switch."""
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

    def _update_graph(self):
        """Refresh networkx graph with latest link weights."""
        self.graph.clear()
        for sw in self.switches:
            self.graph.add_node(sw)

        for u in self.links:
            for v, d in self.links[u].items():
                w = self._compute_weight(u, v)
                self.links[u][v]['w'] = w
                self.graph.add_edge(u, v, weight=w)

        self.logger.info("=== TOPOLOGY UPDATED ===")
        for u in self.links:
            for v, d in self.links[u].items():
                self.logger.info("  %s -> %s port=%s weight=%.2f", u, v, d['port'], d['w'])
        self.logger.info("========================")

    def _get_path(self, src, dst):
        """Compute shortest path between two switches."""
        try:
            return nx.shortest_path(self.graph, src, dst, weight='weight')
        except nx.NetworkXNoPath:
            self.logger.warning("No path %s -> %s", src, dst)
            return None

    def _install_path(self, path, dst_mac, buf=None):
        """Install flow rules along the computed path."""
        plan = []

        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            if u in self.links and v in self.links[u]:
                port = self.links[u][v]['port']
                plan.append((u, port))

        # Last hop: toward destination host
        last_sw = path[-1]
        if dst_mac in self.mac_table[last_sw]:
            plan.append((last_sw, self.mac_table[last_sw][dst_mac]))
        else:
            self.logger.warning("Unknown host port for %s on s%s", dst_mac, last_sw)

        # Install flow rules
        for i, (sw, out_port) in enumerate(plan):
            dp = self.switches.get(sw)
            if not dp:
                continue
            parser = dp.ofproto_parser
            match = parser.OFPMatch(eth_dst=dst_mac)
            actions = [parser.OFPActionOutput(out_port)]
            self._add_flow(dp, 10, match, actions, buf if i == 0 else None, idle=60)
            self.logger.info("Installed rule s%s: dst=%s -> port %s", sw, dst_mac, out_port)

    def _get_host_location(self, mac):
        """Find the switch and port where this host MAC is connected."""
        for sw in self.mac_table:
            port = self.mac_table[sw].get(mac)
            if not port:
                continue
            # Exclude inter-switch ports (uplinks)
            uplinks = {info['port'] for info in self.links.get(sw, {}).values()}
            if port not in uplinks:
                return (sw, port)
        return None

    # -------------------------------------------------------------------------
    # Ryu Event Handlers
    # -------------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def _on_switch_connect(self, ev):
        dp = ev.msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        dpid = dp.id
        self.switches[dpid] = dp
        self.mac_table.setdefault(dpid, {})

        # LLDP rule
        match_lldp = parser.OFPMatch(eth_type=0x88cc)
        actions_lldp = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        dp.send_msg(parser.OFPFlowMod(datapath=dp, priority=65535,
                                      match=match_lldp,
                                      instructions=[parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions_lldp)]))
        self.logger.info("LLDP rule installed on s%s", dpid)

        # Table miss rule
        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER, ofp.OFPCML_NO_BUFFER)]
        self._add_flow(dp, 0, match, actions)

    @set_ev_cls(event.EventSwitchEnter)
    def _on_switch_enter(self, ev):
        sw = ev.switch.dp
        self.switches[sw.id] = sw
        self.logger.info("Switch added: s%s", sw.id)
        self._update_graph()

    @set_ev_cls(event.EventSwitchLeave)
    def _on_switch_leave(self, ev):
        sw = ev.switch.dp
        self.switches.pop(sw.id, None)
        self.logger.info("Switch removed: s%s", sw.id)
        self._update_graph()

    @set_ev_cls(event.EventLinkAdd)
    def _on_link_add(self, ev):
        link = ev.link
        u, v = link.src.dpid, link.dst.dpid
        port = link.src.port_no
        self.links[u][v] = {'port': port, 'w': self._compute_weight(u, v)}
        self.logger.info("Link added: %s -> %s", u, v)
        self._update_graph()

    @set_ev_cls(event.EventLinkDelete)
    def _on_link_del(self, ev):
        link = ev.link
        u, v = link.src.dpid, link.dst.dpid
        self.links[u].pop(v, None)
        self.logger.info("Link removed: %s -> %s", u, v)
        self._update_graph()

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _on_packet_in(self, ev):
        msg = ev.msg
        dp = msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        in_port = msg.match['in_port']
        dpid = dp.id

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocol(ethernet.ethernet)
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        src, dst = eth.src, eth.dst
        self.mac_table[dpid][src] = in_port

        # Handle broadcast or multicast
        if dst.lower() == "ff:ff:ff:ff:ff:ff" or (int(dst.split(':')[0], 16) & 1):
            actions = [parser.OFPActionOutput(ofp.OFPP_FLOOD)]
            self._add_flow(dp, 5, parser.OFPMatch(eth_dst=dst), actions, idle=10)
            dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                            in_port=in_port, actions=actions, data=msg.data))
            self.logger.info("Broadcast/multicast flooded on s%s", dpid)
            return

        # Find destination location
        loc = self._get_host_location(dst)
        if not loc:
            actions = [parser.OFPActionOutput(ofp.OFPP_FLOOD)]
            dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                            in_port=in_port, actions=actions, data=msg.data))
            self.logger.info("Flood: unknown dst %s from %s", dst, src)
            return

        dst_sw, dst_port = loc
        path = self._get_path(dpid, dst_sw)
        self.logger.info("Path %s -> %s: %s", dpid, dst_sw, path)

        if not path or len(path) == 1:
            out_port = dst_port
        else:
            out_port = self.links[dpid][path[1]]['port']

        self._install_path(path, dst, msg.buffer_id)
        actions = [parser.OFPActionOutput(out_port)]
        dp.send_msg(parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                        in_port=in_port, actions=actions, data=msg.data))
        self.logger.info("Forward %s -> %s via s%s port %s", src, dst, dpid, out_port)


# =============================================================================
# REST API for link metrics
# =============================================================================
class LinkMetricAPI(ControllerBase):
    def __init__(self, req, link, data, **config):
        super(LinkMetricAPI, self).__init__(req, link, data, **config)
        self.app = data['app']

    @route('metric', '/link_metric', methods=['POST'])
    def set_link_metric(self, req, **kwargs):
        """Accept link metric updates (bw, delay)."""
        body = req.json if req.body else {}
        try:
            src, dst = int(body['src']), int(body['dst'])
            bw, delay = float(body['bw']), float(body['delay_ms'])
        except Exception as e:
            return Response(status=400, body=str(e))

        self.app.link_metrics[(src, dst)] = {'bw': bw, 'delay_ms': delay}
        self.app.logger.info("Metric %s->%s bw=%.2f delay=%.2f", src, dst, bw, delay)
        self.app._update_graph()
        return Response(status=200, body=json.dumps({"ok": True}))
