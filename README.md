# 构语 FormNote — 离线 3D 审阅与轻量化布尔编辑工作台

**简体中文** | [English](README_EN.md)

**FormNote（构语）**是一套**纯离线、零新增外部依赖**的 3D 模型审阅与轻量化单件布尔编辑工作台，同时配套零第三方依赖的 Python 修订计划 CLI（`plan.py`）、本地单实例会话网关（`formnote view`）与 AI Agent Skill（`skill/formnote/`）。如需免安装体验，可直接点击仓库右侧 **About / Website** 中的在线预览页（全部运算均在本地浏览器完成，不上传任何模型文件）。

> **它解决什么问题？**
> 在机械结构、工业设计与 AI 辅助建模协作中，审阅者往往需要在不安装重型 CAD 软件、不上传敏感模型到云端的前提下，直接查看 STL / OBJ / 3MF 装配体、在 3D 表面精准标注修改意见、指定移动方向与目标尺寸，甚至做轻量布尔打孔/切槽验证；FormNote 将这些批注沉淀为结构化 JSON（`cad-review/2`），再经 `formnote plan` 转化为面向 CAD 工程师或 AI Agent 的可执行修订提案（`formnote-plan/1`），**全链路不修改原始 CAD 源文件**。

### 核心亮点

- **100% 纯离线、零依赖**：直接用浏览器打开即可审阅 3D 模型，无 CDN、无账号、无模型上云；CLI 与本地网关仅依赖 Python 标准库（兼容 `python3 -I` 隔离模式）。
- **结构化 3D 审阅与批注**：支持 STL / OBJ / 3MF 导入、表面锚点批注、方向矢量移动箭头（`arrows`）、两点测距与目标距离标注（`targetDistance`）、零件显隐隔离与平移预览，导出为 `cad-review/2` JSON。
- **单件轻量化实体编辑**：内置纯前端闭合流形布尔内核（`vendor/solid-tools.js`），提供 XYZ 平移/旋转组合手柄（无损正交旋转）、长方体/圆柱体布尔切除与加料、双渲染 3D 线框实时预览与单件二进制 STL 导出。
- **AI Agent 协同闭环**：一条 `formnote view <files...>` 即可由终端或 AI Agent 唤起本地 3D 审阅台自动加载多零件装配与审阅状态；导出批注后由 `formnote plan --baseline ...` 做严格身份核验并生成逐零件修改方案。

```mermaid
flowchart LR
  A["本地 3D 模型 (STL / OBJ / 3MF)"] -->|"formnote view"| B["离线 3D 审阅与轻量化编辑工作台"]
  B -->|"表面批注 / 方向箭头 / 目标测距"| C["cad-review/2 审阅 JSON"]
  C -->|"formnote plan --baseline"| D["formnote-plan/1 修订提案"]
  D -->|"人工确认后修改 CAD 副本"| E["更新模型并复核"]
  B -.->|"单件布尔编辑 (独立副本)"| F["导出编辑后二进制 STL"]
```

---

## 0. 界面截图与功能演示

### 完整交互演示（装配审阅 → XYZ 手柄与圆柱布尔切除 → 双语切换）

![FormNote 交互演示动图](docs/screenshots/demo-walkthrough.gif)

### 0.1 装配审阅、表面批注、方向箭头与目标测距

支持同时加载多个零件装配体并自动着色区分，直接在 3D 表面放置编号批注、创建带移动距离与方向（`+X/-X/+Y/-Y/+Z/-Z/±N`）的矢量箭头、测量两点实际距离并设置目标距离（如 `15.00 mm → 2.00 mm`），同时支持盒体切除/加料意图预览。

![装配审阅、表面批注、方向箭头与目标测距](docs/screenshots/01-review-workbench.png)

### 0.2 单件编辑工作台：XYZ 组合手柄与 3D 布尔线框实时预览

点击顶栏「进入编辑工作台」即可对选中零件副本进行独立几何修改：视口中同时呈现红/绿/蓝 XYZ 平移箭头与同色旋转圆环，无需切换工具；配置长方体或圆柱体切除/加料工具时，Canvas 与 Three.js 双渲染模式均实时绘制 3D 工具线框预览。

