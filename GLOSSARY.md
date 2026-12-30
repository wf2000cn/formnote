# FormNote 领域词典与跨模块窄契约（GLOSSARY & Narrow Contract Seams）

> 本文档冻结 FormNote 离线 3D 审阅与轻量化布尔编辑工作台（M3 双端封版及 M4 本地单实例会话网关 / 全局 CLI 扩展）的核心领域术语、唯一真源规则与七大跨模块窄契约（Seam 1–7）。后续所有演进与重构均须严格遵守本契约，确保纯离线、零新增依赖与外部行为 100% 兼容。

---

## 0. 真源与构建同步约束（Single Source of Truth）

- **唯一真源**：仓库根目录 [index.html](index.html) 与 [vendor/solid-tools.js](vendor/solid-tools.js)（以及同目录离线运行库 [vendor/three.min.js](vendor/three.min.js)、[vendor/three-LICENSE](vendor/three-LICENSE)）。
- **技能包同步**：[skill/formnote/assets/viewer/](skill/formnote/assets/viewer/) 下的 `index.html` 与 `vendor/solid-tools.js` 必须与根目录真源保持字节级一致（SHA-256 完全一致，`cmp -s` 通过）。
- **离线、零私有外部路径与默认 Demo**：严格纯离线、零新增外部依赖；仓库源码与同步产物严禁包含本机绝对路径、私有外部路径或外网资源引用（零私有外部路径不变量）。[index.html](index.html) 内置默认 Demo `DEFAULT` 的零件顺序与 ID 恒为 `['Jade', 'Amber']`，由 [build_viewer.py](build_viewer.py) 与 [tests/verify_repo_contracts.py](tests/verify_repo_contracts.py) 强制校验。
- **几何规模分层硬指标**：
  - **单件布尔编辑**：单零件三角面数 `<= 32,000`（`MAX = 32000`）。
  - **渲染分层**：Canvas 软光栅推荐 `<= 250,000` 面；当导入模型整装三角面数 `> 32,000` 面时自动切换至 Three.js WebGL 模式。
  - **审阅导入上限**：整装总三角面数 `<= 1,000,000`（`maxTriangles = 1000000`），模型单文件体积 `<= 128 MiB`，最大零件数 `<= 2,048`（`maxParts = 2048`）；`plan.py` 审阅/基线 JSON 输入 `<= 8 MiB`（`8 * 1024**2` 字节）。

---

## Seam 1：Float32 安全布尔契约（`vendor/solid-tools.js`）

- **模块边界**：`window.FormNoteSolid = Object.freeze({ apply, stl })`
  - `apply(positions: Float32Array, opts: { op: 'cut' | 'add', shape: 'box' | 'cylinder', center: [x,y,z], size: [sx,sy,sz] }) => Promise<Float32Array>`
  - `stl(positions: Float32Array) => Blob`（`type: 'model/stl'`，二进制 little-endian）
- **输入与输出不变量**：
  - 输入 `positions` 保持不可变（Immutability），长度须为 `9` 的正整数倍且 `<= 9 * 32000`，所有坐标有限且 `|x| <= 1e12`。
  - 输入与输出网格均须通过流形与体积校验（`inspect`）：闭合流形（每条无向边恰好被两个方向相反的三角面共享）、零退化三角形、正向外法线且总体积 `> 0`。
  - 布尔结果为空或超复杂度/超面数上限时必须明确 reject，严禁返回损坏网格。
- **Float32 量化安全防线**：
  - 在将双精度 BSP/缝合结果量化输出为 `Float32Array` 之前，必须执行**尺度自适应顶点吸附与窄边折叠**。
  - 吸附与缝合容差下界须满足：`tol >= max(4e-9, 8 * ULP)`（其中 `ULP` 按当前模型包围盒与世界坐标量级动态计算）。
  - 必须确保在世界坐标大偏移（`|origin| <= 1e4 mm`）及 48 边形圆柱（`ring.length === 48`）连续布尔运算下，输出仍为闭合流形、零退化面、零 T-junction。

