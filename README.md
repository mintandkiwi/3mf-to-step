# 3MF to STEP Converter

[![Tests](https://github.com/mintandkiwi/3mf-to-step/actions/workflows/tests.yml/badge.svg)](https://github.com/mintandkiwi/3mf-to-step/actions/workflows/tests.yml)
[![Python 3.10–3.13](https://img.shields.io/badge/Python-3.10--3.13-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

一个本地运行的 3MF → STEP 转换工具，提供图形界面和命令行。支持普通 3MF、
Production 扩展、包内外部 `.model` 部件、嵌套组件、单位与仿射变换。

An offline GUI and CLI tool for converting 3MF triangle meshes into faceted
STEP shells or solids. It supports 3MF Production Extension model parts,
nested components, units, transforms, topology-preserving decimation, and
split output for multi-object projects.

> [!IMPORTANT]
> 3MF 是三角网格格式，而 STEP 通常保存 CAD 曲面和 B-Rep 实体。转换结果不会
> 自动恢复圆柱、圆角、草图、尺寸约束或参数化建模历史。

## 功能

- 读取 3MF Core 网格、Build 项、单位与 3D 变换
- 解析 Production Extension `p:path` 和包内外部 `.model`
- 递归展开嵌套组件并检测循环引用
- 相邻三角面缝合，闭合壳体转换为 STEP 实体
- 保持边界、法向和拓扑的二次误差减面
- 合并相邻共面三角面，减少 STEP 面数和文件体积
- 多 Build 项合并输出，或拆分为多个 STEP
- AP203、AP214 和 AP242DIS
- 流式 XML 解析和紧凑 NumPy 数组，适合大型 3MF
- GUI 转换在独立进程中运行，支持取消并在结束后释放 CAD 内存

当前版本转换几何和组件位姿，不转换纹理、顶点颜色、材料及打印参数。

## 安装

需要 Python 3.10–3.13。当前不建议使用 Python 3.14，因为 CadQuery/OpenCascade
的预编译包覆盖仍不稳定。

```bash
git clone https://github.com/mintandkiwi/3mf-to-step.git
cd 3mf-to-step
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

CadQuery 会安装 OpenCascade，PyMeshLab 用于高面数模型的拓扑保持减面，因此首次
安装下载量较大。

Ubuntu/Debian 需要为 PyMeshLab 安装 OpenGL 运行库：

```bash
sudo apt-get update
sudo apt-get install -y libgl1 libegl1 libopengl0
```

### macOS 快速启动

克隆或下载仓库后：

1. 首次双击 `install.command`，创建 `.venv` 并安装依赖。
2. 以后双击 `start.command` 启动图形界面。

如果 macOS 阻止首次运行，可右键脚本并选择“打开”。

## 图形界面

安装后运行：

```bash
3mf-to-step-gui
```

也可以在源码目录运行：

```bash
python run_gui.py
```

推荐保留以下默认选项：

- 缝合相邻三角面
- 闭合壳体生成实体
- 合并共面三角面
- 高面数自动减面，总面数上限 `100000`

大型多对象工程建议勾选“按 Build 项拆分多个 STEP”。选择输出文件
`model.step` 后，拆分结果会写入 `model_parts/`。

## 命令行

```bash
3mf-to-step input.3mf output.step
```

省略输出路径时，会在输入文件旁生成同名 `.step`：

```bash
3mf-to-step input.3mf
```

按 Build 项拆分：

```bash
3mf-to-step --split input.3mf output.step
```

调整高面数模型预算：

```bash
3mf-to-step --triangle-budget 60000 input.3mf output.step
```

主要选项：

```text
--tolerance MM       缝合公差，默认 0.001 mm
--triangle-budget N  进入 STEP 前的总三角面上限，默认 100000；0 禁用减面
--split              按顶层 Build 项拆分到 *_parts 文件夹
--no-sew             不缝合，仅输出独立三角面
--no-solid           不把闭合壳体转换为实体
--no-optimize        不合并共面三角面
--schema SCHEMA      AP203 / AP214 / AP242DIS
```

## 为什么 STEP 可能很大？

在分面 STEP 中，一个三角形不只是三个索引，而可能展开为平面、三条边、线框和
拓扑关系。一个包含 160 万个三角面的 3MF，若逐三角写出，STEP 可能达到数 GB。

本工具默认把总三角面控制在 100,000 以内。预算越高，保留的局部细节越多，但
内存、时间和 STEP 文件大小也近似线性增加：

| 三角面预算 | 适用场景 |
|---:|---|
| `60000` | 更小文件、快速交换、曲面较平滑的打印模型 |
| `100000` | 推荐的质量与体积平衡 |
| `200000` | 需要更多局部细节，且 CAD/内存充足 |
| `0` | 完全禁用减面，仅适合面数较低或必须逐三角保真的模型 |

基准示例（Apple Silicon，样本文件不包含在仓库）：

- 101,568 面多对象模型：拆分输出峰值约 532 MB
- 1,627,072 面曲面模型：读取峰值约 425 MB；100,000 面预算生成约 253 MB
  的 STEP，包含 4 个有效闭合实体

实际结果取决于模型拓扑、共面程度和 Build 项数量。

## 限制

- 输出是分面 B-Rep，不是参数化 CAD 重建。
- 自动减面会近似原始网格；关键尺寸应在目标 CAD 中复核。
- 输入网格存在孔、非流形边或面方向错误时，输出可能只能形成开放壳体。
- 纹理、颜色、材料和切片器打印设置不会写入 STEP。
- 单个对象本身面数极高时，即使拆分输出仍可能需要较多内存。

## 开发与测试

```bash
git clone https://github.com/mintandkiwi/3mf-to-step.git
cd 3mf-to-step
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
PYTHONPATH=src python -m unittest discover -s tests -v
```

测试覆盖：

- 单位、组件和嵌套变换
- Production Extension 外部 `.model`
- 合并和拆分 STEP 输出
- STEP 回读与闭合实体检查
- 共面三角面合并
- 拓扑保持减面
- GUI 独立转换进程

欢迎提交 Issue 和 Pull Request。提交代码前请运行完整测试，并避免提交 3MF/STEP
测试大文件或受版权保护的模型。

## License

[MIT License](LICENSE)