![单件编辑工作台：XYZ 平移旋转手柄与圆柱布尔切除预览](docs/screenshots/02-boolean-editor-gizmo.png)

### 0.3 实时布尔实体运算结果与中英双语界面

执行布尔运算后直接生成闭合流形网格（底部状态栏实时反馈面数），可一键撤销/重做或导出单件二进制 STL；顶栏支持一键切换中文 / English 界面与 Canvas / Three.js WebGL 双渲染引擎。

![实时布尔切除实体效果与英文界面](docs/screenshots/03-boolean-result-en.png)

---

## 1. 核心交付成果清单与主要产物路径

### 1.1 双端唯一真源与技能包镜像

| 类别 | 路径 | 说明 |
| --- | --- | --- |
| 根目录唯一真源 | `index.html` | 离线 3D 审阅与单件编辑工作台唯一真源（内置默认 Demo 零件恒为 `['Jade', 'Amber']`） |
| 版本号唯一真源 | `VERSION` | 语义化版本号唯一真源（格式 `^v\d+\.\d+\.\d+$`），由 `build_viewer.py` 联动写入双端 `index.html` 的 `#appVersion` |
| 几何布尔内核真源 | `vendor/solid-tools.js` | Float32 尺度自适应顶点焊接与盒/柱闭合流形布尔内核（`window.FormNoteSolid`） |
| 离线渲染运行库 | `vendor/three.min.js`、`vendor/three-LICENSE` | 本地 Three.js 运行时与许可证（无任何外网 CDN 依赖） |
| 技能包双端镜像 | `skill/formnote/assets/viewer/` | 由 `build_viewer.py` 从根真源同步生成，与根真源保持 SHA-256 及 `cmp -s` 字节级一致 |
| Agent Skill 规范 | `skill/formnote/SKILL.md` | 离线 Agent 技能工作流指引（含 `formnote view` / `formnote plan` 全局调用规范与安全边界） |
| 修订计划 CLI | `skill/formnote/scripts/plan.py` | 纯 Python 标准库（兼容 `python3 -I` 隔离模式）修订计划生成与基线核验工具 |
| 本地会话网关与全局 CLI | `server.py`、`bin/formnote`、`scripts/formnote_cli.py` | 纯标准库单实例环回会话服务（默认 `127.0.0.1:18765`）与全局 `formnote` CLI（`view` / `plan` / `serve` / `status` / `stop` / `restart` / `update`） |
| 一键软链部署脚本 | `install.sh` | 幂等软链部署 `bin/formnote` 与 `skill/formnote`，支持 `--check`、`--uninstall` 与环境变量重定向 |
| 双端总装同步脚本 | `build_viewer.py`、`scripts/sync_assets.py` | 真源同步、`--bump patch\|minor\|major` 版本升级联动、`--check` 一致性校验、默认 Demo 与离线引用自检脚本 |
| 领域词典与窄契约 | `GLOSSARY.md` | M3/M4 封版七大跨模块窄契约与领域统一术语表 |

### 1.2 自动化回归与契约验证套件

| 测试类别 | 路径 | 覆盖范围 |
| --- | --- | --- |
| Node 几何内核单测 | `solid-tools.test.cjs`、`tests/solid-tools-extreme.test.cjs`、`tests/solid-manifold-defense.test.cjs` | 基础布尔、大坐标偏移（`1e4 mm`）、48 边形圆柱连续流形、无损旋转与异常输入防御 |
| 浏览器交互回归 | `orbit-browser.test.cjs`、`transform-browser.test.cjs`、`typing-browser.test.cjs` | 视角轨道、Canvas/Three.js 双渲染平移/旋转组合手柄、快捷键与输入交互 |
| 专项浏览器回归 | `tests/rotation-lossless.test.cjs`、`tests/tool-preview-dual-renderer.test.cjs`、`tests/viewer-i18n-drawer-malformed.test.cjs` | 连续无损旋转、双渲染 3D 线框像素对齐、中英双语、窄屏抽屉与 STL/OBJ/3MF 畸形/XSS 防御 |
| Python 契约套件 | `tests/test_plan_baseline.py`、`tests/test_plan_review_extensions.py`、`tests/test_dev_server.py`、`tests/test_session_gateway_and_cli.py`、`tests/test_install_symlinks.py`、`tests/test_docs_contract.py`、`tests/test_skill_offline_hygiene.py`、`tests/test_version_sync.py`、`tests/verify_repo_contracts.py` | CLI `--baseline` 与方向箭头/测距扩展、本地会话网关与全局 CLI、`install.sh` 软链自检、三文档契约一致、离线私有路径清理、版本真源联动与 SHA-256 仓库契约 |

