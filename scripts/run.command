#!/bin/zsh
set -o pipefail
cd "$(dirname "$0")/.."
mkdir -p logs
log_file="logs/run-$(date +%Y%m%d-%H%M%S).log"
python3 -B src/customs_exporter.py --config config/config.json run 2>&1 | tee -a "$log_file"
exit_code=$?
echo "日志：$log_file"
read -r "?按回车关闭窗口..."
exit $exit_code
