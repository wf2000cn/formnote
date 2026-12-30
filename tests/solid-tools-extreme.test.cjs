const { test } = require('node:test');
const assert = require('node:assert/strict');

if (!global.window) global.window = {};
if (!global.window.FormNoteSolid) {
  require('../vendor/solid-tools.js');
}
const { apply, stl } = global.window.FormNoteSolid;

const MAX_PART_TRIS = 32000;
const MAX_ASSEMBLY_TRIS = 250000;

function makeBox(center, size) {
  const [cx, cy, cz] = center;
  const [hx, hy, hz] = size.map(v => v / 2);
  const pts = [
    [cx - hx, cy - hy, cz - hz],
    [cx + hx, cy - hy, cz - hz],
    [cx + hx, cy + hy, cz - hz],
    [cx - hx, cy + hy, cz - hz],
    [cx - hx, cy - hy, cz + hz],
    [cx + hx, cy - hy, cz + hz],
    [cx + hx, cy + hy, cz + hz],
    [cx - hx, cy + hy, cz + hz],
  ];
  const quads = [
    [0, 3, 2, 1],
    [4, 5, 6, 7],
    [0, 1, 5, 4],
    [1, 2, 6, 5],
    [2, 3, 7, 6],
    [3, 0, 4, 7],
  ];
  return new Float32Array(quads.flatMap(([a, b, c, d]) => [a, b, c, a, c, d].flatMap(i => pts[i])));
}

function float32Ulp(v) {
  const a = Math.abs(v);
  if (a === 0) return 0;
  return Math.pow(2, Math.floor(Math.log2(a)) - 23);
}

