'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');

global.window = global.window || {};
require('../vendor/solid-tools.js');
const Solid = window.FormNoteSolid;
const { apply, stl } = Solid;

// ---------------------------------------------------------------------------
// Geometry & Manifold Verification Helpers (Seam-level, zero internal coupling)
// ---------------------------------------------------------------------------

function ulp32(x) {
  const a = Math.abs(x);
  if (!(a > 0)) return 0;
  const e = Math.floor(Math.log2(a));
  return Math.pow(2, Math.max(e - 23, -149));
}

function makeBox(center, size) {
  const [cx, cy, cz] = center;
  const [hx, hy, hz] = [size[0] / 2, size[1] / 2, size[2] / 2];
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
  return new Float32Array(
    quads.flatMap(([a, b, c, d]) => [a, b, c, a, c, d].flatMap(i => pts[i]))
  );
}

function inspectManifold(mesh) {
  assert.ok(mesh instanceof Float32Array, 'mesh must be Float32Array');
  assert.ok(mesh.length > 0 && mesh.length % 9 === 0, 'mesh length must be positive multiple of 9');
  const triCount = mesh.length / 9;
  assert.ok(triCount <= 32000, `triangle count ${triCount} exceeds MAX=32000`);

  const verts = new Map();
  const dirEdges = new Map();
  const undirEdges = new Set();
  const origin = [mesh[0], mesh[1], mesh[2]];
  let volume = 0;
  let degenerateTris = 0;
  let minEdgeLen = Infinity;
  let maxAbsCoord = 0;

  for (let i = 0; i < mesh.length; i += 9) {
    const tri = [
      [mesh[i], mesh[i + 1], mesh[i + 2]],
      [mesh[i + 3], mesh[i + 4], mesh[i + 5]],
      [mesh[i + 6], mesh[i + 7], mesh[i + 8]],
    ];
    const ids = [0, 0, 0];
    for (let t = 0; t < 3; t++) {
      const v = tri[t];
      for (let k = 0; k < 3; k++) {
        assert.ok(Number.isFinite(v[k]), 'non-finite coordinate in output');
        const abs = Math.abs(v[k]);
        if (abs > maxAbsCoord) maxAbsCoord = abs;
      }
      const vk = `${v[0]},${v[1]},${v[2]}`;
      let id = verts.get(vk);
      if (id === undefined) {
        id = verts.size;
        verts.set(vk, id);
      }
      ids[t] = id;
    }

    const ax = tri[1][0] - tri[0][0], ay = tri[1][1] - tri[0][1], az = tri[1][2] - tri[0][2];
    const bx = tri[2][0] - tri[0][0], by = tri[2][1] - tri[0][1], bz = tri[2][2] - tri[0][2];
    const nx = ay * bz - az * by;
    const ny = az * bx - ax * bz;
    const nz = ax * by - ay * bx;
    const area2 = Math.hypot(nx, ny, nz);
    if (!(area2 > 0) || ids[0] === ids[1] || ids[1] === ids[2] || ids[2] === ids[0]) {
      degenerateTris++;
    }

    const rx = tri[0][0] - origin[0], ry = tri[0][1] - origin[1], rz = tri[0][2] - origin[2];
    volume += (rx * nx + ry * ny + rz * nz) / 6;

    for (let j = 0; j < 3; j++) {
      const u = ids[j], v = ids[(j + 1) % 3];
      const d = Math.hypot(
        tri[(j + 1) % 3][0] - tri[j][0],
        tri[(j + 1) % 3][1] - tri[j][1],
        tri[(j + 1) % 3][2] - tri[j][2]
      );
      if (d < minEdgeLen) minEdgeLen = d;
      const dk = `${u}->${v}`;
      dirEdges.set(dk, (dirEdges.get(dk) || 0) + 1);
      undirEdges.add(u < v ? `${u},${v}` : `${v},${u}`);
    }
  }

  let openEdges = 0;
  let nonManifoldEdges = 0;
  for (const ek of undirEdges) {
    const [u, v] = ek.split(',');
    const fwd = dirEdges.get(`${u}->${v}`) || 0;
    const rev = dirEdges.get(`${v}->${u}`) || 0;
    if (fwd === 1 && rev === 1) continue;
    if (fwd + rev === 1) openEdges++;
    else nonManifoldEdges++;
  }

  const V = verts.size;
  const E = undirEdges.size;
  const F = triCount;
  return {
    V,
    E,
    F,
    euler: V - E + F,
    volume,
    degenerateTris,
    openEdges,
    nonManifoldEdges,
    minEdgeLen,
    maxAbsCoord,
  };
}

