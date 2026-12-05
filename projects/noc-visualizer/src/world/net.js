// world/net.js: what the Network altitude shows, as data and text. Nothing here draws.
//
//   const net = createNet(A, { state, has, edges, pinInfo });
//   net.lensEdges(lens)   → [{ k, ids:[from,…,to], meta }]   paths a lens draws
//   net.describe(id)      → { k, t, made, rows:[[k,v]], cmd }  what any object or path is, and where it was read from
//   net.lensPanel(lens)   → { ctl, fnd }                     the left panel's HTML for a lens: controls and findings
//   net.neighbors(id), net.edgesFor(id), net.colorLegend(mode), net.worth()
// state: { lens, layers, colorBy, dnsEdges }; has(id): is it drawn; edges(): the paths drawn now;
// pinInfo(id): a published-port pin.
import { esc, wb } from '../core/util.js';
import { selMatch, pstr } from '../data/analyze.js';

// Path colors say how much risk a path carries. Contained paths (inside the cluster, the platform, the known
// services it calls out to: Flux sources, alert providers, ACME, image pulls) stay cool or muted, with mint for
// routes through a Gateway and apricot for admission webhooks, which see every request they match. Exposure
// runs warm, from yellow (reachable from outside, private ranges) through amber (LoadBalancer ports), orange
// (NodePorts on every node) and pink (host network, as on host-network pods and pins) to red-orange (no egress
// policy at all) and red (public addresses). A path to something broken is red too, and blinks (BAD).
export const BAD='#ff2d55';
export const EK={
 in:{t:'From outside',c:'#ffe14d'},lb:{t:'LoadBalancer ports',c:'#ffc233'},np:{t:'NodePorts, every node',c:'#ff8a1f'},host:{t:'Host network and hostPorts',c:'#ff6fb5'},
 web:{t:'Routes to Services',c:'#3fe0b0'},back:{t:'Service to its pods',c:'#7d8aa0'},reach:{t:'Allowed by NetworkPolicy',c:'#8f9bff'},dnsq:{t:'DNS lookups',c:'#cfd8e6'},
 open:{t:'No egress policy: anywhere',c:'#ff5a36'},net:{t:'Public addresses, by policy',c:'#ff3b4f'},lan:{t:'Private ranges, by policy',c:'#ffd23f'},pull:{t:'Image pulls',c:'#c79a7a'},
 ctl:{t:'Control plane',c:'#aeb8c7'},mesh:{t:'Pod network between nodes',c:'#6f86a6'},fwd:{t:'DNS forwards',c:'#9fe8ff'},
 src:{t:'Flux sources',c:'#b9a3ff'},alert:{t:'Alert providers',c:'#e39cf0'},acme:{t:'ACME certificate issuers',c:'#8fd0a8'},hook:{t:'Admission webhooks',c:'#e0a060'},
 phys:{t:'Lab cabling',c:'#5b8bd6'}};
export const MAKER={Flux:0x8f9bff,Helm:0x4fd8ff,Kyverno:0xff8a1f,'Jarvis render':0xc98bff,k3s:0xdde5f0,Kubernetes:0x7d8aa0,kubectl:0xff6fb5,Other:0x4b576b};
// Layer presets: the usual questions.
export const PRESET={
 none:{t:'None',d:'No paths: just what runs where',ks:[]},
 risk:{t:'Risks',d:'Only the warm layers: what can reach in from outside, and what can reach the internet or the LAN',ks:['in','lb','np','host','open','net','lan']},
 openings:{t:'Openings',d:'Every way in or out of the cluster, risky or not',ks:['in','lb','np','host','web','open','net','lan','pull','fwd','src','alert','acme']},
 inside:{t:'Inside',d:'Traffic within the cluster: Services to their pods, what policy allows, DNS lookups',ks:['back','reach','dnsq']},
 platform:{t:'Platform',d:'What keeps the cluster running: control plane, webhooks, the pod network, DNS, image pulls, Flux, alerts, certificates, cabling',ks:['ctl','hook','mesh','dnsq','fwd','pull','src','alert','acme','phys']},
 all:{t:'All',d:'Every layer',ks:Object.keys(EK)}};
// the layers Atlas starts with: the Risks preset (what the warm colors mean)
export const START_LAYERS=Object.fromEntries(Object.keys(EK).map(k=>[k,PRESET.risk.ks.includes(k)?1:0]));
export const LENS=[
 {id:'combined',t:'Combined',d:'Everything in one view. Pick the layers, and color by kind, health, policy coverage or who made it.',edges:null},
 {id:'exposure',t:'Exposure',d:'Everything that answers from outside the cluster: on which node, which port, and what is behind it.',edges:['in','lb','np','host','web','back']},
 {id:'reach',t:'Reachability',b:'Reach',d:'Who may reach whom inside the cluster, worked out from every NetworkPolicy. Namespaces with no policy are open.',edges:['reach','dnsq']},
 {id:'egress',t:'Egress',d:'Where traffic can leave the cluster: ranges policies allow, namespaces with no egress policy, image pulls, DNS, and add-ons that fetch or send.',edges:['open','net','lan','pull','fwd','src','alert','acme']},
 {id:'dns',t:'DNS',d:'How names resolve: cluster DNS, the zones it forwards, DNS published on the nodes, and the hostnames routes serve.',edges:['fwd','dnsq']},
 {id:'control',t:'Control plane',b:'Control',d:'The API server, the admission webhooks and APIServices it calls, the kubelets and etcd.',edges:['ctl','hook','mesh']},
 {id:'health',t:'Health',report:1,d:'What is broken or at risk, from status fields and Warning events.',edges:[]},
 {id:'jarvis',t:'Jarvis openings',b:'Jarvis',report:1,d:'Shown because this looks like a Jarvis cluster. What each hosted app asks for, what the env granted, and which object each grant made. Objects are colored by who made them.',edges:['in','lb','web','reach','net','lan','host'],jarvis:1}];