---

## Seam 2：单件编辑工作台无损旋转与基准网格缓存契约（`index.html` 几何变换层）

- **问题域**：直接对 `Float32Array` 顶点反复就地乘以旋转矩阵会在多次旋转后累积 `1 ULP` 舍入误差，导致闭合网格出现裂隙、非流形退化或旋转枢轴漂移。
- **基准网格缓存数据结构（工作副本零件 `part`）**：
  - `baseMesh: Float32Array`：当前连续旋转序列的不可变**基准网格（Base Mesh）**，长度与 `part.a` 一致。进入单件编辑工作台时初始化为 `part.original.a`，每次布尔运算成功提交或零件重置时同步刷新。
  - `rotMatrix: Float64Array | number[9]`：3×3 行优先双精度**正交旋转矩阵**（初始为单位矩阵 `I = [1,0,0, 0,1,0, 0,0,1]`），表示自 `baseMesh` 起累积的纯旋转变换；双精度矩阵乘法后须保持正交约束（`R^T R = I`、`det(R) = +1`，必要时执行 Gram-Schmidt 重正交化以抑制浮点漂移）。
  - `rotPivot: [px, py, pz]`：与 `baseMesh` 绑定的零件局部坐标旋转枢轴（默认取 `baseMesh` 包围盒中心），确保多轮连续旋转围绕恒定枢轴计算。
  - `a: Float32Array`：由基准网格与正交旋转矩阵派生的当前只读顶点缓冲，公式为 `v' = rotPivot + rotMatrix * (v_base - rotPivot)`（在 IEEE 754 `Float64` 下计算后一次性量化写入新分配的 `Float32Array`），供 Canvas/Three.js 渲染、表面拾取（`pick`）、布尔引擎输入与 STL 导出统一消费。
- **状态流转与快照不变量**：
  - **无损旋转拖拽**：每次旋转交互（`axes` 旋转环拖拽）基于拖拽起点记录的 `rotMatrix` 左乘当次轴角增量矩阵 `R_delta` 得到新 `rotMatrix`，再从 `baseMesh` + `rotMatrix` + `rotPivot` 一次性重算 `part.a`，严禁在已旋转的 `Float32Array` 顶点上迭代累加。
  - **布尔提交与重置**：`solidApply` 以当前 `part.a.slice()` 为输入；成功后将返回的新流形网格同时写入 `part.a` 与 `part.baseMesh`，并将 `rotMatrix` 重置为单位矩阵 `I`、`rotPivot` 同步更新为新网格包围盒中心。`solidReset` 同步恢复 `a = baseMesh = original.a`、`rotMatrix = I`、`rotPivot` 与 `t = original.t.slice()`。
  - **撤销/重做快照（`partState` / `stepPart`）**：单件编辑历史栈必须完整快照 `{ a, baseMesh, rotMatrix, rotPivot, t }`（`rotMatrix`、`rotPivot`、`t` 深拷贝，`a` 与 `baseMesh` 遵循不可变替换语义），确保撤销/重做后继续旋转仍保持无损。
  - **坐标系与流形不变量**：旋转前后的包围盒、表面拾取、测距、工具体定位与布尔工具输入保持同一零件局部坐标系约定（`assembled-before-review-translation` 基准语义），杜绝多次旋转产生 `1 ULP` 裂隙。

---

## Seam 3：3D 预览交互、工具体线框叠加层、视觉色板、双语词典与 DOM 安全契约（`index.html`）