function assertWatertightManifold(mesh, label) {
  const s = inspectManifold(mesh);
  assert.equal(s.degenerateTris, 0, `${label}: expected 0 degenerate triangles, got ${s.degenerateTris}`);
  assert.equal(s.openEdges, 0, `${label}: expected 0 open edges, got ${s.openEdges}`);
  assert.equal(s.nonManifoldEdges, 0, `${label}: expected 0 non-manifold edges, got ${s.nonManifoldEdges}`);
  assert.ok(s.volume > 0, `${label}: expected positive volume, got ${s.volume}`);
  return s;
}

function near(actual, expected, relTol = 1e-3, label = '') {
  const absTol = Math.max(1e-4, Math.abs(expected) * relTol);
  assert.ok(
    Math.abs(actual - expected) <= absTol,
    `${label}: ${actual} != ${expected} (diff=${Math.abs(actual - expected)}, tol=${absTol})`
  );
}

// 48-gon regular polygon area inscribed in ellipse (rx, ry)
function cyl48Area(rx, ry) {
  return 48 * 0.5 * rx * ry * Math.sin((2 * Math.PI) / 48);
}

// ---------------------------------------------------------------------------
// Double-Precision Orthogonal Rotation Helpers (Seam 2 Contract)
// ---------------------------------------------------------------------------

function matMul3(A, B) {
  const C = new Float64Array(9);
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 3; c++) {
      C[r * 3 + c] =
        A[r * 3 + 0] * B[0 * 3 + c] +
        A[r * 3 + 1] * B[1 * 3 + c] +
        A[r * 3 + 2] * B[2 * 3 + c];
    }
  }
  return C;
}

function rotAxis3(axis, rad) {
  const c = Math.cos(rad);
  const s = Math.sin(rad);
  if (axis === 0) return new Float64Array([1, 0, 0, 0, c, -s, 0, s, c]);
  if (axis === 1) return new Float64Array([c, 0, s, 0, 1, 0, -s, 0, c]);
  return new Float64Array([c, -s, 0, s, c, 0, 0, 0, 1]);
}

function orthonormalize3(M) {
  let c0 = [M[0], M[3], M[6]];
  const n0 = Math.hypot(c0[0], c0[1], c0[2]);
  c0 = [c0[0] / n0, c0[1] / n0, c0[2] / n0];

  let c1 = [M[1], M[4], M[7]];
  const d01 = c0[0] * c1[0] + c0[1] * c1[1] + c0[2] * c1[2];
  c1 = [c1[0] - d01 * c0[0], c1[1] - d01 * c0[1], c1[2] - d01 * c0[2]];
  const n1 = Math.hypot(c1[0], c1[1], c1[2]);
  c1 = [c1[0] / n1, c1[1] / n1, c1[2] / n1];

  const c2 = [
    c0[1] * c1[2] - c0[2] * c1[1],
    c0[2] * c1[0] - c0[0] * c1[2],
    c0[0] * c1[1] - c0[1] * c1[0],
  ];
  return new Float64Array([
    c0[0], c1[0], c2[0],
    c0[1], c1[1], c2[1],
    c0[2], c1[2], c2[2],
  ]);
}