function analyzeMesh(positions, label = 'mesh') {
  assert.ok(positions instanceof Float32Array, `${label}: expected Float32Array`);
  assert.ok(positions.length > 0 && positions.length % 9 === 0, `${label}: length must be positive multiple of 9`);
  const triCount = positions.length / 9;
  assert.ok(triCount <= MAX_PART_TRIS, `${label}: triCount ${triCount} exceeds ${MAX_PART_TRIS}`);

  const vertMap = new Map();
  const verts = [];
  const tris = [];
  const halfEdges = new Map();
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  const origin = [positions[0], positions[1], positions[2]];

  const getVert = (x, y, z) => {
    assert.ok(Number.isFinite(x) && Number.isFinite(y) && Number.isFinite(z), `${label}: non-finite coord`);
    assert.ok(Math.abs(x) <= 1e12 && Math.abs(y) <= 1e12 && Math.abs(z) <= 1e12, `${label}: excessive coord`);
    lo[0] = Math.min(lo[0], x); lo[1] = Math.min(lo[1], y); lo[2] = Math.min(lo[2], z);
    hi[0] = Math.max(hi[0], x); hi[1] = Math.max(hi[1], y); hi[2] = Math.max(hi[2], z);
    const k = `${x},${y},${z}`;
    let id = vertMap.get(k);
    if (id === undefined) {
      id = verts.length;
      vertMap.set(k, id);
      verts.push([x, y, z]);
    }
    return id;
  };

  let volume = 0;
  for (let i = 0; i < positions.length; i += 9) {
    const a = getVert(positions[i], positions[i + 1], positions[i + 2]);
    const b = getVert(positions[i + 3], positions[i + 4], positions[i + 5]);
    const c = getVert(positions[i + 6], positions[i + 7], positions[i + 8]);
    assert.ok(a !== b && b !== c && c !== a, `${label}: duplicate vertex in triangle ${i / 9}`);

    const va = verts[a], vb = verts[b], vc = verts[c];
    const abx = vb[0] - va[0], aby = vb[1] - va[1], abz = vb[2] - va[2];
    const acx = vc[0] - va[0], acy = vc[1] - va[1], acz = vc[2] - va[2];
    const nx = aby * acz - abz * acy;
    const ny = abz * acx - abx * acz;
    const nz = abx * acy - aby * acx;
    const area2 = Math.hypot(nx, ny, nz);
    assert.ok(area2 > 0, `${label}: degenerate zero-area triangle ${i / 9}`);

    volume += ((va[0] - origin[0]) * nx + (va[1] - origin[1]) * ny + (va[2] - origin[2]) * nz) / 6;
    tris.push([a, b, c]);

    const edges = [[a, b], [b, c], [c, a]];
    for (const [u, v] of edges) {
      const hk = `${u}->${v}`;
      assert.ok(!halfEdges.has(hk), `${label}: duplicate directed half-edge ${hk} (non-manifold)`);
      halfEdges.set(hk, [u, v]);
    }
  }

  // Every directed half-edge must have an exact opposite half-edge
  for (const [u, v] of halfEdges.values()) {
    assert.ok(halfEdges.has(`${v}->${u}`), `${label}: boundary/open half-edge ${u}->${v} missing opposite`);
  }

  assert.ok(volume > 0, `${label}: expected positive outward volume, got ${volume}`);

  // Connected components via vertex adjacency (union-find)
  const parent = new Int32Array(verts.length);
  for (let i = 0; i < verts.length; i++) parent[i] = i;
  const find = x => {
    while (parent[x] !== x) {
      parent[x] = parent[parent[x]];
      x = parent[x];
    }
    return x;
  };
  const unite = (x, y) => {
    const rx = find(x), ry = find(y);
    if (rx !== ry) parent[rx] = ry;
  };
  for (const [a, b, c] of tris) {
    unite(a, b);
    unite(b, c);
  }
  const compSet = new Set();
  for (let i = 0; i < verts.length; i++) compSet.add(find(i));

  const V = verts.length;
  const E = halfEdges.size / 2;
  const F = tris.length;
  const C = compSet.size;
  const euler = V - E + F;
  assert.equal(Math.abs(euler % 2), 0, `${label}: Euler characteristic ${euler} (V=${V},E=${E},F=${F}) must be even`);
  const genus = C - euler / 2;
  assert.ok(genus >= 0, `${label}: invalid negative genus ${genus} (C=${C}, chi=${euler})`);

  // Build vertex adjacency so edges meeting at an acute angle at a shared vertex
  // are not misclassified as T-junctions.
  const neighbors = Array.from({ length: V }, () => new Set());
  for (const [a, b, c] of tris) {
    neighbors[a].add(b); neighbors[a].add(c);
    neighbors[b].add(a); neighbors[b].add(c);
    neighbors[c].add(a); neighbors[c].add(b);
  }

  // T-junction check: no non-adjacent vertex may lie strictly on any undirected edge within 1.5 * Float32 ULP
  const maxAbs = Math.max(...lo.map(Math.abs), ...hi.map(Math.abs));
  const tTol = Math.max(1e-9, 1.5 * float32Ulp(maxAbs));
  const sortedX = verts.map((v, idx) => ({ x: v[0], idx })).sort((p, q) => p.x - q.x);
  const lowerX = x => {
    let l = 0, r = sortedX.length;
    while (l < r) {
      const m = (l + r) >> 1;
      if (sortedX[m].x < x) l = m + 1;
      else r = m;
    }
    return l;
  };
  for (const [u, v] of halfEdges.values()) {
    if (u > v) continue;
    const nu = neighbors[u], nv = neighbors[v];
    const a = verts[u], b = verts[v];
    const dx = b[0] - a[0], dy = b[1] - a[1], dz = b[2] - a[2];
    const l2 = dx * dx + dy * dy + dz * dz;
    const xMin = Math.min(a[0], b[0]) - tTol;
    const xMax = Math.max(a[0], b[0]) + tTol;
    const start = lowerX(xMin);
    for (let i = start; i < sortedX.length && sortedX[i].x <= xMax; i++) {
      const idx = sortedX[i].idx;
      if (idx === u || idx === v || nu.has(idx) || nv.has(idx)) continue;
      const p = verts[idx];
      if (p[1] < Math.min(a[1], b[1]) - tTol || p[1] > Math.max(a[1], b[1]) + tTol) continue;
      if (p[2] < Math.min(a[2], b[2]) - tTol || p[2] > Math.max(a[2], b[2]) + tTol) continue;
      const t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy + (p[2] - a[2]) * dz) / l2;
      if (t > 1e-6 && t < 1 - 1e-6) {
        const px = a[0] + t * dx - p[0];
        const py = a[1] + t * dy - p[1];
        const pz = a[2] + t * dz - p[2];
        const dist = Math.hypot(px, py, pz);
        assert.ok(dist > tTol, `${label}: T-junction detected! vertex ${idx} lies ${dist} from edge (${u},${v}) (tol=${tTol})`);
      }
    }
  }

  // Verify binary STL serialization succeeds
  const blob = stl(positions);
  assert.equal(blob.type, 'model/stl');
  assert.equal(blob.size, 84 + F * 50);

  return { V, E, F, C, euler, genus, volume, lo, hi };
}

