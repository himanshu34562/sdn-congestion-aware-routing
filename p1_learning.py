#!/usr/bin/env python3
"""
simple_learning_switch.py

Minimal Learning Switch (cleaned, trivial naming, reordered).

- Learns (MAC → Port) mappings per switch.
- Forwards known destinations directly.
- Floods unknown destinations.
- Installs flow entries with idle timeout to reduce controller load.

Usage:
    ryu-manager simple_learning_switch.py
"""

from ryu.base import app_manager
from ryu.controller import ofp_event
from ryu.controller.handler import CONFIG_DISPATCHER, MAIN_DISPATCHER, set_ev_cls
from ryu.ofproto import ofproto_v1_3
from ryu.lib.packet import packet, ethernet, ether_types


class SimpleLearningSwitch(app_manager.RyuApp):
    OFP_VERSIONS = [ofproto_v1_3.OFP_VERSION]

    def __init__(self, *args, **kwargs):
        super(SimpleLearningSwitch, self).__init__(*args, **kwargs)
        self.mac_table = {}  # {dpid: {mac: port}}
        self.logger.info("Simple Learning Switch initialized")

    # -------------------------------------------------------------------------
    # Utility Functions
    # -------------------------------------------------------------------------
    def _add_flow(self, dp, priority, match, actions, buf_id=None, idle=0):
        """Install a flow entry on switch `dp`."""
        ofp = dp.ofproto
        parser = dp.ofproto_parser
        inst = [parser.OFPInstructionActions(ofp.OFPIT_APPLY_ACTIONS, actions)]

        if buf_id is not None:
            mod = parser.OFPFlowMod(datapath=dp, buffer_id=buf_id,
                                    priority=priority, match=match,
                                    instructions=inst, idle_timeout=idle)
        else:
            mod = parser.OFPFlowMod(datapath=dp, priority=priority,
                                    match=match, instructions=inst,
                                    idle_timeout=idle)
        dp.send_msg(mod)

    # -------------------------------------------------------------------------
    # Ryu Event Handlers
    # -------------------------------------------------------------------------
    @set_ev_cls(ofp_event.EventOFPSwitchFeatures, CONFIG_DISPATCHER)
    def _on_switch_connect(self, ev):
        """Called when a new switch connects. Set up table-miss flow."""
        dp = ev.msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        dpid = dp.id

        self.logger.info("Switch connected: s%s", dpid)
        self.mac_table.setdefault(dpid, {})

        match = parser.OFPMatch()
        actions = [parser.OFPActionOutput(ofp.OFPP_CONTROLLER,
                                          ofp.OFPCML_NO_BUFFER)]
        self._add_flow(dp, 0, match, actions)

    @set_ev_cls(ofp_event.EventOFPPacketIn, MAIN_DISPATCHER)
    def _on_packet_in(self, ev):
        """Handle incoming packets with MAC learning + intelligent forwarding."""
        msg = ev.msg
        dp = msg.datapath
        parser = dp.ofproto_parser
        ofp = dp.ofproto
        in_port = msg.match['in_port']
        dpid = dp.id

        pkt = packet.Packet(msg.data)
        eth = pkt.get_protocols(ethernet.ethernet)[0]

        if eth.ethertype == ether_types.ETH_TYPE_LLDP:
            return  # ignore LLDP

        src = eth.src
        dst = eth.dst

        # Learn source MAC location
        self.mac_table.setdefault(dpid, {})
        self.mac_table[dpid][src] = in_port
        self.logger.info("Learned: %s -> port %s on s%s", src, in_port, dpid)

        # Check if we know destination MAC
        if dst in self.mac_table[dpid]:
            out_port = self.mac_table[dpid][dst]
            self.logger.info("Forward: %s -> %s via port %s on s%s",
                             src, dst, out_port, dpid)
        else:
            out_port = ofp.OFPP_FLOOD
            self.logger.info("Flood: %s -> unknown %s on s%s", src, dst, dpid)

        actions = [parser.OFPActionOutput(out_port)]

        # Install flow for known destinations
        if out_port != ofp.OFPP_FLOOD:
            match = parser.OFPMatch(in_port=in_port, eth_dst=dst, eth_src=src)
            self._add_flow(dp, 1, match, actions,
                           msg.buffer_id if msg.buffer_id != ofp.OFP_NO_BUFFER else None,
                           idle=30)

            if msg.buffer_id != ofp.OFP_NO_BUFFER:
                return  # packet already sent

        # Forward packet manually
        data = msg.data if msg.buffer_id == ofp.OFP_NO_BUFFER else None
        out = parser.OFPPacketOut(datapath=dp, buffer_id=msg.buffer_id,
                                  in_port=in_port, actions=actions, data=data)
        dp.send_msg(out)

    @set_ev_cls(ofp_event.EventOFPPortStatus, MAIN_DISPATCHER)
    def _on_port_status(self, ev):
        """Handle port status updates and cleanup MAC entries."""
        msg = ev.msg
        dp = msg.desc.datapath
        ofp = dp.ofproto
        dpid = dp.id
        port_no = msg.desc.port_no

        if msg.reason == ofp.OFPPR_ADD:
            reason = "ADDED"
        elif msg.reason == ofp.OFPPR_DELETE:
            reason = "DELETED"
        elif msg.reason == ofp.OFPPR_MODIFY:
            reason = "MODIFIED"
        else:
            reason = "UNKNOWN"

        self.logger.info("Port %s on s%s %s", port_no, dpid, reason)

        # Cleanup MAC entries on port delete
        if msg.reason == ofp.OFPPR_DELETE and dpid in self.mac_table:
            stale = [mac for mac, p in self.mac_table[dpid].items() if p == port_no]
            for mac in stale:
                del self.mac_table[dpid][mac]
                self.logger.info("Removed learned MAC %s (port %s on s%s)", mac, port_no, dpid)
