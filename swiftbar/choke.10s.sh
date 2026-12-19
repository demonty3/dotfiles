#!/usr/bin/env bash
# <xbar.title>Choke</xbar.title>
# <xbar.desc>Quiet when the Mac is fine; shouts when memory, CPU or heat is choking it, and names the culprit.</xbar.desc>
# <swiftbar.hideAbout>true</swiftbar.hideAbout>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# <swiftbar.hideDisablePlugin>true</swiftbar.hideDisablePlugin>
#
# Signals (all read-only, no sudo):
#   memory  kern.memorystatus_vm_pressure_level: 1 normal, 2 warning, 4 critical
#   cpu     busy % over the last second (top), and 1-min load vs core count
#   heat    pmset CPU_Speed_Limit below 100 means macOS is throttling
#   swap    shown for context only (macOS keeps swap around long after pressure ends)

PATH=/usr/bin:/bin:/usr/sbin:/sbin

cores=$(sysctl -n hw.ncpu)
mem_total_gb=$(( $(sysctl -n hw.memsize) / 1073741824 ))

# --- memory ---
pressure=$(sysctl -n kern.memorystatus_vm_pressure_level 2>/dev/null || echo 1)
free_pct=$(memory_pressure -Q 2>/dev/null | awk -F': ' '/free percentage/ {gsub("%","",$2); print $2}')
swap_used=$(sysctl -n vm.swapusage | awk '{for(i=1;i<=NF;i++) if($i=="used") {v=$(i+2); sub("M","",v); printf "%.1f", v/1024}}')

# --- cpu ---
cpu_busy=$(top -l 2 -n 0 -s 1 | awk '/CPU usage/ {idle=$7} END {gsub("%","",idle); printf "%d", 100-idle+0.5}')
load1=$(sysctl -n vm.loadavg | awk '{print $2}')
load_hi=$(awk -v l="$load1" -v c="$cores" 'BEGIN{print (l > c*1.0) ? 1 : 0}')

# --- heat ---
speed_limit=$(pmset -g therm 2>/dev/null | awk -F'= ' '/CPU_Speed_Limit/ {print $2+0}')
speed_limit=${speed_limit:-100}

# --- verdict: 0 fine, 1 strained, 2 choking ---
level=0; reasons=()
bump() { (( $1 > level )) && level=$1; reasons+=("$2"); }

case "$pressure" in
  4) bump 2 "MEM" ;;
  2) bump 1 "MEM" ;;
esac
if   (( cpu_busy >= 90 )) && (( load_hi )); then bump 2 "CPU"
elif (( cpu_busy >= 75 )); then bump 1 "CPU"
fi
if   (( speed_limit < 70 ));  then bump 2 "HOT"
elif (( speed_limit < 100 )); then bump 1 "HOT"
fi

# --- menu bar line ---
# No color= on rows that have submenus (SwiftBar 2.1.1 bug); the title line has none anyway.
label="${reasons[*]}"
case $level in
  0) echo "| sfimage=gauge.with.dots.needle.33percent sfcolor=#8e8e93" ;;
  1) echo "$label | sfimage=gauge.with.dots.needle.67percent sfcolor=#ff9f0a color=#ff9f0a" ;;
  2) echo "$label | sfimage=gauge.with.dots.needle.100percent sfcolor=#ff453a color=#ff453a" ;;
esac
echo "---"

case $level in
  0) echo "Running fine | sfimage=checkmark.circle" ;;
  1) echo "Strained: ${label// /, } | sfimage=exclamationmark.circle" ;;
  2) echo "Choking: ${label// /, } | sfimage=exclamationmark.triangle" ;;
esac
echo "---"

case "$pressure" in 4) p="critical";; 2) p="warning";; *) p="normal";; esac
echo "Memory pressure: $p (${free_pct:-?}% free of ${mem_total_gb} GB) | sfimage=memorychip"
echo "Swap in use: ${swap_used} GB | size=12"
echo "CPU: ${cpu_busy}% busy, load ${load1} on ${cores} cores | sfimage=cpu"
if (( speed_limit < 100 )); then
  echo "Heat: throttled to ${speed_limit}% speed | sfimage=thermometer.high"
else
  echo "Heat: not throttled | sfimage=thermometer.medium"
fi
echo "---"

echo "Top CPU | size=12"
ps -Aceo pcpu,comm -r | awk 'NR>1 && NR<=6 {pct=$1; $1=""; sub(/^ /,""); printf "%5.0f%%  %s | font=Menlo size=12\n", pct, substr($0,1,40)}'
echo "Top memory | size=12"
# top's MEM is the memory footprint Activity Monitor shows (counts compressed pages; ps RSS does not).
top -l 1 -o mem -n 5 -stats pid,mem | awk 'f {print} /^PID/ {f=1}' | while read -r pid mem; do
  name=$(ps -co comm= -p "$pid" 2>/dev/null) || continue
  printf "%6s  %s | font=Menlo size=12\n" "${mem%[+-]}" "${name:0:40}"
done
echo "---"
echo "Open Activity Monitor | bash=/usr/bin/open param1=-a param2='Activity Monitor' terminal=false"
echo "Refresh | refresh=true"
