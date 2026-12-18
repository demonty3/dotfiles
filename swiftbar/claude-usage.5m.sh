#!/usr/bin/env bash
# <xbar.title>Claude Usage</xbar.title>
# <xbar.desc>Claude Code usage in the menu bar: current 5-hour block, real limit %, personal scoreboard, and mates leaderboard.</xbar.desc>
# SwiftBar runs this every 5 minutes (the ".5m" in the filename).
# Data comes from caches maintained by scripts in ~/.claude/:
#   usage-fetch.sh   -> usage-cache.json    (block / today / week / limits / GBP rate)
#   usage-records.sh -> usage-records.json  (all-time high scores)
#   usage-publish.sh -> secret gist          (your scores, for mates' leaderboards)
# Costs are shown in pound sterling at a live USD->GBP rate; published gists
# stay in USD so everyone's leaderboards agree.

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

DATA=$("$HOME/.claude/usage-fetch.sh" 2>/dev/null)
[ -z "$DATA" ] && DATA=$(cat "$HOME/.claude/usage-cache.json" 2>/dev/null)
[ -z "$DATA" ] && DATA='{}'

RATE=$(echo "$DATA" | jq -r '.gbpRate // 0.78')

# ---------- Styling (liquid glass fintech) ----------
# Colours are "lightmode,darkmode" pairs (SwiftBar picks per system theme) so
# the status colours stay legible on a white menu, not just a dark one.
MUTED="#6B7280,#9CA3AF"   # secondary labels
MINT="#047857,#34D399"    # healthy   (emerald-700 / emerald-400)
AMBER="#B45309,#FBBF24"   # getting warm (amber-700 / amber-400)
RED="#DC2626,#F87171"     # nearly out  (red-600 / red-400)
MONO="font=Menlo size=12"

gbp()  { echo "$1" | awk -v r="$RATE" '{printf "£%.2f", $1*r}'; }   # £8.75
gbp0() { # whole pounds with thousands separators: £1,112
  echo "$1" | awk -v r="$RATE" '{ n=sprintf("%.0f",$1*r); s="";
    while (length(n)>3) { s=","substr(n,length(n)-2)s; n=substr(n,1,length(n)-3) }
    printf "£%s%s", n, s }'
}

fmt_tokens() {
  echo "$1" | awk '{ if ($1 >= 1000000000) printf "%.2fB", $1/1000000000; else if ($1 >= 1000000) printf "%.1fM", $1/1000000; else if ($1 >= 1000) printf "%.0fK", $1/1000; else printf "%d", $1 }'
}

# Capsule progress bar: fill = % used, 10 segments  ▰▰▰▱▱▱▱▱▱▱
bar() {
  awk -v p="$1" 'BEGIN{ n=int(p/10+0.5); if(n>10)n=10; if(n<0)n=0;
    s=""; for(i=0;i<n;i++)s=s"▰"; for(i=n;i<10;i++)s=s"▱"; printf "%s", s }'
}

# Colour by how much is LEFT
left_color() {
  awk -v l="$1" -v g="$MINT" -v a="$AMBER" -v r="$RED" \
    'BEGIN{ print (l>=40)?g:((l>=15)?a:r) }'
}

# Limit data (real subscription utilisation, same source as /usage)
pct5=$(echo "$DATA" | jq -r '.limits.fiveHourPct // empty')
pct7=$(echo "$DATA" | jq -r '.limits.sevenDayPct // empty')

# Limit figures older than 20 minutes are not shown as if they were live: the
# fetcher keeps the last good reading when Anthropic's usage call fails, and an
# old reading once sat in the menu bar for two days looking current.
limits_at=$(echo "$DATA" | jq -r '.limits.fetchedAt // 0')
limits_note=""
if [ -n "$pct5$pct7" ] && [ $(( $(date +%s) - limits_at )) -gt 1200 ]; then
  if [ "$(date -r "$limits_at" +%F)" = "$(date +%F)" ]; then
    limits_note="Limits out of date · last read $(date -r "$limits_at" +"%-I:%M %p")"
  else
    limits_note="Limits out of date · last read $(date -r "$limits_at" +"%a %-I:%M %p")"
  fi
  limits_why="Anthropic's usage check is failing; retried on every refresh"
  [ "$(echo "$DATA" | jq -r '.limitsAuthExpired // false')" = "true" ] \
    && limits_why="Claude sign-in expired · run claude in a terminal once to renew"
  pct5=""; pct7=""