### 1.3 主要导出物与报告格式

- **审阅状态 JSON（`cad-review/2`）**：在审阅工作台点击「导出审阅 JSON」生成，记录表面标注（`note`）、零件平移预览、测距与模型指纹（`modelKey`），不包含原始模型几何体或单件实体裁剪/旋转结果。
- **修订计划 JSON（`formnote-plan/1`）**：由 `plan.py` 输出至 `stdout`，包含按零件组织的修改提案、测距原始/平移对比（`assembledDistance` / `reviewDistance`）及基线核验状态（可自行重定向至新本地文件）。
- **编辑后单件二进制 STL**：在单件编辑工作台点击「导出当前零件 STL」生成，包含当前旋转矩阵、平移与布尔运算后的二进制 little-endian 三角网格。

---

## 2. 环境准备与一键快速启动

### 2.1 运行环境要求

- **仅离线使用工作台**：任意现代桌面浏览器（Chrome / Edge / Firefox / Safari），无需安装依赖、无需联网、无需账号。
- **运行修订计划 CLI 与同步脚本**：Python 3.8+（仅使用标准库，推荐使用 `python3 -I` 隔离模式；Windows 可使用 `py -3 -I`）。
- **运行全套自动化测试**：Node.js 18+ 与本机 Chromium / Chrome（用于 Headless Chromium 回归）。

### 2.2 一键快速启动与交互体验命令

在工程根目录执行以下真实可运行命令：

```sh
# 1. 同步双端镜像并校验默认 Demo 与 SHA-256 字节一致
python3 -I build_viewer.py && python3 -I build_viewer.py --check

# 2. 启动本地纯离线静态服务体验 3D 工作台（启动后在浏览器访问 localhost:8000）
python3 -m http.server 8000 --bind 127.0.0.1

# 3. 也可直接在桌面浏览器中打开根目录 index.html（或技能包 skill/formnote/assets/viewer/index.html）

# 4. 查看隔离模式修订计划 CLI 帮助
python3 -I skill/formnote/scripts/plan.py --help
```

### 2.3 一键软链部署（`install.sh`）

在工程根目录执行 `./install.sh`，通过软链接（`ln -sfn`）一键将全局 CLI 与 Agent Skill 部署到用户目录（纯离线、幂等，仓库更新后即时生效，且绝不覆盖已存在的普通文件或真实目录）：

```sh
# 默认安装：
#   bin/formnote   -> ~/.local/bin/formnote
#   skill/formnote -> ~/.agents/skills/formnote
./install.sh

# 健康检查：验证两条软链存在、指向当前仓库且 CLI 可执行
./install.sh --check

# 干净卸载：仅移除指向当前仓库的软链，不触碰其他软链或普通文件/目录
./install.sh --uninstall

# 环境变量重定向（适用于自定义路径或沙箱隔离测试）：
FORMNOTE_BIN_DIR=/tmp/formnote-bin FORMNOTE_SKILLS_DIR=/tmp/formnote-skills ./install.sh
```

若目标 CLI 目录（默认 `~/.local/bin`）尚未加入当前 `PATH`，`install.sh` 会输出友好提示，指引将其添加到 `~/.bashrc` 或 `~/.zshrc`。

### 2.4 版本号管理与升级命令

根目录 `VERSION` 为系统版本号唯一真源（严格遵循 `vMAJOR.MINOR.PATCH` 语义化格式）。发布新版本时，使用 `build_viewer.py --bump` 一次性完成 `VERSION` 递增、根目录 `index.html` `#appVersion` 更新以及 `skill/formnote/assets/viewer/` 双端镜像同步与校验：

