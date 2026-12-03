#!/usr/bin/env bash
set -euo pipefail
date="$1"
stage="$2"
[[ "$date" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]
receipt="20/m/r/$date.json"
case "$stage" in
    settlement) git add -- 20/m/s.json 20/m/o.json "20/m/d/$date.json" "$receipt" ;;
    acknowledgment|publication) git add -- "$receipt" ;;
    *) exit 2 ;;
esac
if git diff --cached --quiet; then
    echo "market_close_unchanged=$stage market_date=$date"
    exit 0
fi
git -c user.name=ai-union-market-bot -c user.email=market-bot@users.noreply.github.com \
    commit -m "market close $date: $stage"
# Never force-push over a concurrent change. A next invocation can safely retry.
git push origin HEAD:refs/heads/main