function orthoMetrics(R) {
  let maxErr = 0;
  for (let i = 0; i < 3; i++) {
    for (let j = 0; j < 3; j++) {
      const dot =
        R[0 * 3 + i] * R[0 * 3 + j] +
        R[1 * 3 + i] * R[1 * 3 + j] +
        R[2 * 3 + i] * R[2 * 3 + j];
      const err = Math.abs(dot - (i === j ? 1 : 0));
      if (err > maxErr) maxErr = err;
    }
  }
  const det =
    R[0] * (R[4] * R[8] - R[5] * R[7]) -
    R[1] * (R[3] * R[8] - R[5] * R[6]) +
    R[2] * (R[3] * R[7] - R[4] * R[6]);
  return { maxErr, det };
}

function computePivot(mesh) {
  const lo = [Infinity, Infinity, Infinity];
  const hi = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i < mesh.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      const x = mesh[i + k];
      if (x < lo[k]) lo[k] = x;
      if (x > hi[k]) hi[k] = x;
    }
  }
  return [(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2];
}

function recomputeFromBaseMesh(baseMesh, rotMatrix, pivot) {
  const out = new Float32Array(baseMesh.length);
  const [px, py, pz] = pivot;
  for (let i = 0; i < baseMesh.length; i += 3) {
    const dx = baseMesh[i] - px;
    const dy = baseMesh[i + 1] - py;
    const dz = baseMesh[i + 2] - pz;
    out[i] = px + rotMatrix[0] * dx + rotMatrix[1] * dy + rotMatrix[2] * dz;
    out[i + 1] = py + rotMatrix[3] * dx + rotMatrix[4] * dy + rotMatrix[5] * dz;
    out[i + 2] = pz + rotMatrix[6] * dx + rotMatrix[7] * dy + rotMatrix[8] * dz;
  }
  return out;
}

// ---------------------------------------------------------------------------
// Test 1: Seam 1 Public API Freeze & Immutability
// ---------------------------------------------------------------------------

test('Seam 1: FormNoteSolid surface is frozen and preserves input Float32Array immutability', async () => {
  assert.ok(Object.isFrozen(Solid), 'window.FormNoteSolid must be Object.freeze()d');
  assert.deepEqual(Object.keys(Solid).sort(), ['apply', 'stl']);

  const box = makeBox([10, -20, 30], [12, 12, 12]);
  const snapshot = box.slice();
  const out = await apply(box, {
    op: 'cut',
    shape: 'box',
    center: [10, -20, 30],
    size: [4, 4, 20],
  });
  assert.deepEqual(box, snapshot, 'apply() must not mutate input Float32Array');

  const blob = stl(out);
  assert.equal(blob.type, 'model/stl');
  const buf = await blob.arrayBuffer();
  const dv = new DataView(buf);
  const triCount = dv.getUint32(80, true);
  assert.equal(triCount, out.length / 9);
  assert.equal(buf.byteLength, 84 + triCount * 50);
});

// ---------------------------------------------------------------------------
// Test 2: Requirement 1 — Large Offset (|origin| <= 1e4 mm), Scale-Adaptive
// Vertex Snapping & Narrow-Edge Collapse (tol >= max(4e-9, 8 * ULP))
// ---------------------------------------------------------------------------