function cyl48Area(rx, ry) {
  return 24 * rx * ry * Math.sin(Math.PI / 24);
}

const nearRel = (actual, expected, relTol = 2e-3, msg = '') => {
  const err = Math.abs(actual - expected);
  const limit = Math.max(1e-4, Math.abs(expected) * relTol);
  assert.ok(err <= limit, `${msg}: actual=${actual}, expected=${expected}, err=${err} > limit=${limit}`);
};

test('large coordinate offset |origin|=1e4mm: box and 48-gon cylinder cut/add remain closed manifold with exact Euler & volume', async () => {
  const origin = [10000, -10000, 10000];
  const base = makeBox(origin, [10, 10, 10]);
  const snapshot = base.slice();

  // 1. Box cut at corner
  const step1 = await apply(base, {
    op: 'cut',
    shape: 'box',
    center: [origin[0] + 5, origin[1] + 5, origin[2] + 5],
    size: [4, 4, 4],
  });
  assert.deepEqual(base, snapshot, 'input buffer must remain immutable');
  const m1 = analyzeMesh(step1, '1e4-box-cut');
  assert.equal(m1.euler, 2);
  nearRel(m1.volume, 1000 - 8, 1e-3, '1e4 box cut volume');

  // 2. 48-gon cylinder through-hole cut
  const step2 = await apply(step1, {
    op: 'cut',
    shape: 'cylinder',
    center: [origin[0] - 1, origin[1] - 1, origin[2]],
    size: [4, 4, 20],
  });
  const m2 = analyzeMesh(step2, '1e4-cyl-through-cut');
  assert.equal(m2.euler, 0, 'single through-hole must have Euler characteristic 0 (genus 1)');
  nearRel(m2.volume, 992 - cyl48Area(2, 2) * 10, 2e-3, '1e4 cyl through-hole volume');

  // 3. 48-gon cylinder boss add overlapping the cut
  const step3 = await apply(step2, {
    op: 'add',
    shape: 'cylinder',
    center: [origin[0] - 1, origin[1] - 1, origin[2] + 6],
    size: [6, 6, 4],
  });
  const m3 = analyzeMesh(step3, '1e4-cyl-boss-add');
  assert.equal(m3.C, 1);
  assert.ok(m3.volume > m2.volume, 'adding boss must increase volume');
});