fi

left5=""; left7=""
[ -n "$pct5" ] && left5=$(awk -v p="$pct5" 'BEGIN{printf "%.0f", 100-p}')
[ -n "$pct7" ] && left7=$(awk -v p="$pct7" 'BEGIN{printf "%.0f", 100-p}')

reset_fmt() { # ISO timestamp -> "1:30 PM" today, else "Sat 9 PM"
  local epoch
  epoch=$(echo "$1" | jq -Rr 'sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601' 2>/dev/null)
  [ -z "$epoch" ] && { echo "?"; return; }
  if [ "$(date -r "$epoch" +%F)" = "$(date +%F)" ]; then
    date -r "$epoch" +"%-I:%M %p"
  else
    date -r "$epoch" +"%a %-I %p"
  fi
}

# Real 5-hour limit reset, as an epoch. This is the clock the user actually
# cares about (same one /usage shows) — NOT ccusage's synthetic block window,
# which is a fixed UTC bucket that can be hours away from the real reset.
reset5_epoch=$(echo "$DATA" | jq -r '.limits.fiveHourResetsAt // empty' \
  | jq -Rr 'select(length > 0) | sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601' 2>/dev/null)
reset5_mins=""
if [ -n "$reset5_epoch" ] && [ -z "$limits_note" ]; then
  reset5_mins=$(( (reset5_epoch - $(date +%s)) / 60 ))
  [ "$reset5_mins" -lt 0 ] && reset5_mins=0
fi

# ---------- Menu bar line ----------
active=$(echo "$DATA" | jq -r '.block.isActive // false' 2>/dev/null)
block_cost=$(echo "$DATA" | jq -r '.block.costUSD // 0')
end_epoch=$(echo "$DATA" | jq -r '(.block.endTime // empty) | sub("\\.[0-9]+Z$"; "Z") | fromdateiso8601' 2>/dev/null)

# The block counts as "current" while its 5-hour window is still running, even
# if Claude itself is closed — the spend doesn't reset just because the
# terminal did. Only show "idle" once the window has actually expired.
current="no"
if [ -n "$end_epoch" ] && [ "$end_epoch" -gt "$(date +%s)" ] 2>/dev/null; then current="yes"; fi

if [ "$current" = "yes" ]; then
  if [ -n "$left5" ] && [ -n "$reset5_mins" ]; then
    printf '%s · %s%% · %dh%02dm | sfimage=asterisk\n' "$(gbp "$block_cost")" "$left5" $((reset5_mins / 60)) $((reset5_mins % 60))
  elif [ -n "$left5" ]; then
    printf '%s · %s%% | sfimage=asterisk\n' "$(gbp "$block_cost")" "$left5"
  else
    printf '%s this block | sfimage=asterisk\n' "$(gbp "$block_cost")"
  fi
else
  if [ -n "$left5" ] && [ -n "$reset5_mins" ]; then
    printf 'idle · %s%% · resets %dh%02dm | sfimage=asterisk\n' "$left5" $((reset5_mins / 60)) $((reset5_mins % 60))
  elif [ -n "$left5" ]; then
    printf 'idle · %s%% | sfimage=asterisk\n' "$left5"
  else
    echo "idle | sfimage=asterisk"
  fi
fi

echo "---"
echo "C L A U D E   U S A G E | size=11 color=$MUTED"
echo "---"

# ---------- Current block ----------
if [ "$current" = "yes" ]; then
  block_tokens=$(echo "$DATA" | jq -r '.block.totalTokens // 0')
  block_end_local=$(date -r "$end_epoch" +"%-I:%M %p")
  printf '%s this block · %s tokens | sfimage=bolt.fill\n' "$(gbp "$block_cost")" "$(fmt_tokens "$block_tokens")"
  if [ "$active" = "true" ]; then
    burn=$(echo "$DATA" | jq -r '.block.burnRate.costPerHour // 0')
    printf 'Block window ends %s · burn %s/hr | size=11 color=%s\n' "$block_end_local" "$(gbp0 "$burn")" "$MUTED"
  else
    printf 'Paused · block window ends %s | size=11 color=%s\n' "$block_end_local" "$MUTED"
  fi
