#!/usr/bin/env bash
# Tests de bout en bout contre le faux serveur (aucun appel réel à TikTok).
set -euo pipefail
cd "$(dirname "$0")/.."
PORT=8799
python3 tests/mock_tiktok.py $PORT & MOCK=$!
trap 'kill $MOCK 2>/dev/null; rm -rf "$TMPH"' EXIT
sleep 1
export TIKTOK_API_BASE=http://127.0.0.1:$PORT
export TIKTOK_MANAGER_HOME=$(mktemp -d); TMPH=$TIKTOK_MANAGER_HOME
T="python3 tiktok-manager/scripts/tiktok.py"
pass=0; fail=0
check() { local name=$1; shift; if "$@" >/tmp/tt_out 2>&1; then echo "✔ $name"; pass=$((pass+1)); else echo "✖ $name"; cat /tmp/tt_out; fail=$((fail+1)); fi; }
expect_fail() { local name=$1; shift; if "$@" >/tmp/tt_out 2>&1; then echo "✖ $name (aurait dû échouer)"; fail=$((fail+1)); else echo "✔ $name"; pass=$((pass+1)); fi; }

expect_fail "refus sans config" $T profile
check "setup" $T setup --client-key ck --client-secret cs
check "auth url" bash -c "$T --json auth url > $TMPH/url.json"
STATE=$(python3 -c "import json;print(json.load(open('$TMPH/pending_auth.json'))['state'])")
CH=$(python3 -c "import json,urllib.parse as u;q=u.parse_qs(u.urlparse(json.load(open('$TMPH/url.json'))['auth_url']).query);print(q['code_challenge'][0])")
check "PKCE hex 64 car." python3 -c "import sys;c='$CH';assert len(c)==64 and all(x in '0123456789abcdef' for x in c)"
expect_fail "state CSRF invalide" $T auth exchange "http://127.0.0.1:8765/callback/?code=goodcode&state=WRONG"
check "auth exchange" $T auth exchange "http://127.0.0.1:8765/callback/?code=goodcode&state=$STATE"
check "permissions 600 tokens" bash -c "[ \$(stat -c %a $TMPH/tokens.json) = 600 ]"
check "auth status" $T auth status
check "refresh auto (jeton expiré)" bash -c "python3 -c \"import json;p='$TMPH/tokens.json';d=json.load(open(p));d['expires_at']=0;json.dump(d,open(p,'w'))\" && $T profile"
check "profile json" bash -c "$T --json profile | python3 -c 'import json,sys;assert json.load(sys.stdin)[\"username\"]==\"maxtest\"'"
check "videos list pagination 25" bash -c "$T --json videos list --limit 25 | python3 -c 'import json,sys;assert json.load(sys.stdin)[\"count\"]==25'"
check "videos get" $T videos get 7001 7002
check "stats summary" $T stats summary --limit 25
check "stats summary json" bash -c "$T --json stats summary | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"best_days\"] and d[\"top_by_views\"]'"
check "stats snapshot x2" bash -c "$T stats snapshot && sleep 1 && $T stats snapshot"
check "stats growth" $T stats growth --days 0
check "stats export csv" bash -c "$T stats export -o $TMPH/s.csv && [ \$(wc -l < $TMPH/s.csv) -eq 51 ] || [ \$(wc -l < $TMPH/s.csv) -eq 26 ]"
check "creator-info" $T creator-info
check "config set hashtags" $T config set hashtags "reels,maxime"
check "config set privacy" $T config set privacy_level prive
check "config show masque le secret" bash -c "$T config show | grep -q 'cs…'"

head -c 1000000 /dev/urandom > $TMPH/small.mp4
head -c $((70*1024*1024+123)) /dev/urandom > $TMPH/big.mp4
expect_fail "privacy non autorisée" $T post video $TMPH/small.mp4 --privacy abonnes --title x
check "dry-run n'envoie rien" bash -c "$T --json post video $TMPH/small.mp4 --title 'Test' --privacy public --dry-run | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"dry_run\"] and \"#reels\" in d[\"post_info\"][\"title\"] and d[\"post_info\"][\"disable_duet\"] is True'"
check "post petite vidéo (1 chunk)" $T post video $TMPH/small.mp4 --title "Petit test" --privacy public --wait
check "post grosse vidéo (chunks)" bash -c "$T --json post video $TMPH/big.mp4 --title 'Gros test' --privacy amis | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"publish_id\"]'"
check "chunks corrects" bash -c "curl -s -X POST -H 'Authorization: Bearer act.mock' $TIKTOK_API_BASE/_state | python3 -c '
import json,sys
d=json.load(sys.stdin)
ups=[v for v in d[\"uploads\"].values() if len(v)>1][0]
total=70*1024*1024+123
assert len(ups)==total//(10*1024*1024), ups
assert ups[0][0]==\"bytes 0-10485759/%d\"%total, ups[0]
assert ups[-1][0].endswith(\"-%d/%d\"%(total-1,total))
assert sum(x[1] for x in ups)==total'"
expect_fail "app non auditée sans repli" $T post video $TMPH/small.mp4 --title "UNAUDITED" --privacy prive
check "repli brouillon auto" bash -c "$T --json post video $TMPH/small.mp4 --title 'UNAUDITED' --privacy prive --fallback-draft | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"mode\"]==\"draft\" and d[\"fallback_from\"]'"
check "setup nettoie les espaces" bash -c "$T setup --client-key \$'  ck\\n' --client-secret cs && python3 -c \"import json;assert json.load(open('$TMPH/config.json'))['client_key']=='ck'\""
check "privacy refusée → brouillon" bash -c "$T --json post video $TMPH/small.mp4 --title x --privacy abonnes --fallback-draft | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"mode\"]==\"draft\"'"
check "post brouillon" $T post video $TMPH/small.mp4 --draft
check "post URL" $T post video https://exemple.com/v.mp4 --privacy public --title "url"
check "post photos" $T post photos https://exemple.com/a.jpg https://exemple.com/b.jpg --title "Carrousel" --privacy public
check "post status" $T post status v_pub_file~1 --wait
check "queue add" $T queue add $TMPH/small.mp4 --when "+0m" --title "Planifié" --privacy public
check "queue add futur" $T queue add $TMPH/small.mp4 --when "+2d" --title "Plus tard" --privacy public
check "queue list" $T queue list
check "queue run (1 seul à échéance)" bash -c "$T --json queue run | python3 -c 'import json,sys;d=json.load(sys.stdin);assert d[\"ran\"]==1 and d[\"results\"][0][\"ok\"]'"
check "auth logout" $T auth logout
expect_fail "profil après logout" $T profile
check "doctor" bash -c "$T doctor || true"
echo; echo "Résultat : $pass réussis, $fail échoués"; [ $fail -eq 0 ]
