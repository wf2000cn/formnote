# FormNote (构语) — Pure-Offline 3D Review & Lightweight Boolean Workbench

[简体中文](README.md) | **English**

**Try the Live Browser Demo (100% Offline, Nothing Uploaded):** [wf2000cn.github.io/formnote](https://wf2000cn.github.io/formnote/)

**FormNote** is a **pure-offline, zero-dependency** 3D model review and lightweight single-part boolean editing workbench, paired with a standard-library Python CAD revision planner CLI (`plan.py`), a loopback-only single-instance local session gateway (`formnote view`), and an **AI Agent Skill** (`skill/formnote/`).

> **Why FormNote?**
> In mechanical design, 3D printing, and AI-assisted CAD workflows (OpenSCAD / CadQuery / FreeCAD / Build123d), reviewers need a fast way to inspect STL / OBJ / 3MF assemblies without installing heavy CAD suites or uploading confidential models to the cloud — and without trying to describe 3D coordinates in plain text. FormNote lets you click directly on 3D surfaces to drop numbered notes, directional move arrows, target-distance checks, or quick boolean edits, exports structured `cad-review/2` JSON, and turns it into part-specific `formnote-plan/1` revision proposals via `formnote plan` — **never mutating your original CAD source files**.

![FormNote Interactive Walkthrough](docs/screenshots/demo-walkthrough.gif)

---

## Key Highlights

- **100% Offline & Zero External Dependencies**: Open `index.html` locally (or via `formnote view`) with no CDN, no account, and no cloud uploads. The CLI and local gateway run strictly on the Python 3 standard library (`python3 -I` isolated mode).
- **Structured 3D Review (`cad-review/2`)**: Load single or multi-part STL (ASCII/Binary), OBJ, and 3MF assemblies; place surface notes, directional move arrows (`+X/-X/+Y/-Y/+Z/-Z/±N`), two-point measurements with optional `targetDistance`, part visibility/isolation, and preview translation offsets.
- **Built-In Manifold Boolean Kernel (`vendor/solid-tools.js`)**: Pure client-side closed-manifold box/cylinder cut & add boolean engine with lossless orthogonal rotation, simultaneous RGB XYZ translation arrows + rotation rings, dual Canvas / Three.js WebGL 3D wireframe preview, undo/redo, and binary STL export.
- **Human-in-the-Loop AI Agent Workflow**: Any CLI-capable AI Agent can launch `formnote view part_a.stl part_b.stl` to present models for visual inspection, receive your exported `cad-review/2` review JSON, and run `formnote plan --baseline <baseline.json> -- <review.json>` to get verified millimeter-exact revision proposals before modifying a CAD copy.

```mermaid
flowchart LR
  A["Local 3D Models (STL / OBJ / 3MF)"] -->|"formnote view"| B["Offline 3D Review & Boolean Workbench"]
  B -->|"Surface Notes / Arrows / Target Distance"| C["cad-review/2 Review JSON"]
  C -->|"formnote plan --baseline"| D["formnote-plan/1 Revision Proposals"]
  D -->|"Confirm & Edit CAD Copy"| E["Updated Model Re-Verification"]
  B -.->|"Single-Part Boolean Edit (Copy Only)"| F["Export Binary STL"]
```

---

## Screenshots

### 1. Assembly Review, Surface Notes, Directional Move Arrows & Target Measurements
Inspect multi-part assemblies with automatic part tinting, numbered surface pins, directional move arrows (`#1 · 4.00 mm`), target-distance callouts (`15.00 mm → 2.00 mm`), and cut/add preview boxes.

![Assembly review with surface notes, directional arrow, and target distance](docs/screenshots/01-review-workbench.png)

### 2. Single-Part Edit Workbench: Combined XYZ Gizmo & Live 3D Boolean Wireframe
Simultaneous RGB XYZ translation arrows and rotation rings with live 3D cut/add box or 48-gon cylinder wireframe preview across both Canvas and Three.js WebGL renderers.

![Single-part boolean editor with XYZ gizmo and cylinder cut wireframe](docs/screenshots/02-boolean-editor-gizmo.png)

### 3. Real-Time Manifold Boolean Result & Bilingual UI (Chinese / English)
Apply closed-manifold boolean cuts or additions directly in the browser, inspect triangle counts in real time, export binary STL, and switch seamlessly between English and Chinese UI.

![Boolean cut result and English UI](docs/screenshots/03-boolean-result-en.png)

---

## Quick Start

### 1. Install Global CLI & AI Agent Skill (Symlink, Zero Build)

```sh
git clone https://github.com/wf2000cn/formnote.git ~/.local/share/formnote
~/.local/share/formnote/install.sh
~/.local/share/formnote/install.sh --check
```

This creates two idempotent symlinks:
- CLI: `~/.local/bin/formnote` → `~/.local/share/formnote/bin/formnote`
- Agent Skill: `~/.agents/skills/formnote` → `~/.local/share/formnote/skill/formnote`

> **Mount the Skill to additional local AI Agents** (e.g., Claude Code, Codex, WorkBuddy, Trae):
> ```sh
> FORMNOTE_SKILLS_DIR=~/.claude/skills ~/.local/share/formnote/install.sh
> FORMNOTE_SKILLS_DIR=~/.codex/skills ~/.local/share/formnote/install.sh
> ```

### 2. Launch 3D Review & Generate Revision Plans

```sh
# Open one or more local .stl / .json files in the single-instance local viewer
formnote view housing_base.stl front_bezel.stl
formnote view housing_base.stl front_bezel.stl review.json --title "Enclosure Rev2"

# Headless / script mode (prints http://127.0.0.1:18765/?session=<sid> without opening a browser)
formnote view housing_base.stl --no-open

# Turn an exported cad-review/2 JSON into part-specific revision proposals (with strict baseline check)
formnote plan --baseline candidate-baseline.json -- review.json

# Manage the local loopback session gateway
formnote status --json
formnote restart
formnote stop
```

### 3. Explicit One-Command Upgrade (100% Offline Normal Execution)

Normal `view` / `plan` / `serve` / `status` commands **never** make outbound network requests. When you explicitly want to pull the latest release:

```sh
formnote update --check   # Check whether upstream commits are available
formnote update           # Fast-forward Git update & auto-restart running gateway
```

---

## Security Boundaries & Hard Resource Limits

- **Loopback-only session gateway**: `/api/health`, `/api/sessions`, and `/api/shutdown` accept loopback clients (`127.0.0.1` / `::1`) only, stream whitelisted regular files via `realpath`, never expose host absolute paths to the browser, and block cross-origin browser CSRF on `/api/shutdown` (`Origin` rejection + `X-FormNote-Control: shutdown`).
- **Geometry & file budgets**:
  - Review assembly import: `<= 1,000,000` triangles, `<= 128 MiB` model file, `<= 2,048` parts (models `> 32,000` triangles auto-switch to Three.js WebGL).
  - Single-part boolean editing: `<= 32,000` triangles (`MAX = 32000`); high-poly parts still support viewing, lossless rotation, and binary STL export.
  - Review / baseline JSON (`plan.py`): regular UTF-8 JSON `<= 8 MiB` (`8 * 1024**2` bytes); duplicate keys and `NaN`/`Infinity` are rejected with exit code `2`.
- **Zero `innerHTML` injection**: All untrusted strings (filenames, `partId`, part names, note text, arrow notes) are rendered exclusively via `textContent` / safe DOM APIs.

---

## Verification Suite

Run the full automated regression and contract gate (zero external packages required; Node.js 18+, Python 3.8+, and local Chrome/Chromium for browser tests):

```sh
python3 -I build_viewer.py --check \
  && python3 -I -m unittest discover -s tests -p 'test_*.py' \
  && python3 -I tests/verify_repo_contracts.py \
  && node --test solid-tools.test.cjs tests/solid-tools-extreme.test.cjs tests/solid-manifold-defense.test.cjs tests/viewer-i18n-drawer-malformed.test.cjs
```

---

## License

Released under the **MIT License** — see [LICENSE](LICENSE).

Third-party bundled runtime: `vendor/three.min.js` (Three.js), also licensed under the **MIT License** (see `vendor/three-LICENSE`).