else
  echo "No usage yet in the current 5-hour window | color=$MUTED sfimage=moon.zzz.fill"
fi

# ---------- Limits (the real ones, from /usage's data source) ----------
echo "---"
if [ -n "$left5" ] || [ -n "$left7" ]; then
  echo "L I M I T S | size=11 color=$MUTED"
  if [ -n "$left5" ]; then
    r5=$(reset_fmt "$(echo "$DATA" | jq -r '.limits.fiveHourResetsAt // empty')")
    printf '5-hour  %s  %s%% left | %s color=%s\n' "$(bar "$pct5")" "$left5" "$MONO" "$(left_color "$left5")"
    printf 'resets %s | size=11 color=%s\n' "$r5" "$MUTED"
  fi
  if [ -n "$left7" ]; then
    r7=$(reset_fmt "$(echo "$DATA" | jq -r '.limits.sevenDayResetsAt // empty')")
    printf 'Weekly  %s  %s%% left | %s color=%s\n' "$(bar "$pct7")" "$left7" "$MONO" "$(left_color "$left7")"
    printf 'resets %s | size=11 color=%s\n' "$r7" "$MUTED"
  fi
elif [ -n "$limits_note" ]; then
  echo "$limits_note | color=$AMBER sfimage=exclamationmark.triangle.fill"
  echo "$limits_why | size=11 color=$MUTED"
else
  echo "Limit data unavailable | color=$MUTED"
fi

# ---------- Today / week ----------
echo "---"
today_cost=$(echo "$DATA" | jq -r '.today.totalCost // 0')
today_tokens=$(echo "$DATA" | jq -r '.today.totalTokens // 0')
week_cost=$(echo "$DATA" | jq -r '.week.cost // 0')
printf 'Today  %s · %s tokens | sfimage=sun.max.fill\n' "$(gbp "$today_cost")" "$(fmt_tokens "$today_tokens")"
printf 'Week   %s | sfimage=calendar\n' "$(gbp "$week_cost")"

# ---------- Scoreboard (all-time high scores) ----------
echo "---"
REC="$HOME/.claude/usage-records.json"
echo "Scoreboard | sfimage=trophy.fill"
if [ -f "$REC" ]; then
  bd_cost=$(jq -r '.bestDay.cost // 0' "$REC");      bd_date=$(jq -r '.bestDay.date // "?"' "$REC")
  bs_cost=$(jq -r '.bestSession.cost // 0' "$REC");  bs_tok=$(jq -r '.bestSession.tokens // 0' "$REC")
  bs_when=$(jq -r '.bestSession.when // ""' "$REC" | cut -c1-10)
  bb_cost=$(jq -r '.bestBlock.cost // 0' "$REC");    bb_when=$(jq -r '.bestBlock.when // ""' "$REC" | cut -c1-10)
  reply_tok=$(jq -r '.biggestReplyTokens // 0' "$REC")
  bp_tok=$(jq -r '.biggestPrompt.tokens // 0' "$REC"); bp_when=$(jq -r '.biggestPrompt.when // ""' "$REC" | cut -c1-10)
  life_cost=$(jq -r '.lifetime.cost // 0' "$REC");   life_tok=$(jq -r '.lifetime.tokens // 0' "$REC")
  life_days=$(jq -r '.lifetime.days // 0' "$REC");   life_since=$(jq -r '.lifetime.since // empty' "$REC")

  # Is today beating the all-time best day? Show a live "on fire" line.
  beating=$(echo "$today_cost $bd_cost" | awk '{print ($1 >= $2) ? "yes" : "no"}')
  [ "$beating" = "yes" ] && echo "-- Today IS your new best day! | sfimage=flame.fill color=$AMBER"

  printf -- '-- Best day  %s (%s)\n' "$(gbp0 "$bd_cost")" "$bd_date"
  printf -- '-- Best session  %s · %s tokens (%s)\n' "$(gbp0 "$bs_cost")" "$(fmt_tokens "$bs_tok")" "$bs_when"
  printf -- '-- Best 5h block  %s (%s)\n' "$(gbp0 "$bb_cost")" "$bb_when"
  printf -- '-- Biggest single reply  %s tokens\n' "$(fmt_tokens "$reply_tok")"
  if [ "$bp_tok" -gt 0 ] 2>/dev/null; then
    if [ -n "$bp_when" ]; then
      printf -- '-- Fattest single prompt  %s tokens (%s)\n' "$(fmt_tokens "$bp_tok")" "$bp_when"
    else
      printf -- '-- Fattest single prompt  %s tokens\n' "$(fmt_tokens "$bp_tok")"
    fi
  fi
  echo "-----"
  # "days" = days with Claude activity in the local logs, NOT account age —
  # Claude Code prunes transcripts after ~30 days, so anything older only
  # survives via the persistent ledger usage-records.sh keeps.
  printf -- '-- Lifetime  %s · %s tokens · %s active days\n' "$(gbp0 "$life_cost")" "$(fmt_tokens "$life_tok")" "$life_days"
  if [ -n "$life_since" ]; then
    since_pretty=$(date -jf %Y-%m-%d "$life_since" +"%-d %b %Y" 2>/dev/null)
    [ -n "$since_pretty" ] && printf -- '-- tracked on this Mac since %s | size=11 color=%s\n' "$since_pretty" "$MUTED"
  fi
  echo "-- Recount records now | bash=$HOME/.claude/usage-records.sh param1=--force terminal=false refresh=true"