- **Canvas / Three.js 工具体 3D 线框叠加层渲染契约（60fps）**：
  - **触发条件与数据源**：仅在单件编辑工作台（`review !== null`）且激活零件 `target` 存在并可见（`target.visible === true`）时绘制；参数实时读取当前工具状态：`op`（`#solidOp`：`cut` | `add`）、`shape`（`#solidShape`：`box` | `cylinder`）、`center`（`target.center`，零件局部坐标 mm）与 `size`（`target.size`，XYZ 全尺寸 mm；圆柱模式下 X/Y 为直径、Z 为高度）。当 `center` 或 `size` 含非有限值或非正尺寸时静默跳过绘制，不得抛出异常。
  - **双渲染一致叠加机制**：无论处于 Canvas 软渲染模式（`usingGPU === false`）还是 Three.js WebGL 模式（`usingGPU === true`），工具体 3D 线框均通过顶部 2D 叠加画布 `#cv` 的 `overlay()` 在主模型绘制后渲染（Three.js 模式下 `#gl` 渲染 3D 网格、`#cv` 清屏后执行 `overlay()` 与 `markers()`），与 `cam = { R, U, F, s, w, h }` 及 `screen({ partId, xyz })` 共享同一正交投影矩阵，保证双渲染模式像素级对齐、无 WebGL 资源泄漏，且 `render(true)` 表面拾取路径不干扰像素缓冲。
  - **几何线框拓扑**：
    - `box`：绘制 `center ± size/2` 定义的 8 角点与 12 条棱边。
    - `cylinder`（Z 轴对齐）：绘制上下两个端面闭合环（半轴 `rx = size[0]/2`、`ry = size[1]/2`，端面高度 `center[2] ± size[2]/2`，采样分段 `>= 32`，推荐 48 段与布尔核对齐）及至少 4 条沿 Z 轴的竖向母线，完整表达圆柱轮廓与高度。
  - **实时响应与语义色**：修改 `#solidOp`、`#solidShape`、`#solidCenter`、`#solidSize`、点击表面定位中心、切换/平移/旋转零件或变换相机视角时，须经 `draw()`（`requestAnimationFrame` 合批）以 60fps 实时重绘，不阻塞主线程交互；线框语义色严格复用 `cut`（`#ff9a79`）与 `add`（`#9affca`），并确保与暗色背景及 `#axes` 变换手柄视觉分层清晰。
- **70 / 20 / 10 暗色分层色板**：
  - **70% 背景层**：`#101719` / `#151e21`
  - **20% 控件层**：`#212e32` / `#364449`
  - **10% 语义色层**：
    - 主强调色：`#a1ebce`
    - 切除（Cut）：`#ff9a79`
    - 加料（Add）：`#9affca`
    - 测距（Measure）：`#ffe690`
    - XYZ 坐标轴：`#ff6969`（X） / `#51dc88`（Y） / `#65a8ff`（Z）
- **双语词典（`catalog`）100% 覆盖**：
  - 所有界面静态文案、动态提示、错误反馈与按钮标签 100% 录入 `catalog` 中英双语词典，严禁在业务逻辑中硬编码未登记的裸文案，确保中/英文切换零漏翻。
- **窄屏抽屉交互状态机契约（`@media (max-width: 720px)`）**：
  - **状态同步**：窄屏模式（`compact.matches`）下侧边控制栏以抽屉形态呈现，展开/收起状态由 `main.classList.contains('drawer')` 与 `#railToggle` 的 `aria-expanded` 属性（`'true'` / `'false'`）通过 `drawer(open)` 原子同步。
  - **状态流转**：点击 `#railToggle` 切换抽屉开关；抽屉展开时按下 `Escape` 键自动收起；进入单件编辑工作台（`review !== null`）时在窄屏下自动展开抽屉，退出编辑返回审阅模式（`review === null`）时自动收起，避免窄屏 3D 视口与工具面板互遮。
- **DOM 注入安全契约**：
  - 严禁将任何外部数据（文件名、零件 ID/名称、审阅备注 `note`、方向箭头 `arrows[].note`、导入 JSON 字段等）直接拼入 `innerHTML`；所有动态文本必须通过 `textContent` 或安全的 DOM 节点 API 渲染。