test('Seam 1 Defense [1]: |origin|=1e4mm sub-ULP & near-coplanar perturbations snap cleanly into zero-degenerate closed manifold', async () => {
  const origin = [-9998.5, 9999.25, -9997.75];
  const worldUlp = ulp32(10000);
  const adaptiveTol = Math.max(4e-9, 8 * worldUlp);
  assert.ok(adaptiveTol >= 8 * worldUlp && adaptiveTol >= 4e-9);

  const base = makeBox(origin, [20, 20, 20]);

  // Perturb tool boundary by sub-ULP (0.5 ULP) and few-ULP (3 ULP) offsets relative to box face
  const faceX = origin[0] + 10;
  const perturbedCut = await apply(base, {
    op: 'cut',
    shape: 'box',
    center: [faceX - 3 + 0.5 * worldUlp, origin[1] + 3 * worldUlp, origin[2]],
    size: [6, 8, 20 + 2 * worldUlp],
  });
  const s1 = assertWatertightManifold(perturbedCut, '1e4mm sub-ULP box cut');
  assert.equal(s1.euler, 2, 'corner notch cut should preserve genus-0 Euler characteristic');
  near(s1.volume, 20 * 20 * 20 - 6 * 8 * 20, 2e-3, '1e4mm sub-ULP box cut volume');

  // Follow up with a 48-gon cylinder add shifted by 2 * ULP from top face
  const cylAdd = await apply(perturbedCut, {
    op: 'add',
    shape: 'cylinder',
    center: [origin[0] - 4, origin[1] - 4, origin[2] + 10 + 2 * worldUlp],
    size: [6, 6, 8],
  });
  const s2 = assertWatertightManifold(cylAdd, '1e4mm perturbed 48-gon cylinder add');
  assert.equal(s2.euler, 2, 'boss add should remain genus-0');
  const expectedAddVol = s1.volume + cyl48Area(3, 3) * 4;
  near(s2.volume, expectedAddVol, 2e-3, '1e4mm perturbed 48-gon cylinder add volume');

  // Verify binary STL export succeeds on the extreme-offset result
  const blob = stl(cylAdd);
  assert.equal(blob.type, 'model/stl');
  assert.equal(blob.size, 84 + (cylAdd.length / 9) * 50);
});

// ---------------------------------------------------------------------------
// Test 3: Requirement 2 — 48-gon Cylinder & Box Continuous Add/Cut Chain
// (Euler Characteristic chi = 2 - 2g & Watertightness)
// ---------------------------------------------------------------------------

test('Seam 1 Defense [2]: 48-gon cylinder & box continuous add/cut chain preserves Euler characteristic (g=0->1->2->0) and watertightness', async () => {
  const origin = [-8400, 9100, -7600];
  let mesh = makeBox(origin, [40, 24, 16]);
  let st = assertWatertightManifold(mesh, 'initial box');
  assert.equal(st.euler, 2, 'initial box must have chi=2 (g=0)');
  near(st.volume, 40 * 24 * 16, 1e-4, 'initial box volume');

  // Step 1: 1st 48-gon cylinder through-hole -> genus 1 (chi = 0)
  mesh = await apply(mesh, {
    op: 'cut',
    shape: 'cylinder',
    center: [origin[0] - 10, origin[1], origin[2]],
    size: [8, 8, 24],
  });
  st = assertWatertightManifold(mesh, 'step 1: 1st through-hole');
  assert.equal(st.euler, 0, 'single through-hole must have chi=0 (g=1)');
  const holeArea = cyl48Area(4, 4);
  near(st.volume, 40 * 24 * 16 - holeArea * 16, 1e-3, 'step 1 volume');

  // Step 2: 2nd disjoint 48-gon cylinder through-hole -> genus 2 (chi = -2)
  mesh = await apply(mesh, {
    op: 'cut',
    shape: 'cylinder',
    center: [origin[0] + 10, origin[1], origin[2]],
    size: [8, 8, 24],
  });
  st = assertWatertightManifold(mesh, 'step 2: 2nd through-hole');
  assert.equal(st.euler, -2, 'two disjoint through-holes must have chi=-2 (g=2)');
  near(st.volume, 40 * 24 * 16 - 2 * holeArea * 16, 1e-3, 'step 2 volume');

  // Step 3: Box add (rib across top, not sealing holes) -> still genus 2 (chi = -2)
  mesh = await apply(mesh, {
    op: 'add',
    shape: 'box',
    center: [origin[0], origin[1] + 9, origin[2] + 10],
    size: [36, 4, 4],
  });
  st = assertWatertightManifold(mesh, 'step 3: top rib box add');
  assert.equal(st.euler, -2, 'non-sealing rib add must preserve chi=-2 (g=2)');
  near(st.volume, 40 * 24 * 16 - 2 * holeArea * 16 + 36 * 4 * 4, 1e-3, 'step 3 volume');

  // Step 4: Box cut (blind pocket on bottom) -> still genus 2 (chi = -2)
  mesh = await apply(mesh, {
    op: 'cut',
    shape: 'box',
    center: [origin[0], origin[1] - 9, origin[2] - 7],
    size: [12, 4, 4],
  });
  st = assertWatertightManifold(mesh, 'step 4: blind pocket box cut');
  assert.equal(st.euler, -2, 'blind pocket cut must preserve chi=-2 (g=2)');

  // Step 5: Plug both holes with a solid box add -> back to genus 0 (chi = 2)
  mesh = await apply(mesh, {
    op: 'add',
    shape: 'box',
    center: [origin[0], origin[1], origin[2]],
    size: [32, 12, 16],
  });
  st = assertWatertightManifold(mesh, 'step 5: plug holes back to genus 0');
  assert.equal(st.euler, 2, 'plugging both holes must restore chi=2 (g=0)');
  assert.ok(st.F <= 32000, `triangle count ${st.F} must stay within MAX=32000`);
});

