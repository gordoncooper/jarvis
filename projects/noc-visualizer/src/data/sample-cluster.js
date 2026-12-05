// data/sample-cluster.js: example cluster objects, written the way kubectl returns them.
//
// The same seven-node home lab the lab layout describes (node-1 … node-7, 192.168.50.21–27, eGPU
// on node-1), running Jarvis core and hosted apps. Addresses, placement, NodePorts, the problems
// Health shows and the jarvis.io/grant annotations are examples.
export function sampleCluster(){
 const I=[],Z='lab.home.arpa',AZ='apps.'+Z,LAN=['192.168.50.0/24','192.168.60.0/24'];
 const ND=[['node-1','192.168.50.21',['control_plane','edge','gpu'],1,1,0],['node-2','192.168.50.22',['edge','workers'],0,1,0],['node-3','192.168.50.23',['workers'],0,0,0],['node-4','192.168.50.24',['workers'],0,0,0],['node-5','192.168.50.25',['workers'],0,0,0],['node-6','192.168.50.26',['workers'],0,0,0],['node-7','192.168.50.27',['backup'],0,0,1]];
 const H=n=>n,NIP={},NPC={},NX={};
 ND.forEach(([n,ip,roles,cp,lb,taint],i)=>{const labels={'kubernetes.io/hostname':H(n),'kubernetes.io/os':'linux','kubernetes.io/arch':'amd64'};
  roles.forEach(r=>labels['node-role.jarvis.io/'+r]='true');
  if(cp)Object.assign(labels,{'node-role.kubernetes.io/control-plane':'true','node-role.kubernetes.io/etcd':'true','node-role.kubernetes.io/master':'true'});
  if(lb)labels['svccontroller.k3s.cattle.io/enablelb']='true';
  NIP[n]=ip;NPC[n]='10.52.'+i+'.';NX[n]=4;
  I.push({apiVersion:'v1',kind:'Node',metadata:{name:H(n),labels,annotations:{'flannel.alpha.coreos.com/backend-type':'vxlan','flannel.alpha.coreos.com/public-ip':ip,'flannel.alpha.coreos.com/backend-data':'{"VNI":1,"VtepMAC":"6e:2f:4a:1'+i+':c3:0'+i+'"}'}},
   spec:{podCIDR:'10.52.'+i+'.0/24',taints:taint?[{key:'node-role.jarvis.io/dedicated',value:'true',effect:'NoSchedule'}]:undefined},
   status:{addresses:[{type:'InternalIP',address:ip},{type:'Hostname',address:H(n)}],daemonEndpoints:{kubeletEndpoint:{Port:10250}},conditions:[{type:'NetworkUnavailable',status:'False'},{type:'Ready',status:'True'}],nodeInfo:{kubeletVersion:'v1.34.2+k3s1'}}})});
 const APP=[
  {id:'chat',node:'node-3',web:[['chat',8080,'']],ports:[],lan:[],pa:[['llm','ollama','api'],['vectors','qdrant','http']],pl:[],net:1,bk:1},
  {id:'ollama',node:'node-1',web:[],ports:[['api','ollama',11434,11434,'TCP']],lan:[],pa:[],pl:[],net:1,bk:0},
  {id:'code-factory',deploy:1,node:'node-4',web:[['code-factory',3000,'']],ports:[],lan:[],pa:[['git','gitea','ssh'],['llm','ollama','api'],['database','postgres','sql']],pl:[],net:1,bk:1},
  {id:'gitea',deploy:1,node:'node-4',web:[['gitea-http',3000,'']],ports:[['ssh','gitea-ssh',22,22,'TCP']],lan:[['ssh',2222]],pa:[['database','postgres','sql']],pl:[],net:1,bk:1},
  {id:'qdrant',node:'node-5',web:[],ports:[['http','qdrant',6333,6333,'TCP']],lan:[],pa:[],pl:[],bk:1},
  {id:'postgres',node:'node-6',web:[],ports:[['sql','postgres',5432,5432,'TCP']],lan:[],pa:[],pl:[],bk:1},
  {id:'photos',node:'node-1',web:[['photos',80,''],['photos-share',3000,'share']],ports:[],lan:[],pa:[['database','postgres','sql']],pl:[],net:1,bk:1,ready:false},
  {id:'home-assistant',node:'node-5',web:[['home-assistant',8123,'']],ports:[],lan:[],pa:[],pl:[],bk:1,host:1},
  {id:'unifi',node:'node-3',web:[],ports:[['inform','unifi',8080,8080,'TCP'],['stun','unifi',3478,3478,'UDP'],['ui','unifi',8443,8443,'TCP']],lan:[['inform',8080],['stun',3478],['ui',8443]],pa:[],pl:[],bk:1,restarts:3},
  {id:'node-red',node:'node-2',web:[['node-red',1880,'']],ports:[],lan:[],pa:[['broker','mqtt','mqtt-tls']],pl:[['hue-bridge','192.168.60.5/32',[80,443]]],bk:1},
  {id:'uptime-kuma',node:'node-6',web:[['uptime-kuma',3001,'']],ports:[],lan:[],pa:[],pl:[],net:1,lanall:1,bk:0},
  {id:'adguard',node:'node-2',web:[['adguard-ui',80,'']],ports:[['dns-udp','adguard-dns',53,53,'UDP'],['dns-tcp','adguard-dns',53,53,'TCP']],lan:[['dns-udp',1053],['dns-tcp',1053]],pa:[],pl:[],net:1,bk:1},
  {id:'mqtt',node:'node-6',web:[],ports:[['mqtt','mqtt',1883,1883,'TCP'],['mqtt-tls','mqtt',8883,8883,'TCP']],lan:[['mqtt',1883],['mqtt-tls',8883]],pa:[],pl:[],bk:1}];
 const AP={};APP.forEach(a=>AP[a.id]=a);
 ['default','kube-system','kube-public','kube-node-lease','flux-system','kyverno','platform-cert-manager','platform-gateway','platform-app-dns','platform-backups'].concat(APP.map(a=>'app-'+a.id))
  .forEach(n=>I.push({apiVersion:'v1',kind:'Namespace',metadata:{name:n,labels:{'kubernetes.io/metadata.name':n}}}));
 const P=[],S=[];
 const pod=(ns,name,node,labels,ports,o={})=>{const ip=o.host?NIP[node]:NPC[node]+(NX[node]++);
  const p={apiVersion:'v1',kind:'Pod',metadata:{namespace:ns,name,labels,ownerReferences:[{kind:o.owner||'ReplicaSet',name:o.ownerName||name.replace(/-[a-z0-9]+$/,'')}]},
   spec:{nodeName:H(node),hostNetwork:o.host||undefined,containers:[{name:o.c||'main',image:o.image||'ghcr.io/example/'+name.split('-')[0]+':1.0',ports:ports.map(([port,proto,nm,hp])=>({containerPort:port,protocol:proto||'TCP',name:nm||undefined,hostPort:hp||undefined}))}],tolerations:o.tol},
   status:{phase:'Running',podIP:ip,hostIP:NIP[node],conditions:[{type:'Ready',status:o.ready===false?'False':'True'}],containerStatuses:[{name:o.c||'main',ready:o.ready!==false,restartCount:o.restarts||0}]}};
  P.push(p);I.push(p);return p};
 const svc=(ns,name,type,cip,ports,sel,o={})=>{const s={apiVersion:'v1',kind:'Service',metadata:{namespace:ns,name,annotations:o.ann},
  spec:{type,clusterIP:cip,ports:ports.map(([port,proto,nm,tp,np])=>({name:nm||undefined,port,protocol:proto||'TCP',targetPort:tp??port,nodePort:np})),selector:sel,allocateLoadBalancerNodePorts:o.alloc},
  status:{loadBalancer:o.lb?{ingress:o.lb.map(ip=>({ip,ipMode:'VIP'}))}:{}}};S.push(s);I.push(s);return s};
 const EIP=['node-1','node-2'].map(n=>NIP[n]);
 pod('kube-system','coredns-6799fbcd5-7kq2x','node-1',{'k8s-app':'kube-dns'},[[53,'UDP','dns'],[53,'TCP','dns-tcp'],[9153,'TCP','metrics']],{image:'docker.io/rancher/mirrored-coredns-coredns:1.12.1'});
 pod('kube-system','traefik-6b8c4d97f-p4m9z','node-2',{'app.kubernetes.io/name':'traefik'},[[8000,'TCP','web'],[8443,'TCP','websecure']],{image:'docker.io/rancher/mirrored-library-traefik:3.3.6'});
 pod('kube-system','metrics-server-5985cbc9d7-hx2lw','node-3',{'k8s-app':'metrics-server'},[[10250,'TCP','https']],{image:'docker.io/rancher/mirrored-metrics-server:v0.7.2'});
 pod('kube-system','local-path-provisioner-5cf85fd84d-9tq7c','node-4',{app:'local-path-provisioner'},[],{image:'docker.io/rancher/local-path-provisioner:v0.0.31'});
 svc('kube-system','kube-dns','ClusterIP','10.53.0.10',[[53,'UDP','dns'],[53,'TCP','dns-tcp'],[9153,'TCP','metrics']],{'k8s-app':'kube-dns'});
 svc('kube-system','metrics-server','ClusterIP','10.53.112.40',[[443,'TCP','https',10250]],{'k8s-app':'metrics-server'});
 svc('kube-system','traefik','LoadBalancer','10.53.71.9',[[80,'TCP','web',8000,31786],[443,'TCP','websecure',8443,30893]],{'app.kubernetes.io/name':'traefik'},{lb:EIP});
 svc('default','kubernetes','ClusterIP','10.53.0.1',[[443,'TCP','https',6443]],undefined);
 [['source-controller','node-1',[[9090,'TCP','http']]],['kustomize-controller','node-3',[]],['helm-controller','node-4',[]],['notification-controller','node-5',[[9090,'TCP','http'],[9292,'TCP','http-webhook']]]]
  .forEach(([n,node,ports],i)=>pod('flux-system',n+'-'+['7c9f6d4b8','6bd4f8c9d','58d9c7f6b','5c7f9b8d4'][i]+'-'+['q2z8m','x7k4p','m9t2c','w4r8n'][i],node,{app:n},ports,{image:'ghcr.io/fluxcd/'+n+':v1.6.0'}));
 svc('flux-system','source-controller','ClusterIP','10.53.40.11',[[80,'TCP','http',9090]],{app:'source-controller'});
 svc('flux-system','notification-controller','ClusterIP','10.53.40.12',[[80,'TCP','http',9090]],{app:'notification-controller'});
 svc('flux-system','webhook-receiver','ClusterIP','10.53.40.13',[[80,'TCP','http',9292]],{app:'notification-controller'});
 [['admission-controller','node-3',[[9443,'TCP','https']]],['background-controller','node-4',[]],['cleanup-controller','node-5',[[9443,'TCP','https']]],['reports-controller','node-3',[]]]
  .forEach(([c,node,ports],i)=>pod('kyverno','kyverno-'+c+'-'+['7d4b9c6f5','6f8d5b7c9','5b7c4d8f6','84cd9b6f7'][i]+'-'+['xk2p9','mm4q1','tt8x2','p2v7w'][i],node,{'app.kubernetes.io/component':c,'app.kubernetes.io/part-of':'kyverno'},ports,{image:'reg.kyverno.io/kyverno/'+(c==='admission-controller'?'kyverno':c)+':v1.15.0'}));
 svc('kyverno','kyverno-svc','ClusterIP','10.53.88.20',[[443,'TCP','https',9443]],{'app.kubernetes.io/component':'admission-controller'});
 svc('kyverno','kyverno-cleanup-controller','ClusterIP','10.53.88.21',[[443,'TCP','https',9443]],{'app.kubernetes.io/component':'cleanup-controller'});
 pod('platform-cert-manager','cert-manager-6dc66985d4-8xg2n','node-4',{'app.kubernetes.io/name':'cert-manager'},[[9402,'TCP','http-metrics']],{image:'quay.io/jetstack/cert-manager-controller:v1.18.2'});
 pod('platform-cert-manager','cert-manager-cainjector-5c9d8f7b6-d4h7q','node-3',{'app.kubernetes.io/name':'cainjector'},[],{image:'quay.io/jetstack/cert-manager-cainjector:v1.18.2'});
 pod('platform-cert-manager','cert-manager-webhook-7b6c5d9f8-r2n5k','node-5',{'app.kubernetes.io/name':'webhook'},[[10250,'TCP','https']],{image:'quay.io/jetstack/cert-manager-webhook:v1.18.2'});
 svc('platform-cert-manager','cert-manager','ClusterIP','10.53.91.4',[[9402,'TCP','tcp-prometheus-servicemonitor']],{'app.kubernetes.io/name':'cert-manager'});
 svc('platform-cert-manager','cert-manager-webhook','ClusterIP','10.53.91.5',[[443,'TCP','https',10250]],{'app.kubernetes.io/name':'webhook'});
 pod('platform-app-dns','k8s-gateway-7f9c8d6b5-zr4kq','node-1',{'app.kubernetes.io/name':'k8s-gateway'},[[1053,'UDP','dns-udp'],[1053,'TCP','dns-tcp']],{image:'quay.io/oriedge/k8s_gateway:v0.4.0'});
 svc('platform-app-dns','k8s-gateway','LoadBalancer','10.53.0.53',[[53,'UDP','dns-udp',1053,32053],[53,'TCP','dns-tcp',1053,31553]],{'app.kubernetes.io/name':'k8s-gateway'},{lb:EIP});
 pod('platform-backups','restic-apps-6c5d8f7b9-l2k8v','node-7',{'app.kubernetes.io/name':'restic-apps'},[[8000,'TCP','http']],{image:'docker.io/restic/rest-server:0.13.0',tol:[{key:'node-role.jarvis.io/dedicated',operator:'Exists',effect:'NoSchedule'}]});
 svc('platform-backups','restic-apps','ClusterIP','10.53.60.8',[[8000,'TCP','http']],{'app.kubernetes.io/name':'restic-apps'});
 APP.forEach((a,i)=>{const ns='app-'+a.id,lab={'app.kubernetes.io/name':a.id},seen={},ports=[];
  a.web.forEach(w=>{const k=w[1]+'TCP';if(!seen[k]){seen[k]=1;ports.push([w[1],'TCP',w[2]?w[2]:'http'])}});
  a.ports.forEach(p=>{const k=p[3]+p[4];if(!seen[k]){seen[k]=1;ports.push([p[3],p[4],p[0]])}});
  pod(ns,a.id+'-0',a.node,lab,ports,{host:a.host,ready:a.ready,restarts:a.restarts,owner:'StatefulSet',ownerName:a.id});
  const sv={};a.web.forEach(w=>(sv[w[0]]=sv[w[0]]||[]).push([w[1],'TCP',w[2]||'http',w[1]]));a.ports.forEach(p=>(sv[p[1]]=sv[p[1]]||[]).push([p[2],p[4],p[0],p[3]]));
  Object.entries(sv).forEach(([n,ps],j)=>svc(ns,n,'ClusterIP','10.53.'+(20+i)+'.'+(10+j),ps,lab));
  a.lan.forEach(([pn,num],j)=>{const p=a.ports.find(x=>x[0]===pn);svc(ns,'lan-'+pn,'LoadBalancer','10.53.'+(20+i)+'.'+(50+j),[[num,p[4],pn,p[3]]],lab,{lb:EIP,alloc:false,ann:{'coredns.io/hostname':a.id+'.'+AZ}})})});
 S.filter(s=>s.spec.type==='LoadBalancer').forEach((s,k)=>['node-1','node-2'].forEach(n=>pod('kube-system','svclb-'+s.metadata.name+'-'+(4096+k*7919).toString(36)+'-'+n,n,
  {'svccontroller.k3s.cattle.io/svcname':s.metadata.name,'svccontroller.k3s.cattle.io/svcnamespace':s.metadata.namespace},s.spec.ports.map(p=>[p.port,p.protocol,'lb-'+p.port,p.port]),{owner:'DaemonSet',ownerName:'svclb-'+s.metadata.name,image:'docker.io/rancher/klipper-lb:v0.4.13'})));
 S.forEach((s,k)=>{const sel=s.spec.selector,ns=s.metadata.namespace;let eps;
  if(!sel){if(s.metadata.name!=='kubernetes')return;eps=[{addresses:['192.168.50.21'],conditions:{ready:true}}]}
  else eps=P.filter(p=>p.metadata.namespace===ns&&Object.entries(sel).every(([x,y])=>p.metadata.labels[x]===y)).map(p=>({addresses:[p.status.podIP],conditions:{ready:p.status.conditions[0].status==='True'},nodeName:p.spec.nodeName,targetRef:{kind:'Pod',namespace:ns,name:p.metadata.name}}));
  I.push({apiVersion:'discovery.k8s.io/v1',kind:'EndpointSlice',metadata:{namespace:ns,name:s.metadata.name+'-'+(k*7919%46656).toString(36),labels:{'kubernetes.io/service-name':s.metadata.name}},addressType:'IPv4',endpoints:eps,
   ports:s.spec.ports.map(p=>({name:p.name,port:typeof p.targetPort==='number'?p.targetPort:p.port,protocol:p.protocol}))})});
 const np=(ns,name,spec)=>I.push({apiVersion:'networking.k8s.io/v1',kind:'NetworkPolicy',metadata:{namespace:ns,name},spec});
 const nsSel=n=>({matchLabels:{'kubernetes.io/metadata.name':n}});
 APP.forEach(a=>{const ns='app-'+a.id,sel={matchLabels:{'app.kubernetes.io/name':a.id}};
  np(ns,'default-deny',{podSelector:{},policyTypes:['Ingress','Egress']});
  np(ns,'same-namespace',{podSelector:{},policyTypes:['Ingress','Egress'],ingress:[{from:[{podSelector:{}}]}],egress:[{to:[{podSelector:{}}]}]});
  np(ns,'cluster-dns',{podSelector:{},policyTypes:['Egress'],egress:[{to:[{namespaceSelector:nsSel('kube-system'),podSelector:{matchLabels:{'k8s-app':'kube-dns'}}}],ports:[{port:53,protocol:'UDP'},{port:53,protocol:'TCP'}]}]});
  if(a.web.length)np(ns,'app-web',{podSelector:sel,policyTypes:['Ingress'],ingress:[{from:[{namespaceSelector:nsSel('kube-system'),podSelector:{matchLabels:{'app.kubernetes.io/name':'traefik'}}}],ports:[...new Set(a.web.map(w=>w[1]))].map(port=>({port,protocol:'TCP'}))}]});
  if(a.bk)np(ns,'app-backups',{podSelector:{},policyTypes:['Egress'],egress:[{to:[{namespaceSelector:nsSel('platform-backups'),podSelector:{matchLabels:{'app.kubernetes.io/name':'restic-apps'}}}],ports:[{port:8000,protocol:'TCP'}]}]});
  if(a.net)np(ns,'env-internet',{podSelector:{},policyTypes:['Egress'],egress:[{to:[{ipBlock:{cidr:'0.0.0.0/0',except:['10.0.0.0/8','172.16.0.0/12','192.168.0.0/16','100.64.0.0/10','169.254.0.0/16']}}]}]});
  if(a.lanall)np(ns,'env-lan-all',{podSelector:{},policyTypes:['Egress'],egress:[{to:LAN.map(c=>({ipBlock:{cidr:c}}))}]});
  a.pl.forEach(([need,cidr,ps])=>np(ns,'env-need-'+need,{podSelector:{},policyTypes:['Egress'],egress:[{to:[{ipBlock:{cidr}}],ports:ps.map(port=>({port,protocol:'TCP'}))}]}));
  a.pa.forEach(([need,pid,pn])=>{const pp=AP[pid].ports.find(x=>x[0]===pn),psel={matchLabels:{'app.kubernetes.io/name':pid}};
   np(ns,'env-need-'+need,{podSelector:{},policyTypes:['Egress'],egress:[{to:[{namespaceSelector:nsSel('app-'+pid),podSelector:psel}],ports:[{port:pp[3],protocol:pp[4]}]}]});
   np('app-'+pid,'env-from-'+a.id,{podSelector:psel,policyTypes:['Ingress'],ingress:[{from:[{namespaceSelector:nsSel(ns)}],ports:[{port:pp[3],protocol:pp[4]}]}]})});
  if(a.lan.length)np(ns,'env-ports',{podSelector:sel,policyTypes:['Ingress'],ingress:[{from:[{ipBlock:{cidr:'0.0.0.0/0'}}],ports:a.lan.map(([pn])=>{const p=a.ports.find(x=>x[0]===pn);return{port:p[3],protocol:p[4]}})}]})});
 np('flux-system','allow-egress',{podSelector:{},policyTypes:['Ingress','Egress'],ingress:[{from:[{podSelector:{}}]}],egress:[{}]});
 np('flux-system','allow-scraping',{podSelector:{},policyTypes:['Ingress'],ingress:[{from:[{namespaceSelector:{}}],ports:[{port:8080,protocol:'TCP'}]}]});
 np('flux-system','allow-webhooks',{podSelector:{matchLabels:{app:'notification-controller'}},policyTypes:['Ingress'],ingress:[{from:[{namespaceSelector:{}}]}]});
 I.push({apiVersion:'gateway.networking.k8s.io/v1',kind:'Gateway',metadata:{namespace:'platform-gateway',name:'jarvis'},spec:{gatewayClassName:'traefik',listeners:[
  {name:'core',protocol:'HTTPS',port:8443,hostname:'*.'+Z,tls:{certificateRefs:[{name:'wildcard-tls'}]},allowedRoutes:{namespaces:{from:'Selector'}}},
  {name:'apps',protocol:'HTTPS',port:8443,hostname:'*.'+AZ,tls:{certificateRefs:[{name:'wildcard-apps-tls'}]},allowedRoutes:{namespaces:{from:'Selector'}}},
  {name:'http',protocol:'HTTP',port:8000,allowedRoutes:{namespaces:{from:'Same'}}}]},
  status:{addresses:EIP.map(v=>({type:'IPAddress',value:v})),conditions:[{type:'Accepted',status:'True'},{type:'Programmed',status:'True'}]}});
 const route=(ns,name,hosts,section,backs,redirect)=>I.push({apiVersion:'gateway.networking.k8s.io/v1',kind:'HTTPRoute',metadata:{namespace:ns,name},
  spec:{parentRefs:[{name:'jarvis',namespace:'platform-gateway',sectionName:section}],hostnames:hosts,rules:[{backendRefs:backs.map(([n,port])=>({name:n,port})),filters:redirect?[{type:'RequestRedirect',requestRedirect:{scheme:'https',statusCode:302}}]:undefined}]},
  status:{parents:[{parentRef:{name:'jarvis',namespace:'platform-gateway',sectionName:section},conditions:[{type:'Accepted',status:'True'},{type:'ResolvedRefs',status:'True'}]}]}});
 route('platform-gateway','https-redirect',[],'http',[],1);
 APP.forEach(a=>a.web.forEach(w=>route('app-'+a.id,'app-web'+(w[2]?'-'+w[2]:''),[a.id+(w[2]?'-'+w[2]:'')+'.'+AZ],'apps',[[w[0],w[1]]])));
 const hook=(kind,name,ns,s,path)=>I.push({apiVersion:'admissionregistration.k8s.io/v1',kind,metadata:{name},webhooks:[{name:name.replace(/-cfg$/,'')+'.example.io',failurePolicy:'Fail',clientConfig:{service:{namespace:ns,name:s,path,port:443}}}]});
 hook('ValidatingWebhookConfiguration','kyverno-resource-validating-webhook-cfg','kyverno','kyverno-svc','/validate/fail');
 hook('MutatingWebhookConfiguration','kyverno-resource-mutating-webhook-cfg','kyverno','kyverno-svc','/mutate/fail');
 hook('ValidatingWebhookConfiguration','cert-manager-webhook','platform-cert-manager','cert-manager-webhook','/validate');
 hook('MutatingWebhookConfiguration','cert-manager-webhook','platform-cert-manager','cert-manager-webhook','/mutate');
 I.push({apiVersion:'apiregistration.k8s.io/v1',kind:'APIService',metadata:{name:'v1beta1.metrics.k8s.io'},spec:{service:{namespace:'kube-system',name:'metrics-server',port:443},group:'metrics.k8s.io',version:'v1beta1'},status:{conditions:[{type:'Available',status:'True'}]}});
 I.push({apiVersion:'v1',kind:'ConfigMap',metadata:{namespace:'kube-system',name:'coredns'},data:{Corefile:'.:53 {\n    errors\n    health\n    ready\n    kubernetes cluster.local in-addr.arpa ip6.arpa {\n      pods insecure\n      fallthrough in-addr.arpa ip6.arpa\n    }\n    hosts /etc/coredns/NodeHosts {\n      ttl 60\n      reload 15s\n      fallthrough\n    }\n    prometheus :9153\n    forward . /etc/resolv.conf\n    cache 30\n    loop\n    reload\n    loadbalance\n    import /etc/coredns/custom/*.override\n}\nimport /etc/coredns/custom/*.server\n'}});
 I.push({apiVersion:'v1',kind:'ConfigMap',metadata:{namespace:'kube-system',name:'coredns-custom'},data:{'app-dns.server':Z+':53 {\n    errors\n    cache 30\n    forward . 10.53.0.53\n}\n'}});
 I.push({apiVersion:'v1',kind:'Event',metadata:{namespace:'app-photos',name:'photos-0.18a7c2d4e'},type:'Warning',reason:'Unhealthy',message:'Readiness probe failed: HTTP probe failed with statuscode: 503',count:41,involvedObject:{kind:'Pod',namespace:'app-photos',name:'photos-0'}});
 I.push({apiVersion:'v1',kind:'Event',metadata:{namespace:'app-unifi',name:'unifi-0.18a7b9e01'},type:'Warning',reason:'BackOff',message:'Back-off restarting failed container main in pod unifi-0',count:3,involvedObject:{kind:'Pod',namespace:'app-unifi',name:'unifi-0'}});
 /* who made what, the way the objects themselves say it */
 const T0='2026-11-20T08:00:00Z',lab=(o,x)=>{o.metadata.labels=Object.assign({},o.metadata.labels,x)},ann=(o,x)=>{o.metadata.annotations=Object.assign({},o.metadata.annotations,x)};
 const KS=(o,k)=>lab(o,{'kustomize.toolkit.fluxcd.io/name':k,'kustomize.toolkit.fluxcd.io/namespace':'flux-system'});
 const HRl=(o,r)=>{lab(o,{'helm.toolkit.fluxcd.io/name':r,'helm.toolkit.fluxcd.io/namespace':'flux-system','app.kubernetes.io/managed-by':'Helm'});ann(o,{'meta.helm.sh/release-name':r,'meta.helm.sh/release-namespace':o.metadata.namespace})};
 const KY=(o,pn)=>lab(o,{'app.kubernetes.io/managed-by':'kyverno','generate.kyverno.io/policy-name':pn});
 const GR=(o,lines,app)=>ann(o,{'jarvis.io/grant':lines.join('\n'),'jarvis.io/grant-app':app});
 const LAYER={'flux-system':'platform','kyverno':'platform','platform-cert-manager':'platform','platform-gateway':'platform','platform-backups':'platform','platform-app-dns':'feature'};
 I.forEach(o=>{const m=o.metadata,ns=m.namespace,n=m.name,k=o.kind;
  if(k==='Node'){m.managedFields=[{manager:'k3s',operation:'Update',time:T0}];return}
  if(k==='EndpointSlice'){lab(o,{'endpointslice.kubernetes.io/managed-by':'endpointslice-controller.k8s.io'});return}
  if(k==='Pod'||k==='Event')return;
  if(k==='Namespace'){if(LAYER[n]){lab(o,{'jarvis.io/layer':LAYER[n]});KS(o,'platform-configs')}
   else if(n.startsWith('app-')){lab(o,{'hosting.jarvis.io/app':n.slice(4)});ann(o,Object.assign({'hosting.jarvis.io/apps-domain':AZ},n==='app-home-assistant'?{'hosting.jarvis.io/host-network':'true'}:{}));KS(o,n+'-wiring')}return}
  if(ns==='kube-system'){if(n==='traefik'){lab(o,{'app.kubernetes.io/managed-by':'Helm'});ann(o,{'meta.helm.sh/release-name':'traefik','meta.helm.sh/release-namespace':'kube-system'})}else ann(o,{'objectset.rio.cattle.io/id':''});return}
  if(ns==='default'){m.managedFields=[{manager:'kube-apiserver',operation:'Update',time:T0}];return}
  if(ns==='flux-system'){m.managedFields=[{manager:'flux-operator',operation:'Apply',time:T0}];return}
  if(ns==='kyverno')return HRl(o,'kyverno');if(ns==='platform-cert-manager')return HRl(o,'cert-manager');if(ns==='platform-app-dns')return HRl(o,'k8s-gateway');
  if(ns==='platform-backups')return KS(o,'app-hosting');if(ns==='platform-gateway')return KS(o,k==='HTTPRoute'?'app-hosting':'platform-configs');
  if(!ns||!ns.startsWith('app-'))return;const id=ns.slice(4),a=AP[id];
  if(k==='HTTPRoute')return KY(o,'app-derive');
  if(k==='NetworkPolicy'){if(n==='app-web')return KY(o,'app-derive');if(n==='app-backups')return KY(o,'app-derive-backups');KS(o,ns+'-wiring');
   if(n==='env-internet')GR(o,['internet'],id);if(n==='env-lan-all')GR(o,['lan-all'],id);
   if(n==='env-ports')GR(o,a.lan.map(([q,num])=>'lan-port '+q+' '+num),id);
   if(n.startsWith('env-need-')){const need=n.slice(9),pa=a.pa.find(x=>x[0]===need),pl=a.pl.find(x=>x[0]===need);GR(o,pa?['provide '+need+' '+pa[1]+':'+pa[2]]:pl[2].map(port=>'provide '+need+' '+pl[1]+' '+port+'/TCP'),id)}
   if(n.startsWith('env-from-')){const c=n.slice(9),pa=AP[c].pa.find(x=>x[1]===id);GR(o,['provide '+pa[0]+' '+id+':'+pa[2]],c)}return}
  if(k==='Service'){if(n.startsWith('lan-')){KS(o,ns+'-wiring');const q=n.slice(4),l=a.lan.find(x=>x[0]===q);GR(o,['lan-port '+q+' '+l[1]],id)}else if(a.deploy)KS(o,'app-'+id);else HRl(o,'app-'+id)}});
 APP.forEach(a=>I.push({apiVersion:'hosting.jarvis.io/v1alpha1',kind:'App',metadata:{namespace:'app-'+a.id,name:a.id,labels:{'kustomize.toolkit.fluxcd.io/name':'app-'+a.id+'-file','kustomize.toolkit.fluxcd.io/namespace':'flux-system'}},
  spec:{network:{web:a.web.map(([sv,port,e])=>Object.assign(e?{name:e}:{},{service:sv,port})),ports:a.ports.map(([nm,sv,port,tp,pr])=>({name:nm,service:sv,port,protocol:pr})),needs:[...a.pa.map(x=>x[0]),...a.pl.map(x=>x[0])],
   egress:Object.assign({},a.net?{internet:true}:{},a.lanall?{lan:true}:{})},risky:a.host?{hostNetwork:true}:undefined}}));
 const fx=(apiVersion,kind,name,spec)=>I.push({apiVersion,kind,metadata:{namespace:'flux-system',name},spec:spec||{},status:{conditions:[{type:'Ready',status:'True',reason:'Succeeded',message:'Applied revision'}]}});
 ['flux-system','jarvis-core'].concat(APP.map(a=>'app-'+a.id)).forEach(n=>fx('source.toolkit.fluxcd.io/v1','GitRepository',n));
 ['kyverno','cert-manager','k8s-gateway','flux-operator'].forEach(n=>fx('source.toolkit.fluxcd.io/v1','OCIRepository',n));fx('source.toolkit.fluxcd.io/v1','HelmRepository','backube');
 ['flux-system','platform-controllers','platform-configs','features','app-hosting'].forEach(n=>fx('kustomize.toolkit.fluxcd.io/v1','Kustomization',n));
 APP.forEach(a=>{fx('kustomize.toolkit.fluxcd.io/v1','Kustomization','app-'+a.id+'-wiring');fx('kustomize.toolkit.fluxcd.io/v1','Kustomization','app-'+a.id+'-file');if(a.deploy)fx('kustomize.toolkit.fluxcd.io/v1','Kustomization','app-'+a.id)});
 ['kyverno','cert-manager','k8s-gateway','volsync','flux-operator'].concat(APP.filter(a=>!a.deploy).map(a=>'app-'+a.id)).forEach(n=>fx('helm.toolkit.fluxcd.io/v2','HelmRelease',n));
 fx('notification.toolkit.fluxcd.io/v1beta3','Provider','alerts',{type:'discord',secretRef:{name:'alerts-address'}});fx('notification.toolkit.fluxcd.io/v1beta3','Alert','cluster',{providerRef:{name:'alerts'}});
 I.push({apiVersion:'cert-manager.io/v1',kind:'ClusterIssuer',metadata:{name:'internal-ca'},spec:{ca:{secretName:'cert-manager-ca'}},status:{conditions:[{type:'Ready',status:'True'}]}});
 const cert=(name,secret,dns,days)=>I.push({apiVersion:'cert-manager.io/v1',kind:'Certificate',metadata:{namespace:'platform-gateway',name,labels:{'kustomize.toolkit.fluxcd.io/name':'platform-configs','kustomize.toolkit.fluxcd.io/namespace':'flux-system'}},
  spec:{secretName:secret,dnsNames:dns,issuerRef:{kind:'ClusterIssuer',name:'internal-ca'}},status:{conditions:[{type:'Ready',status:'True'}],notAfter:new Date(Date.now()+days*864e5).toISOString()}});
 cert('wildcard','wildcard-tls',['*.'+Z],74);cert('wildcard-apps','wildcard-apps-tls',['*.'+AZ],15);
 return{apiVersion:'v1',kind:'List',items:I}}