- **方向箭头与目标测距交互契约（`arrows` / `measurements[].targetDistance`）**：
  - **方向箭头（`arrows`）**：支持在模型表面锚点创建方向箭头以表达期望移动方向与位移量，单条结构为 `{ id, partId, xyz, direction, distance, note }`（`direction` 为有限非零三维向量，`distance > 0` 为目标位移 mm，`note` 为不受信任备注文本）；Canvas 与 Three.js 双渲染模式下统一经 `#cv` 2D 叠加层按正交投影绘制，相关标签与提示 100% 录入 `catalog` 双语词典。
  - **目标测距（`measurements[].targetDistance`）**：测距条目支持可选的有限非负目标距离 `targetDistance`（mm），在 3D 视口标签与审阅清单中与当前实测 `distance` 并列呈现，未设置时保持原有测距展示不变。

---

## Seam 4：`plan.py` CLI 审阅计划与 `--baseline` 对比契约（`skill/formnote/scripts/plan.py`）

- **运行环境与输入上限**：
  - 严格兼容 Python 隔离模式：`python3 -I skill/formnote/scripts/plan.py ...`，仅使用标准库，零第三方依赖。
  - 输入审阅 JSON 文件必须为常规文件且单文件输入体积 `<= 8 MiB`（`8 * 1024**2` 字节），拒绝重复 JSON 键与非有限浮点数（`NaN` / `Infinity`）。
- **Schema 与强校验**：
  - 输入协议：`schema == 'cad-review/2'`、`units == 'mm'`、`space == 'assembled-before-review-translation'`。
  - 输出协议：`schema == 'formnote-plan/1'`，只读输出修订提案（`proposals`）与人工审批门禁（`gates`），`ensure_ascii=True` 且 `allow_nan=False`。
  - **`cad-review/2` 向后兼容可选字段契约（v1.2.0 冻结）**：
    - `arrows`（可选数组，缺省视为 `[]`）：元素结构为 `{ id, partId, xyz, direction, distance, note }`，强校验 `id` 为正整数且在 `arrows` 内唯一、`partId` 命中 `parts`、`xyz` 与 `direction` 为有限 3 元向量且 `||direction|| > 0`、`distance` 为有限正数（mm）、`note` 为字符串；在 `formnote-plan/1` 中生成 `kind == 'propose_directional_move'` 提案（含 `arrowId`、`anchor`、`direction`、`distance`、`untrustedNote`）。
    - `measurements[].targetDistance`（可选数值，缺省忽略）：若存在须为有限非负浮点数（`>= 0`，单位 mm），在 `verify_distance` 提案中透传 `targetDistance`；未提供时保持原有 `verify_distance` 输出结构 100% 向后兼容。
- **`--baseline` 候选模型基线对比契约**：
  - 强校验待审阅导出与候选模型基线导出的 `modelKey`、`units`、`space` 以及有序 `partId` 列表（含类型与顺序）完全一致；任一不匹配时以非零退出码（`2`）拒绝。
  - 解耦候选模型与审阅导出之间的 `filename` 差异：当核心身份（`modelKey`、`units`、`space` 与有序 `partId`）一致而仅文件名不同时，允许通过并将 `baseline` 标记为 `viewer_identity_matches_filename_differs_not_proof_of_provenance`，在输出 JSON 中附带 `baselineFilename` 与 `warnings`，同时向 `stderr` 输出规范提示文案（`Note: Candidate baseline filename differs from review filename ...`）。

---

## Seam 5：STL / OBJ / 3MF 外部不受信任输入安全解析边界（`index.html` 模型解析层）

- **规模与资源分层上限**：
  - 单件布尔编辑三角面数 `<= 32,000`（`MAX = 32000`）；Canvas 软光栅推荐 `<= 250,000` 面（整装 `> 32,000` 面时自动切换至 Three.js WebGL 渲染）；审阅导入整装总三角面数 `<= 1,000,000`（`maxTriangles = 1000000`）、单文件体积 `<= 128 MiB`、整装零件数 `<= 2,048`（`maxParts = 2048`）；3MF（ZIP）解压与二进制 STL/文本 OBJ 解析须受尺寸与面数上限约束，防止畸形输入导致内存耗尽。
- **确定性降级报错**：
  - 对损坏、截断、非法二进制长度、越界顶点索引、非有限坐标、空几何/零三角面或非闭合/退化流形输入，解析器与几何核必须确定性拒绝并输出已登记至 `catalog` 的本地化错误提示，同时保持既有场景与编辑状态无损，严禁静默截断、未捕获异常或写入损坏网格。
