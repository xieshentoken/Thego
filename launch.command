#!/bin/zsh -f
set -eu
unsetopt BG_NICE
umask 077

app="${0:A:h}/local_enhance"
python="$app/.venv/bin/python"
runtime="$app/.command-state"
pid_file="$runtime/server.pid"
log_file="$runtime/server.log"

fail() {
  print -u2 -r -- "$1"
  exit 1
}

valid_port() {
  [[ $1 =~ '^[1-9][0-9]{0,4}$' ]] && (( $1 <= 65535 ))
}

is_managed() {
  local process=$1 port=$2 descriptor
  [[ $process == <1-> ]] && valid_port "$port" || return 1
  # macOS Python can replace argv[0] with the framework binary after exec.
  descriptor=$(/usr/sbin/lsof -nP -a -p "$process" -d 1 -Fn 2>/dev/null) || return 1
  [[ $descriptor == *$'\n'"n$log_file" ]]
}

show_app() {
  local message=$1 url="http://127.0.0.1:$2/"
  print -r -- "Thego $message $url"
  if [[ ${THEGO_NO_BROWSER:-0} != 1 ]] && ! /usr/bin/open "$url"; then
    print -u2 -r -- "请在浏览器打开 $url"
  fi
}

require_free_port() {
  if /usr/sbin/lsof -nP -i4TCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; then
    fail "端口 $1 已被使用。可设置 THEGO_PORT 后重新启动。"
  fi
}

stop_server() {
  local process=$1 port=$2 step
  if ! is_managed "$process" "$port"; then
    /bin/rm -f -- "$pid_file"
    print 'Thego 未运行。'
    return
  fi

  if ! kill -TERM -- "-$process" 2>/dev/null && is_managed "$process" "$port"; then
    fail "无法终止 Thego（PID $process）。"
  fi
  # OpenFOAM 子进程与 GUI 在同一个进程组内。等进程组退出后再重启。
  for step in {1..100}; do
    if ! kill -0 -- "-$process" 2>/dev/null; then
      /bin/rm -f -- "$pid_file"
      print 'Thego 已终止。'
      return
    fi
    /bin/sleep 0.1
  done
  fail "Thego 未在 10 秒内退出（PID $process）。日志：$log_file"
}

action=${1:---start}
case "$action" in
  --start|--stop|--restart) ;;
  *) fail '用法：launch.command [--start | --stop | --restart]' ;;
esac
(( $# <= 1 )) || fail '用法：launch.command [--start | --stop | --restart]'

[[ -f "$app/gui/__main__.py" ]] || fail "找不到 Thego 程序：$app"
/bin/mkdir -p -- "$runtime"
zmodload zsh/system
: >> "$runtime/launcher.lock"
zsystem flock -t 30 "$runtime/launcher.lock" || fail '另一个 Thego 启停操作仍在进行。'

server_pid='' server_port=''
if [[ -s "$pid_file" ]]; then
  read -r server_pid server_port < "$pid_file" || true
fi

if [[ $action == --stop ]]; then
  stop_server "$server_pid" "$server_port"
  exit 0
fi

if [[ $action == --start ]] && is_managed "$server_pid" "$server_port"; then
  show_app '已在运行。' "$server_port"
  exit 0
fi

port=${THEGO_PORT:-8766}
if [[ $action == --restart && -z ${THEGO_PORT:-} ]] && is_managed "$server_pid" "$server_port"; then
  port=$server_port
fi
valid_port "$port" || fail 'THEGO_PORT 必须是 1 到 65535 的整数。'
[[ -x "$python" ]] || fail "找不到 Python 虚拟环境。请按 $app/README.md 安装依赖。"

move_id=${THEGO_MOVE_ID:-}
if [[ -n $move_id ]]; then
  [[ $action == --restart && $server_pid == "${THEGO_MOVE_PID:-}" && $port == "$server_port" ]] &&
    is_managed "$server_pid" "$port" || fail '迁移请求与当前服务不符。'
fi
if [[ $action == --restart ]]; then
  if [[ $port != "$server_port" ]]; then
    require_free_port "$port"
  fi
  stop_server "$server_pid" "$server_port"
fi

require_free_port "$port"

cd -- "$app"
if [[ -n $move_id ]]; then
  "$python" -B -m gui.storage_worker run || "$python" -B -m gui.storage_worker rollback
elif [[ -f "$runtime/migration.json" ]]; then
  "$python" -B -m gui.storage_worker recover
fi
if [[ -z $move_id && -f "$runtime/storage-copy.json" ]]; then
  "$python" -B -m gui.storage_location > "$runtime/storage-copy.log" 2>&1
fi
start_service() {
# The detached session also owns solver processes started by the GUI.
/usr/bin/nohup /usr/bin/env -u THEGO_MOVE_ID -u THEGO_MOVE_PID "$python" -c 'import os, sys; os.setsid(); os.execv(sys.executable, [sys.executable, *sys.argv[1:]])' \
  -u -m gui --host 127.0.0.1 --port "$port" --no-browser \
  </dev/null > "$log_file" 2>&1 &!
server_pid=$!
print -r -- "$server_pid $port" > "$pid_file"

for step in {1..100}; do
  if /usr/sbin/lsof -nP -a -p "$server_pid" -i4TCP@127.0.0.1:"$port" -sTCP:LISTEN >/dev/null 2>&1 &&
    /usr/bin/curl -fsS --noproxy '*' --max-time 1 "http://127.0.0.1:$port/api/cases" >/dev/null 2>&1; then
    return 0
  fi
  kill -0 "$server_pid" 2>/dev/null || break
  /bin/sleep 0.1
done

return 1
}

stop_failed_service() {
  if is_managed "$server_pid" "$port"; then
    stop_server "$server_pid" "$port"
  else
    /bin/rm -f -- "$pid_file"
  fi
}

if ! start_service; then
  stop_failed_service
  [[ -n $move_id ]] || fail "Thego 启动失败。日志：$log_file"
  "$python" -B -m gui.storage_worker rollback
  if ! start_service; then
    stop_failed_service
    fail "已恢复原数据路径，但服务未能启动。日志：$log_file"
  fi
fi
if [[ -n $move_id ]]; then
  "$python" -B -m gui.storage_worker finish
fi
show_app '已启动。' "$port"
