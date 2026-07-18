# Contributing

感谢你改进 3MF to STEP Converter。

## 开发环境

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
PYTHONPATH=src python -m unittest discover -s tests -v
```

## 提交建议

- 先搜索现有 Issue，较大改动建议先说明设计方案。
- 新功能和 bug 修复应附带自动化测试。
- 不要提交 `.3mf`、`.step`、`.stp` 等大型模型文件。
- 不要提交无权再分发的模型、纹理或切片器工程。
- 几何算法改动请说明精度、拓扑、内存和文件体积的权衡。

提交 Pull Request 前，请确保测试全部通过，并在描述中列出验证过的平台和 Python
版本。