- **外部数据 DOM 隔离**：
  - 来自 STL / OBJ / 3MF 的外部文件名、零件名、对象分组名及元数据均视为不受信任输入，严禁拼入 `innerHTML`，必须统一经 `textContent` 或安全 DOM API 渲染。

---

## Seam 6：单实例本地会话服务 API、安全白名单与 Viewer `?session=<sid>` 契约（`server.py` / `index.html`）

- **单实例服务运行时与响应头约定（`server.py`）**：
  - 纯 Python 3 标准库实现，严格兼容 `python3 -I` 隔离模式，零第三方依赖。
  - 默认监听本地环回地址 `127.0.0.1:18765`（支持 `--host`、`--port` 与 `PORT` 环境变量覆盖，端口解析优先级 `--port` > `PORT` > `18765`）；所有静态资源与 API 响应均恒定附带 `Cache-Control: no-store`，所有 JSON API 响应使用 `Content-Type: application/json; charset=utf-8`（`ensure_ascii=True`、`allow_nan=False`）。
- **环回地址安全限制（Loopback-Only Boundary）**：
  - 所有 `/api/*` 端点（含 `GET /api/health`、`POST /api/sessions`、`GET /api/sessions/<sid>` 与 `GET /api/sessions/<sid>/files/<idx>`）强制校验对端来源 IP（`client_address[0]`）必须为本地环回地址（`127.0.0.1`、`::1` 或 IPv4 映射环回 `::ffff:127.0.0.1`）。
  - 即使服务以非环回 `--host` 启动，非环回来源对会话注册与读取 API 的请求一律以 `403 Forbidden`（`{"error": "loopback_only", "message": "..."}`）拒绝，防止局域网侧越权读取本机文件。
- **白名单文件安全边界与防内存泄漏约束**：
  - **路径规范化与常规文件校验**：注册会话时对每个输入路径执行 `os.path.realpath()` / `Path.resolve(strict=True)` 规范化，强制校验目标存在、可读且为**常规文件**（`stat.S_ISREG`），拒绝目录、悬空符号链接、管道、套接字与设备节点；文件读取端点仅通过 `<sid>` 与非负整数索引 `<idx>` 从内存白名单表映射，不接受客户端传入任意文件路径或相对遍历（`..`），彻底杜绝路径遍历读取宿主机文件。
  - **显式白名单扩展名与单文件体积上限**（扩展名大小写不敏感）：
    - `.stl`（单件或多件网格）：单文件体积 `<= 128 MiB`（`128 * 1024**2` 字节，对齐 Seam 5）；
    - `.json`（`cad-review/2` 审阅包或工程文件）：单文件体积 `<= 8 MiB`（`8 * 1024**2` 字节，对齐 Seam 4）。
    - 非白名单扩展名返回 `400 Bad Request`，文件不存在返回 `404 Not Found`，超体积上限返回 `413 Payload Too Large`。
  - **请求体与内存会话表容量上限**：`POST /api/sessions` 请求体上限 `<= 1 MiB`；服务端内存会话表强制实施容量上限（默认最大活跃会话数 `MAX_SESSIONS = 64`，超出时按 FIFO/LRU 淘汰最旧会话并支持 TTL 过期清理；单会话最大文件数 `MAX_SESSION_FILES = 64`），防止常驻单实例进程内存泄漏。
  - **路径脱敏**：API 响应向浏览器暴露的文件元数据仅包含安全 basename（`name`）、类型（`kind`）与字节数（`size`），**严禁**将宿主机绝对路径返回给前端。
