// core/glow.js: selective bloom + MSAA output.
//
// Generalized from the drop-in kit's dropin-glow.js so one pipeline serves the whole world:
//   - meshes on GLOW_LAYER with an `emissive` material glow by emissive × material.userData.glow
//     (drop-in LEDs and gauges, cable flows);
//   - anything else on GLOW_LAYER (additive basic materials, points, shaders) glows as it draws itself
//     (network cables, particles, rings);
//   - a ShaderMaterial with a `uBloom` uniform is told when it is drawing the bloom pass;
//   - everything else occludes in black, or is hidden if it is see-through.
// Only what is put on GLOW_LAYER ever blooms, so solids never wash out.
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { GLOW_LAYER } from '../drop-ins/dropin.js';

export { GLOW_LAYER };

const GLOW_CAP = 2.2;

export function createPost(renderer, { samples = 4 } = {}) {
  const size = renderer.getSize(new THREE.Vector2());
  // The bloom source is multisampled too. Without it a thin bright part (a node's load bar, seen edge-on or from
  // afar) is drawn into the bloom as a stair-stepped, flickering line whose glow looks choppy and too wide.
  const bloomComposer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(size.x, size.y, { type: THREE.HalfFloatType, samples }));
  bloomComposer.renderToScreen = false;
  const bloomRender = new RenderPass(new THREE.Scene(), new THREE.Camera());
  bloomComposer.addPass(bloomRender);
  const bloom = new UnrealBloomPass(size, 1, 0, 0);
  bloomComposer.addPass(bloom);

  const mix = new ShaderPass(new THREE.ShaderMaterial({
    uniforms: { baseTexture: { value: null }, bloomTexture: { value: bloomComposer.renderTarget2.texture } },
    vertexShader: 'varying vec2 vUv;void main(){vUv=uv;gl_Position=projectionMatrix*modelViewMatrix*vec4(position,1.);}',
    fragmentShader: 'uniform sampler2D baseTexture,bloomTexture;varying vec2 vUv;void main(){vec4 b=texture2D(baseTexture,vUv);gl_FragColor=vec4(b.rgb+texture2D(bloomTexture,vUv).rgb,b.a);}',
  }), 'baseTexture');
  mix.needsSwap = true;

  const msaa = new THREE.WebGLRenderTarget(size.x, size.y, { type: THREE.HalfFloatType, samples });
  const finalComposer = new EffectComposer(renderer, msaa);
  const finalRender = new RenderPass(new THREE.Scene(), new THREE.Camera());
  finalComposer.addPass(finalRender);
  finalComposer.addPass(mix);
  finalComposer.addPass(new OutputPass());

  const black = new THREE.MeshBasicMaterial({ color: 0 });
  const glowMats = new WeakMap(), swapped = [], hidden = [], selfLit = [];
  let scene = null, camera = null, bloomOn = true;

  function prepare() {
    scene.traverseVisible((o) => {
      if (!(o.isMesh || o.isPoints || o.isLine || o.isSprite)) return;
      if (o.userData.dropinDepthOnly) { hidden.push(o); return; }
      const m = o.material;
      if (!m || Array.isArray(m)) return;
      if (m.uniforms?.uBloom) { m.uniforms.uBloom.value = 1; selfLit.push(m); return; }
      if (o.layers.isEnabled(GLOW_LAYER)) {
        if (!m.emissive) return;                         // draws its own glow
        let gm = glowMats.get(m);
        if (!gm) { gm = new THREE.MeshBasicMaterial(); glowMats.set(m, gm); }
        if (gm.transparent !== m.transparent) {
          gm.transparent = m.transparent; gm.blending = m.transparent ? THREE.AdditiveBlending : THREE.NormalBlending;
          gm.depthWrite = !m.transparent; gm.needsUpdate = true;
        }
        // capped: a part pushed far past 1 (a load bar's surge) makes a halo that swamps its own shape
        gm.color.copy(m.emissive).multiplyScalar(Math.min(GLOW_CAP, (m.userData.glow ?? 0) * (m.emissiveIntensity ?? 1)) * (m.transparent ? m.opacity : 1));
        swapped.push(o, m); o.material = gm;
      } else if ((m.transparent && (!m.depthWrite || m.opacity < 0.5)) || !o.isMesh) hidden.push(o);   // see-through (X-ray ghosts too): no occluding
      else { swapped.push(o, m); o.material = black; }
    });
    for (const o of hidden) o.visible = false;
  }
  function restore() {
    for (let i = 0; i < swapped.length; i += 2) swapped[i].material = swapped[i + 1];
    for (const o of hidden) o.visible = true;
    for (const m of selfLit) m.uniforms.uBloom.value = 0;
    swapped.length = hidden.length = selfLit.length = 0;
  }

  return {
    bloom,
    /** Point both passes at a view's scene and camera. */
    setView(s, c) { scene = s; camera = c; bloomRender.scene = finalRender.scene = s; bloomRender.camera = finalRender.camera = c; },
    /** { strength, radius, falloff:[5 weights, smallest blur first] } */
    setBloom({ strength = 1, radius = 0, falloff = [1, 0.45, 0.12, 0, 0] } = {}) {
      bloom.strength = strength; bloom.radius = radius;
      bloom.compositeMaterial.uniforms.bloomFactors.value = falloff;
    },
    set enabled(v) { bloomOn = v; mix.enabled = v; },
    get enabled() { return bloomOn; },
    render() {
      if (!scene) return;
      if (bloomOn) {
        const bg = scene.background, sm = renderer.shadowMap.autoUpdate;
        scene.background = null; renderer.shadowMap.autoUpdate = false;     // the shadow map from last frame is fine here
        prepare(); bloomComposer.render(); restore();
        scene.background = bg; renderer.shadowMap.autoUpdate = sm;
      }
      finalComposer.render();
    },
    /** CSS size and device pixel ratio. The bloom source renders at no more than 1x: it is blurred anyway. */
    setSize(w, h, pr) {
      bloomComposer.setPixelRatio(Math.min(pr, 1)); bloomComposer.setSize(w, h);
      finalComposer.setPixelRatio(pr); finalComposer.setSize(w, h);
    },
    dispose() {
      for (const c of [bloomComposer, finalComposer]) { c.renderTarget1.dispose(); c.renderTarget2.dispose(); c.passes.forEach((p) => p.dispose?.()); }
    },
  };
}
