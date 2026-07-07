#!/bin/zsh
cd "$(dirname "$0")/.."
python3 -B src/customs_exporter.py --config config/config.json status
read -r "?按回车关闭窗口..."