// ---------------------------------------------------------------------------
// Test 4: Requirement 3a — Base Mesh + Orthogonal Rotation Matrix
// Repeated Re-computation (Zero 1-ULP Cumulative Cracks)
// ---------------------------------------------------------------------------

test('Seam 1 Defense [3a]: baseMesh + orthogonal rotMatrix 100x rotations produce zero 1-ULP cracks and stay boolean-ready', async () => {
  const origin = [250, -180, 90];
  const baseBox = makeBox(origin, [24, 18, 12]);
  const baseMesh = await apply(baseBox, {
    op: 'cut',
    shape: 'cylinder',
    center: origin,
    size: [8, 8, 20],
  });
  const baseStats = assertWatertightManifold(baseMesh, 'baseMesh with through-hole');
  assert.equal(baseStats.euler, 0, 'baseMesh with through-hole must have chi=0');

  const pivot = computePivot(baseMesh);

  // Part A: 72 x 5-degree rotations around Z (exact 360 deg) -> must return bit-exact to baseMesh
  let rot360 = new Float64Array([1, 0, 0, 0, 1, 0, 0, 0, 1]);
  const step5 = rotAxis3(2, (5 * Math.PI) / 180);
  for (let i = 0; i < 72; i++) {
    rot360 = orthonormalize3(matMul3(step5, rot360));
  }
  const m360 = orthoMetrics(rot360);
  assert.ok(m360.maxErr < 1e-14, `360-deg ortho error too high: ${m360.maxErr}`);
  assert.ok(Math.abs(m360.det - 1) < 1e-14, `360-deg det drift: ${m360.det}`);

  const returned = recomputeFromBaseMesh(baseMesh, rot360, pivot);
  let maxCoordDiff = 0;
  for (let i = 0; i < baseMesh.length; i++) {
    const diff = Math.abs(returned[i] - baseMesh[i]);
    if (diff > maxCoordDiff) maxCoordDiff = diff;
  }
  assert.equal(maxCoordDiff, 0, `360-deg roundtrip via baseMesh must have 0 ULP drift, got ${maxCoordDiff}`);

  // Part B: 100 consecutive multi-axis non-cardinal rotations
  let rot = new Float64Array([1, 0, 0, 0, 1, 0, 0, 0, 1]);
  const angles = [0.17, -0.23, 0.31];
  for (let i = 0; i < 100; i++) {
    const delta = rotAxis3(i % 3, angles[i % 3]);
    rot = orthonormalize3(matMul3(delta, rot));
  }
  const m100 = orthoMetrics(rot);
  assert.ok(m100.maxErr < 1e-14, `100x ortho error too high: ${m100.maxErr}`);
  assert.ok(Math.abs(m100.det - 1) < 1e-14, `100x det drift: ${m100.det}`);

  const rotatedMesh = recomputeFromBaseMesh(baseMesh, rot, pivot);
  const rotStats = assertWatertightManifold(rotatedMesh, '100x rotated mesh');
  assert.equal(rotStats.euler, baseStats.euler, '100x rotation must preserve Euler characteristic');
  near(rotStats.volume, baseStats.volume, 1e-4, '100x rotation must preserve volume');

  // Verify the 100x-rotated mesh is directly accepted by FormNoteSolid.apply() and stl()
  const postCut = await apply(rotatedMesh, {
    op: 'cut',
    shape: 'box',
    center: [pivot[0] + 6, pivot[1], pivot[2]],
    size: [6, 6, 30],
  });
  assertWatertightManifold(postCut, 'boolean cut after 100x lossless rotation');
  const blob = stl(postCut);
  assert.equal(blob.type, 'model/stl');
});

