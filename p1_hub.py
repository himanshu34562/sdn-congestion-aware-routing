#!/usr/bin/env python3
"""
simple_hub.py

Minimal Hub Controller (cleaned & reordered, trivial names)

- Floods all packets to all ports except the incoming port.
- Preserves exact behavior of the original controller.
- Handlers grouped; small helper utilities provided.

Usage:
    ryu-manager simple_hub.py
"""
from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types


class SimpleHub(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(SimpleHub, self).__init__(*args, **kwargs)
        self.logger.info("Simple Hub Controller initialized")

    # ----------------------------
    # Utilities
    # ----------------------------
    def _add_flow(self, dp, priority, match, actions, buf_id=None):
        """Install a flow entry on switch `dp`."""
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]

        if buf_id is not None:
            mod = parser.OFPFlowMod(datapath=dp, buffer_id=buf_id,
                                    priority=priority, match=match,
                                    instructions=inst)
        else:
            mod = parser.OFPFlowMod(datapath=dp, priority=priority,
                                    match=match, instructions=inst)
        dp.send_msg(mod)

    def _flood_packet(self, dp, in_port, buf_id, data):
        """Flood the incoming packet out of all non-inport switch ports."""
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        actions = [parser.OFPActionOutput(ofp.OFPP_FLOOD)]

        po = parser.OFPPacketOut(
            datapath=dp,
            buffer_id=buf_id,
            in_port=in_port,
            actions=actions,
            data=data if buf_id == ofp.OFP_NO_BUFFER else None
        )
        dp.send_msg(po)

    # ----------------------------
    # Ryu event handlers (grouped)
    # ----------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def _on_switch_features(self, ev):
        """Install table-miss flow to send unmatched packets to controller."""
        dp = ev.msg.datapath
        ofp = dp.ofproto
        parser = dp.ofproto_parser

        self.logger.info("Switch connected: %s", dp.id)

        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER,
                                          ofp.OFPCML_NO_BUFFER)]
        # priority 0 = table-miss
        self._add_flow(dp, priority=0, match=match, actions=actions)

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _on_packet_in(self, ev):
        """Handle PacketIn: ignore LLDP, then flood the packet (hub behavior)."""
        msg = ev.msg
        dp = msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        in_port = msg.match['in_port']

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]

        # ignore LLDP frames used for topology discovery
        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return

        src = eth.src
        dst = eth.dst
        self.logger.info("PktIn: %s -> %s on s%s:%s FLOOD", src, dst, dp.id, in_port)

        # Use helper to flood (handles buffer_id/data)
        self._flood_packet(dp, in_port, msg.buffer_id, msg.data)
