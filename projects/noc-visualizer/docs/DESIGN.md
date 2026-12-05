# Atlas design

## One world, not two views

An operator who sees a slow pod wants its node, that node's heat, its cable and what may reach it, all at
once. Linked tabs make you rebuild that picture in your head, so Atlas is one scene with altitudes instead
of tabs. The mini-PC model is the node at every height: it stands on the shelf at **Hardware**, then lies down
to become part of the node row on the **Floor**, which the **Network** altitude stands on.

The Floor answers the question between the shelf and the network: which pods run where, and how loaded each
machine is.

The camera belongs to the altitude, not to the lens: changing lens never moves the view. Flights between
altitudes are one eased move, whatever order they come in; the camera's limits for the new altitude take hold
only when it lands.

## Weight

Every cluster object is drawn with GPU instancing (one draw per shape, however many pods there are). Every
path is one instanced ribbon whose curve, pulses and sway run in the vertex and fragment shaders, so the CPU
only touches a path when its ends move. Boxes lying flat skip the shadow pass. A quality ladder steps the
render scale and effects down on slow devices, but never during an altitude change. On the sample the Network
altitude needs about 870 draw calls per frame, shadows and bloom included, and the world's per-frame update
takes under 0.4 ms.

## Layout of the screen

The world fills its element and glass panels float over its edges. The camera centers the picture in the
space the panels leave (a view offset), a touch above the middle so the timeline along the bottom does not
make it read low. Opening the inspector pans the world instead of covering it. The inspector shows while
something is selected; the findings ("Worth a look") open on demand. Panel widths follow the element's
width (size classes), so Atlas fits a side pane as well as a full window.

## The look

- **One ground under all three altitudes**, nothing on walls or a ceiling: a fine grid whose major lines run
  through the nodes, fading into the dark. At Hardware the ground sinks below the cables that hang under the
  shelf, so nothing cuts them, and a wide, soft pool of pale teal-blue light spreads under the shelf. Going up,
  the ground rises to meet the boxes as they lie down and the pool fades.
- **On the Floor and Network** each node sends out rings that light the grid, and **racers**: soft comets
  along the grid lines, faster and brighter the more traffic the node carries. Each node's racers integrate
  their own phase, so a change of speed never makes them jump.
- **Glow** is selective bloom: only lights, flows and paths glow. The bloom source is multisampled and each
  part's glow is capped, so thin bright parts glow evenly at any angle or distance.
- **Path colors show risk.** Contained paths stay cool or muted: Service to pods (gray), allowed by
  NetworkPolicy (periwinkle), DNS lookups (silver), DNS forwards (ice), control plane (steel), the pod network
  (slate), lab cabling (blue), image pulls (tan), Flux sources (lavender), alert providers (orchid), ACME
  issuers (sage), routes to Services (mint) and admission webhooks (apricot, since they see every request they
  match). Exposure runs warm: from outside (yellow), private ranges (gold), LoadBalancer ports (amber),
  NodePorts on every node (orange), host network (pink), no egress policy (red-orange) and public addresses
  (red, like the planet they reach). A path to something broken is red as well, and blinks. The bar above the
  layers reads from contained to the internet.
- **Layer presets** answer the usual questions: None, **Risks** (only the warm layers; where Atlas starts),
  Openings (every way in or out), Inside (Services to pods, policy, DNS), Platform (control plane, webhooks,
  pod network, DNS, image pulls, Flux, alerts, certificates, cabling) and All. Each group heading turns its
  whole group on or off.
- **X-ray**, at every altitude: while something is selected, whatever it does not touch turns see-through.
  Other boxes become glass shells, their lights and bars dim, and unrelated cables, pods, paths and labels
  fade; the selection's own cables stay solid and show through the glass. On by default, remembered per
  browser (or per the host's `storage`).
- **What is real at each height**: the exposure path runs through the router and the actual switches to the
  node that publishes the port when the layout says so, and from the cluster's edge when it does not. Cables
  on the Floor are the layout's links, pulsing at each link's measured traffic. A shared stretch of cable can be
  selected on its own and lights every path through it.

## Using it

- **Back and forward** (the arrows at the top, Alt+← and Alt+→, Backspace, or the mouse's back button): every
  step remembers the altitude, lens, layers and colors, the selection, the findings panel and the camera. The
  breadcrumb beside the arrows shows where you are; click the altitude to clear the selection and reset the
  view, or a parent (namespace or node) to go to it.
- **Camera tools** (bottom right): zoom in, zoom out, reset, fly to the selection, X-ray, labels, glow and
  shadows.
- **Top bar**: the numbers are shortcuts. Nodes and Pods go to the Floor, CPU and Power color the machines,
  Findings and the health ring open the Health lens, Alerts opens what is worth a look.
- **Mouse**: drag to turn; right or middle drag (or Shift + drag) to pan, along the ground on the Floor and
  Network; wheel in to zoom toward what is under the pointer, wheel out to back straight away from the pivot;
  double-click to fly to something, or to zoom in on that spot. Turning never moves the pivot; after a zoom or
  a pan it settles on whatever is in the middle of the view, and it stays inside the world.
- **Timeline**: the last five minutes of every machine as a heat strip. Drag across it and the whole world
  replays that moment; LEDs, glows, bars, labels and the inspector all read the telemetry at the playhead.
- **Keys**: ↑ ↓ (or PageUp, PageDown, or the altimeter) altitude · 1–9 lenses on Network, CPU / temperature /
  network / power on Hardware and Floor · ⌘K or / search and commands · F fly to the selection · X X-ray ·
  I locate (blinks blue at every altitude) · J K next or previous machine · , . step the replay 5 s · End
  live · Space pause · W findings · L labels · E effects · \ hide the panels · ? help and the shapes key.

