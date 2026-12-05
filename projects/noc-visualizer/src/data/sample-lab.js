// data/sample-lab.js: the physical layout of the example home lab (schema jarvis.lab/1).
//
// Which box is which and what is cabled where can't be read from Kubernetes on any k3s cluster, so it
// comes from the operator, per env (data/lab.js has the contract and its validator). A device with `node`
// is matched to a cluster node by InternalIP (or by name) and shares that node's id, selection and health
// at every altitude. Devices without one (switches) are physical only. Leave the layout out and the
// Hardware altitude is simply off.
export const SAMPLE_LAB = {
  schema: 'jarvis.lab/1',
  name: 'home-ai-lab',
  arrangement: 'shelf-on-edge',     // nodes stand on edge in a row, switches stacked at the right
  devices: [
    ...[1, 2, 3, 4, 5, 6, 7].map((i) => ({
      key: `node-${i}`, model: 'minipc-1l', node: { ip: `192.168.50.2${i}` },
      extras: i === 1 ? [{ kind: 'egpu', via: 'usb_c', name: 'eGPU (USB4)' }] : undefined,
    })),
    { key: 'sw25', model: 'switch-8x2g5', name: '2.5G switch', capacityGbps: 20 },
    { key: 'sw1g', model: 'switch-8p', name: 'Gigabit switch', capacityGbps: 8 },
  ],
  links: [
    ...[1, 2, 3, 4, 5, 6, 7].map((i) => ({ a: [`node-${i}`, 'eth0'], b: ['sw25', `port_${i}`], kind: 'eth', speed: '2.5g' })),
    { a: ['sw25', 'port_8'], b: ['sw1g', 'port_1'], kind: 'uplink', speed: '1g' },
    { a: ['sw1g', 'port_2'], peer: 'Router / LAN', kind: 'wan', speed: '1g' },
  ],
};