- **HTTP API 端点与请求/响应 JSON 契约**：
  - **`GET /api/health`**：服务探活与状态查询。
    - 响应 `200 OK` JSON：
      ```json
      {
        "status": "ok",
        "service": "formnote",
        "version": "v1.2.0",
        "pid": 12345,
        "host": "127.0.0.1",
        "port": 18765,
        "sessions": 0
      }
      ```
  - **`POST /api/sessions`**：注册白名单文件会话（仅限环回来源）。
    - 请求 JSON（须为 JSON 对象）：
      ```json
      {
        "files": ["<local-path-1.stl>", "<local-path-2.json>"],
        "title": "optional session title"
      }
      ```
      - `files`（必填，非空字符串数组，长度 `1 .. MAX_SESSION_FILES`）：待装载的本地白名单文件路径；服务端原子校验全部条目，任一条目非法则拒绝整次注册。
      - `title`（可选字符串，缺省为空字符串）：会话显示标题，前端须经 `textContent` 渲染。
    - 响应 `201 Created` JSON：
      ```json
      {
        "sid": "<url-safe-random-id>",
        "createdAt": 1735366671.0,
        "title": "optional session title",
        "urlPath": "/?session=<sid>",
        "files": [
          {
            "index": 0,
            "name": "part.stl",
            "kind": "stl",
            "size": 102400,
            "url": "/api/sessions/<sid>/files/0"
          }
        ]
      }
      ```
      - `sid`：使用 `secrets.token_urlsafe` 等加密安全随机源生成，仅含 `[A-Za-z0-9_-]`；`files[].kind` 枚举为 `'stl' | 'json'`。
  - **`GET /api/sessions/<sid>`**：读取会话文件清单（仅限环回来源）。
    - 响应 `200 OK` JSON：与 `POST /api/sessions` 返回结构一致（含 `sid`、`createdAt`、`title`、`urlPath`、`files[]`）；`<sid>` 非法返回 `400 Bad Request`，会话不存在或已淘汰返回 `404 Not Found`。
  - **`GET /api/sessions/<sid>/files/<idx>`**：受控流式读取会话白名单第 `<idx>` 个文件（仅限环回来源）。
    - 响应 `200 OK`：返回原始文件字节流（`.stl` 返回 `model/stl` 或 `application/octet-stream`，`.json` 返回 `application/json; charset=utf-8`），附带 `Cache-Control: no-store` 与 `X-Content-Type-Options: nosniff`。读取前复核文件仍为常规文件且未超出体积上限；`<sid>` 或 `<idx>` 不存在返回 `404 Not Found`，原文件已被删除或不可读返回 `410 Gone`（或 `404 Not Found`）。
- **Viewer URL 查询参数契约（`index.html`）**：
  - **空参回退 `['Jade', 'Amber']`**：启动时读取 `new URLSearchParams(window.location.search).get('session')`；当参数缺失或为空时，100% 保持既有行为加载内置默认 Demo `['Jade', 'Amber']`，且不发起任何 `/api/*` 请求（保证直接离线打开 `index.html` 零报错）。
  - **`?session=<sid>` 自动装载**：
    - 校验 `sid` 匹配 `^[A-Za-z0-9_-]{1,64}$` 后，以 `cache: 'no-store'` 请求同源 `GET /api/sessions/<sid>` 获取文件清单，并按序拉取 `GET /api/sessions/<sid>/files/<idx>` 字节流；
    - 完整复用既有离线 STL / JSON 解析与安全校验管线（遵循单件布尔编辑 `<= 32,000` 面、Canvas 软光栅推荐 `<= 250,000` 面 / 整装 `> 32,000` 面自动切换 WebGL、审阅导入上限 `<= 1,000,000` 面、`<= 128 MiB`、`<= 2,048` 零件与审阅 JSON `<= 8 MiB` 等全部门禁），完成模型装载与相机自动对焦。
  - **失效回退与 UI 不变量**：会话不存在（`404`）、服务不可达、文件损坏或超限时，通过 `catalog` 中英双语词典输出明确错误提示（严禁将外部错误或文件名拼入 `innerHTML`），并安全回退加载默认 `['Jade', 'Amber']` Demo；全过程保持顶栏左上角首位常驻的双段多色 FormNote Logo 与 `#appVersion` 徽标完整无损。

---

