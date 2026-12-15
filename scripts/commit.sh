#!/usr/bin/env bash
# 提交 data / cache / figs 的变化并推送（和别的运行撞车时先 rebase 再重试）
set -u
git config user.name "paper-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add -A data cache figs 2>/dev/null || git add -A data cache
if git diff --cached --quiet; then
  echo "没有变化"
  exit 0
fi
git commit -q -m "${1:-数据更新} $(date -u +%Y-%m-%d)"
for i in 1 2 3 4 5; do
  git pull -q --rebase -X theirs origin "${GITHUB_REF_NAME}" && git push -q origin "HEAD:${GITHUB_REF_NAME}" && exit 0
  sleep $((i * 10))
done
exit 1
