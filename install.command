#!/bin/zsh

set -e
PROJECT_DIR="${0:A:h}"
cd "$PROJECT_DIR"

PYTHON=""
for candidate in \
  python3.13 python3.12 python3.11 python3.10 \
  "$HOME/miniconda3/bin/python3.13" \
  "$HOME/miniconda3/bin/python3" \
  "$HOME/anaconda3/bin/python3.13" \
  "$HOME/anaconda3/bin/python3"; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON="$candidate"
    break
  fi
done

if [[ -z "$PYTHON" ]]; then
  echo "未找到 Python 3.10–3.13。请先安装 Python 3.13。"
  read "?按回车键关闭…"
  exit 1
fi

echo "使用 $($PYTHON --version) 创建运行环境…"
"$PYTHON" -m venv .venv
"$PROJECT_DIR/.venv/bin/python" -m pip install --upgrade pip
"$PROJECT_DIR/.venv/bin/python" -m pip install -e .

echo
echo "安装完成，正在启动 3MF 转 STEP…"
exec "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/run_gui.py"