// ---------------------------------------------------------------------------
// Test 5: Requirement 3b — Safe Rejection Contract for MAX = 32000 Limit
// & Degenerate / Malformed Input Triangles
// ---------------------------------------------------------------------------

test('Seam 1 Defense [3b]: safe rejection of >32000 triangles, degenerate triangles, non-manifold/open/inverted meshes, and invalid tool opts', async () => {
  const validBox = makeBox([0, 0, 0], [10, 10, 10]);
  const validOpts = { op: 'cut', shape: 'box', center: [0, 0, 0], size: [4, 4, 20] };

  // 1. Triangle count limits: 0 triangles, non-multiple of 9, and MAX+1 (32001) triangles
  const overMax = new Float32Array(9 * 32001);
  for (const bad of [new Float32Array(0), new Float32Array(10), overMax]) {
    assert.throws(() => stl(bad), /1–32000/);
    await assert.rejects(apply(bad, validOpts), /1–32000/);
  }

  // 2. Degenerate triangle: collinear vertices (3 distinct points on X axis)
  const collinear = validBox.slice();
  collinear[0] = 0; collinear[1] = 0; collinear[2] = 0;
  collinear[3] = 1; collinear[4] = 0; collinear[5] = 0;
  collinear[6] = 2; collinear[7] = 0; collinear[8] = 0;
  assert.throws(() => stl(collinear), /Degenerate/);
  await assert.rejects(apply(collinear, validOpts), /Degenerate/);

  // 3. Degenerate triangle: repeated vertex (v0 === v1)
  const repeatedVert = validBox.slice();
  repeatedVert[3] = repeatedVert[0];
  repeatedVert[4] = repeatedVert[1];
  repeatedVert[5] = repeatedVert[2];
  assert.throws(() => stl(repeatedVert), /Degenerate/);
  await assert.rejects(apply(repeatedVert, validOpts), /Degenerate/);

  // 4. Open mesh (missing 1 triangle)
  const openMesh = validBox.slice(9);
  assert.throws(() => stl(openMesh), /Open mesh/);
  await assert.rejects(apply(openMesh, validOpts), /Open mesh/);

  // 5. Inverted winding (negative volume)
  const inverted = new Float32Array(validBox.length);
  for (let i = 0; i < validBox.length; i += 9) {
    // Swap v1 and v2 to flip triangle winding
    inverted.set(validBox.subarray(i, i + 3), i);
    inverted.set(validBox.subarray(i + 6, i + 9), i + 3);
    inverted.set(validBox.subarray(i + 3, i + 6), i + 6);
  }
  assert.throws(() => stl(inverted), /positive volume/);
  await assert.rejects(apply(inverted, validOpts), /positive volume/);

  // 6. Non-finite & excessive coordinates (|x| > 1e12)
  for (const badVal of [NaN, Infinity, -Infinity, 1e13, -1e13]) {
    const badCoord = validBox.slice();
    badCoord[0] = badVal;
    assert.throws(() => stl(badCoord), /Invalid or excessive coordinate/);
    await assert.rejects(apply(badCoord, validOpts), /Invalid or excessive coordinate/);
  }

  // 7. Invalid tool options & feature-too-small guard
  const badToolPatches = [
    { op: 'intersect' },
    { shape: 'cone' },
    { size: [0, 4, 4] },
    { size: [-2, 4, 4] },
    { size: [1e-8, 4, 4] }, // < scale * 1e-7
    { center: [1e13, 0, 0] },
    { center: [0, NaN, 0] },
  ];
  for (const patch of badToolPatches) {
    await assert.rejects(apply(validBox, { ...validOpts, ...patch }));
  }
});