test('large non-integer coordinate offset (4mm small part at |origin|~1e4mm) under 48-gon cylinder booleans', async () => {
  const origin = [9876.543, -9123.456, 8765.321];
  const base = makeBox(origin, [4, 4, 4]);

  const cut1 = await apply(base, {
    op: 'cut',
    shape: 'cylinder',
    center: [origin[0] + 0.3, origin[1] - 0.2, origin[2]],
    size: [1.8, 1.4, 8],
  });
  const m1 = analyzeMesh(cut1, 'small-1e4-cut1');
  assert.equal(m1.euler, 0);
  nearRel(m1.volume, 64 - cyl48Area(0.9, 0.7) * 4, 5e-3, 'small 1e4 cyl cut volume');

  // Intersecting second 48-gon cylinder cut overlapping the first hole
  const cut2 = await apply(cut1, {
    op: 'cut',
    shape: 'cylinder',
    center: [origin[0] - 0.4, origin[1] + 0.3, origin[2]],
    size: [1.6, 1.6, 8],
  });
  const m2 = analyzeMesh(cut2, 'small-1e4-cut2');
  assert.equal(m2.euler, 0);
  assert.ok(m2.volume < m1.volume && m2.volume > 0);

  // Add back a 48-gon cylinder partially plugging and protruding
  const add1 = await apply(cut2, {
    op: 'add',
    shape: 'cylinder',
    center: [origin[0], origin[1], origin[2] + 1.5],
    size: [2.2, 2.2, 3],
  });
  const m3 = analyzeMesh(add1, 'small-1e4-add1');
  assert.ok(m3.volume > m2.volume);
});

test('48-gon cylinder multi-step alternating cut/add chain (intersecting, tangent, coplanar) at origin', async () => {
  let mesh = makeBox([0, 0, 0], [20, 20, 10]);

  const ops = [
    // Intersecting through-hole
    { name: 'cut-center', op: 'cut', shape: 'cylinder', center: [0, 0, 0], size: [6, 6, 14] },
    // Overlapping intersecting cut (creates shallow-angle 48-gon edge intersections)
    { name: 'cut-overlap', op: 'cut', shape: 'cylinder', center: [3, 0, 0], size: [6, 6, 14] },
    // External tangent cylinder cut kissing the block's outer +X wall at x=10 (manifold no-op)
    { name: 'cut-tangent-wall', op: 'cut', shape: 'cylinder', center: [13, 0, 0], size: [6, 6, 14] },
    // Coplanar-top boss add overlapping cuts
    { name: 'add-coplanar', op: 'add', shape: 'cylinder', center: [1.5, 2, 2.5], size: [7, 5, 5] },
    // Cut back into the added boss with slightly shifted 48-gon
    { name: 'cut-re-bore', op: 'cut', shape: 'cylinder', center: [1.55, 2.02, 2.5], size: [4, 4, 12] },
    // Add protruding elliptical cylinder tangent to top face z=5
    { name: 'add-tangent-cap', op: 'add', shape: 'cylinder', center: [-5, -4, 7], size: [5, 7, 4] },
    // Cut side pocket intersecting both base and added boss
    { name: 'cut-pocket', op: 'cut', shape: 'cylinder', center: [-3.5, -2.5, 4], size: [4.5, 4.5, 6] },
    // Final box cut slicing across multiple 48-gon cylinders
    { name: 'cut-slice', op: 'cut', shape: 'box', center: [0, -10, 0], size: [12, 8, 12] },
  ];

  for (const step of ops) {
    mesh = await apply(mesh, step);
    const stats = analyzeMesh(mesh, `chain-${step.name}`);
    assert.ok(stats.F <= MAX_PART_TRIS, `${step.name}: tri count ${stats.F} exceeded budget`);
  }
});