```sh
# 修订号 +1（patch，例如 v1.1.0 -> v1.1.1）
python3 -I build_viewer.py --bump patch

# 次版本号 +1（minor，例如 v1.1.0 -> v1.2.0）
python3 -I build_viewer.py --bump minor

# 主版本号 +1（major，例如 v1.1.0 -> v2.0.0）
python3 -I build_viewer.py --bump major

# 仅校验 VERSION、双端 #appVersion、默认 Demo、SHA-256 与离线引用一致（--check 与 --bump 互斥）
python3 -I build_viewer.py --check
```

若手工调整了 `VERSION`，直接执行 `python3 -I build_viewer.py` 即可将最新版本号重新同步至双端 `index.html`。

---

## 3. 核心功能模块使用指南

### 3.1 离线 3D 审阅与中英双语工作台

- **导入与默认 Demo**：打开 `index.html`（需保留同级 `vendor/` 目录）即默认加载内置双零件 Demo `['Jade', 'Amber']`。可通过文件选择器导入本地 STL（ASCII/Binary）、OBJ 或 3MF 模型，并在 70/20/10 暗色分层界面下进行表面标注、测距、零件平移预览与显隐隔离。
- **双语切换与窄屏适配**：顶栏支持一键切换中文与 English（默认中文并记住偏好）；窄屏环境下可通过侧边「工具」按钮呼出或关闭抽屉面板（支持点击遮罩与 `Escape` 关闭）。
- **保存与恢复审阅**：导出审阅 JSON（`cad-review/2`）后请妥善保留原模型文件；恢复审阅时须先打开原模型，再导入对应的审阅 JSON。切勿直接打开他人作为模型或审阅文件提供的未知 HTML。

### 3.2 单件编辑工作台（无损旋转与盒/柱布尔编辑）

- **进入与平移/旋转组合手柄**：点击顶栏 **进入编辑工作台** 并选中目标零件，Canvas 与 Three.js 双渲染模式均同时呈现 XYZ 箭头（红 X、绿 Y、蓝 Z）与同色旋转圆环，无需切换工具。箭头在交叉处优先于圆环，前景弧优先于背景弧；悬停高亮且按下后锁定当前轴直至释放。
- **无损旋转机制**：旋转围绕工作网格旋转前的包围盒中心执行，并维护基准网格与正交旋转矩阵重算顶点，连续多次旋转不引入 1 ULP 裂隙；每次拖动支持独立 **撤销零件编辑**。
- **盒/柱布尔切除与加料**：支持使用长方体或圆柱体对闭合流形零件执行切除（cut）或加料（add），双渲染模式下实时绘制 3D 工具线框预览。单件布尔编辑三角面数上限为 `<= 32,000`（`MAX = 32000`）；超过 `32,000` 面的高面数零件仍可在工作台审阅、平移/旋转并导出二进制 STL，但不可执行布尔运算。
- **导出边界**：单件实体编辑与旋转属于独立几何修改，**不是审阅变换**；返回审阅模式将恢复原始装配与标注。如需保留实体改动，请在返回前点击 **导出当前零件 STL**，必要时再将其作为新模型打开并审阅。

### 3.3 修订计划生成与候选模型 `--baseline` 核验（CLI）

在工程根目录或已安装的 `skill/formnote/` 目录下，使用 Python 隔离模式（`-I`）执行：

```sh
# 在工程根目录运行：
python3 -I skill/formnote/scripts/plan.py -- review.json
python3 -I skill/formnote/scripts/plan.py --baseline candidate-baseline.json -- review.json

# 或在 skill/formnote 目录（及已安装的 formnote 技能目录）内运行：
python3 -I scripts/plan.py -- review.json
python3 -I scripts/plan.py --baseline candidate-baseline.json -- review.json
```