## Seam 7：全局 `formnote` CLI 子命令与 `install.sh` 软链部署契约（`bin/formnote` / `scripts/formnote_cli.py` / `install.sh`）

- **全局 CLI 入口与运行时约束**：
  - 可执行脚本 `bin/formnote` 解析自身软链真实路径定位仓库根目录，并以 `python3 -I` 调度 `scripts/formnote_cli.py`；纯 Python 3 标准库实现，零第三方依赖，支持在宿主机任意工作目录下调用。
- **`formnote` 子命令规范**：
  - **`formnote view <files...> [--host 127.0.0.1] [--port 18765] [--no-open]`**：
    - 校验至少传入 1 个本地存在的白名单文件（`.stl` / `.json`）并解析为绝对真实路径；
    - 向目标环回地址探测 `GET /api/health`：若单实例服务已运行且健康则直接复用；若未运行则在后台静默拉起 `server.py` 并轮询 `/api/health` 直至就绪（超时则向 `stderr` 输出诊断并以非零退出码退出）；
    - 调用 `POST /api/sessions` 注册本次白名单文件并构造本地访问地址（默认 `127.0.0.1:18765/?session=<sid>`，HTTP 协议）；
    - 默认自动非阻塞拉起系统浏览器新标签页打开会话地址；若显式传入 `--no-open` 或处于无图形环境（如缺少 `DISPLAY` / `WAYLAND_DISPLAY` 或无可用浏览器命令），不中断报错，直接向 `stdout` 输出清晰可访问的会话 URL 并以退出码 `0` 结束。
  - **`formnote plan [args...]`**：
    - 无损透传所有参数（含 `--baseline`、`--` 等）、标准输入输出与进程退出码至 `python3 -I skill/formnote/scripts/plan.py ...`，与 Seam 4 契约 100% 一致。
  - **`formnote serve [--host 127.0.0.1] [--port 18765] [--quiet]`**：
    - 前台运行 `server.py` 单实例服务（端口优先级 `--port` > `PORT` 环境变量 > 默认 `18765`）。
  - **`formnote status [--host 127.0.0.1] [--port 18765] [--json]`**：
    - 探测目标地址 `GET /api/health`，输出运行状态、PID、版本号、监听地址与活跃会话数（指定 `--json` 时输出单行机器可读 JSON）；服务健康返回退出码 `0`，未运行或不可达返回非零退出码（`1`）。
- **`install.sh` 软链部署与环境变量覆盖约定**：
  - **幂等软链目标（`ln -sfn`）**：
    - CLI 软链：仓库 `bin/formnote` -> `${FORMNOTE_BIN_DIR:-$HOME/.local/bin}/formnote`
    - Skill 软链：仓库 `skill/formnote` -> `${FORMNOTE_SKILLS_DIR:-$HOME/.agents/skills}/formnote`
  - **环境变量覆盖约定**：严格支持 `FORMNOTE_BIN_DIR` 与 `FORMNOTE_SKILLS_DIR` 覆盖默认目标目录，便于沙箱与自动化测试隔离执行且不污染真实 `$HOME`；若目标 CLI 目录不在当前 `PATH` 中，输出友好配置提醒；仓库脚本严禁硬编码宿主绝对路径。
  - **子选项与防误删边界**：
    - 默认执行：自动创建目标父目录并幂等建立/刷新上述两条软链；若目标路径已存在且为**非软链**的普通文件或真实目录，必须拒绝覆盖并以非零退出码报错；
    - `--check`：只读自检两条软链均存在、解析目标严格指向当前仓库的 `bin/formnote` 与 `skill/formnote` 且 `bin/formnote` 可执行，通过返回 `0`，缺失或指向漂移返回非零；
    - `--uninstall`：仅移除指向当前仓库的上述两条软链，跳过不存在项且严禁删除非本仓库软链或普通文件/目录。
  - **Agent Skill 协同约定**：`skill/formnote/SKILL.md` 明确指引 AI Agent 在向用户展示 3D 模型时优先使用 `formnote view`，在消费审阅包时优先使用 `formnote plan`。