test('extreme 1e4mm offset + 48-gon cylinder multi-step alternating cut/add + near-tangent slivers', async () => {
  const ox = 10000, oy = -9500, oz = 8500;
  let mesh = makeBox([ox, oy, oz], [20, 20, 10]);

  const ops = [
    // Cut 1: central 48-gon bore
    { name: '1e4-c1', op: 'cut', shape: 'cylinder', center: [ox, oy, oz], size: [6, 6, 14] },
    // Cut 2: tiny offset (0.05 mm) same-diameter re-bore -> extreme sliver vertices & narrow edges
    { name: '1e4-c2-sliver', op: 'cut', shape: 'cylinder', center: [ox + 0.05, oy + 0.02, oz], size: [6, 6, 14] },
    // Add 1: intersecting 48-gon flange with coplanar bottom z = oz - 5
    { name: '1e4-a1-coplanar', op: 'add', shape: 'cylinder', center: [ox + 4, oy, oz - 2], size: [8, 8, 6] },
    // Cut 3: tangent 48-gon cut touching flange (center distance = 4 + 2 = 6)
    { name: '1e4-c3-tangent', op: 'cut', shape: 'cylinder', center: [ox - 2, oy, oz], size: [4, 4, 14] },
    // Add 2: overlapping tall 48-gon pin
    { name: '1e4-a2-pin', op: 'add', shape: 'cylinder', center: [ox + 1.5, oy + 3, oz + 2], size: [5, 5, 10] },
    // Cut 4: sub-ULP-level shifted re-cut against existing cylinder wall
    { name: '1e4-c4-subulp', op: 'cut', shape: 'cylinder', center: [ox + 1.5005, oy + 3.0005, oz + 2], size: [3, 3, 14] },
  ];

  for (const step of ops) {
    mesh = await apply(mesh, step);
    const stats = analyzeMesh(mesh, step.name);
    assert.ok(stats.F <= MAX_PART_TRIS, `${step.name}: tri count ${stats.F} exceeded budget`);
  }
});

test('rosette of 6 overlapping 48-gon cylinders at large offset and assembly triangle budget', async () => {
  const origins = [
    [8500, -9200, 7400],
    [-9800, 9100, -8600],
    [10000, 10000, -10000],
  ];
  let totalAssemblyTris = 0;

  for (let p = 0; p < origins.length; p++) {
    const [ox, oy, oz] = origins[p];
    let mesh = makeBox([ox, oy, oz], [24, 24, 8]);
    for (let k = 0; k < 6; k++) {
      const ang = (k * Math.PI) / 3;
      const cx = ox + Math.cos(ang) * 4.5;
      const cy = oy + Math.sin(ang) * 4.5;
      const op = k % 2 === 0 ? 'cut' : 'add';
      const cz = op === 'cut' ? oz : oz + 2;
      const h = op === 'cut' ? 12 : 8;
      mesh = await apply(mesh, {
        op,
        shape: 'cylinder',
        center: [cx, cy, cz],
        size: [5.5, 5.5, h],
      });
      const stats = analyzeMesh(mesh, `rosette-p${p}-k${k}-${op}`);
      assert.ok(stats.F <= MAX_PART_TRIS);
    }
    totalAssemblyTris += mesh.length / 9;
  }

  assert.ok(
    totalAssemblyTris <= MAX_ASSEMBLY_TRIS,
    `assembly tri count ${totalAssemblyTris} exceeds ${MAX_ASSEMBLY_TRIS}`,
  );
});

test('small-scale precision preservation (0.02mm micro-part near origin)', async () => {
  const base = makeBox([0, 0, 0], [0.02, 0.02, 0.02]);
  const cut = await apply(base, {
    op: 'cut',
    shape: 'cylinder',
    center: [0, 0, 0],
    size: [0.008, 0.008, 0.04],
  });
  const m = analyzeMesh(cut, 'micro-part-cut');
  assert.equal(m.euler, 0);
  const expected = Math.pow(0.02, 3) - cyl48Area(0.004, 0.004) * 0.02;
  nearRel(m.volume, expected, 1e-3, 'micro-part volume');
});