- **初筛模式（不传 `--baseline`）**：向 `stdout` 输出 `formnote-plan/1` JSON（标记 `baseline: "not_checked"`），用于快速梳理审阅意图。历史旧版审阅需先在兼容工作台中恢复并重新导出为 `cad-review/2`。
- **严格核心身份校验（`--baseline`）**：先在工作台独立打开待改或候选模型并直接导出空白基线 JSON，再与审阅文件比对。CLI 严格校验 `modelKey`、`units`（`mm`）、`space`（`assembled-before-review-translation`）以及有序 `partId` 列表（顺序与字符串/整数类型均须一致）；任何不匹配或非法输入均以退出码 `2` 中止并向 `stderr` 输出诊断信息，不产出计划。
- **候选文件名解耦与提示**：当 `modelKey`、`units`、`space` 与有序 `partId` 完全匹配、仅 `filename` 不同时，`plan.py` 放行并将 `baseline` 置为 `viewer_identity_matches_filename_differs_not_proof_of_provenance`（匹配且同名时为 `viewer_identity_matches_not_proof_of_provenance`），同时在 `formnote-plan/1` 中输出 `baselineFilename` 与 `warnings`，并在 `stderr` 打印 `Note: Candidate baseline filename differs from review filename ...`。
- **溯源边界**：`modelKey` 仅代表工作台视图指纹一致性，不构成加密级来源证明；修改独立 CAD 副本前仍须人工确认源文件与公差。标注点与包围盒中心均基于平移前的装配坐标系（`assembled-before-review-translation`），测距同时报告 `assembledDistance` 与 `reviewDistance`。

### 3.4 全局 CLI 与 AI Agent 协同工作流

完成 `./install.sh` 软链部署后，用户或任意 AI Agent 可在宿主机任意工作目录下调用全局 `formnote` 命令，串联「3D 可视化审阅 -> 导出修订批注 -> 生成修订计划」闭环：

```sh
# 1. 唤起单实例 3D 审阅工作台加载一个或多个本地 .stl / .json 文件
#    自动探活复用运行中的 127.0.0.1:18765 服务，未运行则后台静默拉起并打开浏览器标签页
formnote view part_a.stl part_b.stl
formnote view part_a.stl review.json --port 18765 --title "Housing Rev2"

# 无图形环境或脚本/Agent 仅需获取会话地址时使用 --no-open（输出 127.0.0.1:18765/?session=<sid>，HTTP 协议）
formnote view part_a.stl --no-open

# 2. 解析用户导出的 cad-review/2 审阅 JSON（无损透传至 python3 -I skill/formnote/scripts/plan.py）
formnote plan --baseline candidate-baseline.json -- review.json

# 3. 查看、重启或停止本地单实例会话网关（版本变更时 view 会自动重启旧版后台网关）
formnote status --json
formnote restart
formnote stop
formnote serve --host 127.0.0.1 --port 18765

# 4. 显式检查或一键升级本地 Git 软链安装（日常 view/plan 仍 100% 离线，绝不静默联网）
formnote update --check
formnote update
```

**AI Agent 标准协同流程**（详见 `skill/formnote/SKILL.md`）：

1. **展示模型**：当 AI Agent 需要向用户展示 3D 模型或既有审阅状态时，优先调用 `formnote view <files...>` 唤起本地 3D 审阅工作台，由用户进行直观审阅、表面标注、方向矢量箭头标注（`arrows`）、测距与目标距离标注（`targetDistance`），并导出 `cad-review/2` JSON。
2. **解析批注**：用户提供导出的审阅 JSON（及候选模型空白基线 JSON）后，Agent 调用 `formnote plan --baseline <baseline.json> -- <review.json>` 获取只读 `formnote-plan/1` 修订提案，与用户逐项确认后再修改 CAD 副本。
3. **复核验证**：修改并重新导出模型后，Agent 可再次调用 `formnote view <updated.stl>` 供用户复核装配与尺寸。

### 3.5 手动安装 Agent Skill（无软链场景）

