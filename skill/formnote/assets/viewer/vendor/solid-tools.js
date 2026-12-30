/* FormNote offline solid tools. Classic script; no imports, workers or network. */
(() => {
  'use strict';
  const fail = message => { throw new Error('FormNote: ' + message); };
  const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const cross = (a, b) => [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
  const norm = a => Math.hypot(a[0], a[1], a[2]);
  const dist2 = (a, b) => {
    const dx = a[0] - b[0], dy = a[1] - b[1], dz = a[2] - b[2];
    return dx * dx + dy * dy + dz * dz;
  };
  const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
  const mix = (a, b, t) => [
    a[0] + t * (b[0] - a[0]),
    a[1] + t * (b[1] - a[1]),
    a[2] + t * (b[2] - a[2]),
  ];
  const normal = (a, b, c) => cross(sub(b, a), sub(c, a));
  const f32 = x => { const r = Math.fround(x); return r === 0 ? 0 : r; };
  const key = p => p[0] + ',' + p[1] + ',' + p[2];
  const edgeKey = (a, b) => (a < b ? a * 1048576 + b : b * 1048576 + a);
  const dirKey = (a, b) => a * 1048576 + b;
  const MAX = 32000;
  const EPS = 1e-9;

  function ulp32(x) {
    const a = Math.abs(x);
    if (!(a > 0)) return 0;
    const e = Math.floor(Math.log2(a));
    return Math.pow(2, Math.max(e - 23, -149));
  }

  function inspect(p) {
    if (!(p instanceof Float32Array) || !p.length || p.length % 9 || p.length > 9 * MAX) {
      fail('Expected 1–32000 complete Float32 triangles.');
    }
    const lo = [Infinity, Infinity, Infinity];
    const hi = [-Infinity, -Infinity, -Infinity];
    const edges = new Map();
    const vertices = new Map();
    let volume = 0;
    const origin = [p[0], p[1], p[2]];
    for (let i = 0; i < p.length; i += 9) {
      const tri = [
        [p[i], p[i + 1], p[i + 2]],
        [p[i + 3], p[i + 4], p[i + 5]],
        [p[i + 6], p[i + 7], p[i + 8]],
      ];
      const ids = [0, 0, 0];
      for (let t = 0; t < 3; t++) {
        const v = tri[t];
        for (let k = 0; k < 3; k++) {
          const x = v[k];
          if (!Number.isFinite(x) || Math.abs(x) > 1e12) fail('Invalid or excessive coordinate.');
          if (x < lo[k]) lo[k] = x;
          if (x > hi[k]) hi[k] = x;
        }
        const s = key(v);
        let id = vertices.get(s);
        if (id === undefined) { id = vertices.size; vertices.set(s, id); }
        ids[t] = id;
      }
      const n = normal(tri[0], tri[1], tri[2]);
      if (!norm(n)) fail('Degenerate triangle.');
      volume += dot(sub(tri[0], origin), n) / 6;
      for (let j = 0; j < 3; j++) {
        const a = ids[j], b = ids[(j + 1) % 3];
        const k = edgeKey(a, b);
        const sign = a < b ? 1 : -1;
        if (edges.has(k)) {
          if (edges.get(k) !== -sign) fail('Non-manifold or inconsistent winding.');
          edges.set(k, 0);
        } else {
          edges.set(k, sign);
        }
      }
    }
    for (const count of edges.values()) {
      if (count) fail('Open mesh: every edge must have two incident faces.');
    }
    if (!(volume > 0)) fail('Expected an outward-facing solid with positive volume.');
    return { lo, hi };
  }

  function polygon(v, n) {
    if (!n) {
      n = normal(v[0], v[1], v[2]);
      const len = norm(n);
      if (!len) fail('Degenerate face.');
      n = [n[0] / len, n[1] / len, n[2] / len];
    }
    return { v, n, w: dot(v[0], n) };
  }

  function split(p, plane, same, opposite, front, back) {
    const verts = p.v;
    const len = verts.length;
    const ds = new Array(len);
    const types = new Array(len);
    let mask = 0;
    for (let i = 0; i < len; i++) {
      const d = dot(plane.n, verts[i]) - plane.w;
      ds[i] = d;
      const t = d > EPS ? 1 : d < -EPS ? 2 : 0;
      types[i] = t;
      mask |= t;
    }
    if (mask !== 3) {
      (mask === 1 ? front : mask === 2 ? back : dot(p.n, plane.n) > 0 ? same : opposite).push(p);
      return;
    }
    const f = [], b = [];
    for (let i = 0; i < len; i++) {
      const j = (i + 1) % len;
      const t = types[i];
      if (t !== 2) f.push(verts[i]);
      if (t !== 1) b.push(verts[i]);
      if ((t | types[j]) === 3) {
        const pt = mix(verts[i], verts[j], ds[i] / (ds[i] - ds[j]));
        f.push(pt);
        b.push(pt);
      }
    }
    if (f.length >= 3) front.push(polygon(f, p.n));
    if (b.length >= 3) back.push(polygon(b, p.n));
  }

  // A BSP stores outward boundary planes; absent back leaves are solid.
  class Node {
    constructor(work) { this.work = work; this.faces = []; }
    build(ps, depth = 0) {
      if (!ps.length) return;
      if (depth > 900 || (this.work.left -= ps.length) < 0) fail('Mesh exceeds boolean complexity limit.');
      this.plane ||= ps[ps.length >> 1];
      const f = [], b = [];
      for (let i = 0; i < ps.length; i++) split(ps[i], this.plane, this.faces, this.faces, f, b);
      if (f.length) (this.front ||= new Node(this.work)).build(f, depth + 1);
      if (b.length) (this.back ||= new Node(this.work)).build(b, depth + 1);
    }
    clip(ps) {
      if (!this.plane || !ps.length) return ps;
      if ((this.work.left -= ps.length) < 0) fail('Mesh exceeds boolean complexity limit.');
      const f = [], b = [];
      for (let i = 0; i < ps.length; i++) split(ps[i], this.plane, f, b, f, b);
      const rf = this.front ? this.front.clip(f) : f;
      const rb = this.back ? this.back.clip(b) : [];
      return rf.concat(rb);
    }
    clipTo(tree) {
      this.faces = tree.clip(this.faces);
      if (this.front) this.front.clipTo(tree);
      if (this.back) this.back.clipTo(tree);
    }
    invert() {
      const flip = p => polygon(p.v.slice().reverse(), [-p.n[0], -p.n[1], -p.n[2]]);
      this.faces = this.faces.map(flip);
      if (this.plane) this.plane = flip(this.plane);
      if (this.front) this.front.invert();
      if (this.back) this.back.invert();
      const tmp = this.front; this.front = this.back; this.back = tmp;
    }
    all() {
      let out = this.faces.slice();
      if (this.front) out = out.concat(this.front.all());
      if (this.back) out = out.concat(this.back.all());
      return out;
    }
  }

  function tool(shape, c, s) {
    const ring = shape === 'box'
      ? [[-1, -1], [1, -1], [1, 1], [-1, 1]]
      : Array.from({ length: 48 }, (_, i) => [Math.cos(i * Math.PI / 24), Math.sin(i * Math.PI / 24)]);
    const layer = h => ring.map(([x, y]) => [c[0] + s[0] * x / 2, c[1] + s[1] * y / 2, c[2] + s[2] * h / 2]);
    const low = layer(-1), high = layer(1);
    return [
      polygon(low.slice().reverse()),
      polygon(high),
      ...low.map((v, i) => {
        const j = (i + 1) % low.length;
        return polygon([v, low[j], high[j], high[i]]);
      }),
    ];
  }

  // Decompose a circular walk of vertex IDs into simple loops by removing
  // consecutive duplicates, cancelling x->y->x hairpins, and splitting pinched vertices.
  function extractSimpleLoops(border) {
    const loops = [];
    const queue = [border];
    while (queue.length) {
      let ring = queue.pop();
      // Iteratively remove consecutive duplicates and x->y->x hairpins
      let changed = true;
      while (changed && ring.length >= 2) {
        changed = false;
        const next = [];
        for (let i = 0; i < ring.length; i++) {
          const v = ring[i];
          if (next.length && next[next.length - 1] === v) { changed = true; continue; }
          if (next.length >= 2 && next[next.length - 2] === v) { next.pop(); changed = true; continue; }
          next.push(v);
        }
        ring = next;
        while (ring.length >= 2 && ring[0] === ring[ring.length - 1]) { ring.pop(); changed = true; }
        while (ring.length >= 3 && ring[0] === ring[ring.length - 2]) { ring.pop(); ring.shift(); changed = true; }
        while (ring.length >= 3 && ring[1] === ring[ring.length - 1]) { ring.pop(); ring.shift(); changed = true; }
      }
      if (ring.length < 3) continue;
      // Check for any repeated vertex (pinch) and split into two sub-loops
      const seen = new Map();
      let splitA = -1, splitB = -1;
      for (let i = 0; i < ring.length; i++) {
        const prev = seen.get(ring[i]);
        if (prev !== undefined) { splitA = prev; splitB = i; break; }
        seen.set(ring[i], i);
      }
      if (splitA !== -1) {
        const loop1 = ring.slice(splitA, splitB);
        const loop2 = ring.slice(0, splitA).concat(ring.slice(splitB));
        if (loop1.length >= 3) queue.push(loop1);
        if (loop2.length >= 3) queue.push(loop2);
      } else {
        loops.push(ring);
      }
    }
    return loops;
  }

  // General ear-clipping triangulation of a simple planar loop (handles both convex
  // polygons with T-junctions and mildly non-convex loops without adding centroid vertices).
  function pointInTri2D(px, py, ax, ay, bx, by, cx, cy) {
    const c1 = (bx - ax) * (py - ay) - (by - ay) * (px - ax);
    const c2 = (cx - bx) * (py - by) - (cy - by) * (px - bx);
    const c3 = (ax - cx) * (py - cy) - (ay - cy) * (px - cx);
    return c1 >= -1e-12 && c2 >= -1e-12 && c3 >= -1e-12;
  }

  function triangulateLoop(loop, points, faceNormal, outTris) {
    const n = loop.length;
    if (n < 3) return;
    let areaSum = 0;
    const p0 = points[loop[0]];
    for (let i = 1; i + 1 < n; i++) {
      areaSum += dot(normal(p0, points[loop[i]], points[loop[i + 1]]), faceNormal);
    }
    if (!(areaSum > 0)) return;
    if (n === 3) {
      outTris.push([loop[0], loop[1], loop[2]]);
      return;
    }

    // Build orthonormal 2D basis (ux, uy) in the polygon's plane for robust ear containment tests
    const ax = Math.abs(faceNormal[0]), ay = Math.abs(faceNormal[1]), az = Math.abs(faceNormal[2]);
    const ref = ax <= ay && ax <= az ? [1, 0, 0] : (ay <= az ? [0, 1, 0] : [0, 0, 1]);
    const uRaw = cross(faceNormal, ref);
    const uLen = norm(uRaw);
    const ux = [uRaw[0] / uLen, uRaw[1] / uLen, uRaw[2] / uLen];
    const uy = cross(faceNormal, ux);
    const proj = id => {
      const p = points[id];
      return [dot(p, ux), dot(p, uy)];
    };

    const work = loop.slice();
    const coords = new Map();
    for (let i = 0; i < n; i++) coords.set(loop[i], proj(loop[i]));

    while (work.length > 3) {
      const m = work.length;
      let bestIdx = -1;
      let bestScore = -1;
      for (let i = 0; i < m; i++) {
        const prev = work[(i + m - 1) % m];
        const curr = work[i];
        const next = work[(i + 1) % m];
        const a = points[prev], b = points[curr], c = points[next];
        const signed = dot(normal(a, b, c), faceNormal);
        if (!(signed > 0)) continue;
        // Verify no other vertex of work lies inside ear (prev, curr, next)
        const pa = coords.get(prev), pb = coords.get(curr), pc = coords.get(next);
        let blocked = false;
        for (let k = 0; k < m; k++) {
          const vid = work[k];
          if (vid === prev || vid === curr || vid === next) continue;
          const pv = coords.get(vid);
          if (pointInTri2D(pv[0], pv[1], pa[0], pa[1], pb[0], pb[1], pc[0], pc[1])) {
            blocked = true;
            break;
          }
        }
        if (blocked) continue;
        const perim2 = dist2(a, b) + dist2(b, c) + dist2(c, a);
        const score = perim2 > 0 ? signed / perim2 : 0;
        if (score > bestScore) {
          bestScore = score;
          bestIdx = i;
        }
      }
      if (bestIdx === -1) {
        // Fallback: clip highest positive signed-area ear to avoid ever dropping a face
        for (let i = 0; i < m; i++) {
          const prev = work[(i + m - 1) % m], curr = work[i], next = work[(i + 1) % m];
          const signed = dot(normal(points[prev], points[curr], points[next]), faceNormal);
          if (signed > bestScore) { bestScore = signed; bestIdx = i; }
        }
        if (bestIdx === -1) break;
      }
      const prev = work[(bestIdx + m - 1) % m];
      const curr = work[bestIdx];
      const next = work[(bestIdx + 1) % m];
      outTris.push([prev, curr, next]);
      work.splice(bestIdx, 1);
    }
    if (work.length === 3) {
      const signed = dot(normal(points[work[0]], points[work[1]], points[work[2]]), faceNormal);
      if (signed > 0) outTris.push([work[0], work[1], work[2]]);
    }
  }

  // Phase A: Scale-adaptive spatial-hash weld + canonical symmetric T-junction edge split
  // + hairpin/pinch cleanup + corner-safe ear triangulation, then exact Float32 projection.
  function extractTriangles(faces, origin, scale, unitTol, work) {
    if (!faces.length) fail('Boolean result is empty.');
    const points = [];
    const aliases = new Map();
    const bins = new Map();
    const cell = unitTol;
    const invCell = 1 / cell;

    function weld(p) {
      let id = aliases.get(p);
      if (id !== undefined) return id;
      const bx = Math.floor(p[0] * invCell);
      const by = Math.floor(p[1] * invCell);
      const bz = Math.floor(p[2] * invCell);
      let bestId = -1;
      let bestD2 = cell * cell;
      for (let dx = -1; dx <= 1; dx++) {
        for (let dy = -1; dy <= 1; dy++) {
          for (let dz = -1; dz <= 1; dz++) {
            const list = bins.get((bx + dx) + ',' + (by + dy) + ',' + (bz + dz));
            if (!list) continue;
            for (let i = 0; i < list.length; i++) {
              const cand = list[i];
              const d2 = dist2(points[cand], p);
              if (d2 <= bestD2) { bestD2 = d2; bestId = cand; }
            }
          }
        }
      }
      if (bestId === -1) {
        bestId = points.length;
        points.push(p);
        const bk = bx + ',' + by + ',' + bz;
        let list = bins.get(bk);
        if (!list) { list = []; bins.set(bk, list); }
        list.push(bestId);
      }
      aliases.set(p, bestId);
      return bestId;
    }

    const rings = faces.map(f => ({ n: f.n, ids: f.v.map(weld) }));
    const indices = points.map((_, i) => i);
    const axes = [0, 1, 2].map(k => indices.slice().sort((a, b) => points[a][k] - points[b][k]));

    function lower(arr, k, x) {
      let a = 0, b = arr.length;
      while (a < b) {
        const m = (a + b) >> 1;
        if (points[arr[m]][k] < x) a = m + 1; else b = m;
      }
      return a;
    }

    const splitCache = new Map();
    const cell2 = cell * cell;

    // Canonical symmetric edge splitting: undirected {u,v} always splits identically
    // in forward (u->v) and reverse (v->u) directions.
    function getInteriorSplits(u, v) {
      const forward = u < v;
      const loId = forward ? u : v;
      const hiId = forward ? v : u;
      const ek = loId + ',' + hiId;
      let mids = splitCache.get(ek);
      if (mids === undefined) {
        const a = points[loId], b = points[hiId];
        const d = sub(b, a);
        const l2 = dot(d, d);
        mids = [];
        if (l2 > 0) {
          let axis = 0, start = 0, end = Infinity;
          for (let j = 0; j < 3; j++) {
            const s = lower(axes[j], j, Math.min(a[j], b[j]) - cell);
            const e = lower(axes[j], j, Math.max(a[j], b[j]) + cell);
            if (e - s < end - start) { axis = j; start = s; end = e; }
          }
          if ((work.left -= (end - start)) < 0) fail('Mesh exceeds stitching complexity limit.');
          const hits = [];
          for (let j = start; j < end; j++) {
            const vid = axes[axis][j];
            if (vid === loId || vid === hiId) continue;
            const pv = points[vid];
            const t = dot(sub(pv, a), d) / l2;
            if (t > 0 && t < 1 && dist2(pv, mix(a, b, t)) <= cell2) {
              hits.push([t, vid]);
            }
          }
          if (hits.length > 1) hits.sort((x, y) => x[0] - y[0] || x[1] - y[1]);
          for (let j = 0; j < hits.length; j++) mids.push(hits[j][1]);
        }
        splitCache.set(ek, mids);
      }
      return forward ? mids : mids.slice().reverse();
    }

    const rawTris = [];
    for (let r = 0; r < rings.length; r++) {
      const { n: fn, ids } = rings[r];
      const border = [];
      for (let i = 0; i < ids.length; i++) {
        const u = ids[i], v = ids[(i + 1) % ids.length];
        if (u === v) continue;
        border.push(u);
        const mids = getInteriorSplits(u, v);
        for (let m = 0; m < mids.length; m++) border.push(mids[m]);
      }
      const loops = extractSimpleLoops(border);
      for (let l = 0; l < loops.length; l++) {
        triangulateLoop(loops[l], points, fn, rawTris);
      }
    }

    // Project to double-precision world coordinates first so scale-adaptive
    // welding and narrow-edge collapse execute BEFORE Float32 quantization.
    const verts64 = points.map(v => [
      origin[0] + v[0] * scale,
      origin[1] + v[1] * scale,
      origin[2] + v[2] * scale,
    ]);
    return { verts: verts64, tris: rawTris };
  }

  // Prune index-degenerate triangles and cancel opposite-winding duplicate fin pairs.
  function pruneDegeneratesAndFins(tris) {
    const groups = new Map();
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      const a = t[0], b = t[1], c = t[2];
      if (a === b || b === c || c === a) continue;
      let x = a, y = b, z = c, sign = 1;
      if (x > y) { const tmp = x; x = y; y = tmp; sign = -sign; }
      if (y > z) { const tmp = y; y = z; z = tmp; sign = -sign; }
      if (x > y) { const tmp = x; x = y; y = tmp; sign = -sign; }
      const k = x + ',' + y + ',' + z;
      let g = groups.get(k);
      if (!g) { g = { pos: [], neg: [] }; groups.set(k, g); }
      if (sign > 0) g.pos.push(t); else g.neg.push(t);
    }
    const out = [];
    for (const g of groups.values()) {
      const cancel = Math.min(g.pos.length, g.neg.length);
      for (let i = cancel; i < g.pos.length; i++) out.push(g.pos[i]);
      for (let i = cancel; i < g.neg.length; i++) out.push(g.neg[i]);
    }
    return out;
  }

  // Deduplicate exact identical Float32 vertices and compact vertex list.
  function compactMesh(verts, tris) {
    const map = new Map();
    const newVerts = [];
    const remap = new Int32Array(verts.length);
    remap.fill(-1);
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      for (let j = 0; j < 3; j++) {
        const vid = t[j];
        if (remap[vid] !== -1) continue;
        const v = verts[vid];
        const k = key(v);
        let nid = map.get(k);
        if (nid === undefined) {
          nid = newVerts.length;
          map.set(k, nid);
          newVerts.push(v);
        }
        remap[vid] = nid;
      }
    }
    const newTris = [];
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      const a = remap[t[0]], b = remap[t[1]], c = remap[t[2]];
      if (a !== b && b !== c && c !== a) newTris.push([a, b, c]);
    }
    return { verts: newVerts, tris: pruneDegeneratesAndFins(newTris) };
  }

  function buildAdjacency(vertCount, tris) {
    const vTris = Array.from({ length: vertCount }, () => []);
    const vNeighbors = Array.from({ length: vertCount }, () => new Set());
    const halfEdgeCount = new Map();
    const halfEdgeTri = new Map();
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      const a = t[0], b = t[1], c = t[2];
      vTris[a].push(i); vTris[b].push(i); vTris[c].push(i);
      vNeighbors[a].add(b); vNeighbors[a].add(c);
      vNeighbors[b].add(a); vNeighbors[b].add(c);
      vNeighbors[c].add(a); vNeighbors[c].add(b);
      for (let j = 0; j < 3; j++) {
        const u = t[j], v = t[(j + 1) % 3];
        const dk = dirKey(u, v);
        halfEdgeCount.set(dk, (halfEdgeCount.get(dk) || 0) + 1);
        halfEdgeTri.set(dk, i);
      }
    }
    return { vTris, vNeighbors, halfEdgeCount, halfEdgeTri };
  }

  function triArea2(verts, t) {
    return norm(normal(verts[t[0]], verts[t[1]], verts[t[2]]));
  }

  function triAltitude(verts, t) {
    const a = verts[t[0]], b = verts[t[1]], c = verts[t[2]];
    const area2 = norm(normal(a, b, c));
    const maxLen = Math.max(dist(a, b), dist(b, c), dist(c, a));
    return maxLen > 0 ? area2 / maxLen : 0;
  }

  // Evaluate max plane-deviation cost when moving all incident faces of {u,v} to target coordinate.
  function collapseTargetCost(verts, tris, vTris, u, v, targetId) {
    const target = verts[targetId];
    let maxErr = 0;
    const seen = new Set();
    for (const src of [u, v]) {
      const list = vTris[src];
      for (let i = 0; i < list.length; i++) {
        const ti = list[i];
        if (seen.has(ti)) continue;
        seen.add(ti);
        const t = tris[ti];
        const a = verts[t[0]], b = verts[t[1]], c = verts[t[2]];
        const n = normal(a, b, c);
        const len = norm(n);
        if (!(len > 0)) continue;
        const err = Math.abs(dot(n, sub(target, a))) / len;
        if (err > maxErr) maxErr = err;
      }
    }
    return maxErr;
  }

  // Exact 2-manifold link condition for collapsing edge (u, v):
  // Every vertex w adjacent to BOTH u and v MUST form a triangle (u, v, w) incident to (u, v).
  // Otherwise merging u and v glues edge (u, w) onto (v, w), creating a non-manifold edge.
  function linkConditionSafe(vTris, tris, vNeighbors, u, v) {
    const edgeOpps = new Set();
    const listU = vTris[u];
    for (let i = 0; i < listU.length; i++) {
      const t = tris[listU[i]];
      if (t[0] === v || t[1] === v || t[2] === v) {
        const opp = t[0] !== u && t[0] !== v ? t[0] : (t[1] !== u && t[1] !== v ? t[1] : t[2]);
        edgeOpps.add(opp);
      }
    }
    const nu = vNeighbors[u], nv = vNeighbors[v];
    for (const w of nu) {
      if (w !== v && nv.has(w) && !edgeOpps.has(w)) return false;
    }
    return true;
  }

  // Collapse short edges (length <= worldTol) while preserving sharp corners & manifold topology.
  function collapseShortEdges(verts, tris, worldTol) {
    const { vTris, vNeighbors, halfEdgeCount } = buildAdjacency(verts.length, tris);
    const tol2 = worldTol * worldTol;
    const edgeSet = new Map();
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      for (let j = 0; j < 3; j++) {
        const u = t[j], v = t[(j + 1) % 3];
        const ek = edgeKey(u, v);
        if (!edgeSet.has(ek)) {
          const d2 = dist2(verts[u], verts[v]);
          if (d2 <= tol2) edgeSet.set(ek, [d2, u, v]);
        }
      }
    }
    if (!edgeSet.size) return { verts, tris, changed: false };

    const candidates = Array.from(edgeSet.values()).sort((a, b) => a[0] - b[0]);
    const parent = new Int32Array(verts.length);
    for (let i = 0; i < verts.length; i++) parent[i] = i;
    const find = x => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
    const touched = new Uint8Array(verts.length);
    let collapsed = 0;

    for (let i = 0; i < candidates.length; i++) {
      const u = find(candidates[i][1]);
      const v = find(candidates[i][2]);
      if (u === v) continue;
      if (touched[u] || touched[v]) continue;
      if (!linkConditionSafe(vTris, tris, vNeighbors, u, v)) continue;

      const costU = collapseTargetCost(verts, tris, vTris, u, v, u);
      const costV = collapseTargetCost(verts, tris, vTris, u, v, v);
      const keep = costU < costV - 1e-12 ? u
        : costV < costU - 1e-12 ? v
        : (vTris[u].length >= vTris[v].length ? u : v);
      const drop = keep === u ? v : u;
      parent[drop] = keep;
      touched[u] = 1;
      touched[v] = 1;
      for (const w of vNeighbors[u]) touched[w] = 1;
      for (const w of vNeighbors[v]) touched[w] = 1;
      collapsed++;
    }
    if (!collapsed) return { verts, tris, changed: false };

    const nextTris = [];
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      const a = find(t[0]), b = find(t[1]), c = find(t[2]);
      if (a !== b && b !== c && c !== a) nextTris.push([a, b, c]);
    }
    return { ...compactMesh(verts, nextTris), changed: true };
  }

  // Eliminate zero-area / collinear / narrow-cap triangles via manifold-preserving edge flip
  // across their longest edge, and batch-collapse any remaining unflippable zero-area needles.
  function eliminateSliverCaps(verts, tris, sliverTol) {
    const { vTris, vNeighbors, halfEdgeCount, halfEdgeTri } = buildAdjacency(verts.length, tris);
    const active = new Uint8Array(tris.length);
    active.fill(1);
    const newTris = [];
    const fallbackCollapses = [];
    let changed = false;

    for (let i = 0; i < tris.length; i++) {
      if (!active[i]) continue;
      const t = tris[i];
      const a = verts[t[0]], b = verts[t[1]], c = verts[t[2]];
      const nT = normal(a, b, c);
      const area2 = norm(nT);
      const dab = dist(a, b), dbc = dist(b, c), dca = dist(c, a);
      const maxLen = Math.max(dab, dbc, dca);
      const alt = maxLen > 0 ? area2 / maxLen : 0;
      if (area2 > 0 && alt > sliverTol) continue;

      // Identify longest directed edge (u -> v) and opposite vertex w
      let u, v, w;
      if (dab >= dbc && dab >= dca) { u = t[0]; v = t[1]; w = t[2]; }
      else if (dbc >= dab && dbc >= dca) { u = t[1]; v = t[2]; w = t[0]; }
      else { u = t[2]; v = t[0]; w = t[1]; }

      // Look up unique neighbor triangle sharing opposite half-edge (v -> u)
      if ((halfEdgeCount.get(dirKey(u, v)) || 0) === 1 && (halfEdgeCount.get(dirKey(v, u)) || 0) === 1) {
        const oppIdx = halfEdgeTri.get(dirKey(v, u));
        if (oppIdx !== undefined && oppIdx !== i && active[oppIdx]) {
          const opp = tris[oppIdx];
          let d = -1;
          for (let j = 0; j < 3; j++) {
            if (opp[j] !== u && opp[j] !== v) { d = opp[j]; break; }
          }
          if (d !== -1 && d !== w && !vNeighbors[w].has(d)) {
            const t1 = [u, d, w];
            const t2 = [d, v, w];
            const nOpp = normal(verts[opp[0]], verts[opp[1]], verts[opp[2]]);
            const areaOpp = norm(nOpp);
            const n1 = normal(verts[t1[0]], verts[t1[1]], verts[t1[2]]);
            const n2 = normal(verts[t2[0]], verts[t2[1]], verts[t2[2]]);
            const a1 = norm(n1), a2 = norm(n2);
            const alt1 = triAltitude(verts, t1);
            const alt2 = triAltitude(verts, t2);
            const orientOk = areaOpp === 0
              ? (a1 > 0 || a2 > 0)
              : (a1 > 0 && a2 > 0 && dot(n1, nOpp) > 0 && dot(n2, nOpp) > 0);
            const improves = area2 === 0 ? orientOk : (orientOk && Math.min(alt1, alt2) > alt * 1.05);
            if (improves) {
              active[i] = 0;
              active[oppIdx] = 0;
              newTris.push(t1, t2);
              vNeighbors[w].add(d);
              vNeighbors[d].add(w);
              changed = true;
              continue;
            }
          }
        }
      }

      // Queue shortest edge of unflippable zero-area triangle for batch collapse
      if (area2 === 0) {
        let su, sv, sd;
        if (dab <= dbc && dab <= dca) { su = t[0]; sv = t[1]; sd = dab; }
        else if (dbc <= dab && dbc <= dca) { su = t[1]; sv = t[2]; sd = dbc; }
        else { su = t[2]; sv = t[0]; sd = dca; }
        fallbackCollapses.push([sd, su, sv]);
      }
    }

    let out = [];
    for (let i = 0; i < tris.length; i++) if (active[i]) out.push(tris[i]);
    for (let i = 0; i < newTris.length; i++) out.push(newTris[i]);

    if (fallbackCollapses.length) {
      fallbackCollapses.sort((x, y) => x[0] - y[0]);
      const parent = new Int32Array(verts.length);
      for (let i = 0; i < verts.length; i++) parent[i] = i;
      const find = x => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
      const touched = new Uint8Array(verts.length);
      let didCollapse = false;
      for (let k = 0; k < fallbackCollapses.length; k++) {
        const u = find(fallbackCollapses[k][1]);
        const v = find(fallbackCollapses[k][2]);
        if (u === v || touched[u] || touched[v]) continue;
        const costU = collapseTargetCost(verts, tris, vTris, u, v, u);
        const costV = collapseTargetCost(verts, tris, vTris, u, v, v);
        const keep = costU <= costV ? u : v;
        const drop = keep === u ? v : u;
        parent[drop] = keep;
        touched[u] = 1;
        touched[v] = 1;
        for (const nb of vNeighbors[u]) touched[nb] = 1;
        for (const nb of vNeighbors[v]) touched[nb] = 1;
        didCollapse = true;
      }
      if (didCollapse) {
        const merged = [];
        for (let i = 0; i < out.length; i++) {
          const tk = out[i];
          const x = find(tk[0]), y = find(tk[1]), z = find(tk[2]);
          if (x !== y && y !== z && z !== x) merged.push([x, y, z]);
        }
        out = merged;
        changed = true;
      }
    }

    if (!changed) return { verts, tris, changed: false };
    return { ...compactMesh(verts, out), changed: true };
  }

  // Resolve zero-thickness quad-fins (opposite-diagonal flat blisters) and tiny pinched
  // sliver pockets attached strictly along non-manifold edges.
  function resolveNonManifoldPinches(verts, tris) {
    const edgeTris = new Map();
    const halfEdgeCount = new Map();
    for (let i = 0; i < tris.length; i++) {
      const t = tris[i];
      for (let j = 0; j < 3; j++) {
        const u = t[j], v = t[(j + 1) % 3];
        const ek = edgeKey(u, v);
        let list = edgeTris.get(ek);
        if (!list) { list = []; edgeTris.set(ek, list); }
        list.push(i);
        const dk = dirKey(u, v);
        halfEdgeCount.set(dk, (halfEdgeCount.get(dk) || 0) + 1);
      }
    }

    const nonManifoldEdges = new Set();
    for (const [ek, list] of edgeTris) {
      if (list.length !== 2) {
        nonManifoldEdges.add(ek);
      } else {
        const t0 = tris[list[0]], t1 = tris[list[1]];
        // Also check opposite winding
        let e0 = 0;
        for (let j = 0; j < 3; j++) {
          if (edgeKey(t0[j], t0[(j + 1) % 3]) === ek) { e0 = t0[j] < t0[(j + 1) % 3] ? 1 : -1; break; }
        }
        let e1 = 0;
        for (let j = 0; j < 3; j++) {
          if (edgeKey(t1[j], t1[(j + 1) % 3]) === ek) { e1 = t1[j] < t1[(j + 1) % 3] ? 1 : -1; break; }
        }
        if (e0 !== -e1) nonManifoldEdges.add(ek);
      }
    }
    if (!nonManifoldEdges.size) return { verts, tris, changed: false };

    // Partition triangles into manifold patches (flood-fill without crossing non-manifold edges)
    const patchOf = new Int32Array(tris.length);
    patchOf.fill(-1);
    const patches = [];
    for (let i = 0; i < tris.length; i++) {
      if (patchOf[i] !== -1) continue;
      const pid = patches.length;
      const members = [];
      const stack = [i];
      patchOf[i] = pid;
      while (stack.length) {
        const cur = stack.pop();
        members.push(cur);
        const t = tris[cur];
        for (let j = 0; j < 3; j++) {
          const ek = edgeKey(t[j], t[(j + 1) % 3]);
          if (nonManifoldEdges.has(ek)) continue;
          const list = edgeTris.get(ek);
          for (let k = 0; k < list.length; k++) {
            const nb = list[k];
            if (patchOf[nb] === -1) { patchOf[nb] = pid; stack.push(nb); }
          }
        }
      }
      patches.push(members);
    }

    if (patches.length <= 1) return { verts, tris, changed: false };

    // Compute area and boundary half-edge signature for each patch
    const patchArea = patches.map(members => {
      let a = 0;
      for (let i = 0; i < members.length; i++) a += triArea2(verts, tris[members[i]]);
      return a * 0.5;
    });
    const totalArea = patchArea.reduce((s, x) => s + x, 0);

    // Try removing tiny sliver patches (or pairs of tiny patches) whose removal strictly
    // reduces non-manifold edges without introducing new open edges.
    const dropPatch = new Uint8Array(patches.length);
    const simHalf = new Map(halfEdgeCount);
    const order = patches.map((_, pid) => pid).sort((a, b) => patchArea[a] - patchArea[b]);

    // Check individual self-cancelling tiny closed blisters or tiny patches bounded by 4-face edges
    for (let idx = 0; idx < order.length; idx++) {
      const pid = order[idx];
      if (patchArea[pid] > totalArea * 0.01 || patches[pid].length > 64) continue;
      // Compute boundary half-edges of this patch
      const patchHalf = new Map();
      const members = patches[pid];
      for (let i = 0; i < members.length; i++) {
        const t = tris[members[i]];
        for (let j = 0; j < 3; j++) {
          const dk = dirKey(t[j], t[(j + 1) % 3]);
          patchHalf.set(dk, (patchHalf.get(dk) || 0) + 1);
        }
      }
      // Remove patch if every external boundary half-edge (u->v) of the patch has remaining count >= 1
      // (i.e., removing it resolves excess multiplicity without creating an open hole!)
      let safe = true;
      let improves = false;
      for (const [dk, cnt] of patchHalf) {
        const u = Math.floor(dk / 1048576), v = dk - u * 1048576;
        const oppKey = dirKey(v, u);
        if (patchHalf.has(oppKey)) continue; // internal edge of this patch
        const curCnt = simHalf.get(dk) || 0;
        const oppCnt = simHalf.get(oppKey) || 0;
        const afterCnt = curCnt - cnt;
        if (afterCnt < oppCnt) { safe = false; break; }
        if (curCnt > 1) improves = true;
      }
      if (safe && improves) {
        dropPatch[pid] = 1;
        for (const [dk, cnt] of patchHalf) {
          simHalf.set(dk, (simHalf.get(dk) || 0) - cnt);
        }
      }
    }

    // Also check pairs of tiny patches (front + back of a pinched blister / quad-fin)
    // whose combined boundary edges cancel each other on 4-face non-manifold edges!
    const smallPids = order.filter(pid => !dropPatch[pid] && patchArea[pid] <= totalArea * 0.01 && patches[pid].length <= 64);
    for (let a = 0; a < smallPids.length; a++) {
      const p1 = smallPids[a];
      if (dropPatch[p1]) continue;
      for (let b = a + 1; b < smallPids.length; b++) {
        const p2 = smallPids[b];
        if (dropPatch[p2]) continue;
        const combined = new Map();
        for (const pid of [p1, p2]) {
          const members = patches[pid];
          for (let i = 0; i < members.length; i++) {
            const t = tris[members[i]];
            for (let j = 0; j < 3; j++) {
              const dk = dirKey(t[j], t[(j + 1) % 3]);
              combined.set(dk, (combined.get(dk) || 0) + 1);
            }
          }
        }
        // Check if combined pair is a closed zero-thickness pocket sitting on 4-face edges
        let safe = true;
        let improves = false;
        for (const [dk, cnt] of combined) {
          const u = Math.floor(dk / 1048576), v = dk - u * 1048576;
          const oppKey = dirKey(v, u);
          const oppInPair = combined.get(oppKey) || 0;
          if (cnt !== oppInPair) { safe = false; break; }
          const curCnt = simHalf.get(dk) || 0;
          if (curCnt > 1) improves = true;
        }
        if (safe && improves) {
          dropPatch[p1] = 1;
          dropPatch[p2] = 1;
          for (const [dk, cnt] of combined) {
            simHalf.set(dk, (simHalf.get(dk) || 0) - cnt);
          }
          break;
        }
      }
    }

    let droppedAny = false;
    for (let i = 0; i < dropPatch.length; i++) if (dropPatch[i]) { droppedAny = true; break; }
    if (!droppedAny) return { verts, tris, changed: false };

    const out = [];
    for (let i = 0; i < tris.length; i++) {
      if (!dropPatch[patchOf[i]]) out.push(tris[i]);
    }
    return { ...compactMesh(verts, out), changed: true };
  }

  // Repair open boundary half-edges: split boundary T-junctions, weld near boundary vertices,
  // and cap tiny residual boundary loops.
  function repairBoundaries(verts, tris, worldTol) {
    const { halfEdgeCount, halfEdgeTri } = buildAdjacency(verts.length, tris);
    const unpaired = [];
    const boundaryVerts = new Set();
    for (const [dk, cnt] of halfEdgeCount) {
      const u = Math.floor(dk / 1048576);
      const v = dk - u * 1048576;
      const opp = halfEdgeCount.get(dirKey(v, u)) || 0;
      if (cnt > opp) {
        unpaired.push([u, v]);
        boundaryVerts.add(u);
        boundaryVerts.add(v);
      }
    }
    if (!unpaired.length) return { verts, tris, changed: false };

    // 1. Split any unpaired half-edge u->v that passes within worldTol of another boundary vertex w
    const bList = Array.from(boundaryVerts);
    const tol2 = worldTol * worldTol;
    const splitMap = new Map();
    for (let i = 0; i < unpaired.length; i++) {
      const [u, v] = unpaired[i];
      const a = verts[u], b = verts[v];
      const d = sub(b, a);
      const l2 = dot(d, d);
      if (!(l2 > 0)) continue;
      let bestW = -1, bestT = 0, bestD2 = tol2;
      for (let j = 0; j < bList.length; j++) {
        const w = bList[j];
        if (w === u || w === v) continue;
        const t = dot(sub(verts[w], a), d) / l2;
        if (t > 1e-6 && t < 1 - 1e-6) {
          const d2 = dist2(verts[w], mix(a, b, t));
          if (d2 <= bestD2) { bestD2 = d2; bestW = w; bestT = t; }
        }
      }
      if (bestW !== -1) {
        const ti = halfEdgeTri.get(dirKey(u, v));
        if (ti !== undefined && !splitMap.has(ti)) splitMap.set(ti, [u, v, bestW]);
      }
    }
    if (splitMap.size) {
      const out = [];
      for (let i = 0; i < tris.length; i++) {
        const sp = splitMap.get(i);
        if (!sp) { out.push(tris[i]); continue; }
        const [u, v, w] = sp;
        const t = tris[i];
        const opp = t[0] !== u && t[0] !== v ? t[0] : (t[1] !== u && t[1] !== v ? t[1] : t[2]);
        out.push([u, w, opp], [w, v, opp]);
      }
      return { ...compactMesh(verts, out), changed: true };
    }

    // 2. Spatial-hash weld pairs of boundary vertices within 2 * worldTol
    const weldTol = worldTol * 2;
    const weldTol2 = weldTol * weldTol;
    const invCell = 1 / weldTol;
    const bBins = new Map();
    const parent = new Int32Array(verts.length);
    for (let i = 0; i < verts.length; i++) parent[i] = i;
    const find = x => { while (parent[x] !== x) { parent[x] = parent[parent[x]]; x = parent[x]; } return x; };
    let welded = false;
    for (let i = 0; i < bList.length; i++) {
      const vid = bList[i];
      const p = verts[vid];
      const bx = Math.floor(p[0] * invCell);
      const by = Math.floor(p[1] * invCell);
      const bz = Math.floor(p[2] * invCell);
      for (let dx = -1; dx <= 1; dx++) {
        for (let dy = -1; dy <= 1; dy++) {
          for (let dz = -1; dz <= 1; dz++) {
            const list = bBins.get((bx + dx) + ',' + (by + dy) + ',' + (bz + dz));
            if (!list) continue;
            for (let k = 0; k < list.length; k++) {
              const u = find(list[k]);
              const v = find(vid);
              if (u !== v && dist2(verts[u], verts[v]) <= weldTol2) {
                parent[v] = u;
                welded = true;
              }
            }
          }
        }
      }
      const bk = bx + ',' + by + ',' + bz;
      let list = bBins.get(bk);
      if (!list) { list = []; bBins.set(bk, list); }
      list.push(vid);
    }
    if (welded) {
      const out = [];
      for (let i = 0; i < tris.length; i++) {
        const t = tris[i];
        const a = find(t[0]), b = find(t[1]), c = find(t[2]);
        if (a !== b && b !== c && c !== a) out.push([a, b, c]);
      }
      return { ...compactMesh(verts, out), changed: true };
    }

    // 3. Cap small closed boundary loops (in reverse orientation to match unpaired edges)
    const nextMap = new Map();
    for (let i = 0; i < unpaired.length; i++) {
      const [u, v] = unpaired[i];
      // Need cap edge v -> u
      if (!nextMap.has(v)) nextMap.set(v, []);
      nextMap.get(v).push(u);
    }
    const usedEdge = new Set();
    const caps = [];
    for (let i = 0; i < unpaired.length; i++) {
      const start = unpaired[i][1];
      const firstNext = unpaired[i][0];
      const startKey = dirKey(start, firstNext);
      if (usedEdge.has(startKey)) continue;
      const loop = [start];
      let curr = firstNext;
      usedEdge.add(startKey);
      let guard = 0;
      while (curr !== start && guard++ < 24) {
        loop.push(curr);
        const nexts = nextMap.get(curr);
        if (!nexts) break;
        let picked = -1;
        for (let k = 0; k < nexts.length; k++) {
          const nk = dirKey(curr, nexts[k]);
          if (!usedEdge.has(nk)) { usedEdge.add(nk); picked = nexts[k]; break; }
        }
        if (picked === -1) break;
        curr = picked;
      }
      if (curr === start && loop.length >= 3 && loop.length <= 16) {
        // Compute Newell normal of the cap loop
        const fn = [0, 0, 0];
        for (let k = 0; k < loop.length; k++) {
          const p1 = verts[loop[k]], p2 = verts[loop[(k + 1) % loop.length]];
          fn[0] += (p1[1] - p2[1]) * (p1[2] + p2[2]);
          fn[1] += (p1[2] - p2[2]) * (p1[0] + p2[0]);
          fn[2] += (p1[0] - p2[0]) * (p1[1] + p2[1]);
        }
        const fl = norm(fn);
        if (fl > 0) {
          triangulateLoop(loop, verts, [fn[0] / fl, fn[1] / fl, fn[2] / fl], caps);
        }
      }
    }
    if (caps.length) {
      return { ...compactMesh(verts, tris.concat(caps)), changed: true };
    }
    return { verts, tris, changed: false };
  }

  // Strictly geometry-preserving coplanar edge collapse (error <= 0.25 * worldUlp).
  // Eliminates redundant BSP flat-face subdivisions to keep triangle count well within budget.
  function simplifyCoplanar(verts, tris, worldTol, worldUlp, scale) {
    const flatTol = Math.max(1e-9 * scale, 0.25 * worldUlp);
    let curVerts = verts;
    let curTris = tris;

    for (let pass = 0; pass < 20; pass++) {
      if (curTris.length <= 64) break;
      const { vTris, vNeighbors, halfEdgeCount } = buildAdjacency(curVerts.length, curTris);

      // Precompute unit normals of all triangles
      const tNorm = new Array(curTris.length);
      for (let i = 0; i < curTris.length; i++) {
        const t = curTris[i];
        const n = normal(curVerts[t[0]], curVerts[t[1]], curVerts[t[2]]);
        const l = norm(n);
        tNorm[i] = l > 0 ? [n[0] / l, n[1] / l, n[2] / l] : null;
      }

      // Identify manifold vertices (all incident half-edges strictly paired 1-to-1)
      const isManifoldVert = new Uint8Array(curVerts.length);
      isManifoldVert.fill(1);
      for (let i = 0; i < curTris.length; i++) {
        const t = curTris[i];
        for (let j = 0; j < 3; j++) {
          const u = t[j], v = t[(j + 1) % 3];
          if ((halfEdgeCount.get(dirKey(u, v)) || 0) !== 1 || (halfEdgeCount.get(dirKey(v, u)) || 0) !== 1) {
            isManifoldVert[u] = 0;
            isManifoldVert[v] = 0;
          }
        }
      }

      const locked = new Uint8Array(curVerts.length);
      const remap = new Int32Array(curVerts.length);
      for (let i = 0; i < curVerts.length; i++) remap[i] = i;
      let collapsed = 0;

      for (let u = 0; u < curVerts.length; u++) {
        if (locked[u] || !isManifoldVert[u] || !vTris[u].length) continue;
        const inc = vTris[u];
        const pu = curVerts[u];
        let chosenV = -1;

        for (const v of vNeighbors[u]) {
          if (locked[v] || !isManifoldVert[v]) continue;
          // Exact 2-manifold link condition
          if (!linkConditionSafe(vTris, curTris, vNeighbors, u, v)) continue;

          const pv = curVerts[v];
          let ok = true;
          for (let k = 0; k < inc.length; k++) {
            const ti = inc[k];
            const t = curTris[ti];
            if (t[0] === v || t[1] === v || t[2] === v) continue;
            const nOld = tNorm[ti];
            if (!nOld) { ok = false; break; }
            // Target v must lie strictly on the plane of triangle ti
            const planeErr = Math.abs(dot(nOld, sub(pv, pu)));
            if (planeErr > flatTol) { ok = false; break; }
            // Reshaped triangle must remain strictly positive area, non-sliver, and same orientation
            const a = t[0] === u ? pv : curVerts[t[0]];
            const b = t[1] === u ? pv : curVerts[t[1]];
            const c = t[2] === u ? pv : curVerts[t[2]];
            const nNew = normal(a, b, c);
            const lenNew = norm(nNew);
            if (!(lenNew > 0)) { ok = false; break; }
            const maxEdge = Math.max(dist(a, b), dist(b, c), dist(c, a));
            if (maxEdge > 0 && lenNew / maxEdge <= worldTol) { ok = false; break; }
            if (dot(nNew, nOld) / lenNew < 0.9999) { ok = false; break; }
          }
          if (ok) { chosenV = v; break; }
        }

        if (chosenV !== -1) {
          remap[u] = chosenV;
          locked[u] = 1;
          locked[chosenV] = 1;
          for (const w of vNeighbors[u]) locked[w] = 1;
          for (const w of vNeighbors[chosenV]) locked[w] = 1;
          collapsed++;
        }
      }

      if (!collapsed) break;
      const nextTris = [];
      for (let i = 0; i < curTris.length; i++) {
        const t = curTris[i];
        const a = remap[t[0]], b = remap[t[1]], c = remap[t[2]];
        if (a !== b && b !== c && c !== a) nextTris.push([a, b, c]);
      }
      const compacted = compactMesh(curVerts, nextTris);
      curVerts = compacted.verts;
      curTris = compacted.tris;
    }

    return { verts: curVerts, tris: curTris };
  }

  // Phase B: Full scale-adaptive pre-Float32 & post-Float32 cleanup, edge-collapse,
  // sliver-elimination, non-manifold pinch/boundary repair, and coplanar simplification.
  function cleanAndRepairMesh(verts64, tris, worldTol, worldUlp, scale) {
    const sliverTol = Math.max(4e-9, 2 * worldUlp);

    // Stage B1 (Double-Precision Pre-Quantization): execute scale-adaptive short-edge
    // collapse (tol >= max(4e-9, 8*ULP)) and sliver elimination BEFORE Float32 truncation
    // so narrow ribbons collapse cleanly while Float64 manifold separation is intact.
    let mesh = compactMesh(verts64, tris);
    for (let iter = 0; iter < 16; iter++) {
      let anyChange = false;
      const r1 = collapseShortEdges(mesh.verts, mesh.tris, worldTol);
      if (r1.changed) { mesh = { verts: r1.verts, tris: r1.tris }; anyChange = true; }
      const r2 = eliminateSliverCaps(mesh.verts, mesh.tris, sliverTol);
      if (r2.changed) { mesh = { verts: r2.verts, tris: r2.tris }; anyChange = true; }
      const r3 = resolveNonManifoldPinches(mesh.verts, mesh.tris);
      if (r3.changed) { mesh = { verts: r3.verts, tris: r3.tris }; anyChange = true; }
      const r4 = repairBoundaries(mesh.verts, mesh.tris, worldTol);
      if (r4.changed) { mesh = { verts: r4.verts, tris: r4.tris }; anyChange = true; }
      if (!anyChange) break;
    }

    // Stage B2: Quantize to exact IEEE-754 Float32 coordinates and deduplicate.
    const vertsF32 = mesh.verts.map(v => [f32(v[0]), f32(v[1]), f32(v[2])]);
    mesh = compactMesh(vertsF32, mesh.tris);

    // Stage B3 (Post-Quantization Float32 Cleanup & Manifold Repair)
    for (let iter = 0; iter < 24; iter++) {
      let anyChange = false;
      const r1 = collapseShortEdges(mesh.verts, mesh.tris, worldTol);
      if (r1.changed) { mesh = { verts: r1.verts, tris: r1.tris }; anyChange = true; }
      const r2 = eliminateSliverCaps(mesh.verts, mesh.tris, sliverTol);
      if (r2.changed) { mesh = { verts: r2.verts, tris: r2.tris }; anyChange = true; }
      const r3 = resolveNonManifoldPinches(mesh.verts, mesh.tris);
      if (r3.changed) { mesh = { verts: r3.verts, tris: r3.tris }; anyChange = true; }
      const r4 = repairBoundaries(mesh.verts, mesh.tris, worldTol);
      if (r4.changed) { mesh = { verts: r4.verts, tris: r4.tris }; anyChange = true; }
      if (!anyChange) break;
    }

    // Stage B4: Strictly geometry-preserving coplanar simplification (error <= 0.25 ULP)
    mesh = simplifyCoplanar(mesh.verts, mesh.tris, worldTol, worldUlp, scale);

    // Final pass to clear any residual zero-area triangle or pinch
    for (let iter = 0; iter < 8; iter++) {
      let anyChange = false;
      const r1 = eliminateSliverCaps(mesh.verts, mesh.tris, 0);
      if (r1.changed) { mesh = { verts: r1.verts, tris: r1.tris }; anyChange = true; }
      const r2 = resolveNonManifoldPinches(mesh.verts, mesh.tris);
      if (r2.changed) { mesh = { verts: r2.verts, tris: r2.tris }; anyChange = true; }
      if (!anyChange) break;
    }

    return mesh;
  }

  function triangulate(faces, origin, scale, allLo, allHi, work) {
    if (!faces.length) fail('Boolean result is empty.');
    const maxAbs = Math.max(
      Math.abs(allLo[0]), Math.abs(allLo[1]), Math.abs(allLo[2]),
      Math.abs(allHi[0]), Math.abs(allHi[1]), Math.abs(allHi[2]),
      scale
    );
    const worldUlp = ulp32(maxAbs);
    // Scale-adaptive welding & collapse threshold: tol >= max(4e-9, 8 * ULP)
    const worldTol = Math.max(4e-9, 8 * worldUlp);
    // Phase A runs in exact Float64 BSP precision (4 * EPS) to preserve strict manifold
    // topology and convexity; Phase B executes scale-adaptive welding & collapse (worldTol)
    // before and after Float32 quantization.
    const bspStitchTol = EPS * 4;

    const extracted = extractTriangles(faces, origin, scale, bspStitchTol, work);
    const cleaned = cleanAndRepairMesh(extracted.verts, extracted.tris, worldTol, worldUlp, scale);

    if (!cleaned.tris.length) fail('Boolean result is empty.');
    if (cleaned.tris.length > MAX) fail('Result exceeds triangle limit.');

    const result = new Float32Array(cleaned.tris.length * 9);
    for (let i = 0; i < cleaned.tris.length; i++) {
      const t = cleaned.tris[i];
      const base = i * 9;
      for (let j = 0; j < 3; j++) {
        const v = cleaned.verts[t[j]];
        result[base + j * 3] = v[0];
        result[base + j * 3 + 1] = v[1];
        result[base + j * 3 + 2] = v[2];
      }
    }
    inspect(result);
    return result;
  }

  async function apply(p, opts) {
    const { lo, hi } = inspect(p);
    const { op, shape, center, size } = opts || {};
    if (!['cut', 'add'].includes(op) || !['box', 'cylinder'].includes(shape)) {
      fail('Unsupported operation or tool shape.');
    }
    for (const v of [center, size]) {
      if (!Array.isArray(v) || v.length !== 3 || ![...v].every(x => Number.isFinite(x) && Math.abs(x) <= 1e12)) {
        fail('Invalid tool dimensions or center.');
      }
    }
    if (size.some(x => x <= 0)) fail('Tool dimensions must be positive.');
    const origin = lo.map((x, k) => (x + hi[k]) / 2);
    const scale = Math.max(...sub(hi, lo), ...size);
    if (Math.min(...size, ...sub(hi, lo)) < scale * 1e-7) {
      fail('Features are too small relative to the model.');
    }
    const allLo = lo.map((x, k) => Math.min(x, center[k] - size[k] / 2));
    const allHi = hi.map((x, k) => Math.max(x, center[k] + size[k] / 2));
    const unit = v => sub(v, origin).map(x => x / scale);
    const work = { left: 8000000 };
    const ps = [];
    for (let i = 0; i < p.length; i += 9) {
      ps.push(polygon([
        unit([p[i], p[i + 1], p[i + 2]]),
        unit([p[i + 3], p[i + 4], p[i + 5]]),
        unit([p[i + 6], p[i + 7], p[i + 8]]),
      ]));
    }
    const tHalf = size.map(x => x / (2 * scale));
    const tCenter = unit(center);
    const tLo = tCenter.map((x, k) => x - tHalf[k] - 1e-6);
    const tHi = tCenter.map((x, k) => x + tHalf[k] + 1e-6);
    const flipPoly = poly => polygon(poly.v.slice().reverse(), [-poly.n[0], -poly.n[1], -poly.n[2]]);
    const overlapsTool = poly => {
      const vs = poly.v;
      for (let k = 0; k < 3; k++) {
        let pMin = Infinity, pMax = -Infinity;
        for (let i = 0; i < vs.length; i++) {
          const x = vs[i][k];
          if (x < pMin) pMin = x;
          if (x > pMax) pMax = x;
        }
        if (pMax < tLo[k] || pMin > tHi[k]) return false;
      }
      return true;
    };

    const bPolys = tool(shape, tCenter, size.map(x => x / scale));
    const b = new Node(work);
    b.build(bPolys);

    // Clip A ONLY against the clean convex tool BSP `b` (never self-splitting A by A's
    // own planes). Triangles strictly outside the tool's bounding box pass through untouched.
    const untouchedA = [];
    const activeA = [];
    for (let i = 0; i < ps.length; i++) {
      if (overlapsTool(ps[i])) activeA.push(ps[i]);
      else untouchedA.push(ps[i]);
    }

    let keepA;
    if (op === 'cut') {
      keepA = untouchedA.concat(b.clip(activeA.map(flipPoly)).map(flipPoly));
    } else {
      keepA = untouchedA.concat(b.clip(activeA));
    }

    // Use BSP `a` strictly as a spatial classifier for the tool polygons `bPolys`.
    const aLo = unit(lo), aHi = unit(hi);
    const disjointFromA = [0, 1, 2].some(k => tHi[k] < aLo[k] || tLo[k] > aHi[k]);
    let keepB;
    if (disjointFromA) {
      keepB = op === 'cut' ? [] : bPolys;
    } else {
      const a = new Node(work);
      a.build(ps);
      if (op === 'cut') {
        a.invert();
        keepB = a.clip(a.clip(bPolys).map(flipPoly));
      } else {
        keepB = a.clip(a.clip(bPolys).map(flipPoly)).map(flipPoly);
      }
    }

    return triangulate(keepA.concat(keepB), origin, scale, allLo, allHi, work);
  }

  function stl(p) {
    inspect(p);
    const buffer = new ArrayBuffer(84 + p.length / 9 * 50);
    const dv = new DataView(buffer);
    dv.setUint32(80, p.length / 9, true);
    let offset = 84;
    for (let i = 0; i < p.length; i += 9) {
      const a = [p[i], p[i + 1], p[i + 2]];
      const b = [p[i + 3], p[i + 4], p[i + 5]];
      const c = [p[i + 6], p[i + 7], p[i + 8]];
      const n = normal(a, b, c), l = norm(n);
      for (const x of [n[0] / l, n[1] / l, n[2] / l, ...p.subarray(i, i + 9)]) {
        dv.setFloat32(offset, x, true);
        offset += 4;
      }
      offset += 2;
    }
    return new Blob([buffer], { type: 'model/stl' });
  }

  window.FormNoteSolid = Object.freeze({ apply, stl });
})();