else
  echo "-- Crunching your history… check back in a minute"
fi
# Keep records fresh (script exits instantly if cache is <24h old)
("$HOME/.claude/usage-records.sh" >/dev/null 2>&1 &)

# ---------- Mates leaderboard (this week) ----------
echo "---"
LB="$HOME/.claude/leaderboard.json"
echo "Mates leaderboard | sfimage=person.2.fill"
if [ -f "$LB" ] && [ "$(jq -r '.mates | length' "$LB" 2>/dev/null)" -gt 0 ]; then
  my_name=$(jq -r '.me.name // "Me"' "$LB")
  rows=$(printf '%s\t%s (you)' "$week_cost" "$my_name")
  while IFS=$'\t' read -r mname murl; do
    [ -z "$murl" ] && continue
    mcost=$(curl -fsS --max-time 3 "$murl" 2>/dev/null | jq -r '.week.cost // empty' 2>/dev/null)
    if [ -n "$mcost" ]; then
      rows=$(printf '%s\n%s\t%s' "$rows" "$mcost" "$mname")
    else
      rows=$(printf '%s\n%s\t%s' "$rows" "-1" "$mname (no data)")
    fi
  done < <(jq -r '.mates[]? | [.name, .url] | @tsv' "$LB")

  i=0
  echo "$rows" | sort -t$'\t' -k1,1gr | while IFS=$'\t' read -r c n; do
    i=$((i + 1))
    case $i in 1) m="🥇";; 2) m="🥈";; 3) m="🥉";; *) m="$i.";; esac
    if [ "$c" = "-1" ]; then
      printf -- '-- %s %s\n' "$m" "$n"
    else
      printf -- '-- %s %s — %s\n' "$m" "$n" "$(gbp0 "$c")"
    fi
  done
  echo "-- (this week, API-equivalent £) | size=11 color=$MUTED"
else
  echo "-- No mates added yet"
  echo "-- 1. Run: ~/.claude/usage-publish.sh --init"
  echo "-- 2. Swap links with mates, add theirs to ~/.claude/leaderboard.json"
  echo "-- Setup guide: open ~/code/projects/claude-leaderboard/ | bash=/usr/bin/open param1=$HOME/code/projects/claude-leaderboard/MATES-LEADERBOARD.md terminal=false"
fi

# Re-publish my scores hourly, but only if sharing was switched on with --init
gist_id=$(jq -r '.me.gistId // empty' "$LB" 2>/dev/null)
if [ -n "$gist_id" ]; then
  STAMP="$HOME/.claude/.usage-publish-stamp"
  if [ ! -f "$STAMP" ] || [ -n "$(find "$STAMP" -mmin +60 2>/dev/null)" ]; then
    ("$HOME/.claude/usage-publish.sh" >/dev/null 2>&1 &)
  fi
fi

# ---------- Footer ----------
echo "---"
rate_pretty=$(echo "$RATE" | awk '{printf "%.3f", $1}')
echo "£ at live rate $rate_pretty/USD · API-equivalent, not your bill | size=11 color=$MUTED"
echo "Refresh now | refresh=true sfimage=arrow.clockwise"
