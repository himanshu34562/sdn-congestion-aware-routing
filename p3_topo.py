#!/usr/bin/python

from mininet.net import Mininet
from mininet.node import RemoteController, OVSKernelSwitch
from mininet.link import TCLink
from mininet.topo import Topo
from mininet.cli import CLI
import requests  
import re

class CustomTopo(Topo):
    def build(self):
        # Create four switches
        s1 = self.addSwitch('s1', protocols='OpenFlow13')
        s2 = self.addSwitch('s2', protocols='OpenFlow13')
        s3 = self.addSwitch('s3', protocols='OpenFlow13')
        s4 = self.addSwitch('s4', protocols='OpenFlow13')

        # Create four hosts, one for each switch
        h1 = self.addHost('h1')
        h2 = self.addHost('h2')
        h3 = self.addHost('h3')
        h4 = self.addHost('h4')

        # Add links between hosts and their respective switches
        self.addLink(h1, s1)
        self.addLink(h2, s2)
        self.addLink(h3, s3)
        self.addLink(h4, s4)

        # Add links between switches in a cycle with different weights
        self.addLink(s1, s2, bw=2, delay='20ms', cls=TCLink)
        self.addLink(s2, s3, bw=2, delay='10ms', cls=TCLink)
        self.addLink(s3, s4, bw=1, delay='20ms', cls=TCLink)
        self.addLink(s4, s1, bw=1, delay='15ms', cls=TCLink)

def pushMetric(srcName, dstName, bw, delayStr):
    # convert 's1' -> dpid int 1, etc.
    src_dpid = int(srcName.replace('s',''))
    dst_dpid = int(dstName.replace('s',''))

    # convert '20ms' -> 20.0
    m = re.match(r'(\d+)\s*ms', delayStr)
    delay_ms = float(m.group(1)) if m else 1.0  # fallback just in case

    payload = {
        "src": src_dpid,
        "dst": dst_dpid,
        "bw":  float(bw),        # Mbps
        "delay_ms": delay_ms     # ms
    }

    # controller REST is running in your ryu-manager on port 8080
    requests.post("http://127.0.0.1:8080/link_metric", json=payload)
    
def run():
    # Initialize the network with the custom topology
    topo = CustomTopo()
    # net = Mininet(topo=topo, link=TCLink, switch=OVSKernelSwitch, controller=None, build=False)

    net = Mininet(
        topo=topo,
        link=TCLink,
        controller=lambda name: RemoteController(name, ip='127.0.0.1', port=6633)
    )

    # Build and start the topology without connecting to any controller
    # net.build()
    net.start()

    pushMetric('s1', 's2', bw=2, delayStr='20ms')
    pushMetric('s2', 's1', bw=2, delayStr='20ms')

    pushMetric('s2', 's3', bw=2, delayStr='10ms')
    pushMetric('s3', 's2', bw=2, delayStr='10ms')

    pushMetric('s3', 's4', bw=1, delayStr='20ms')
    pushMetric('s4', 's3', bw=1, delayStr='20ms')

    pushMetric('s4', 's1', bw=1, delayStr='15ms')
    pushMetric('s1', 's4', bw=1, delayStr='15ms')

    # After the network is started, connect to the remote controller
    # controller = net.addController('c0', controller=RemoteController, ip='127.0.0.1', port=6633)

    # Reconnect all switches to the remote controller
    # for switch in net.switches:
    #     switch.start([controller])

    # Drop the user into the CLI for testing
    CLI(net)

    # Stop the network after exiting the CLI
    net.stop()

if __name__ == '__main__':
    run()