test('Float32 exponent boundary straddling (8192=2^13), coplanar wedding-cake stack, and thin plate at |origin|=1e4mm', async () => {
  // 1. Straddling 8192 (where Float32 ULP doubles from 2^-11 to 2^-10 across the part)
  let mA = makeBox([8192, -8192, 8192], [12, 12, 8]);
  mA = await apply(mA, { op: 'cut', shape: 'cylinder', center: [8192, -8192, 8192], size: [6, 6, 12] });
  analyzeMesh(mA, '8192-cut1');
  mA = await apply(mA, { op: 'add', shape: 'cylinder', center: [8194.5, -8192, 8193], size: [5, 5, 10] });
  analyzeMesh(mA, '8192-add1');
  mA = await apply(mA, { op: 'cut', shape: 'cylinder', center: [8194.5, -8192, 8193], size: [2.5, 2.5, 14] });
  analyzeMesh(mA, '8192-cut2');

  // 2. Coplanar 48-gon wedding-cake stack + through-bore at [-10000, 10000, 10000]
  let mC = makeBox([-10000, 10000, 10000], [20, 20, 4]);
  mC = await apply(mC, { op: 'add', shape: 'cylinder', center: [-10000, 10000, 10004], size: [14, 14, 4] });
  mC = await apply(mC, { op: 'add', shape: 'cylinder', center: [-10000, 10000, 10008], size: [8, 8, 4] });
  mC = await apply(mC, { op: 'cut', shape: 'cylinder', center: [-10000, 10000, 10004], size: [4, 4, 20] });
  const statsC = analyzeMesh(mC, '1e4-wedding-cake');
  assert.equal(statsC.euler, 0, 'through-bored wedding-cake must have Euler characteristic 0');
  const expectedVolC =
    20 * 20 * 4 +
    cyl48Area(7, 7) * 4 +
    cyl48Area(4, 4) * 4 -
    cyl48Area(2, 2) * 12;
  nearRel(statsC.volume, expectedVolC, 2e-3, '1e4 wedding-cake volume');

  // 3. Thin plate (20 x 20 x 0.5mm) at [10000, -10000, 10000]
  let mD = makeBox([10000, -10000, 10000], [20, 20, 0.5]);
  mD = await apply(mD, { op: 'cut', shape: 'cylinder', center: [10000, -10000, 10000], size: [5, 5, 2] });
  mD = await apply(mD, { op: 'cut', shape: 'cylinder', center: [10003, -10000, 10000], size: [5, 5, 2] });
  mD = await apply(mD, { op: 'add', shape: 'cylinder', center: [9996, -10000, 10000.5], size: [4, 4, 1] });
  analyzeMesh(mD, '1e4-thin-plate');
});

test('10-step alternating cut/add 48-gon cylinder chain at |origin|~1e4mm maintains manifold & bounded face count', async () => {
  let mesh = makeBox([9500, -9500, 9500], [30, 30, 10]);
  for (let i = 0; i < 10; i++) {
    const op = i % 2 === 0 ? 'cut' : 'add';
    const x = 9500 + (i - 4.5) * 2.1;
    const y = -9500 + ((i % 3) - 1) * 1.8;
    const z = op === 'cut' ? 9500 : 9502;
    mesh = await apply(mesh, {
      op,
      shape: 'cylinder',
      center: [x, y, z],
      size: [5, 5, op === 'cut' ? 14 : 8],
    });
    const stats = analyzeMesh(mesh, `10step-${i}-${op}`);
    assert.ok(stats.F <= MAX_PART_TRIS, `step ${i} exceeded single-part face budget: ${stats.F}`);
  }
  // Confirm non-explosive linear face growth (well below 32,000 cap)
  assert.ok(mesh.length / 9 < 8000, `expected compact face count after 10 steps, got ${mesh.length / 9}`);
});

test('mathematically non-manifold pinch (two tangent internal holes sharing a 4-face line) rejects cleanly', async () => {
  let mesh = makeBox([0, 0, 0], [20, 20, 10]);
  mesh = await apply(mesh, { op: 'cut', shape: 'cylinder', center: [-3, 0, 0], size: [6, 6, 14] });
  analyzeMesh(mesh, 'pre-pinch');
  await assert.rejects(
    apply(mesh, { op: 'cut', shape: 'cylinder', center: [3, 0, 0], size: [6, 6, 14] }),
    /Non-manifold/
  );
});
