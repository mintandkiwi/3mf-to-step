#!/bin/zsh

set -u
PROJECT_DIR="${0:A:h}"
cd "$PROJECT_DIR" || exit 1

if [[ -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  exec "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/run_gui.py"
fi

for candidate in \
  python3.13 python3.12 python3.11 python3.10 \
  "$HOME/miniconda3/bin/python3" \
  "$HOME/anaconda3/bin/python3"; do
  if command -v "$candidate" >/dev/null 2>&1 && "$candidate" -c 'import OCP, pymeshlab, tkinter' >/dev/null 2>&1; then
    exec "$candidate" "$PROJECT_DIR/run_gui.py"
  fi
done

echo "没有找到装有 CadQuery/OpenCascade 的 Python 环境。"
echo "请先双击 install.command，或按照 README.md 手动安装。"
echo
read "?按回车键关闭…"