1. 从可信来源获取发布包，解压前检查归档路径，拒绝绝对路径、目录穿越、软链接及未声明的可执行文件或依赖；解压至全新空目录并审阅 `SKILL.md`、Python 脚本与工作台源码。
2. 将整个 `skill/formnote` 目录复制到 Agent 的个人技能目录（如 `<agent-skills-dir>/formnote`）或单个工作区技能目录（如 `<project>/<agent-skills-dir>/formnote`），确保 `SKILL.md` 位于 `formnote/` 根下；重载技能或开启新会话即可生效。
3. 若 Agent 不支持自动发现 `SKILL.md`，可直接向其提供 `SKILL.md` 作为工作流指南并由用户手动调用 `plan.py`。

### 3.6 安全边界与资源硬指标

- **纯离线、零新增外部依赖**：工作台与 CLI 均 100% 离线运行，零外部网络请求、零 CDN、零第三方 Python 包；工作台仅加载同级本地 `vendor/` 资源。
- **输入大小与 JSON 防御**：审阅与基线输入必须为常规 UTF-8 JSON 文件且大小 `<= 8 MiB`（`8 * 1024**2` 字节）；重复 JSON 键、非有限数值（`NaN` / `Infinity`）及过深嵌套均以退出码 `2` 拒绝。
- **几何规模分层硬指标**：单件布尔编辑三角面数 `<= 32,000`（`MAX = 32000`）；Canvas 软光栅推荐 `<= 250,000` 面（整装 `> 32,000` 面时自动切换至 Three.js WebGL 模式）；审阅导入整装总三角面数 `<= 1,000,000`（`maxTriangles = 1000000`）、模型文件 `<= 128 MiB`、最大零件数 `<= 2,048`（`maxParts = 2048`）；`plan.py` 审阅与基线 JSON 输入 `<= 8 MiB`（`8 * 1024**2` 字节）。损坏、截断、空文件或非流形 STL / OBJ / 3MF 输入会确定性失败且不破坏当前场景。
- **零 `innerHTML` 注入**：所有外部输入字符串（文件名、`partId`、零件/分组名、审阅 `note` 文本及导入 JSON 字段）一律视为不可信数据，严禁拼入 `innerHTML`（仅通过 `textContent` 或安全 DOM API 渲染），亦严禁拼接至 Shell 命令、代码或 CAD 宏。
- **真源一致与零私有路径**：根目录 `index.html` 与 `vendor/` 为唯一真源，经 `build_viewer.py` 同步至 `skill/formnote/assets/viewer/` 并保持 SHA-256 一致；默认 Demo 恒为 `['Jade', 'Amber']`，仓库源码与发布包严禁包含本机绝对路径或私有路径。

---

## 4. 一键全量验收命令说明

在工程根目录执行以下一键全量封版门禁命令（全部通过时退出码为 `0`）：

```sh
python3 build_viewer.py \
  && python3 -I build_viewer.py --check \
  && cmp -s index.html skill/formnote/assets/viewer/index.html \
  && cmp -s vendor/solid-tools.js skill/formnote/assets/viewer/vendor/solid-tools.js \
  && node --test solid-tools.test.cjs tests/solid-tools-extreme.test.cjs tests/solid-manifold-defense.test.cjs tests/viewer-i18n-drawer-malformed.test.cjs \
  && node orbit-browser.test.cjs \
  && node transform-browser.test.cjs \
  && node typing-browser.test.cjs \
  && node tests/rotation-lossless.test.cjs \
  && node tests/tool-preview-dual-renderer.test.cjs \
  && python3 -I -m unittest discover -s tests -p 'test_*.py' \
  && python3 -I tests/verify_repo_contracts.py \
  && python3 -I skill/formnote/scripts/plan.py --help >/dev/null
```

发布归档时仅打包经审阅的公开文件（本 `README.md`、`LICENSE`、根工作台与 `vendor/` 运行时及许可证、干净的 `skill/formnote/` 目录），排除用户模型、审阅文件、密钥、隐藏文件、缓存及本机路径。

---

## 5. 开源协议（License）

本项目采用 **MIT License** 开源，完整条款见仓库根目录 [LICENSE](LICENSE)。

- **第三方组件声明**：内置离线渲染运行时 `vendor/three.min.js` 来自 Three.js，同样遵循 **MIT License**，完整许可证见 `vendor/three-LICENSE`（同步镜像位于 `skill/formnote/assets/viewer/vendor/three-LICENSE`）。