export function createNet(A,{state,has,edges,pinInfo}){
const lensesNow=()=>LENS.filter(l=>!l.jarvis||(A&&A.detect.jarvis));
const edgeKinds=L=>L==='combined'?Object.keys(state.layers).filter(k=>state.layers[k]):LENS.find(x=>x.id===L).edges;
const colorMode=()=>({health:'health',reach:'policy',jarvis:'maker'})[state.lens]||(state.lens==='combined'?state.colorBy:'kind');
const edgeOf=id=>id&&id.startsWith('edge:')?edges().find(f=>'edge:'+f.key===id)||null:null;
const BADK=new Set(['web','back','lb','ctl','hook','fwd','in','host']);
function lensEdges(L){const E=[],ks=edgeKinds(L),on=k=>ks.includes(k),e=(k,ids,meta)=>{if(on(k)&&ids.every(has)){meta=meta||{};if(BADK.has(k)&&A.st[ids[ids.length-1]]==='bad')meta.bad=1;E.push({k,ids,meta})}};
 const lbNodes=new Set();A.nodes.forEach(n=>{if(n.pins.length)lbNodes.add(n)});
 if(on('in'))A.nodes.forEach(n=>{if(n.pins.some(p=>L==='combined'&&!state.layers.np?p.via==='lb':true))e('in',['out:'+n.id,n.id],{t:'Reaches '+n.short+' at '+n.ip})});
 A.svcs.forEach(s=>{if(!has(s.id))return;
  if(s.type==='LoadBalancer')s.lb.forEach(ip=>{const n=A.nodeByIp[ip];if(n)e('lb',[n.id,s.id],{t:n.short+' publishes '+s.ns+'/'+s.name,ports:s.ports.map(p=>p.port+'/'+p.proto).join(', ')});else if(has('addr:'+ip)){e('in',['ext:outside'.replace('ext:outside','addr:'+ip),s.id],{t:ip})}});
  if(s.ports.some(p=>p.nodePort))A.nodes.forEach(n=>e('np',[n.id,s.id],{t:'NodePort on '+n.short+' to '+s.ns+'/'+s.name,ports:s.ports.filter(p=>p.nodePort).map(p=>p.nodePort+'/'+p.proto).join(', ')}));
  if(s.type!=='ClusterIP'||L==='exposure')s.backs.forEach(p=>{if(L==='exposure'&&s.type==='ClusterIP'&&!A.routes.some(r=>r.backs.some(b=>b.ns===s.ns&&b.svc===s.name)))return;e('back',[s.id,p.id],{t:'Endpoint '+p.name})})});
 A.pods.forEach(p=>{if(p.node&&p.hostNet&&has(p.id))e('host',[p.node.id,p.id],{t:p.name+' on the host network'})});
 A.gws.forEach(g=>{const lbs=A.svcs.filter(s=>s.type==='LoadBalancer'&&s.lb.some(ip=>g.addrs.includes(ip)));lbs.forEach(s=>e('web',[s.id,g.id],{t:'Gateway '+g.name+' behind '+s.name}));
  g.routes.forEach(r=>r.backs.forEach(b=>{const v=A.svcBy(b.ns,b.svc);if(v)e('web',[g.id,v.id],{t:(r.hosts[0]||r.name)+' to '+v.name,ports:b.port?String(b.port):''})}))});
 A.ings.forEach(i=>{const lbs=A.svcs.filter(s=>s.type==='LoadBalancer'&&s.lb.some(ip=>i.lb.includes(ip)));i.backs.forEach(b=>{const v=A.svcBy(b.ns,b.svc);if(v)lbs.forEach(s=>e('web',[s.id,v.id],{t:(i.hosts[0]||i.name)+' to '+v.name}))})});
 A.reach.forEach(r=>{if(r.dns&&!(L==='dns'||state.dnsEdges||(L==='combined'&&state.layers.dnsq)))return;e(r.dns?'dnsq':'reach',[r.from.id,r.to.id],{t:r.from.name+' to '+r.to.name+' on '+pstr(r.ports),by:r.by,ports:pstr(r.ports),pods:r.pods})});
 A.egress.forEach(x=>{const to=x.to==='public'?'ext:public':'ext:'+x.to;e(x.kind,[x.ns.id,to],{t:x.ns.name+' to '+(x.to==='public'?'public addresses':x.to),by:x.by,ports:x.kind==='open'?'any port':pstr(x.ports||'any')})});
 if(on('pull'))A.nodes.forEach(n=>{if(n.pods.length)e('pull',[n.id,'ext:public'],{t:n.short+' pulls the images of its '+n.pods.length+' pods'})});
 A.zones.forEach(z=>{const dns=A.svcBy('kube-system','kube-dns');if(!dns)return;z.targets.forEach(t=>{if(t.file)e('fwd',[dns.id,'ext:resolver'],{t:(z.zone==='.'?'Everything else':z.zone)+' to the node\'s resolver'});else if(t.svc)e('fwd',[dns.id,t.svc.id],{t:z.zone+' to '+t.svc.ns+'/'+t.svc.name})})});
 if(on('mesh'))A.nodes.forEach((a,i)=>A.nodes.slice(i+1).forEach(b=>{if(a.flannel&&b.flannel)e('mesh',[a.id,b.id],{t:'flannel '+a.flannel+' between '+a.short+' and '+b.short})}));
 if(on('ctl')||on('hook')){const apiN=A.nodes.filter(n=>n.api);apiN.forEach(n=>{A.apiSvc&&e('ctl',[A.apiSvc.id,n.id],{t:'Service kubernetes to the API server on '+n.short});
  A.hooks.forEach(h=>h.targets.forEach(t=>{const v=A.svcBy(t.ns,t.svc);if(v)e('hook',[n.id,v.id],{t:'The API server calls '+h.name})}));
  A.apis.forEach(a=>{const v=A.svcBy(a.ns,a.svc);if(v){e('ctl',[n.id,v.id],{t:'The API server proxies '+a.name});if(/metrics/.test(a.name))A.nodes.forEach(k=>e('ctl',[v.id,k.id],{t:a.svc+' reads the kubelet on '+k.short}))}})})}
 const srcN=A.fx.filter(f=>/Repository$|^Bucket$/.test(f.kind)).length,prov=A.fx.filter(f=>f.kind==='Provider');
 if(A.fluxSrc&&srcN)e('src',[A.fluxSrc,'ext:public'],{t:'Flux fetches '+srcN+' sources'});
 if(A.fluxNotif&&prov.length)e('alert',[A.fluxNotif,'ext:public'],{t:'Alerts go to '+prov.map(p=>p.name+(p.ptype?' ('+p.ptype+')':'')).join(', ')});
 if(A.cmPod&&A.issuers.some(i=>i.type==='ACME'))e('acme',[A.cmPod,'ext:public'],{t:'cert-manager reaches ACME issuers'});
 if(A.traefikSvc)A.routes.filter(r=>/^IngressRoute/.test(r.kind)).forEach(r=>r.backs.forEach(b=>{const v=A.svcBy(b.ns,b.svc);if(v)e('web',[A.traefikSvc.id,v.id],{t:(r.hosts[0]||r.name)+' to '+v.name})}));
 const M=new Map();E.forEach(f=>{const key=f.k+'|'+f.ids.join('>'),o=M.get(key);if(!o){f.meta.ts=[f.meta.t];M.set(key,f)}else{if(!o.meta.ts.includes(f.meta.t))o.meta.ts.push(f.meta.t);if(f.meta.by)o.meta.by=[...new Set([...(o.meta.by||[]),...f.meta.by])];if(f.meta.bad)o.meta.bad=1}});return[...M.values()]}

function neighbors(id){const fe=edgeOf(id);if(fe)return new Set([id,...fe.ids]);const s=new Set([id]);edges().forEach(f=>{if(f.ids.includes(id))f.ids.forEach(x=>s.add(x))});const r=A.R[id];
 if(r&&r.kind==='Namespace'){(r.items||[]).forEach(i=>s.add(i.id));edges().forEach(f=>{if(f.ids.some(x=>(r.items||[]).some(i=>i.id===x)))f.ids.forEach(x=>s.add(x))})}
 if(r&&r.ns)s.add('ns:'+r.ns);if(r&&r.kind==='Pod'&&r.node)s.add(r.node.id);if(r&&r.kind==='Node')r.pods.forEach(p=>s.add(p.id));return s}
function touchIds(id){const ids=new Set([id]),r=A&&A.R[id];if(r&&r.kind==='Namespace'){(r.items||[]).forEach(i=>ids.add(i.id));(r.pods||[]).forEach(p=>ids.add(p.id));(r.svcs||[]).forEach(v=>ids.add(v.id))}return ids}
function edgesFor(id){if(!id||id.startsWith('edge:'))return[];const ids=touchIds(id);return edges().filter(f=>f.ids.some(x=>ids.has(x)))}
const RF={in:'Node InternalIPs and the ports published on them',lb:'Service status.loadBalancer.ingress, matched to node InternalIPs',np:'Service spec.ports[].nodePort',host:'Pod spec.hostNetwork',web:'Gateway, HTTPRoute, Ingress and IngressRoute backends',back:'EndpointSlices',reach:'NetworkPolicies on both sides, worked out pod by pod',dnsq:'NetworkPolicies that allow port 53 to kube-system',open:'No egress NetworkPolicy selects these pods',net:'NetworkPolicy egress rules',lan:'NetworkPolicy egress ipBlocks',pull:'The images of the pods on each node',fwd:'CoreDNS Corefile and coredns-custom',ctl:'Service default/kubernetes and APIServices',hook:'ValidatingWebhookConfigurations and MutatingWebhookConfigurations',mesh:'flannel node annotations',src:'Flux source objects (URLs are not shown)',alert:'Flux Provider objects',acme:'cert-manager ACME issuers'};
function describeEdge(id){const f=edgeOf(id);if(!f)return{k:'Cable',t:'Not drawn here',rows:[]};const m=f.meta||{},nm=x=>{const d=describe0(x);return(d.k&&d.k!=='Not an object'?d.k.replace(/ ·.*/,'')+' ':'')+d.t},last=f.ids[f.ids.length-1];
 const rows=[['From',nm(f.ids[0])],['To',nm(last)]];if(m.ports)rows.push(['Ports',m.ports]);
 if(m.pods)rows.push(['Pods',m.pods.src+' of '+m.pods.srcT+' in '+A.R[f.ids[0]].name+' may open connections to '+m.pods.dst+' of '+m.pods.dstT+' in '+A.R[last].name]);
 if(m.by&&m.by.length)rows.push([f.k==='reach'||f.k==='dnsq'?'Allowed by':'From policy',m.by.join('\n')]);
 if((m.ts||[]).length>1)rows.push(['Carries',m.ts.join('\n')]);
 if(m.bad)rows.push(['Health','The far end is broken: '+((A.issues.find(i=>i.id===last)||{}).t||'not ready')]);
 rows.push(['Read from',RF[f.k]||'']);
 return{k:'Cable · '+EK[f.k].t,t:m.t||'',made:(m.bad?'Blinking red because the far end is broken. ':'')+LD[f.k]+'.',rows,cmd:f.k==='reach'||f.k==='dnsq'?'kubectl -n '+A.R[last].name+' get networkpolicy':''}}
function describe0(id){const r=A.R[id],R=A.R;if(id.startsWith('edge:'))return describeEdge(id);
 if(id.startsWith('det:')){const d=A.detect[id.slice(4)];if(!d)return{k:'',t:id,rows:[]};return{k:'Detected',t:d.t,made:'Read because these objects are present. Nothing here is assumed.',rows:[['Evidence',d.ev.join('\n')],['What it adds',d.adds]]}}
 if(id.startsWith('flux:')){const ns=id.slice(5),fs=A.fx.filter(f=>(f.ns||'flux-system')===ns),by={};fs.forEach(f=>by[f.kind]=(by[f.kind]||0)+1);const bad=fs.filter(f=>f.ready==='False');
  return{k:'Flux objects',t:'Flux in '+ns,made:'Read from Flux\'s own objects. Source URLs are never shown.',rows:[['Objects',Object.entries(by).map(([a,b])=>b+' '+a).join('\n')],['Not Ready',bad.map(f=>f.kind+' '+f.name+(f.msg?': '+f.msg:'')).join('\n')||'none'],['Alert Providers',fs.filter(f=>f.kind==='Provider').map(f=>f.name+(f.ptype?' ('+f.ptype+')':'')).join('\n')||'none']],cmd:'flux get all -n '+ns}}
 if(id.startsWith('pin:')){const p=pinInfo(id);if(!p)return{k:'',t:id,rows:[]};const n=p.node;
  if(p.sys)return{k:'A port on the node itself',t:n.ip+':'+p.port+'/'+p.proto,made:'Held by '+p.what+', a k3s process on the node, outside any pod and any NetworkPolicy.',rows:[['Node',n.name],['Read from',p.what==='API server'?'EndpointSlice of default/kubernetes':p.what==='kubelet'?'Node status.daemonEndpoints.kubeletEndpoint':/flannel/.test(p.what)?'Node annotations flannel.alpha.coreos.com/*':'Node label node-role.kubernetes.io/etcd']],cmd:'kubectl get node '+n.name+' -o yaml'};
  const v={lb:'a LoadBalancer port, held by a ServiceLB svclb pod',np:'a NodePort: kube-proxy opens it on every node',host:'a host-network pod binding the port itself',hostport:'a pod\'s hostPort'}[p.via];
  return{k:'A published port',t:n.ip+':'+p.port+'/'+p.proto,made:'This is '+v+'.',rows:[['Behind it',p.what],['Node',n.name],['Read from',p.via==='lb'?'Service status.loadBalancer.ingress, matched to the node\'s InternalIP':p.via==='np'?'Service spec.ports[].nodePort':'Pod spec.hostNetwork, spec.containers[].ports']],cmd:p.via==='lb'?'kubectl -n kube-system get pods -o wide -l svccontroller.k3s.cattle.io/svcname='+p.what.split('/')[1]:'kubectl get svc -A -o wide'}}
 if(id.startsWith('svclb:'))return{k:'ServiceLB pods',t:'svclb pods in '+id.slice(6),made:'k3s\'s ServiceLB runs one svclb pod per LoadBalancer Service on each node that publishes it. They hold the LoadBalancer ports as hostPorts, so this page folds them into the node pins.',rows:[['Pods',String((A.nsMap[id.slice(6)]||{}).svclb||0)],['Read from','Pod labels svccontroller.k3s.cattle.io/svcname and svcnamespace']],cmd:'kubectl -n kube-system get pods -l svccontroller.k3s.cattle.io/svcname -o wide'};
 if(id.startsWith('ext:')||id.startsWith('addr:')||id.startsWith('out:')){
  if(id==='ext:public'){const u=A.egress.filter(x=>x.to==='public');return{k:'Not an object',t:'Public addresses',made:'Anything outside the private ranges. Who may send here comes from NetworkPolicies, or from having none.',rows:[['By policy',u.filter(x=>x.kind==='net').map(x=>x.ns.name+' ('+x.by.join(', ')+')').join('\n')||'none'],['No egress policy',u.filter(x=>x.kind==='open').map(x=>x.ns.name).join('\n')||'none'],['Image pulls','every node with pods; the node pulls, not the pod']]}}
  if(id==='ext:resolver'){const z=A.zones.filter(x=>x.targets.some(t=>t.file));return{k:'Not an object',t:'Upstream DNS',made:'CoreDNS forwards these zones to /etc/resolv.conf, which comes from the node. The cluster doesn\'t hold the address.',rows:[['Zones',z.map(x=>x.zone==='.'?'everything else':x.zone).join('\n')],['Read from',z.map(x=>x.src).join('\n')]],cmd:'kubectl -n kube-system get configmap coredns -o yaml'}}
  if(id.startsWith('addr:'))return{k:'An address',t:id.slice(5),made:'A LoadBalancer address that isn\'t any node\'s, so a separate load balancer answers it.',rows:[['Read from','Service status.loadBalancer.ingress']]};
  if(id.startsWith('ext:')&&id!=='ext:outside'){const c=id.slice(4),u=A.egress.filter(x=>x.to===c);return{k:'An ipBlock',t:c,made:'A private range NetworkPolicies name. The cluster knows the range and ports, not what sits there.',rows:[['Named in',u.map(x=>x.by.join(', ')+' on '+pstr(x.ports)).join('\n')]]}}
  return{k:'Not an object',t:'Outside the cluster',made:'Nothing out here is a cluster object. Traffic reaches in only at a published port on a node, or at a LoadBalancer address.',rows:[['Published',A.pub.length+' node ports across '+new Set(A.pub.map(p=>p.node.id)).size+' nodes']]}}
 if(!r)return{k:'',t:id,rows:[]};
 const k=r.kind;
 if(k==='Node'){const ps=r.pods.filter(p=>!p.svclb);return{k:'Node',t:r.name,made:'Read from the Node object.',rows:[['InternalIP',r.ip+(r.ext?'\nExternalIP '+r.ext:'')],['spec.podCIDR',r.podCIDR||'none'],['Ready',r.ready?'True':'False'+(r.netUn?'\nNetworkUnavailable':'')],['Version',r.ver],
  ['k3s labels',Object.keys(r.labels).filter(x=>/node-role\.kubernetes\.io|svccontroller/.test(x)).map(x=>x+'='+r.labels[x]).join('\n')||'none'],['Other labels',Object.keys(r.labels).filter(x=>!/node-role\.kubernetes\.io|svccontroller|^kubernetes\.io|^beta\./.test(x)).map(x=>x+'='+r.labels[x]).join('\n')||'none'],
  ['Taints',r.taints.map(t=>t.key+'='+(t.value||'')+':'+t.effect).join('\n')||'none'],['flannel',r.flannel?r.flannel+', public-ip '+(r.ann['flannel.alpha.coreos.com/public-ip']||''):'no flannel annotations'],
  ['Published here',r.pins.map(p=>p.port+'/'+p.proto+'  '+p.what+' ('+({lb:'LoadBalancer',np:'NodePort',host:'host network',hostport:'hostPort'}[p.via])+')').join('\n')||'nothing'],
  ['On the node itself',(r.sys||[]).map(s=>s.port+'/'+s.proto+'  '+s.what).join('\n')||'unknown'],['Pods',ps.length+' (+'+(r.pods.length-ps.length)+' svclb)']],cmd:'kubectl get node '+r.name+' -o wide --show-labels'}}
 if(k==='Namespace'){const inn=A.reach.filter(x=>x.to===r),out=A.reach.filter(x=>x.from===r),eg=A.egress.filter(x=>x.ns===r);
  return{k:'Namespace',t:r.name,made:r.pols.length?r.pols.length+' NetworkPolicies here.':'No NetworkPolicy here: nothing restricts traffic in or out of its pods.',rows:[['Holds',r.pods.length+' pods, '+r.svcs.length+' Services'+(r.svclb?', '+r.svclb+' svclb pods':'')+(r.routes.length?', '+r.routes.length+' routes':'')],
   ['Ingress',r.ingPols.length?(r.ingCov===1?'restricted for every pod':'restricted for '+Math.round(r.ingCov*100)+'% of pods'):'open'],['Egress',r.egPols.length?(r.egCov===1?'restricted for every pod':'restricted for '+Math.round(r.egCov*100)+'% of pods'):'open'],
   ['Reached from',inn.filter(x=>!x.dns).map(x=>x.from.name+' on '+pstr(x.ports)).join('\n')||(r.ingPols.length?'no other namespace':'any namespace whose own egress allows it')],
   ['Reaches',out.filter(x=>!x.dns).map(x=>x.to.name+' on '+pstr(x.ports)).join('\n')||(r.egPols.length?'no other namespace':'anywhere its targets allow')],
   ['Leaves the cluster',eg.map(x=>(x.to==='public'?'public addresses':x.to)+(x.kind==='open'?', no egress policy':' on '+pstr(x.ports||'any'))).join('\n')||'nowhere'],['Policies',r.pols.map(p=>p.name).join('\n')||'none']],cmd:'kubectl -n '+r.name+' get networkpolicy,service,pods -o wide'}}
 if(k==='Pod'){return{k:'Pod',t:r.ns+'/'+r.name,made:r.owner?'Owned by '+r.owner.kind+' '+r.owner.name+'.':'No owner.',rows:[['Node',r.nodeName||'not scheduled'],['Pod IP',r.ip+(r.hostNet?' (the node\'s own: hostNetwork)':'')],['Ready',(r.ready?'yes':'no')+(r.restarts?', '+r.restarts+' restarts':'')],
  ['Ports',r.ports.map(p=>p.port+'/'+p.proto+(p.name?' '+p.name:'')+(p.hostPort?' hostPort '+p.hostPort:'')).join('\n')||'none declared'],['Behind',(r.svcs||[]).map(s=>s.name).join(', ')||'no Service'],
  ['Network rules',r.hostNet?'none apply: host network':A.nsMap[r.ns].pols.filter(p=>selMatch(p.sel,r.labels)).map(p=>p.name).join(', ')||'no policy selects it'],['Images',r.images.join('\n')]],cmd:'kubectl -n '+r.ns+' get pod '+r.name+' -o wide'}}
 if(k==='Service'){const rd=r.eps.filter(e=>e.ready).length;return{k:'Service · '+r.type,t:r.ns+'/'+r.name,made:r.sel?'Selects pods by '+Object.entries(r.sel).map(([a,b])=>a+'='+b).join(', ')+'.':'No selector: its endpoints are set by hand or by a controller.',rows:[
  ['ClusterIP',r.cip],['Ports',r.ports.map(p=>p.port+'/'+p.proto+' to '+p.target+(p.nodePort?', NodePort '+p.nodePort:'')).join('\n')],['Endpoints',rd+' ready of '+r.eps.length+(r.eps.some(e=>e.guess)?' (by selector: no EndpointSlice read)':'')+'\n'+r.eps.slice(0,8).map(e=>e.ip+(e.ready?'':' not ready')).join('\n')],
  ...(r.type==='LoadBalancer'?[['status.loadBalancer',r.lb.join(', ')||'pending'],['allocateLoadBalancerNodePorts',r.alloc===false?'false':'true (default): also open on every node']]:[]),
  ['Annotations',Object.keys(r.ann||{}).map(x=>x+': '+r.ann[x]).join('\n')||'none']],cmd:'kubectl -n '+r.ns+' get service '+r.name+' -o yaml'}}
 if(k==='NetworkPolicy'){const rs=(rules,w)=>rules.map(x=>(x.peers.length?x.peers.map(p=>p.ip?'ipBlock '+p.ip.cidr+(p.ip.except?' except '+p.ip.except.length+' ranges':''):(p.ns!==undefined?'namespaces '+(Object.keys(p.ns.matchLabels||{}).length?Object.values(p.ns.matchLabels).join(','):'all'):'this namespace')+(p.pod!==undefined?', pods '+(Object.keys(p.pod.matchLabels||{}).length?Object.entries(p.pod.matchLabels).map(([a,b])=>a+'='+b).join(','):'all'):'')).join('; '):w)+' on '+pstr(x.ports)).join('\n');
  return{k:'NetworkPolicy',t:r.ns+'/'+r.name,made:'Selects '+(Object.keys(r.sel.matchLabels||{}).length||((r.sel.matchExpressions||[]).length)?'pods '+Object.entries(r.sel.matchLabels||{}).map(([a,b])=>a+'='+b).join(','):'every pod in '+r.ns)+'.',rows:[['policyTypes',r.types.join(', ')],['Ingress from',rs(r.ing,'anywhere')||(r.types.includes('Ingress')?'nothing: deny':'not restricted')],['Egress to',rs(r.eg,'anywhere')||(r.types.includes('Egress')?'nothing: deny':'not restricted')]],cmd:'kubectl -n '+r.ns+' get networkpolicy '+r.name+' -o yaml'}}
 if(k==='Gateway')return{k:'Gateway',t:r.ns+'/'+r.name,made:'Gateway API, class '+r.cls+'.',rows:[['Listeners',r.listeners.map(l=>l.name+': '+l.proto+' '+l.port+(l.host?' '+l.host:'')+(l.certs.length?' ('+l.certs.join(', ')+')':'')+', routes from '+l.from).join('\n')],['status.addresses',r.addrs.join(', ')||'none'],['Routes',r.routes.map(x=>(x.hosts.join(', ')||x.name)+(x.redirect?' (redirect)':'')).join('\n')||'none']],cmd:'kubectl -n '+r.ns+' get gateway '+r.name+' -o yaml'};
 if(/Route$/.test(k)||k==='Ingress')return{k,t:r.ns+'/'+r.name,made:k==='Ingress'?'Ingress'+(r.cls?', class '+r.cls:'')+'.':'Gateway API route.',rows:[['Hostnames',r.hosts.join('\n')||'any'],['Backends',r.backs.map(b=>b.ns+'/'+b.svc+':'+(b.port||'')).join('\n')||(r.redirect?'none: a redirect':'none')],...(k==='Ingress'?[]:[['Parents',r.parents.map(p=>p.ns+'/'+p.name+(p.section?' ('+p.section+')':'')).join('\n')],['Accepted, ResolvedRefs',(r.accepted?'True':'False')+', '+(r.resolved?'True':'False')]])],cmd:'kubectl -n '+r.ns+' get '+k.toLowerCase()+' '+r.name+' -o yaml'};
 if(/Webhook/.test(k))return{k,t:r.name,made:'The API server calls it for the objects it covers.',rows:[['Calls',r.targets.map(t=>t.ns+'/'+t.svc+':'+t.port).join('\n')+(r.urls?'\n'+r.urls+' by URL':'')],['failurePolicy',r.fail?'Fail: if it can\'t answer, the API server refuses':'Ignore']],cmd:'kubectl get '+k.toLowerCase()+' '+r.name+' -o yaml'};
 if(k==='APIService')return{k,t:r.name,made:'An aggregated API the API server proxies to a Service.',rows:[['Service',r.ns+'/'+r.svc+':'+r.port],['Available',r.ok?'True':'False']],cmd:'kubectl get apiservice '+r.name};
 if(k==='Certificate'){const iss=A.issuers.find(i=>r.issuer===i.kind+' '+i.name),ls=A.gws.flatMap(g=>g.listeners.filter(l=>(l.certObjs||[]).includes(r)).map(l=>g.ns+'/'+g.name+', listener '+l.name));
  return{k:'Certificate',t:r.ns+'/'+r.name,made:'cert-manager keeps it in Secret '+(r.secret||'?')+'. Only the Certificate is read, never the Secret.',rows:[['DNS names',r.dns.join('\n')||'none'],['Issuer',r.issuer+(iss?' ('+iss.type+')':'')],['Ready',r.ready||'unknown'],['Expires',r.notAfter?r.notAfter.slice(0,10)+(r.days!==null?' ('+(r.days<0?'expired':r.days+' days left')+')':''):'not read'],['Used by',ls.join('\n')||'no Gateway listener read']],cmd:'kubectl -n '+r.ns+' get certificate '+r.name+' -o wide'}}
 if(k==='App'){const nm=i=>{const o=A.R[i];return o?o.kind+' '+o.name:i};
  return{k:'Jarvis App',t:r.ns+'/'+r.name,made:'Read from the App object. Grants come from the jarvis.io/grant annotation on each object render made, and from the namespace\'s hosting.jarvis.io annotations.',rows:[['Asks for',r.asks.map(q=>q.t).join('\n')||'nothing'],
   ['Granted',r.grants.map(g=>g.line+'\n  by '+g.objs.map(nm).join(', ')+(g.ask?'':'\n  matches no ask')).join('\n')||'nothing'],['Findings',r.find.map(f=>f.t).join('\n')||'none: every grant matches an ask']],cmd:'kubectl -n '+r.ns+' get apps.hosting.jarvis.io '+r.name+' -o yaml'}}
 return{k,t:id,rows:[]}}
function describe(id){const d=describe0(id),r=A.R[id];if(!r||!d.rows)return d;
 {const es=edgesFor(id);if(es.length){const c={};es.forEach(f=>c[EK[f.k].t]=(c[EK[f.k].t]||0)+1);d.rows.push(['Paths',es.length+(r.kind==='Namespace'?', counting everything on the deck':'')+'\n'+Object.entries(c).map(([k,n])=>n+' '+k).join('\n')])}}
 if(r.kind==='Namespace'&&r.layer)d.rows.unshift(['Jarvis layer',r.layer==='app'?'a hosted app'+(r.labels['hosting.jarvis.io/app']?' ('+r.labels['hosting.jarvis.io/app']+')':''):'core, '+r.layer]);
 if(r.kind==='Namespace'&&(r.apps||[]).length)d.rows.push(['Jarvis App',r.apps.map(a=>a.name).join(', ')]);
 if(r.kind==='Namespace'&&(r.certs||[]).length)d.rows.push(['Certificates',r.certs.map(c=>c.name+(c.days!==null?', '+(c.days<0?'expired':c.days+' days left'):'')).join('\n')]);
 if(r.kind==='Gateway'){const cs=r.listeners.flatMap(l=>(l.certObjs||[]).map(c=>l.name+': '+c.ns+'/'+c.name+(c.days!==null?', '+(c.days<0?'expired':c.days+' days left'):'')));if(cs.length)d.rows.push(['Certificates',cs.join('\n')])}
 if(r.maker&&!d.rows.some(x=>x[0]==='Made by'))d.rows.push(['Made by',r.maker.who+': '+r.maker.how+(r.maker.via?'\n'+r.maker.via:'')]);
 return d}

const LD={in:'Outside to each node that publishes a port',lb:'Node to the LoadBalancer Service it publishes',np:'Every node to every NodePort, and their pins',host:'Pods on the node\'s own network',
 web:'Gateways, Ingresses and routes to their Services',back:'Services to their pods',reach:'Namespace pairs a policy allows',dnsq:'Each namespace\'s allowed path to cluster DNS',
 open:'Namespaces with no egress policy',net:'Egress rules to public addresses',lan:'Egress rules to private ranges',pull:'Nodes pulling their pods\' images',fwd:'Zones CoreDNS forwards',
 src:'source-controller fetching Git, OCI and Helm sources',alert:'notification-controller sending alerts',acme:'cert-manager reaching an ACME server',
phys:'The Ethernet between the machines and switches, from the lab layout',
 ctl:'API server, APIServices, and each node\'s own ports',hook:'The API server calling admission webhooks, which see every request they match',mesh:'flannel between nodes'};
const hx=c=>'#'+c.toString(16).padStart(6,'0');
function colorLegend(m){
 if(m==='health')return'<div class="legend"><span><i style="background:#3ddc84"></i>fine</span><span><i style="background:#ffc233"></i>at risk</span><span><i style="background:#ff4d5e"></i>broken</span></div>';
 if(m==='policy')return'<div class="legend"><span><i style="background:#3ddc84"></i>restricted both ways</span><span><i style="background:#ffc233"></i>partly</span><span><i style="background:#ff4d5e"></i>no policy</span></div><p class="note">The small tokens along each namespace\'s front edge are its NetworkPolicies: blue covers ingress, orange is egress only.</p>';
 if(m==='maker'){const c={};Object.values(A.R).forEach(r=>{if(r.maker&&has(r.id)&&/^(pod|svc|rt|ir|gw|cert|app|ing|ns):/.test(r.id))c[r.maker.who]=(c[r.maker.who]||0)+1});
  return'<div class="legend">'+Object.keys(MAKER).filter(k=>c[k]).map(k=>'<span><i style="background:'+hx(MAKER[k])+'"></i>'+esc(k)+' '+c[k]+'</span>').join('')+'</div><p class="note">Read in this order: Jarvis\'s grant annotation, Kyverno\'s labels, Flux\'s and Helm\'s labels, k3s\'s markers, then managedFields (the last writer), then the owner.</p>'}
 if(m==='kind')return'<div class="legend"><span><i style="background:#ffc233"></i>LoadBalancer</span><span><i style="background:#ff8a1f"></i>NodePort</span><span><i style="background:#5c8dff"></i>ClusterIP</span><span><i style="background:#dde5f0"></i>pod</span><span><i style="background:#ff6fb5"></i>host network</span><span><i style="background:#3fe0b0"></i>Gateway, route</span><span><i style="background:#c98bff"></i>Jarvis app</span><span><i style="background:#ff4d5e"></i>path to something broken</span></div>';
 return''}
function worth(){const np=A.pub.filter(p=>p.via==='np'),openNs=A.nsList.filter(n=>n.pods.some(p=>!p.hostNet)&&!n.ingPols.length&&!n.egPols.length),jf=A.japps.flatMap(a=>a.find.filter(f=>f.sev!=='info'));
 return'<h3>Worth a look</h3>'+(np.length?row('lens:exposure','NodePorts open on every node',[...new Set(np.map(p=>p.what))].join(', ')+': LoadBalancers that keep NodePorts answer on all '+A.nodes.length+' nodes, not only where ServiceLB publishes','Exposure','warn'):'')+
  (openNs.length?row('lens:reach',openNs.length+' namespaces with no NetworkPolicy',openNs.map(n=>n.name).join(', '),'Reachability','warn'):'')+
  (A.issues.length?row('lens:health',A.issues.length+' health findings',A.issues.slice(0,2).map(i=>i.t).join('; '),'Health',A.issues[0].sev):row('lens:health','Nothing broken','','Health','ok'))+
  row('lens:egress',A.egress.filter(e=>e.kind==='open').length+' namespaces may send anywhere','No egress policy, or one that allows all','Egress','info')+
  (A.detect.jarvis?row('lens:jarvis',jf.length?jf.length+' Jarvis findings':'Every Jarvis grant matches an ask',jf.length?jf.slice(0,2).map(f=>f.t).join('; '):A.japps.length+' hosted apps read','Jarvis',jf.length?(jf.some(f=>f.sev==='bad')?'bad':'warn'):'ok'):'')}
const row=(id,t,sub,m,sev)=>'<button class="row" type="button" data-go="'+esc(id)+'">'+(sev?'<span class="sev '+sev+'"></span>':'')+'<span class="t">'+esc(t)+(sub?'<small>'+esc(sub)+'</small>':'')+'</span>'+(m?'<span class="m">'+esc(m)+'</span>':'')+'</button>';
const legend=L=>'<div class="legend">'+edgeKinds(L).map(k=>'<span><i style="background:'+EK[k].c+'"></i>'+EK[k].t+'</span>').join('')+'</div>';
const MK='<!--findings-->';
function lensPanel(L=state.lens){const ln=LENS.find(x=>x.id===L);let h='<h2>'+ln.t+'</h2><p>'+ln.d+'</p>'+(L!=='combined'&&ln.edges.length?legend(L):'');if(!['combined','jarvis','reach'].includes(L))h+=MK;
 if(L==='combined'){const y=state.layers,sv={...y};Object.keys(y).forEach(k=>y[k]=1);const allE=lensEdges('combined');Object.assign(y,sv);const cnt=k=>allE.filter(e=>e.k===k).length;
  const has=k=>k==='src'||k==='alert'?!!A.detect.flux:k==='acme'?A.issuers.some(i=>i.type==='ACME'):k==='hook'?A.hooks.length>0:k==='phys'?state.physCount>0:true;
  const GR=[['Into the cluster',['in','lb','np','host','web','back']],['Inside',['reach','dnsq']],['Out of the cluster',['open','net','lan','pull','fwd','src','alert','acme']],['Platform',['ctl','hook','mesh','phys']]];
  const cnt2=k=>k==='phys'?state.physCount:cnt(k),on2=k=>!!y[k];
  const sw=k=>{const n=cnt2(k);return'<label class="sw" style="--c:'+EK[k].c+'"><input type="checkbox" id="ly-'+k+'"'+(on2(k)?' checked':'')+'><span class="knob"></span><span>'+EK[k].t+'<small>'+LD[k]+'. '+(n?n+(n===1?' path':' paths'):'None here')+'</small></span></label>'};
  const same=P=>Object.keys(y).every(k=>!!y[k]===P.includes(k));
  h+='<h3>Layers</h3><div class="riskbar" aria-label="Path colors show risk: cool colors are contained, yellow to orange are exposed, red reaches the public internet"><span>Contained</span><span>Exposed</span><span>Internet</span></div><div class="seg presets" role="group" aria-label="Layer presets">'+Object.keys(PRESET).map(p=>'<button type="button" data-preset="'+p+'" aria-pressed="'+same(PRESET[p].ks)+'" title="'+esc(PRESET[p].d)+'">'+PRESET[p].t+'</button>').join('')+'</div>'+
   GR.map(([g,ks])=>{const v=ks.filter(has),all=v.every(k=>y[k]);return v.length?'<button type="button" class="lgrp" data-group="'+v.join(',')+'" aria-pressed="'+all+'" title="Turn every layer in '+esc(g.toLowerCase())+' '+(all?'off':'on')+'">'+g+'<span>'+(all?'none':'all')+'</span></button>'+v.map(sw).join(''):''}).join('');
  h+='<h3>Color by</h3><div class="seg" role="group" aria-label="Color by">'+[['kind','Kind'],['health','Health'],['policy','Policy coverage'],['maker','Who made it']].map(([v,t])=>'<button type="button" data-color="'+v+'" aria-pressed="'+(state.colorBy===v)+'">'+t+'</button>').join('')+'</div>'+colorLegend(state.colorBy);
  h+=MK+worth()}
 if(L==='jarvis'){const fs=A.japps.flatMap(a=>a.find.map(f=>({a,f})));h+=colorLegend('maker')+MK;
  h+='<h3>Hosted apps ('+A.japps.length+')</h3>'+(A.japps.map(a=>{const n=a.find.filter(f=>f.sev!=='info').length;const pl=(x,w)=>x+' '+w+(x===1?'':'s');return row(a.id,a.name,pl(a.asks.length,'ask')+', '+pl(a.grants.length,'grant')+'; '+(n?pl(n,'finding'):a.grants.length?'every grant matches an ask':'nothing granted'),a.ns,a.sev)}).join('')||'<p class="note">No App objects were read, so Jarvis was found from labels only. Add apps.hosting.jarvis.io to the dump.</p>');
  if(fs.length)h+='<h3>Findings ('+fs.length+')</h3>'+fs.map(x=>row(x.a.id,x.f.t,x.a.name,'',x.f.sev)).join('');
  const core=A.nsList.filter(n=>n.layer==='platform'||n.layer==='feature');
  if(core.length)h+='<h3>Core namespaces ('+core.length+')</h3>'+core.map(n=>row(n.id,n.name,n.layer+'; '+(n.pols.length?n.pols.length+' NetworkPolicies':'no NetworkPolicy'))).join('');
  const jn=A.nodes.filter(n=>n.jroles.length);if(jn.length)h+='<h3>Node roles</h3>'+jn.map(n=>row(n.id,n.short,n.jroles.join(', '))).join('');
  h+='<p class="note">Every grant should match an ask in the app\'s file. A grant with no ask, or a risky ask with no grant, is a finding.</p>'}
 if(L==='exposure'){const g={};A.pub.forEach(p=>{const k=p.via+'|'+p.what+'|'+p.port+'|'+p.proto;(g[k]=g[k]||{p,n:[]}).n.push(p.node.short)});
  const lab={lb:'LoadBalancer',np:'NodePort',host:'host network',hostport:'hostPort'};
  ['lb','np','host','hostport'].forEach(v=>{const rs=Object.values(g).filter(x=>x.p.via===v).sort((a,b)=>a.p.port-b.p.port);if(!rs.length)return;
   h+='<h3>'+({lb:'LoadBalancer ports',np:'NodePorts',host:'Host-network pods',hostport:'hostPorts'}[v])+'</h3>'+rs.map(x=>{const r=A.R[x.p.whatId],bk=r&&r.kind==='Service'?r.eps.filter(e=>e.ready).length+'/'+r.eps.length+' ready':'';
    return row(x.p.whatId,x.p.port+'/'+x.p.proto+'  '+x.p.what,lab[v]+' on '+x.n.join(', ')+(bk?'; '+bk:''),'',v==='np'?'warn':'')}).join('')});
  if(A.gws.length)h+='<h3>Hostnames through Gateways</h3>'+A.gws.flatMap(gw=>gw.routes.map(r=>row(r.id,r.hosts.join(', ')||r.name+(r.redirect?' (redirect)':''),'Gateway '+gw.name+(r.backs.length?' to '+r.backs.map(b=>b.svc+':'+b.port).join(', '):''),'',A.st[r.id]==='bad'?'bad':''))).join('');
  if(A.ings.length)h+='<h3>Ingresses</h3>'+A.ings.map(i=>row(i.id,i.hosts.join(', ')||i.name,i.backs.map(b=>b.svc).join(', '))).join('');
  const irs=A.routes.filter(r=>/^IngressRoute/.test(r.kind));if(irs.length)h+='<h3>Traefik IngressRoutes</h3>'+irs.map(r=>row(r.id,r.hosts.join(', ')||r.name,(r.entry.length?'entry points '+r.entry.join(', ')+'; ':'')+(r.backs.length?'to '+r.backs.map(b=>b.svc+(b.port?':'+b.port:'')).join(', '):'no Service backend'),'',A.st[r.id]==='bad'?'bad':'')).join('')}
 if(L==='reach'){const live=A.nsList.filter(n=>n.pods.some(p=>!p.hostNet)),open=live.filter(n=>!n.ingPols.length&&!n.egPols.length),part=live.filter(n=>!open.includes(n)&&!(n.ingPols.length&&n.egPols.length&&n.ingCov===1&&n.egCov===1));
  h+='<div class="legend"><span><i style="background:#3ddc84"></i>restricted both ways</span><span><i style="background:#ffc233"></i>partly</span><span><i style="background:#ff4d5e"></i>no policy</span></div>';
  h+='<label class="sw"><input type="checkbox" id="dnsE"'+(state.dnsEdges?' checked':'')+'><span class="knob"></span><span>Show DNS lookups<small>Every namespace\'s path to cluster DNS</small></span></label>';
  h+=MK;h+='<h3>Open: no NetworkPolicy ('+open.length+')</h3>'+(open.map(n=>row(n.id,n.name,'Any pod may reach it, and it may reach anything, unless the other side says no','','warn')).join('')||'<p class="note">None.</p>');
  if(part.length)h+='<h3>Partly restricted ('+part.length+')</h3>'+part.map(n=>row(n.id,n.name,'Ingress '+(n.ingPols.length?Math.round(n.ingCov*100)+'%':'open')+', egress '+(n.egPols.length?Math.round(n.egCov*100)+'%':'open')+' of pods covered','','info')).join('');
  h+='<h3>Paths policies allow ('+A.reach.filter(r=>!r.dns).length+')</h3>'+A.reach.filter(r=>!r.dns).map(r=>row('edge:reach|'+r.from.id+'>'+r.to.id,r.from.name+' to '+r.to.name,'on '+pstr(r.ports)+'; '+r.pods.src+' of '+r.pods.srcT+' pods to '+r.pods.dst+' of '+r.pods.dstT+(r.by.length?'; '+r.by.join(', '):''),'',r.pods.src<r.pods.srcT||r.pods.dst<r.pods.dstT?'info':'')).join('');
  h+='<p class="note">Worked out pod by pod: for each pair of namespaces, which pods\' policies let a connection out and which let it in, with named ports matched to the pods\' own ports and port ranges kept. A blue dot means only some pods on one side are covered. '+A.openPairs+' more pairs are open on both sides and not drawn. Not modeled: host-network pods, which no policy covers; ipBlock rules that happen to match pod addresses; and anything a CNI adds beyond the NetworkPolicy standard.</p>'}
 if(L==='egress'){const by=k=>A.egress.filter(e=>e.kind===k);
  h+='<h3>No egress policy: anywhere</h3>'+(by('open').map(e=>row(e.ns.id,e.ns.name,'Its pods may send to any address','','warn')).join('')||'<p class="note">None.</p>');
  h+='<h3>Public addresses, by policy</h3>'+(by('net').map(e=>row(e.ns.id,e.ns.name,e.by.join(', ')+' on '+pstr(e.ports||'any')+(e.except?', except '+e.except.length+' private ranges':''))).join('')||'<p class="note">None.</p>');
  h+='<h3>Private ranges, by policy</h3>'+(by('lan').map(e=>row('ext:'+e.to,e.ns.name+' to '+e.to,e.by.join(', ')+' on '+pstr(e.ports||'any'))).join('')||'<p class="note">None.</p>');
  h+='<h3>From the nodes</h3>'+row('ext:public','Image pulls',A.nodes.filter(n=>n.pods.length).length+' nodes pull '+new Set(A.pods.flatMap(p=>p.images)).size+' distinct images; no NetworkPolicy covers them')+A.zones.filter(z=>z.targets.some(t=>t.file)).map(z=>row('ext:resolver','DNS: '+(z.zone==='.'?'everything else':z.zone),'CoreDNS forwards to the node\'s /etc/resolv.conf')).join('');
  const srcs=A.fx.filter(f=>/Repository$|^Bucket$/.test(f.kind)),prov=A.fx.filter(f=>f.kind==='Provider'),acme=A.issuers.filter(i=>i.type==='ACME'),bk={};srcs.forEach(f=>bk[f.kind]=(bk[f.kind]||0)+1);
  if((srcs.length&&A.fluxSrc)||(prov.length&&A.fluxNotif)||(acme.length&&A.cmPod))h+='<h3>From add-ons</h3>'+(srcs.length&&A.fluxSrc?row(A.fluxSrc,'Flux sources',Object.entries(bk).map(([k,n])=>n+' '+k).join(', ')+', fetched by source-controller. URLs are not shown.'):'')+
   (prov.length&&A.fluxNotif?row(A.fluxNotif,'Flux alerts',prov.map(p=>p.name+(p.ptype?' ('+p.ptype+')':'')).join(', ')+', sent by notification-controller'):'')+(acme.length&&A.cmPod?row(A.cmPod,'ACME issuers',acme.map(i=>i.kind+' '+i.name).join(', ')+', reached by cert-manager'):'')}
 if(L==='control'){h+='<h3>API server</h3>'+A.nodes.filter(n=>n.api).map(n=>row(n.id,n.short+' '+n.ip+':'+n.api,'Endpoint of Service default/kubernetes'+(A.apiSvc?' ('+A.apiSvc.cip+':443)':''))).join('');
  h+='<h3>Admission webhooks</h3>'+(A.hooks.map(x=>row(x.id,x.name,x.kind.replace('WebhookConfiguration','')+' to '+x.targets.map(t=>t.ns+'/'+t.svc).join(', ')+(x.fail?'; failurePolicy Fail':''),'',A.st[x.id])).join('')||'<p class="note">None.</p>');
  h+='<h3>APIServices</h3>'+(A.apis.map(x=>row(x.id,x.name,x.ns+'/'+x.svc,'',A.st[x.id])).join('')||'<p class="note">None.</p>');
  h+='<h3>On every node</h3>'+A.nodes.map(n=>row(n.id,n.short,(n.sys||[]).map(s=>s.port+'/'+s.proto+' '+s.what).join(', '))).join('')}
 if(L==='dns'){h+='<h3>Zones cluster DNS forwards</h3>'+(A.zones.map(z=>row(z.targets[0]&&z.targets[0].svc?z.targets[0].svc.id:'ext:resolver',z.zone==='.'?'Everything else':z.zone,z.targets.map(t=>t.file?'the node\'s '+t.file:t.svc?t.svc.ns+'/'+t.svc.name+' ('+t.svc.cip+')':t.ip).join(', ')+'; '+z.src)).join('')||'<p class="note">No CoreDNS ConfigMap read.</p>');
  const d53=A.pub.filter(p=>p.port===53);h+='<h3>DNS published on the nodes</h3>'+(d53.map(p=>row(p.whatId,p.node.ip+':53/'+p.proto,p.what)).join('')||'<p class="note">None on port 53.</p>');
  const hs=[...A.gws.flatMap(g=>g.listeners.filter(l=>l.host).map(l=>({id:g.id,h:l.host,s:'Gateway '+g.name+' listener '+l.name}))),...A.routes.flatMap(r=>r.hosts.map(x=>({id:r.id,h:x,s:r.kind+' '+r.ns+'/'+r.name}))),...A.ings.flatMap(i=>i.hosts.map(x=>({id:i.id,h:x,s:'Ingress '+i.ns+'/'+i.name})))];
  h+='<h3>Hostnames routes serve ('+hs.length+')</h3>'+hs.map(x=>row(x.id,x.h,x.s)).join('');
  if(A.kgSvc)h+='<h3>Names k8s_gateway answers ('+A.kgNames.length+')</h3><p class="note">Worked out the way k8s_gateway does: route and Ingress hostnames'+(A.kgZones.length?' in the zones cluster DNS forwards to it ('+A.kgZones.join(', ')+')':'')+', and each LoadBalancer Service as name.namespace.zone. Served by '+A.kgSvc.ns+'/'+A.kgSvc.name+'.</p>'+A.kgNames.map(x=>row(x.id,x.h,(x.ips.join(', ')||'no address yet')+'; '+x.src)).join('');
  else h+='<p class="note">No DNS add-on was found that answers for these names.</p>'}
 if(L==='health')h+=A.issues.length?'<h3>'+A.issues.length+(A.issues.length===1?' finding':' findings')+'</h3>'+A.issues.map(i=>row(i.id,i.t,'','',i.sev)).join(''):'<p>Nothing broken in what was read.</p>';
 if(L==='health'&&A.certs.length)h+='<h3>Certificates ('+A.certs.length+')</h3>'+A.certs.map(c=>row(c.id,c.ns+'/'+c.name,c.dns.slice(0,3).join(', ')+(c.dns.length>3?' and '+(c.dns.length-3)+' more':''),c.days!==null?(c.days<0?'expired':c.days+' days'):'',A.st[c.id])).join('');
 if(L==='health'&&A.fx.length){const nss=[...new Set(A.fx.map(f=>f.ns||'flux-system'))];h+='<h3>Flux</h3>'+nss.map(ns=>{const fs=A.fx.filter(f=>(f.ns||'flux-system')===ns),nb=fs.filter(f=>f.ready==='False').length;return row('flux:'+ns,'Flux objects in '+ns,fs.length+(fs.length===1?' object; ':' objects; ')+(nb?nb+' not Ready':'all Ready'),'',A.st['flux:'+ns])}).join('')}
 const mi=h.indexOf(MK),ctl=mi<0?h:h.slice(0,mi),fnd=mi<0?'':h.slice(mi+MK.length);
 return{ctl,fnd}}
return{lensesNow,edgeKinds,colorMode,lensEdges,neighbors,touchIds,edgesFor,describe,describe0,lensPanel,colorLegend,worth,row,PRESET,LD,RF,BADK,edgeOf}}
