#!/bin/sh
# The local runner: every check of this repository, per platform, from one Mac. The GitHub Actions gate
# (.github/workflows/gate.yml, on a push to gate/**, release/** or main) runs the same targets on GitHub-hosted runners, off this
# Mac, and its per-row commit statuses count as this runner's records (import_pool, require).
#
#   ci/run.sh macos-arm64              natively
#   ci/run.sh macos-x64                under Rosetta (arch -x86_64), with the x64 CPython and Node
#   ci/run.sh linux-x64 | linux-arm64  in an ubuntu 22.04 container (pinned by digest; Docker, for example colima), in a
#                                      prepared image with the packages, built once per recipe (linux_recipe)
#   ci/run.sh windows-x64 --azure      the same on a throwaway Azure VM made for this run and deleted after it, pass,
#                                      fail or interrupted (ci/azure-windows.sh; `ci/azure-windows.sh sweep` deletes leftovers)
#   ci/run.sh windows-x64 --host user@host [--key file]   over SSH on a Windows machine (stock Windows with OpenSSH
#                                      server; ci/windows-prepare.ps1 runs there first and installs Git for Windows);
#                                      the job runs detached there (ci/windows-start.ps1), so a dropped connection only
#                                      delays the copy of its results
#   ci/run.sh network                  the corporate-network job (TLS inspection, authenticating proxy), in a container
#   ci/run.sh secrets                  gitleaks over every commit
#   ci/run.sh archives                 the plugin archives, the client tar (its sha256 must equal launcher.json's pin) and
#                                      the install files, with SHA256SUMS (a release build when the tree is stamped)
#   ci/run.sh index                    runtime-<id>.json from the bundles in ci/out/*/bundle (lock_sha256 kept)
#   ci/run.sh summary                  the table of the last results
#   ci/run.sh all [--azure | --host user@host]   everything (Windows from the start, in the background), the table,
#                                      then `record`
#   ci/run.sh record                   copy the table and logs to $THEODORE_CI_LOGS/<date>/plugin-<commit>-<time>/
#                                      (default ~/theodore-ci) and, when every row passed on a clean tree, write the
#                                      stamp green/plugin/<commit> ("checks green at <commit>")
#   ci/run.sh require [commit]         exit 0 only when that commit (default HEAD) has the stamp: release steps call it.
#                                      The GitHub Actions gate's statuses count (gate/plugin, or its per-row parts with this
#                                      Mac's records of the macOS rows: import_pool), and the stamp is then written here
#   ci/run.sh stamp                    record this tree's results per target and write the stamp when every target has
#                                      a green record at this commit (a target that failed for an outside reason is
#                                      rerun alone; a test failure needs a new commit)
#   ci/run.sh plan                     what HEAD needs, from what changed since the nearest stamped ancestor, by the table
#                                      CHANGE_TABLE below (inherit, text, windows, client, runtime), and the targets; a
#                                      release's version bump counts as text when it is nothing else (ci/textcheck.py)
#   ci/run.sh shipped                  the text class's proof: the archives built at HEAD differ from a build of the
#                                      stamped ancestor only in the files the plan allowed (after `archives`)
#   ci/run.sh selected [--azure]       run only those targets, then a stamp that names the ancestor the other rows are
#                                      inherited from (a runtime change runs `all`)
#   ci/run.sh lock-status              the shared lock's holder and its queue in order (lock-waits: today's waits and holds)
#
# Per platform: "shim" is sync_launchers --check and every test suite (on Windows against the real bundle, as the
# workflow did); "runtime" is build_bundle, smoke_test, and the launcher and installer suites against that bundle.
# Each runs with the pinned python-build-standalone CPython of the platform (ci/bootstrap_python.py), the same file
# users get. Outputs: ci/out/<platform>/{shim,runtime}.log and .result (pass, fail or not-run), bundle/ (the
# archives and manifest to publish), and ci/out/summary.txt. Containers mount the repository read-only.
# Exit status: 0 only when every result the target wrote is pass (record, stamp, selected: the stamp was written; all:
# that, and no row of this run failed or was not run). A release step still asks `require`: the stamp is what gates.

set -u
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
OUT="$ROOT/ci/out"
CACHE="$OUT/cache"
# Verified downloads are kept by their pinned sha256 for every job (bootstrap_python.py, build_bundle.py): a rerun never
# fetches them again. The containers see the same folder at /repo/ci/out/cache.
export THEODORE_FETCH_STORE="$CACHE/by-sha256"
# No result depends on where the check is launched: the host that runs it (Claude Code, Codex) exports variables the
# client reads to name its host; none reaches a target (tests/support.py removes them too, for a suite run by hand).
for _marker in $(env | grep -E '^(CLAUDECODE|CLAUDE_PID|THEODORE_HOST|CLAUDE_CODE_[A-Z0-9_]*|CLAUDE_PLUGIN_[A-Z0-9_]*|CODEX_[A-Z0-9_]*)=' | cut -d= -f1); do
  unset "$_marker"
done
# ubuntu:22.04 (glibc 2.35; the runtime's floor is 2.28): the multi-arch index digest, pulled 2026-11-10.
UBUNTU="ubuntu@sha256:076e7bf82319619f28dd0aa9c02ab34b055ad37100395b4f49a2ffba04fb5e11"
GITLEAKS_VERSION=8.30.1
HOST=
KEY=
AZURE=
STANDING=
KNOWN=
LOGS=${THEODORE_CI_LOGS:-$HOME/theodore-ci}
TARGET=${1:-}
[ $# -gt 0 ] && shift
while [ $# -gt 0 ]; do
  case "$1" in --host) HOST=${2:-}; shift ;; --key) KEY=${2:-}; shift ;; --azure) AZURE=1 ;;
    [0-9a-f]*) [ "$TARGET" = require ] && REQUIRE=$1 || { echo "unknown option $1" >&2; exit 64; } ;; *) echo "unknown option $1" >&2; exit 64 ;; esac
  shift
done

say() { printf 'ci: %s\n' "$*"; }
# Lanes and suite processes: 4 each by default on a machine with 8 or more cores (measured 2026-11-17 on 10 cores:
# the whole check in 16 min against about 60 one after another), 1 below that. A value given for either wins.
CI_WIDE=1; [ "$(getconf _NPROCESSORS_ONLN 2>/dev/null || echo 1)" -ge 8 ] 2>/dev/null && CI_WIDE=4
: "${CI_LOCAL_LANES:=$CI_WIDE}" "${CI_SHIM_PROCESSES:=$CI_WIDE}"
# The shim job's suite: every test module once. CI_SHIM_PROCESSES at 1 is unittest discover, as before; above 1 it runs
# the modules in that many processes (ci/par_unittest.py: the same tests, each once). Split the longest modules so
# several minutes of launcher, installer or service tests cannot be left running alone at the end.
# The runtime job's launcher and installer suites the same way (each test once, both dealt out test by test).
SHIM_SPLIT="test_client test_launcher test_installer test_service"
if [ "${CI_SHIM_PROCESSES:-1}" -gt 1 ] 2>/dev/null; then SHIM_SUITE="ci/par_unittest.py $CI_SHIM_PROCESSES --split $SHIM_SPLIT"
  RUNTIME_SUITE="ci/par_unittest.py $CI_SHIM_PROCESSES --only test_launcher test_installer --split test_launcher test_installer"
else SHIM_SUITE="-m unittest discover -s tests -v"; RUNTIME_SUITE="-m unittest -v tests.test_launcher tests.test_installer"; fi
# One machine of several (the GitHub Actions gate, .github/workflows/gate.yml): CI_JOBS=shim or runtime runs only that job
# of a platform target (the other's result is not-run), CI_SHIM_PART=k/n only part k of n of the shim suite and
# CI_RUNTIME_PART=k/n only part k of n of the runtime job's suites (ci/par_unittest.py --part: the n parts are every test
# once; a-b/n: parts a to b). Unset, everything runs, as before.
case "${CI_JOBS:-}" in ''|shim|runtime) ;; *) echo "CI_JOBS is shim or runtime" >&2; exit 64 ;; esac
[ "${CI_JOBS:-}" != shim ] || CI_SHIM_ONLY=1
# CI_SHIM_MODULES="test_a test_b ...": only those modules of the shim suite (ci/par_unittest.py --only; the gate's macOS
# rows run the modules that hold macOS behaviour, MACOS_SHIM_MODULES in gate-jobs.yml, and every other module runs on
# Linux and Windows). Not with CI_SHIM_PART. Unset, every module runs, as before (this Mac's own `ci/run.sh macos-*`).
if [ -n "${CI_SHIM_MODULES:-}" ]; then
  [ -z "${CI_SHIM_PART:-}" ] || { echo "CI_SHIM_MODULES and CI_SHIM_PART do not go together" >&2; exit 64; }
  case "$SHIM_SUITE" in ci/par_unittest.py*) SHIM_SUITE="ci/par_unittest.py $CI_SHIM_PROCESSES --only $CI_SHIM_MODULES --split $SHIM_SPLIT" ;;
    *) SHIM_SUITE="-m unittest -v $(for m in $CI_SHIM_MODULES; do printf 'tests.%s ' "$m"; done)" ;; esac
fi
if [ -n "${CI_SHIM_PART:-}" ]; then
  case "$SHIM_SUITE" in ci/par_unittest.py*) SHIM_SUITE="$SHIM_SUITE --part $CI_SHIM_PART" ;;
    *) echo "CI_SHIM_PART needs CI_SHIM_PROCESSES above 1 (ci/par_unittest.py)" >&2; exit 64 ;; esac
fi
if [ -n "${CI_RUNTIME_PART:-}" ]; then
  case "$RUNTIME_SUITE" in ci/par_unittest.py*) RUNTIME_SUITE="$RUNTIME_SUITE --part $CI_RUNTIME_PART" ;;
    *) echo "CI_RUNTIME_PART needs CI_SHIM_PROCESSES above 1 (ci/par_unittest.py)" >&2; exit 64 ;; esac
fi
host_key() { # this machine's platform key (darwin-arm64, darwin-x64, linux-arm64, linux-x64)
  case "$(uname -s):$(uname -m)" in Darwin:arm64) echo darwin-arm64 ;; Darwin:*) echo darwin-x64 ;;
    Linux:aarch64|Linux:arm64) echo linux-arm64 ;; *) echo linux-x64 ;; esac
}
result() { # name job pass|fail|not-run
  mkdir -p "$OUT/$1"; printf '%s\n' "$3" > "$OUT/$1/$2.result"; say "$1 $2: $3"
}
# name/job...: true only when each one's result is pass. A target's exit status comes from here (the end of this file),
# never from its job function, whose last command is often a line it prints (2026-11-25: the engine's runner exited 0
# with a failed shard for that reason, and this one exited 0 after any failed target).
passed() {
  for _p in "$@"; do [ "$(cat "$OUT/$_p.result" 2>/dev/null | tr -d '\r')" = pass ] || return 1; done
}
host_python() { command -v python3 || echo /usr/bin/python3; }
fresh() { # dir: empty it (the variable is never empty: every caller passes a path under $OUT)
  rm -rf "${1:?}"; mkdir -p "${1:?}"
}

# --- one platform on this Mac (natively or under Rosetta) ----------------------------------------------------------
run_mac() { # name platform-key arch-prefix
  name=$1 key=$2 prefix=$3
  dir="$OUT/$name"
  mkdir -p "$dir" "$CACHE"; fresh "$dir/bundle"; fresh "$dir/tmp"; rm -rf "${dir:?}/work"; rm -f "$dir/"*.result "$dir/"*.log
  PY=$("$(host_python)" "$ROOT/ci/bootstrap_python.py" "$key" "$OUT/python-$key" "$CACHE") ||
    { result "$name" shim fail; result "$name" runtime fail; return; }
  say "$name: $($prefix "$PY" -c 'import platform,sys; print(sys.version.split()[0], platform.machine())')"
  if [ "${CI_JOBS:-}" = runtime ]; then result "$name" shim not-run; else
  ( cd "$ROOT" && export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$dir/tmp" &&
    $prefix "$PY" tools/sync_launchers.py --check && $prefix "$PY" $SHIM_SUITE ) > "$dir/shim.log" 2>&1 \
    && result "$name" shim pass || result "$name" shim fail
  fi
  [ -n "${CI_SHIM_ONLY:-}" ] && { result "$name" runtime not-run; rm -rf "${dir:?}/work" "${dir:?}/tmp"; return; }
  ( cd "$ROOT" && export PYTHONDONTWRITEBYTECODE=1 TMPDIR="$dir/tmp" &&
    $prefix "$PY" runtime/build/build_bundle.py --platform "$key" --out "$dir/bundle" --work "$dir/work" --cache "$CACHE/bundle-$key" &&
    $prefix "$PY" runtime/build/smoke_test.py --bundle "$dir/bundle" --platform "$key" &&
    THEODORE_TEST_BUNDLE="$dir/bundle" $prefix "$PY" $RUNTIME_SUITE ) > "$dir/runtime.log" 2>&1 \
    && result "$name" runtime pass || result "$name" runtime fail
  rm -rf "${dir:?}/work" "${dir:?}/tmp"
}

# --- one platform in a container -------------------------------------------------------------------------------------
# The prepared image every Linux job runs in: the pinned ubuntu digest with what the old runners had and the jobs use (a
# Python to bootstrap the pinned one, curl, openssl, xz, git, one font with fontconfig: skia-canvas measures text with
# the system's fonts, a desktop Linux always has some; tinyproxy for the network job; jq for the gate's own tests) and the user tester. It is named
# after its recipe and platform, built once where the job runs (this Mac's Docker or the standing machine's) and reused:
# no apt at run time, so no mirror can hold a job; a changed recipe is a new name, so a new image by itself.
linux_recipe() {
  cat <<DOCKER
FROM $UBUNTU
RUN echo 'Acquire::Retries "5";' > /etc/apt/apt.conf.d/80retries && export DEBIAN_FRONTEND=noninteractive && apt-get update -qq >/dev/null \\
  && apt-get install -y -qq --no-install-recommends python3 curl ca-certificates openssl xz-utils git fontconfig fonts-dejavu-core tinyproxy jq >/dev/null \\
  && rm -rf /var/lib/apt/lists/* && useradd -m tester
DOCKER
}
linux_image_tag() { echo "theodore-plugin-ci:$(printf '%s %s' "$(linux_recipe)" "$1" | shasum -a 256 | cut -c1-12)"; }
linux_image() { # docker-platform log: the prepared image's tag, built when this Docker does not have it (its output in log)
  tag=$(linux_image_tag "$1")
  docker image inspect "$tag" >/dev/null 2>&1 && { echo "$tag"; return 0; }
  say "building the prepared image $tag for $1 (once)" >&2
  if linux_recipe | docker build --platform "$1" -t "$tag" - > "$2" 2>&1; then echo "$tag"; return 0; fi
  say "the prepared image $tag did not build (docker build of linux_recipe in ci/run.sh; $2)" >&2; return 1
}
in_container() { # docker-platform name script; returns 3 when the prepared image did not build
  dplat=$1 name=$2 script=$3
  command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 || { say "docker is not running"; return 1; }
  mkdir -p "$OUT/$name" "$CACHE"
  image=$(linux_image "$dplat" "$OUT/$name/image.log") || return 3
  # The container's own deadline (CI_CONTAINER_SECONDS, default 1800; a Linux suite takes 6 to 7 minutes on its
  # standing machine): a container that goes past it is killed by name, never another job's (CI of 0.5.10, 3 Dec: an
  # emulated linux/amd64 container ran 88 minutes to the lane's 5400 s deadline, holding the shared lock).
  secs=${CI_CONTAINER_SECONDS:-1800}; cname="theodore-ci-$$-$name-$(date +%s)"
  docker run --rm --name "$cname" --label "theodore-ci=$$" --platform "$dplat" -v "$ROOT:/repo:ro" -v "$OUT/$name:/repo/ci/out/$name" -v "$CACHE:/repo/ci/out/cache" -e THEODORE_FETCH_STORE=/repo/ci/out/cache/by-sha256 -e THEODORE_CI_HOSTED="${THEODORE_CI_HOSTED:-}" \
    -e CI_NAME="$name" -e PYTHONDONTWRITEBYTECODE=1 -w /repo "$image" sh -c "$script" &
  dpid=$!
  ( sleep "$secs"; docker kill "$cname" >/dev/null 2>&1 && say "$name: its container was killed at its deadline ($secs s)" ) &
  tpid=$!
  wait "$dpid"; rc=$?
  kill "$tpid" 2>/dev/null; wait "$tpid" 2>/dev/null
  # On a Linux host the container's chown to its tester user leaves the folders to that uid, which is not this user
  # (on this Mac, Docker's file sharing maps them back): they come back to this user, so the results can be written.
  if [ "$(uname -s)" = Linux ] && { [ ! -w "$OUT/$name" ] || [ ! -w "$CACHE" ]; }; then
    sudo -n chown -R "$(id -u):$(id -g)" "$OUT/$name" "$CACHE" 2>/dev/null || say "$name: the container's files are not this user's (no sudo)"
  fi
  return $rc
}
emulated() { # docker-platform: true when this Mac would run that platform's containers emulated
  case "$(uname -m):$1" in arm64:linux/amd64|x86_64:linux/arm64) return 0 ;; *) return 1 ;; esac
}
SETUP='set -e'

run_linux() { # name docker-platform platform-key
  name=$1 dplat=$2 key=$3
  dir="$OUT/$name"
  mkdir -p "$dir"; rm -rf "${dir:?}/bundle"; rm -f "$dir/"*.result
  # the shim job's line in the container (CI_JOBS=runtime: not run)
  if [ "${CI_JOBS:-}" = runtime ]; then shimline='echo not-run > $O/shim.result'
  else shimline='( $PY tools/sync_launchers.py --check && $PY '"$SHIM_SUITE"' ) > $O/shim.log 2>&1 && echo pass > $O/shim.result || echo fail > $O/shim.result'; fi
  # TMPDIR inside the checkout, as on the macOS rows (run_native: $dir/tmp), so the suite's home folder sits under the
  # working folder here too: a test that reads a path against the working folder fails on Linux as it does on a Mac
  # (3bfc111, test_chatbuild's relative cache, failed only on the macOS row while /tmp hid it here).
  in_container "$dplat" "$name" "$SETUP
    chown -R tester /repo/ci/out/$name /repo/ci/out/cache
    su tester -c 'cd /repo; O=ci/out/$name; rm -rf \$O/tmp; mkdir -p \$O/tmp; export TMPDIR=/repo/\$O/tmp PYTHONDONTWRITEBYTECODE=1
      PY=\$(python3 ci/bootstrap_python.py $key /home/tester/py ci/out/cache) || exit 1
      $shimline
      $( [ -n "${CI_SHIM_ONLY:-}" ] && echo 'exit 0;' )  # shim only: the runner records runtime as not-run
      ( \$PY runtime/build/build_bundle.py --platform $key --out \$O/bundle --work /tmp/work --cache ci/out/cache/bundle-$key &&
        \$PY runtime/build/smoke_test.py --bundle \$O/bundle --platform $key &&
        THEODORE_TEST_BUNDLE=/repo/\$O/bundle \$PY $RUNTIME_SUITE ) > \$O/runtime.log 2>&1 && echo pass > \$O/runtime.result || echo fail > \$O/runtime.result'" \
    || { [ $? -eq 3 ] && { echo fail > "$dir/shim.result"; echo fail > "$dir/runtime.result"; }; say "$name: the container did not finish"; }
  for job in shim runtime; do [ -f "$dir/$job.result" ] || echo not-run > "$dir/$job.result"; say "$name $job: $(cat "$dir/$job.result")"; done
}

# --- one Linux platform on a standing Linux build machine --------------------------------------------------------------
# CI_LINUX_MACHINE_X64 / CI_LINUX_MACHINE_ARM64 (default engine-linux-x64 / engine-linux-arm64; none: this Mac's
# containers): ci/build-machine.sh's Linux machines (BUILD_MACHINE_OS=linux-*), started for the job with a lease and
# deallocated after it when no other run holds them. The same container (the pinned ubuntu digest), the same commands, at
# the machine's own architecture (no emulation); the suites in CI_REMOTE_PROCESSES (default 6) processes. What goes: the
# tracked files of HEAD (as to Windows). What comes back: the job's folder (logs, results, the bundle). Its download and
# bundle caches stay on the machine (~/cache/plugin). A machine that is missing, in use or does not start: this Mac's
# container, as before.
linux_machine() { # name: the standing machine for it, when it exists
  case "$1" in linux-x64) m=${CI_LINUX_MACHINE_X64:-engine-linux-x64} ;; *) m=${CI_LINUX_MACHINE_ARM64:-engine-linux-arm64} ;; esac
  [ "$m" != none ] && [ -f "${BUILD_MACHINE_HOME:-$HOME/.theodore-build}/$m/host" ] && echo "$m"
}
run_linux_standing() { # name docker-platform platform-key machine
  name=$1 dplat=$2 key=$3 m=$4
  dir="$OUT/$name"; mkdir -p "$dir"; rm -rf "${dir:?}/bundle"; rm -f "$dir/"*.result "$dir/"*.log
  t0=$(date +%s)
  export BUILD_MACHINE_LEASE_PID=$$
  if ! rhost=$(bash "$ROOT/ci/build-machine.sh" start "$m" 2>>"$dir/standing.log"); then
    bash "$ROOT/ci/build-machine.sh" stop "$m" >>"$dir/standing.log" 2>&1
    if emulated "$dplat" && [ -z "${CI_LINUX_EMULATED:-}" ]; then
      # Emulated, the suite takes far longer than the lane's deadline (CI of 0.5.10: 88 minutes, then killed): not run
      # now, so the run ends with its other jobs and the shared lock goes. CI_LINUX_EMULATED=1 runs it anyway.
      say "$name: the standing machine $m is in use or did not start ($dir/standing.log), and this Mac would run $dplat emulated: not run; run ci/run.sh $name --azure once $m is free"
      for job in shim runtime; do echo not-run > "$dir/$job.result"; done
      return
    fi
    say "$name: the standing machine $m is in use or did not start ($dir/standing.log): this Mac's container instead"
    run_linux "$name" "$dplat" "$key"; return
  fi
  say "$name: standing machine $m ready after $(( $(date +%s) - t0 )) s"
  rknown=$(bash "$ROOT/ci/build-machine.sh" known-hosts "$m")
  RSSH="-i ${KEY:-$HOME/.ssh/theodore_ci} -o BatchMode=yes -o ConnectTimeout=20 -o ServerAliveInterval=30 -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=$rknown"
  procs=${CI_REMOTE_PROCESSES:-6}
  shim="ci/par_unittest.py $procs --split $SHIM_SPLIT"
  rt="ci/par_unittest.py $procs --only test_launcher test_installer --split test_launcher test_installer"
  [ "$procs" -gt 1 ] 2>/dev/null || { shim="-m unittest discover -s tests -v"; rt="-m unittest -v tests.test_launcher tests.test_installer"; }
  only=; [ -z "${CI_SHIM_ONLY:-}" ] || only='exit 0;'
  # The container's script: run_linux's, with this machine's folders, in the same prepared image built on the machine
  # (kept on its disk between runs)
  img=$(linux_image_tag "$dplat")
  cat > "$dir/remote-job.sh" <<JOB
set -u
rm -rf ~/n; mkdir -p ~/n/repo ~/n/out/$name ~/cache/plugin && tar -xf ~/in.tar -C ~/n/repo && rm -f ~/in.tar || exit 1
mkdir -p ~/n/repo/ci/out/$name ~/n/repo/ci/out/cache  # the mount points (ci/out is not tracked; the repository is mounted read-only)
if ! sudo docker image inspect $img >/dev/null 2>&1; then
  echo "building the prepared image $img for $dplat (once on this machine)"
  sudo docker build --platform $dplat -t $img - <<'RECIPE' || { echo "ci: the prepared image $img did not build (docker build of linux_recipe in ci/run.sh, on $m)"; echo fail > ~/n/out/$name/shim.result; echo fail > ~/n/out/$name/runtime.result; }
$(linux_recipe)
RECIPE
fi
sudo docker image inspect $img >/dev/null 2>&1 &&
sudo docker run --rm --platform $dplat -v ~/n/repo:/repo:ro -v ~/n/out/$name:/repo/ci/out/$name -v ~/cache/plugin:/repo/ci/out/cache \\
  -e THEODORE_FETCH_STORE=/repo/ci/out/cache/by-sha256 -e CI_NAME=$name -e PYTHONDONTWRITEBYTECODE=1 -w /repo $img sh -c '$(printf '%s' "$SETUP" | sed "s/'/'\\\\''/g")
    chown -R tester /repo/ci/out/$name /repo/ci/out/cache
    su tester -c "cd /repo; O=ci/out/$name; rm -rf \\\$O/tmp; mkdir -p \\\$O/tmp; export TMPDIR=/repo/\\\$O/tmp PYTHONDONTWRITEBYTECODE=1
      PY=\\\$(python3 ci/bootstrap_python.py $key /home/tester/py ci/out/cache) || exit 1
      ( \\\$PY tools/sync_launchers.py --check && \\\$PY $shim ) > \\\$O/shim.log 2>&1 && echo pass > \\\$O/shim.result || echo fail > \\\$O/shim.result
      $only
      ( \\\$PY runtime/build/build_bundle.py --platform $key --out \\\$O/bundle --work /tmp/work --cache ci/out/cache/bundle-$key &&
        \\\$PY runtime/build/smoke_test.py --bundle \\\$O/bundle --platform $key &&
        THEODORE_TEST_BUNDLE=/repo/\\\$O/bundle \\\$PY $rt ) > \\\$O/runtime.log 2>&1 && echo pass > \\\$O/runtime.result || echo fail > \\\$O/runtime.result"'
sudo chown -R \$(id -u) ~/n/out
tar -C ~/n/out/$name -cf ~/out.tar . && rm -rf ~/n
JOB
  ( cd "$ROOT" && git ls-files -z | COPYFILE_DISABLE=1 xargs -0 tar --no-mac-metadata --no-xattrs -cf "$dir/in.tar" ) &&
    scp -q $RSSH "$dir/in.tar" "$rhost:in.tar" >>"$dir/standing.log" 2>&1 &&
    ssh $RSSH "$rhost" 'bash -s' < "$dir/remote-job.sh" >>"$dir/standing.log" 2>&1
  scp -q $RSSH "$rhost:out.tar" "$dir/out.tar" >>"$dir/standing.log" 2>&1 && tar -xf "$dir/out.tar" -C "$dir"
  rm -f "$dir/in.tar" "$dir/out.tar"
  # deallocated in the background: the results are here, and the deallocation (minutes) holds nothing of this run
  ( bash "$ROOT/ci/build-machine.sh" stop "$m" >>"$dir/standing.log" 2>&1 & )
  for job in shim runtime; do [ -f "$dir/$job.result" ] || echo not-run > "$dir/$job.result"; say "$name $job: $(cat "$dir/$job.result")"; done
  echo "$(( $(date +%s) - t0 ))" > "$dir/job.seconds"
}

# --- the corporate network: a trusted inspecting certificate and an authenticating proxy --------------------------------
# In a linux/arm64 container: tinyproxy stops after its first request under x86-64 emulation on an Apple-silicon
# host, and the job tests the launcher and the client, which are the same on every Linux.
run_network() {
  dir="$OUT/network"; mkdir -p "$dir"; rm -f "$dir/"*.result "$dir/"*.log
  in_container linux/arm64 network "$SETUP
    openssl req -x509 -newkey rsa:2048 -nodes -keyout /tmp/trusted-key.pem -out /tmp/trusted-cert.pem -days 2 -subj /CN=127.0.0.1 \
      -addext subjectAltName=IP:127.0.0.1,DNS:localhost -addext basicConstraints=critical,CA:TRUE 2>/dev/null
    chmod 644 /tmp/trusted-key.pem
    cp /tmp/trusted-cert.pem /usr/local/share/ca-certificates/theodore-test.crt && update-ca-certificates >/dev/null
    printf 'Port 18888\nListen 127.0.0.1\nTimeout 600\nBasicAuth tester secret\nAllow 127.0.0.1\n' > /tmp/tinyproxy.conf
    tinyproxy -d -c /tmp/tinyproxy.conf > /tmp/tinyproxy.log 2>&1 &
    sleep 1
    code=\$(curl -s -o /dev/null -w '%{http_code}' -x http://127.0.0.1:18888 http://example.com/ || true)
    echo \"proxy without credentials answers \$code\" > ci/out/network/network.log; test \"\$code\" = 407
    chown -R tester ci/out/network ci/out/cache
    su tester -c 'cd /repo; PY=\$(python3 ci/bootstrap_python.py linux-arm64 /home/tester/py ci/out/cache) &&
      THEODORE_TEST_TRUSTED_CERT=/tmp/trusted-cert.pem:/tmp/trusted-key.pem THEODORE_TEST_AUTH_PROXY=http://127.0.0.1:18888 \
      THEODORE_TEST_AUTH_PROXY_CREDENTIALS=tester:secret \$PY -m unittest -v tests.test_launcher.CorporateNetwork' >> ci/out/network/network.log 2>&1" \
    && result network job pass || result network job fail
  grep -E "^Ran|^OK|^FAILED|proxy without" "$dir/network.log" 2>/dev/null
}

# --- secrets: gitleaks over every commit ---------------------------------------------------------------------------------
run_secrets() {
  dir="$OUT/secrets"; mkdir -p "$dir" "$CACHE"
  asset=$(host_key | tr - _)
  tgz="$CACHE/gitleaks_${GITLEAKS_VERSION}_$asset.tar.gz"
  [ -f "$tgz" ] || curl -sSf --proto =https -L --retry 5 --retry-all-errors --retry-delay 2 -C - -o "$tgz" "https://github.com/gitleaks/gitleaks/releases/download/v$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION}_$asset.tar.gz"
  # The release's own checksum file names the sha256 of every archive; the archive must match it.
  sums="$CACHE/gitleaks_${GITLEAKS_VERSION}_checksums.txt"
  [ -f "$sums" ] || curl -sSf --proto =https -L --retry 5 --retry-all-errors --retry-delay 2 -C - -o "$sums" "https://github.com/gitleaks/gitleaks/releases/download/v$GITLEAKS_VERSION/gitleaks_${GITLEAKS_VERSION}_checksums.txt"
  want=$(grep " gitleaks_${GITLEAKS_VERSION}_$asset.tar.gz\$" "$sums" | cut -d' ' -f1)
  got=$(shasum -a 256 "$tgz" | cut -d' ' -f1)
  if [ -z "$want" ] || [ "$got" != "$want" ]; then rm -f "$tgz"; say "gitleaks archive sha256 $got does not match the release's checksums"; result secrets scan fail; return; fi
  tar -xzf "$tgz" -C "$dir" gitleaks
  ( cd "$ROOT" && "$dir/gitleaks" git . --no-banner --redact --exit-code 1 ) > "$dir/scan.log" 2>&1 && result secrets scan pass || result secrets scan fail
  tail -n 2 "$dir/scan.log"
}

# --- the combined runtime index --------------------------------------------------------------------------------------------
run_index() {
  dir="$OUT/index"; fresh "$dir"; mkdir -p "$dir/bundles"
  have=
  for pair in macos-arm64:darwin-arm64 macos-x64:darwin-x64 windows-x64:win32-x64 linux-x64:linux-x64 linux-arm64:linux-arm64; do
    name=${pair%%:*} key=${pair#*:}
    if [ "$(cat "$OUT/$name/runtime.result" 2>/dev/null | tr -d '\r')" = pass ] && ls "$OUT/$name/bundle/"*"$key.manifest.json" >/dev/null 2>&1; then
      ln -s "$OUT/$name/bundle" "$dir/bundles/$key"; have="$have,$key"
    fi
  done
  [ -n "$have" ] || { say "index: no passing bundle"; result index build not-run; return; }
  "$(host_python)" "$ROOT/tools/runtime_index.py" "$dir/bundles" --out "$dir" --platforms "${have#,}" > "$dir/index.log" 2>&1 \
    && result index build pass || result index build fail
  case "$have" in *darwin-arm64*darwin-x64*win32-x64*linux-x64*linux-arm64*) ;; *) say "index: only ${have#,}: not all five platforms, not publishable" ;; esac
  cat "$dir/index.log"
}

# --- Windows over SSH --------------------------------------------------------------------------------------------------------
run_windows() {
  name=windows-x64; dir="$OUT/$name"; fresh "$dir"; commit > "$dir/commit"
  [ -n "$HOST" ] || { say "windows-x64 needs --host user@host"; result "$name" shim not-run; result "$name" runtime not-run; return; }
  pins=$("$(host_python)" -c 'import json,sys; p=json.load(open(sys.argv[1]))["python"]; a=p["assets"]["win32-x64"]; print(p["pbs_release"], a["file"], a["sha256"])' \
    "$ROOT/runtime/locks/versions.json")
  ( cd "$ROOT" && git ls-files -z | COPYFILE_DISABLE=1 xargs -0 tar --no-mac-metadata --no-xattrs -cf "$dir/repo.tar" ) || { result "$name" shim fail; result "$name" runtime fail; return; }
  SSHO="-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ServerAliveInterval=60 ${KNOWN:+-o UserKnownHostsFile=$KNOWN} ${KEY:+-i $KEY}"
  # Retried: a connection can drop (this Mac may switch uplinks); the job itself runs detached on the machine.
  retry() { n=0; until "$@"; do n=$((n + 1)); [ $n -lt 5 ] || return 1; [ -z "${ADMIT:-}" ] || $ADMIT >/dev/null 2>&1; sleep 20; done; }
  # On a throwaway Azure machine the pinned CPython and the bundle cache live in C:\theodore-ci-cache, which outlives
  # the run (a prepared image keeps it).
  keep=; [ -z "$AZURE$STANDING" ] || keep='; New-Item -ItemType Directory -Force C:\theodore-ci-cache | Out-Null'
  # The suites side by side (each test once; windows-run.ps1), the default since the first-run tests wait for the
  # background stage 2 as long as a machine running every suite at once needs (tests/support.py wait_jobs, 240 s; it was
  # 60 s and failed twice under that load on 8 vCPU, 2026-11-13). CI_WINDOWS_SERIAL=1: one after another.
  mode=; [ "${CI_WINDOWS_SERIAL:-}" != 1 ] || mode=serial
  # The poll's limit: the last run that passed here, plus half and 15 min (CI_WINDOWS_TIMEOUT overrides; 3 h without one).
  # The history is kept per kind of machine (a warm standing machine's time must never budget a cold throwaway run: the
  # engine's watchdog cut rc.17's Windows build that way), and the limit never goes under 5400 s (it is for a hang).
  if [ -n "$STANDING" ]; then hist="-standing"; elif [ -n "$AZURE" ]; then hist="-azure"; else hist="-host"; fi
  limit=${CI_WINDOWS_TIMEOUT:-}
  if [ -z "$limit" ]; then
    last=$(cat "$LOGS/history/plugin-windows$hist.seconds" 2>/dev/null)
    case "$last" in ''|*[!0-9]*) limit=10800 ;; *) limit=$(( last * 3 / 2 + 900 )); [ "$limit" -ge 5400 ] || limit=5400 ;; esac
  fi
  say "windows-x64: poll limit $limit s"
  if retry ssh $SSHO -o ConnectTimeout=20 "$HOST" "powershell -NoProfile -Command \"Remove-Item -Recurse -Force C:\\theodore-ci -ErrorAction SilentlyContinue; New-Item -ItemType Directory C:\\theodore-ci\\repo | Out-Null$keep\"" > "$dir/remote.log" 2>&1 &&
      retry scp -q $SSHO -o ConnectTimeout=20 "$dir/repo.tar" "$HOST:C:/theodore-ci/repo.tar" >> "$dir/remote.log" 2>&1 &&
      retry ssh $SSHO -o ConnectTimeout=20 "$HOST" "(if not exist C:\\theodore-ci\\started C:\\Windows\\System32\\tar.exe -xf C:\\theodore-ci\\repo.tar -C C:\\theodore-ci\\repo) & powershell -NoProfile -ExecutionPolicy Bypass -File C:\\theodore-ci\\repo\\ci\\windows-start.ps1 $pins $mode" >> "$dir/remote.log" 2>&1; then
    # windows-run.ps1 writes runtime.result last. A failed poll (a dropped connection) is only retried, up to the limit.
    wstart=$(date +%s)
    until ssh $SSHO -o ConnectTimeout=20 "$HOST" 'if exist C:\theodore-ci\out\runtime.result echo done' 2>/dev/null | grep -q done; do
      [ $(( $(date +%s) - wstart )) -lt "$limit" ] || { say "windows-x64: no result after $limit s"; break; }
      # Not answering: on Azure, this Mac may have changed address; admit the new one (the job runs on regardless).
      ssh $SSHO -o ConnectTimeout=20 "$HOST" 'echo up' >/dev/null 2>&1 || { [ -z "${ADMIT:-}" ] || $ADMIT >> "$dir/remote.log" 2>&1; }
      sleep 30
    done
  fi
  retry scp -q -r $SSHO -o ConnectTimeout=20 "$HOST:C:/theodore-ci/out/*" "$dir/" 2>>"$dir/remote.log"
  for job in shim runtime; do [ -f "$dir/$job.result" ] || echo not-run > "$dir/$job.result"; say "$name $job: $(tr -d '\r' < "$dir/$job.result")"; done
  [ -z "${wstart:-}" ] || echo "$(( $(date +%s) - wstart ))" > "$dir/job.seconds"
  if [ "$(tr -d '\r' < "$dir/shim.result")" = pass ] && [ "$(tr -d '\r' < "$dir/runtime.result")" = pass ] && [ -n "${wstart:-}" ]; then
    mkdir -p "$LOGS/history" && echo "$(( $(date +%s) - wstart ))" > "$LOGS/history/plugin-windows$hist.seconds"
  fi
  rm -f "$dir/repo.tar"
}

# --- Windows on the standing build machine ----------------------------------------------------------------------------------
# With --azure, Windows goes to the standing build machine CI_WIN_MACHINE (default plugin-win; ci/build-machine.sh, the
# same file as the engine's scripts/build-machine.sh) when it exists: started for this run with a lease, its warm
# C:\theodore-ci-cache kept (the pinned CPython, the bundle download cache), deallocated after the run when no other run
# holds it. CI_WIN_MACHINE=none, a machine that is missing, in use or does not start: the throwaway VM, as before.
standing_name() {
  m=${CI_WIN_MACHINE:-plugin-win}
  [ "$m" != none ] && [ -f "${BUILD_MACHINE_HOME:-$HOME/.theodore-build}/$m/host" ] && echo "$m"
}
run_windows_standing() {
  m=$(standing_name); dir="$OUT/windows-x64"; mkdir -p "$dir"
  started=$(date +%s)
  export BUILD_MACHINE_LEASE_PID=$$
  trap "bash '$ROOT/ci/build-machine.sh' stop '$m' >> '$dir/standing.log' 2>&1" EXIT
  trap 'exit 130' INT TERM HUP
  if HOST=$(bash "$ROOT/ci/build-machine.sh" start "$m" 2>>"$dir/standing.log"); then
    KEY=${KEY:-$HOME/.ssh/theodore_ci} KNOWN=$(bash "$ROOT/ci/build-machine.sh" known-hosts "$m") STANDING=1
    say "windows-x64: standing machine $m ready after $(( $(date +%s) - started )) s"
    run_windows
    trap - EXIT INT TERM HUP
    # deallocated in the background: the results are here, and the deallocation (minutes) holds nothing of this run
    ( bash "$ROOT/ci/build-machine.sh" stop "$m" >> "$dir/standing.log" 2>&1 & )
  else
    trap - EXIT INT TERM HUP
    bash "$ROOT/ci/build-machine.sh" stop "$m" >> "$dir/standing.log" 2>&1
    say "windows-x64: the standing machine $m is in use or did not start (ci/out/windows-x64/standing.log): a throwaway VM instead"
    HOST=; run_windows_azure
  fi
}

# --- Windows on a throwaway Azure VM ---------------------------------------------------------------------------------------
run_windows_azure() {
  state="$OUT/azure-windows"; dir="$OUT/windows-x64"
  mkdir -p "$dir"
  if [ -f "$state/group" ] && [ "$(az group exists -n "$(cat "$state/group")" -o tsv 2>/dev/null)" = false ]; then
    say "clearing $state: its group $(cat "$state/group") no longer exists"; rm -rf "${state:?}"
  fi
  [ ! -f "$state/group" ] || { say "$state still names a machine: ci/azure-windows.sh down $state"; result windows-x64 shim not-run; result windows-x64 runtime not-run; return; }
  # The VM is deleted on every way out: the end of this function, a failure, or a signal (the signal handler exits,
  # which runs the EXIT trap). The trap carries the paths by value.
  trap "bash '$ROOT/ci/azure-windows.sh' down '$state' >> '$dir/azure.log' 2>&1" EXIT
  trap 'exit 130' INT TERM HUP
  # Started by ci/run.sh all: end (and delete the machine) as soon as that run is gone.
  if [ -n "${CI_PARENT:-}" ]; then me=$$; ( while kill -0 "$CI_PARENT" 2>/dev/null; do sleep 10; done; kill -TERM "$me" 2>/dev/null ) & fi
  # Groups an earlier run could not delete (its Mac lost the network): past their deadline, deleted now.
  bash "$ROOT/ci/azure-windows.sh" sweep $(( ${CI_AZURE_DEADLINE_HOURS:-4} + 1 )) >> "$dir/azure.log" 2>&1
  started=$(date +%s)
  if CI_AZURE_KEY="${KEY:-$HOME/.ssh/theodore_ci}" bash "$ROOT/ci/azure-windows.sh" up "$state" > "$dir/azure.log" 2>&1; then
    HOST=$(cat "$state/host") KEY=${KEY:-$HOME/.ssh/theodore_ci} KNOWN="$state/known_hosts"
    ADMIT="bash $ROOT/ci/azure-windows.sh admit $state"
    say "windows-x64: $(cat "$state/size" 2>/dev/null) ready after $(( $(date +%s) - started )) s"
    cp "$dir/azure.log" "$OUT/azure-up.log"
    run_windows
    # CI_AZURE_CAPTURE=1: a run that passed makes this machine the next version of the prepared image.
    if [ "${CI_AZURE_CAPTURE:-}" = 1 ]; then
      if [ "$(tr -d '\r' < "$dir/shim.result")" = pass ] && [ "$(tr -d '\r' < "$dir/runtime.result")" = pass ]; then
        ssh $SSHO -o ConnectTimeout=20 "$HOST" 'powershell -NoProfile -Command "Remove-Item -Recurse -Force C:\theodore-ci -ErrorAction SilentlyContinue"' >> "$dir/remote.log" 2>&1
        bash "$ROOT/ci/azure-windows.sh" capture "$state" >> "$OUT/azure-up.log" 2>&1 && say "windows-x64: image captured" || say "windows-x64: image capture failed"
      else say "windows-x64: not every job passed: no image captured"; fi
    fi
    cat "$OUT/azure-up.log" "$dir/azure.log" > "$OUT/azure.tmp" 2>/dev/null; mv "$OUT/azure.tmp" "$dir/azure.log"; rm -f "$OUT/azure-up.log"
  else
    say "windows-x64: the Azure machine could not be made (ci/out/windows-x64/azure.log)"
    result windows-x64 shim not-run; result windows-x64 runtime not-run
  fi
  bash "$ROOT/ci/azure-windows.sh" down "$state" >> "$dir/azure.log" 2>&1
  trap - EXIT INT TERM HUP
  echo "$(( $(date +%s) - started ))" > "$dir/azure.seconds"
  say "windows-x64: machine deleted; $(( ($(date +%s) - started) / 60 )) min from create to delete"
}

# --- the archives ----------------------------------------------------------------------------------------------------------
run_archives() {
  dir="$OUT/archives"; fresh "$dir"; commit > "$dir/commit"; mkdir -p "$CACHE"
  key=$(host_key)
  PY=$("$(host_python)" "$ROOT/ci/bootstrap_python.py" "$key" "$OUT/python-$key" "$CACHE") || { result archives build fail; return; }
  ( cd "$ROOT" && export PYTHONDONTWRITEBYTECODE=1 &&
    if "$PY" -c 'import sys; sys.path.insert(0, "tools"); import build_plugin_archives as b; sys.exit(1 if b.placeholder_keys(b.ROOT) else 0)'; then
      rel=--release; echo "stamped tree: release build"; else rel=; echo "placeholder key: development build (a release build would refuse it)"; fi &&
    "$PY" tools/build_plugin_archives.py --out "$dir/plugin" $rel &&
    "$PY" runtime/build/build_client.py --out "$dir/client" &&
    mkdir -p "$dir/install" && cp install/install.md install/install.sh install/install.cmd "$dir/install/" &&
    want=$("$PY" -c 'import json; print(json.load(open("plugins/theodore/skills/pptx/scripts/launcher.json"))["stage1_client_sha256"])') &&
    got=$(shasum -a 256 "$dir/client/"client-*.tar | cut -d' ' -f1) &&
    { [ "$got" = "$want" ] || { echo "client tar sha256 $got is not launcher.json's stage1_client_sha256 $want"; false; }; } &&
    echo "client tar sha256 equals launcher.json's pin" &&
    ( cd "$dir" && shasum -a 256 plugin/* client/* install/* > SHA256SUMS ) ) > "$dir/archives.log" 2>&1 \
    && result archives build pass || result archives build fail
  tail -n 3 "$dir/archives.log"
}

# --- the text class's proof: what ships changed only where the plan allowed ---------------------------------------------
# The archives of the stamped ancestor are built from its tracked files (git archive, the same build tools at that
# commit) and compared with ci/out/archives member by member: the client tar, both plugin archives and the install
# files may differ only in the files the plan counted as text or as the version bump (PLAN_ALLOWED). It closes the gap
# between the diff and the bytes (an untracked file in the tree ships; a build tool could read anything).
run_shipped() {
  dir="$OUT/shipped"; fresh "$dir"; commit > "$dir/commit"
  { [ "$(cat "$OUT/archives/commit" 2>/dev/null)" = "$(commit)" ] && [ "$(cat "$OUT/archives/build.result" 2>/dev/null)" = pass ]; } ||
    { say "shipped: no passing archives build at this commit (ci/run.sh archives first)"; result shipped check fail; return; }
  [ -n "$PLAN_FROM" ] || { say "shipped: no stamped ancestor"; result shipped check fail; return; }
  key=$(host_key)
  PY=$("$(host_python)" "$ROOT/ci/bootstrap_python.py" "$key" "$OUT/python-$key" "$CACHE") || { result shipped check fail; return; }
  # shellcheck disable=SC2086
  ( set -e; mkdir -p "$dir/tree" "$dir/base/install"; git -C "$ROOT" archive "$PLAN_FROM" | tar -xf - -C "$dir/tree"
    cd "$dir/tree"; export PYTHONDONTWRITEBYTECODE=1
    "$PY" tools/build_plugin_archives.py --out "$dir/base/plugin" --root "$dir/tree" >/dev/null
    "$PY" runtime/build/build_client.py --out "$dir/base/client" >/dev/null
    cp install/install.md install/install.sh install/install.cmd "$dir/base/install/"
    echo "the ancestor $PLAN_FROM built; allowed: $PLAN_ALLOWED"
    "$(host_python)" "$ROOT/ci/textcheck.py" shipped "$dir/base" "$OUT/archives" $PLAN_ALLOWED ) > "$dir/check.log" 2>&1 \
    && result shipped check pass || result shipped check fail
  rm -rf "${dir:?}/tree" "${dir:?}/base"
  tail -n 1 "$dir/check.log"
}

summary() {
  {
    printf '%-12s %-8s %-8s %-62s %s\n' platform shim runtime "bundle manifest" sha256
    for name in macos-arm64 macos-x64 windows-x64 linux-x64 linux-arm64; do
      m=$(ls "$OUT/$name/bundle/"*.manifest.json 2>/dev/null | head -n 1)
      printf '%-12s %-8s %-8s %-62s %s\n' "$name" "$(tr -d '\r' 2>/dev/null < "$OUT/$name/shim.result" || echo not-run)" \
        "$(tr -d '\r' 2>/dev/null < "$OUT/$name/runtime.result" || echo not-run)" "${m#$ROOT/}" "$( [ -n "$m" ] && shasum -a 256 "$m" | cut -d' ' -f1)"
    done
    for job in network/job secrets/scan archives/build index/build; do
      printf '%-12s %s\n' "${job%/*}" "$(cat "$OUT/$job.result" 2>/dev/null || echo not-run)"
    done
    ls "$OUT/index/"runtime-*.json 2>/dev/null | sed "s|$ROOT/||"
  } | tee "$OUT/summary.txt"
}

# --- the record: a dated folder outside the repository, and the stamp a release step requires ---------------------------
commit() { git -C "$ROOT" rev-parse HEAD; }
record() {
  sha=$(commit); short=$(printf %.12s "$sha")
  dest="$LOGS/$(date +%Y-%m-%d)/plugin-$short-$(date +%H%M%S)"; mkdir -p "$dest"
  for name in macos-arm64 macos-x64 windows-x64 linux-x64 linux-arm64 network secrets archives index; do
    [ -d "$OUT/$name" ] || continue
    mkdir -p "$dest/$name"; find "$OUT/$name" -maxdepth 1 -type f \( -name '*.log' -o -name '*.result' -o -name '*.seconds' -o -name SHA256SUMS -o -name 'runtime-*.json' \) -exec cp {} "$dest/$name/" \;
  done
  cp "$OUT/summary.txt" "$dest/table.txt"
  # Every row must pass. index is only required when all five bundles were built (it is the publish input).
  bad=$(grep -vE '^platform ' "$OUT/summary.txt" | grep -vE '^ci/out/' | awk '$1 != "index" { for (i = 2; i <= 3 && i <= NF; i++) if ($i == "fail" || $i == "not-run") print $1 } $1 == "index" && $2 == "fail" { print $1 }' | sort -u | tr '\n' ' ')
  dirty=$(git -C "$ROOT" status --porcelain --untracked-files=no)
  note_parts
  if [ -n "$dirty" ]; then line="checks NOT green at $sha: the tree has uncommitted changes (no stamp)"
  elif [ -f "$LOGS/green/plugin-plans/$sha" ] && stamp_from_plan "$dest"; then line="checks green at $sha (plan $(sed -n 1p "$LOGS/green/plugin-plans/$sha"))"
  elif [ ! -f "$LOGS/green/plugin-plans/$sha" ] && stamp_from_parts; then line="checks green at $sha"
  else line="checks NOT green at $sha: ${bad:-a target without a green record at this commit} (rerun a target that failed for an outside reason alone: ci/run.sh <target>)"; fi
  echo "$line" | tee "$dest/result.txt"
  say "record: $dest"
  case "$line" in "checks green at "*) return 0 ;; esac; return 1
}
# The stamp is assembled from per-target records at one commit. Each job that passes on a clean tree leaves a green
# record of its own ($LOGS/green/plugin-parts/<sha>/<target>-<job>: its time and a copy of its log), so a target that
# failed for a reason outside the code (a network reset, a VM that did not come up) is rerun alone with
# `ci/run.sh <target>` at the same commit. A job that failed with a test failure in its log is marked, and no later
# pass at that commit counts: a test failure needs its fix and a new commit. The stamp is written when every
# required job has a green record and none is marked.
REQUIRED_PARTS="secrets-scan macos-arm64-shim macos-arm64-runtime macos-x64-shim macos-x64-runtime windows-x64-shim windows-x64-runtime linux-x64-shim linux-x64-runtime linux-arm64-shim linux-arm64-runtime network-job archives-build"
# The GitHub Actions gate (.github/workflows/gate.yml) runs the rows on GitHub-hosted runners, off this Mac, and posts a commit
# status per part (gate/plugin/<part>, split as the workflow splits them; gate/plugin/testfail/<part> marks a test
# failure). Those statuses are taken here as per-target records of the commit (import_pool), so a release check no
# longer depends on this Mac's sessions for the pool's rows:
#   every row: secrets-scan network-job archives-build linux-x64-* linux-arm64-* windows-x64-* macos-arm64-* and
#               macos-x64-* (GitHub's macos-15 runners; macos-x64 under Rosetta), and the gate's index from all five
# The record names the run. CI_POOL=off ignores the gate's statuses; inside the workflow itself they are never read.
CI_GITHUB_REPO=${CI_GITHUB_REPO:-Theodore-and/theodore-plugin}
pool_parts_of() { # part: the gate's rows that make its record: those of main's REQUIRED_PARTS named <part> or <part>:<k>of<n>
  # (the gate splits a part into rows: gate-jobs.yml); main's list unreadable, the part itself
  [ -n "${POOL_REQUIRED:-}" ] || POOL_REQUIRED=$(bash "$ROOT/.github/ci/gate-status.sh" required "$CI_GITHUB_REPO" 2>/dev/null | tr '\n' ' ')
  pp_out=; for pp in $POOL_REQUIRED; do case "$pp" in "$1"|"$1":*) pp_out="$pp_out $pp" ;; esac; done
  echo "${pp_out:-$1}"
}
import_pool() { # sha: the gate's green parts at that commit become per-target records here, its test-failure marks marks
  [ -z "${GITHUB_ACTIONS:-}" ] && [ "${CI_POOL:-on}" != off ] && [ -f "$ROOT/.github/ci/gate-status.sh" ] || return 0
  ip_sha=$1; ip_dir="$LOGS/green/plugin-parts/$ip_sha"
  ip_st=$(bash "$ROOT/.github/ci/gate-status.sh" parts "$CI_GITHUB_REPO" plugin "$ip_sha" 2>/dev/null) || return 0
  [ -n "$ip_st" ] || return 0
  POOL_REQUIRED=$(bash "$ROOT/.github/ci/gate-status.sh" required "$CI_GITHUB_REPO" 2>/dev/null | tr '\n' ' ')
  for ip_part in $REQUIRED_PARTS; do
    ip_ok=1 ip_url= ip_marks=
    for ip_p in $(pool_parts_of "$ip_part"); do
      ip_line=$(printf '%s\n' "$ip_st" | awk -F'\t' -v c="$ip_p" '$1 == c')
      [ "$(printf '%s' "$ip_line" | cut -f2)" = success ] || ip_ok=
      ip_url=${ip_url:-$(printf '%s' "$ip_line" | cut -f3)}
      printf '%s\n' "$ip_st" | awk -F'\t' -v c="testfail/$ip_p" '$1 == c { f = 1 } END { exit !f }' && ip_marks="$ip_marks $ip_p"
    done
    if [ -n "$ip_marks" ]; then
      [ -f "$ip_dir/$ip_part.testfail" ] || { mkdir -p "$ip_dir"
        printf 'test failure at %s\n%s\nthe GitHub Actions gate marked:%s (%s)\n' "$ip_sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$ip_marks" "$ip_url" > "$ip_dir/$ip_part.testfail"; }
    elif [ -n "$ip_ok" ] && [ ! -f "$ip_dir/$ip_part" ]; then
      mkdir -p "$ip_dir"
      printf 'green at %s\n%s\nthe GitHub Actions gate: %s (%s)\n' "$ip_sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$(pool_parts_of "$ip_part")" "$ip_url" > "$ip_dir/$ip_part"
    fi
  done
}
# This Mac asleep while a job ran (a lid closed on battery: no assertion prevents that sleep) is an outside failure too:
# tests that wait on a clock, and every connection to a build machine, fail then. True when the power log holds a
# Sleep entry between the birth of the job's log and the time of its result.
slept_during() { # <job log> <job result>
  local from to first_day last_day
  command -v pmset >/dev/null 2>&1 || return 1
  from=$(stat -f %B "$1" 2>/dev/null) && to=$(stat -f %m "$2" 2>/dev/null) || return 1
  [ "$from" -le "$to" ] || return 1
  # The log uses local dates with a numeric UTC offset. Include a day either side for the date filter,
  # then compare absolute times so a change in offset during the job (e.g. DST) still works.
  first_day=$(date -u -r "$((from - 86400))" +%Y-%m-%d) &&
    last_day=$(date -u -r "$((to + 86400))" +%Y-%m-%d) || return 1
  pmset -g log 2>/dev/null | LC_ALL=C awk -v from="$from" -v to="$to" -v first="$first_day" -v last="$last_day" '
    function previous_leap_years(y) {
      return int((y - 1) / 4) - int((y - 1) / 100) + int((y - 1) / 400)
    }
    BEGIN {
      split("0 31 59 90 120 151 181 212 243 273 304 334", month_start)
    }
    $4 == "Sleep" && $1 >= first && $1 <= last &&
      $0 ~ /^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2} [+-][0-9]{4} Sleep / {
      split($1, day, "-")
      split($2, time, ":")
      year = day[1] + 0
      month = day[2] + 0
      days = (year - 1970) * 365 + previous_leap_years(year) - previous_leap_years(1970)
      days += month_start[month] + day[3] - 1
      if (month > 2) days += previous_leap_years(year + 1) - previous_leap_years(year)
      offset = (substr($3, 2, 2) * 60 + substr($3, 4, 2)) * 60
      if (substr($3, 1, 1) == "-") offset = -offset
      at = days * 86400 + time[1] * 3600 + time[2] * 60 + time[3] - offset
      if (at >= from && at <= to) { found = 1; exit }
    }
    END { exit !found }
  '
}
# This Mac overloaded while one of its own jobs ran (load past CI_OVERLOAD, default three times its cores: other work on
# the machine, 6 Dec: load 60 on 10 cores failed timing tests and a 120 s subprocess bound at a97b55c) is an outside
# failure too, rerun alone like a sleep: a real fault fails the rerun again. The watchdog of a macOS job samples the
# 1-minute load into load.log (epoch load) every 5 s; true when a sample between the job log's birth and its result
# reaches the limit.
overloaded_during() { # <load samples> <job log> <job result>
  local from to limit
  [ "$(uname)" = Darwin ] && [ -f "$1" ] || return 1
  from=$(stat -f %B "$2" 2>/dev/null) && to=$(stat -f %m "$3" 2>/dev/null) || return 1
  limit=${CI_OVERLOAD:-$(( $(sysctl -n hw.ncpu 2>/dev/null || echo 8) * 3 ))}
  awk -v from="$from" -v to="$to" -v limit="$limit" '$1 >= from && $1 <= to && $2 + 0 >= limit { found = 1; exit }
    END { exit !found }' "$1"
}
# The log a job writes: <name>/<job>.log, but for the network job (network.log) and the archives (archives.log). A test
# failure is looked up in it, so a wrong name reads nothing and the failure never gets a mark.
job_log() { # <name> <job>
  case "$1/$2" in
    network/job) echo "$OUT/network/network.log" ;;
    archives/build) echo "$OUT/archives/archives.log" ;;
    *) echo "$OUT/$1/$2.log" ;;
  esac
}
note_parts() { # record this run's results as per-target records for the commit
  sha=$(commit); dirty=$(git -C "$ROOT" status --porcelain --untracked-files=no)
  [ -z "$dirty" ] || { say "parts: the tree has uncommitted changes; no records"; return 0; }
  parts="$LOGS/green/plugin-parts/$sha"; mkdir -p "$parts"
  for part in $REQUIRED_PARTS shipped-check; do       # shipped: a text plan's own check (not in the full matrix)
    job=${part##*-}; name=${part%-*}
    [ "$(cat "$OUT/$name/commit" 2>/dev/null)" = "$sha" ] || continue       # a result of another commit never counts
    res=$(tr -d '\r' 2>/dev/null < "$OUT/$name/$job.result")
    log=$(job_log "$name" "$job")
    case "$res" in
      pass) [ -f "$parts/$part" ] && [ "$OUT/$name/$job.result" -ot "$parts/$part" ] && continue
            { printf 'green at %s\n%s\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; cat "$OUT/$name/"*.log 2>/dev/null; true; } > "$parts/$part.tmp" && mv "$parts/$part.tmp" "$parts/$part" ;;
      # Test modules that could not import only because the job's runtime bundle was not built (support.py finds no
      # bundle manifest) are an outside failure, not a test failure.
      fail) if [ -f "$log" ] && slept_during "$log" "$OUT/$name/$job.result"; then
              say "parts: $part failed while this Mac was asleep during the job: an outside failure, rerun it (ci/run.sh $name)"
            elif [ -f "$log" ] && overloaded_during "$OUT/$name/load.log" "$log" "$OUT/$name/$job.result"; then
              say "parts: $part failed while this Mac was overloaded during the job: an outside failure, rerun it (ci/run.sh $name)"
            elif [ -f "$log" ] && grep -E '^(FAIL|ERROR): test' "$log" | { if grep -q 'REAL_BUNDLE).glob' "$log"; then grep -v '_FailedTest'; else cat; fi; } | grep -q .; then
              { printf 'test failure at %s\n%s\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)"; grep -E '^(FAIL|ERROR): ' "$log"; } > "$parts/$part.testfail"
            fi ;;
    esac
  done
}
main_required() { # main's REQUIRED_PARTS (origin/main after a fetch): a commit cannot drop a part from what its stamp
  # needs by dropping it from its own list; unreadable, nothing is printed and it fails
  git -C "$ROOT" fetch -q origin main 2>/dev/null || true
  git -C "$ROOT" show origin/main:ci/run.sh 2>/dev/null | sed -n 's/^REQUIRED_PARTS="\(.*\)"$/\1/p' | grep .
}
stamp_from_parts() { # [sha] (default HEAD)
  sha=${1:-$(commit)}; import_pool "$sha"; parts="$LOGS/green/plugin-parts/$sha"; missing=; marked=
  # the parts: this commit's list and main's (outside the workflow; main's list unreadable: no stamp)
  sp_required=$REQUIRED_PARTS
  if [ -z "${GITHUB_ACTIONS:-}" ] && [ "${CI_REQUIRED_FLOOR:-on}" != off ]; then
    sp_main=$(main_required) || { say "no stamp: main's REQUIRED_PARTS is not readable (git fetch origin main): the stamp needs at least main's parts"; return 1; }
    sp_required=$(printf '%s\n' $REQUIRED_PARTS $sp_main | awk '!seen[$0]++' | tr '\n' ' ')
  fi
  for part in $sp_required; do
    [ -f "$parts/$part.testfail" ] && marked="$marked $part"
    [ -f "$parts/$part" ] || missing="$missing $part"
  done
  if [ -n "$marked" ]; then say "no stamp: test failures at this commit (${marked# }): fix them in a new commit"; return 1; fi
  if [ -n "$missing" ]; then say "no stamp yet: no green record at this commit for${missing}"; return 1; fi
  case "$(cat "$parts"/* 2>/dev/null)" in *"the GitHub Actions gate"*) parts="$parts (rows from the GitHub Actions gate among them)" ;; esac
  mkdir -p "$LOGS/green/plugin"
  printf 'checks green at %s\n%s\n%s\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$parts" > "$LOGS/green/plugin/$sha"
  say "checks green at $sha (every target has a green record: $parts)"
}
# A `selected` run leaves its plan at its commit ($LOGS/green/plugin-plans/<sha>: class, ancestor, deciding file). A target
# of that plan that failed for an outside reason is then rerun alone (ci/run.sh <target>), and `record` judges the
# commit by that plan, from the per-target records, as record_selected does: before, it judged the full matrix, which a
# plan that is not `runtime` never runs (CI of 0.5.10 at 4c77c87f, 3 Dec: linux-x64 rerun alone, passed, no stamp).
parts_of() { # target: its per-target records
  case "$1" in
    secrets) echo secrets-scan ;; archives) echo archives-build ;; network) echo network-job ;; shipped) echo shipped-check ;;
    windows-x64) echo windows-x64-shim windows-x64-runtime ;;
    *:shim) echo "${1%:shim}-shim" ;;
  esac
}
stamp_from_plan() { # dest: true when the commit's recorded plan is complete (then the stamp is written)
  sha=$(commit); file="$LOGS/green/plugin-plans/$sha"; parts="$LOGS/green/plugin-parts/$sha"
  [ -f "$file" ] || return 1
  import_pool "$sha"
  class=$(sed -n 1p "$file"); from=$(sed -n 2p "$file"); decided=$(sed -n 3p "$file")
  missing=; marked=
  for t in $(targets_of "$class"); do
    for part in $(parts_of "$t"); do
      [ -f "$parts/$part.testfail" ] && marked="$marked $part"
      [ -f "$parts/$part" ] || missing="$missing $part"
    done
  done
  if [ -n "$marked" ]; then say "no stamp: test failures at this commit (${marked# }): fix them in a new commit"; return 1; fi
  if [ -n "$missing" ]; then say "no stamp yet (plan $class): no green record at this commit for${missing}"; return 1; fi
  mkdir -p "$LOGS/green/plugin"
  printf 'checks green at %s\n%s\n%s\ninherited from %s for every row but: %s (plan %s, decided by %s)\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "$1" "$from" "$(targets_of "$class")" "$class" "${decided:-none}" > "$LOGS/green/plugin/$sha"
  say "checks green at $sha (plan $class from its per-target records; the rest inherited from $(printf %.12s "$from"))"
}
require() {
  sha=$(git -C "$ROOT" rev-parse "${REQUIRE:-HEAD}") || exit 2
  if [ -f "$LOGS/green/plugin/$sha" ]; then head -n 1 "$LOGS/green/plugin/$sha"; exit 0; fi
  # The GitHub Actions gate (.github/workflows/gate.yml: every REQUIRED_PARTS row and the index) stamps the commit itself
  # with the status gate/plugin; when it is green there, the local stamp is written from it, naming the run.
  if [ "${CI_POOL:-on}" != off ] && url=$(bash "$ROOT/.github/ci/gate-status.sh" green "$CI_GITHUB_REPO" gate/plugin "$sha" 2>/dev/null); then
    mkdir -p "$LOGS/green/plugin"
    printf 'checks green at %s\n%s\n%s (GitHub Actions gate)\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$url" > "$LOGS/green/plugin/$sha"
    head -n 1 "$LOGS/green/plugin/$sha"; exit 0
  fi
  # The gate's rows at that commit with this Mac's own records of the others (the macOS rows until the Mac is its runner)
  if stamp_from_parts "$sha" >&2 && [ -f "$LOGS/green/plugin/$sha" ]; then head -n 1 "$LOGS/green/plugin/$sha"; exit 0; fi
  echo "no green check for $sha: push it to gate/<name> (the GitHub Actions gate: every row but the macOS ones on GitHub-hosted runners), then run ci/run.sh macos-arm64 and ci/run.sh macos-x64 at that commit here; or ci/run.sh all --azure (stamps in $LOGS/green/plugin/)" >&2; exit 1
}

# --- which checks a commit needs: one table ---------------------------------------------------------------------------
# Each changed file takes the class of the first row its path matches; the commit needs the highest class of its files.
#   inherit  nothing that ships or that a test reads: secrets only
#   text     the skill stubs', the agents' and the plugin's text, and a release's version bump when that is all a
#            version-carrying file changed (ci/textcheck.py version-only: the version literal from the ancestor's to
#            HEAD's, the client tar's sha256 and size pins): secrets, archives, shipped (the archives differ from the
#            ancestor's only in those files) and the macos-arm64 shim job (every test module once; sync_launchers --check
#            proves the pins)
#   windows  Windows-only files: secrets, archives, windows-x64
#   client   the client, the launchers, the install files, the build tools or the tests: secrets, archives, network and
#            the shim job on every platform (bundles untouched, so no runtime job; windows-x64 runs whole)
#   runtime  the runtime recipe, its locks or anything else: everything (`all`)
CHANGE_TABLE='
.github/*|inherit
README.md|inherit
SECURITY.md|inherit
CHANGELOG.md|inherit
THIRD-PARTY-NOTICES.md|inherit
ci/run.sh|inherit
ci/lock.sh|inherit
.gitleaksignore|inherit
.gitleaks.toml|inherit
plugins/*/skills/*/SKILL.md|text
plugins/*/agents/*.md|text
plugins/*/README.md|text
ci/windows-*.ps1|windows
ci/azure-*.sh|windows
ci/build-machine.sh|windows
plugins/*/scripts/*.cmd|windows
install/install.cmd|windows
client/truststore/_windows.py|windows
runtime/build/vc_redist.py|windows
client/*|client
plugins/*|client
install/*|client
tests/*|client
tools/sync_launchers.py|client
tools/build_plugin_archives.py|client
tools/snapshot_*|client
ci/textcheck.py|client
*|runtime
'
CLASS_RANK="inherit text windows client runtime"
class_of() {
  printf '%s\n' "$CHANGE_TABLE" | while IFS= read -r row; do
    [ -n "$row" ] || continue
    pattern=${row%|*}
    # shellcheck disable=SC2254
    case "$1" in $pattern) echo "${row##*|}"; break ;; esac
  done
}
rank_of() { i=0; for c in $CLASS_RANK; do [ "$c" = "$1" ] && { echo $i; return; }; i=$((i + 1)); done; echo 99; }
stamped_ancestor() {
  # the nearest stamped ancestor, by a local stamp or by the GitHub Actions gate's status, whichever is nearer
  gh_hit=; [ "${CI_POOL:-on}" = off ] || gh_hit=$(bash "$ROOT/.github/ci/gate-status.sh" stamped-ancestor "$CI_GITHUB_REPO" gate/plugin "$(commit)" 2>/dev/null) || gh_hit=
  for c in $(git -C "$ROOT" rev-list --max-count=300 HEAD); do
    { [ -f "$LOGS/green/plugin/$c" ] || [ "$c" = "$gh_hit" ]; } && { echo "$c"; return 0; }
  done
  return 1
}
targets_of() { # class
  case "$1" in
    inherit) echo "secrets" ;;
    text) echo "secrets archives shipped macos-arm64:shim" ;;
    windows) echo "secrets archives windows-x64" ;;
    client) echo "secrets archives network macos-arm64:shim macos-x64:shim linux-x64:shim linux-arm64:shim windows-x64" ;;
    *) echo "all" ;;
  esac
}
plan() { # sets PLAN_CLASS PLAN_FROM PLAN_FILE PLAN_ALLOWED; prints the verdict
  PLAN_CLASS=runtime PLAN_FROM= PLAN_FILE= PLAN_ALLOWED=
  PLAN_FROM=$(stamped_ancestor) || { echo "runtime: no stamped ancestor within 300 commits: all"; return 0; }
  if [ "$PLAN_FROM" = "$(commit)" ]; then PLAN_CLASS=green; echo "green: HEAD is stamped"; return 0; fi
  files=$(git -C "$ROOT" diff --name-only --no-renames "$PLAN_FROM" HEAD)
  # The version-carrying files whose whole change is the release's version bump take the class text (nothing printed,
  # or a helper that fails: each file keeps its row's class)
  # shellcheck disable=SC2086
  bumped=" $(cd "$ROOT" && "$(host_python)" ci/textcheck.py version-only "$PLAN_FROM" $files 2>/dev/null | tr '\n' ' ') "
  best=inherit bestfile= n=0 nb=0
  for f in $files; do
    n=$((n + 1))
    case "$bumped" in *" $f "*) c=text nb=$((nb + 1)) ;; *) c=$(class_of "$f") ;; esac
    [ "$c" = text ] && PLAN_ALLOWED="$PLAN_ALLOWED $f"
    if [ "$(rank_of "$c")" -gt "$(rank_of "$best")" ]; then best=$c bestfile=$f; fi
  done
  PLAN_CLASS=$best PLAN_FILE=$bestfile
  echo "$best: ${bestfile:-only files no check reads} ($n files changed since the stamped $(printf %.12s "$PLAN_FROM"), $nb of them the version bump only): $(targets_of "$best")"
}
record_selected() { # after `selected`: the targets it ran must pass; the stamp names the ancestor for the rest
  sha=$(commit); short=$(printf %.12s "$sha")
  # its plan and per-target records stay at this commit, so a target rerun alone is judged by the same plan (record)
  if [ -z "$(git -C "$ROOT" status --porcelain --untracked-files=no)" ]; then
    mkdir -p "$LOGS/green/plugin-plans"
    printf '%s\n%s\n%s\n' "$PLAN_CLASS" "$PLAN_FROM" "${PLAN_FILE:-}" > "$LOGS/green/plugin-plans/$sha"
    note_parts
  fi
  dest="$LOGS/$(date +%Y-%m-%d)/plugin-$short-selected-$(date +%H%M%S)"; mkdir -p "$dest"
  cp "$OUT/summary.txt" "$dest/table.txt" 2>/dev/null
  bad=
  for t in $(targets_of "$PLAN_CLASS"); do
    case "$t" in
      *:shim) r=$(cat "$OUT/${t%:shim}/shim.result" 2>/dev/null) ;;
      windows-x64) r=pass; for j in shim runtime; do [ "$(tr -d '\r' < "$OUT/windows-x64/$j.result" 2>/dev/null)" = pass ] || r=fail; done ;;
      network) r=$(cat "$OUT/network/job.result" 2>/dev/null) ;;
      secrets) r=$(cat "$OUT/secrets/scan.result" 2>/dev/null) ;;
      archives) r=$(cat "$OUT/archives/build.result" 2>/dev/null) ;;
      shipped) r=$(cat "$OUT/shipped/check.result" 2>/dev/null); cp "$OUT/shipped/check.log" "$dest/shipped.log" 2>/dev/null ;;
    esac
    [ "$r" = pass ] || bad="$bad$t "
  done
  dirty=$(git -C "$ROOT" status --porcelain --untracked-files=no)
  if [ -z "$bad" ] && [ -z "$dirty" ]; then
    mkdir -p "$LOGS/green/plugin"
    printf 'checks green at %s\n%s\n%s\ninherited from %s for every row but: %s (plan %s, decided by %s)\n' "$sha" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      "$dest" "$PLAN_FROM" "$(targets_of "$PLAN_CLASS")" "$PLAN_CLASS" "${PLAN_FILE:-none}" > "$LOGS/green/plugin/$sha"
    line="checks green at $sha (plan $PLAN_CLASS; the rest inherited from $(printf %.12s "$PLAN_FROM"))"
  elif [ -n "$dirty" ]; then line="checks NOT green at $sha: the tree has uncommitted changes (no stamp)"
  else line="checks NOT green at $sha: ${bad% }"; fi
  echo "$line" | tee "$dest/result.txt"
  case "$line" in "checks green at "*) return 0 ;; esac; return 1
}

# --- guards: one matrix run at a time on this Mac, a load ceiling, a hard deadline per job ------------------------------
# The lock is shared by the three repositories' runners ($THEODORE_CI_LOGS/locks/matrix); a lock whose process is gone
# is taken over. Before each heavy local job the runner waits until the 1- and 5-minute load averages are under
# CI_MAX_LOAD (default 8). Each local job runs in its own process group under a hard deadline, and a watchdog kills it,
# with its containers (label theodore-ci=<runner pid>), on the deadline or as soon as this runner is gone, however it died.
# The shared lock is a fair queue (ci/lock.sh, the same file in the three repositories): the oldest waiter of the
# highest priority goes next; CI_LOCK_PRIORITY=release (a release check), normal (default) or low (rehearsals,
# measurements). `ci/run.sh lock-status` shows the holder and the waiters in order.
. "$ROOT/ci/lock.sh"
acquire_lock() { ci_lock_acquire "$1"; }
release_lock() { ci_lock_release; }
wait_load() {
  max=${CI_MAX_LOAD:-8}; said=
  while :; do
    set -- $(sysctl -n vm.loadavg 2>/dev/null | tr -d '{}') 0 0
    [ "${1%.*}" -lt "$max" ] && [ "${2%.*}" -lt "$max" ] && return 0
    [ -n "$said" ] || say "load $1 $2, limit $max: waiting"; said=1; sleep 60
  done
}
kill_containers() { docker ps -q --filter "label=theodore-ci=$$" 2>/dev/null | xargs docker kill >/dev/null 2>&1; }
limited() { # seconds label command...: the command in its own process group, killed on the deadline or when this runner dies
  secs=$1 label=$2; shift 2
  mkdir -p "$OUT/$label"; commit > "$OUT/$label/commit"        # its results count for this commit only
  loads=; case $label in macos-*) loads="$OUT/$label/load.log"; : > "$loads" ;; esac   # see overloaded_during
  set -m; "$@" & cpid=$!; set +m
  runner=$$
  ( n=0
    while kill -0 "$cpid" 2>/dev/null; do
      [ -z "$loads" ] || printf '%s %s\n' "$(date +%s)" "$(sysctl -n vm.loadavg 2>/dev/null | tr -d '{}' | awk '{print $1}')" >> "$loads"
      if ! kill -0 "$runner" 2>/dev/null || [ "$n" -ge "$secs" ]; then
        [ "$n" -ge "$secs" ] && echo "ci: $label: killed at its hard deadline ($secs s)" >&2
        kill -TERM -"$cpid" 2>/dev/null || kill -TERM "$cpid" 2>/dev/null
        docker ps -q --filter "label=theodore-ci=$runner" 2>/dev/null | xargs docker kill >/dev/null 2>&1
        sleep 10; kill -KILL -"$cpid" 2>/dev/null; break
      fi
      sleep 5; n=$((n + 5))
    done ) &
  wd=$!
  wait "$cpid"; rc=$?
  kill "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
  return $rc
}
heavy() { # seconds label command...: wait for the load, then run it under its deadline
  wait_load; limited "$@"
}

# The four platform jobs of `all` and `selected` (macos-arm64, macos-x64 under Rosetta, linux-x64 and linux-arm64 in
# containers) in CI_LOCAL_LANES lanes side by side (1: one after another, each after its own load wait, as
# before). With more lanes the load is waited for once, before they start, and job k goes to lane k mod lanes in the
# order macos-arm64 linux-arm64 macos-x64 linux-x64 (2 lanes: the Mac's two beside the containers' two). Every job keeps
# its own folder, log, result and hard deadline; the containers have their own CPUs (the Docker VM's).
LANE_ORDER="macos-arm64 linux-arm64 macos-x64 linux-x64"
platform_job() { # name [shim]: one platform job, under its deadline (the load is waited for by the caller)
  case "$1" in
    macos-arm64) limited 5400 macos-arm64 run_mac macos-arm64 darwin-arm64 "" ;;
    macos-x64) limited 5400 macos-x64 run_mac macos-x64 darwin-x64 "arch -x86_64" ;;
    linux-x64|linux-arm64)
      dp=linux/amd64; [ "$1" = linux-arm64 ] && dp=linux/arm64
      if lm=$(linux_machine "$1"); then limited 5400 "$1" run_linux_standing "$1" "$dp" "$1" "$lm"
      else limited 5400 "$1" run_linux "$1" "$dp" "$1"; fi ;;
  esac
}
platform_jobs() { # [shim] name...: the named jobs (shim: the shim job only), in lanes; returns when all have ended
  shim=; [ "$1" = shim ] && { shim=1; shift; }
  lanes=${CI_LOCAL_LANES:-1}; case "$lanes" in ''|*[!0-9]*|0) lanes=1 ;; esac
  if [ "$lanes" -le 1 ]; then
    for j in "$@"; do ( [ -z "$shim" ] || export CI_SHIM_ONLY=1; wait_load; platform_job "$j" ); done
    return
  fi
  wait_load
  say "the platform jobs in $lanes lanes side by side: $*"
  lpids= k=0
  while [ "$k" -lt "$lanes" ]; do
    mine= i=0
    for j in $LANE_ORDER; do
      case " $* " in *" $j "*) [ $((i % lanes)) -eq "$k" ] && mine="$mine $j"; i=$((i + 1)) ;; esac
    done
    if [ -n "$mine" ]; then
      ( [ -z "$shim" ] || export CI_SHIM_ONLY=1; for j in $mine; do t0=$(date +%s); platform_job "$j"; say "$j: $(( $(date +%s) - t0 )) s"; done ) & lpids="$lpids $!"
    fi
    k=$((k + 1))
  done
  for p in $lpids; do wait "$p"; done
}

mkdir -p "$OUT"
cleanup() { [ -n "${wpid:-}" ] && kill "$wpid" 2>/dev/null; kill_containers; release_lock; }
trap 'cleanup' EXIT
trap 'exit 130' INT TERM HUP
case "$TARGET" in
  macos-arm64|macos-x64|linux-x64|linux-arm64|network|archives) acquire_lock "plugin $TARGET at $(git -C "$ROOT" rev-parse --short HEAD)" ;;
esac
# `selected` and `all` take the lock themselves, after their Windows job has started: that job runs on its own machine,
# and waiting in the queue first only delayed the longest job of the run.
verdict=0
case "$TARGET" in
  macos-arm64) heavy 5400 macos-arm64 run_mac macos-arm64 darwin-arm64 "" ;;
  macos-x64) heavy 5400 macos-x64 run_mac macos-x64 darwin-x64 "arch -x86_64" ;;
  linux-x64|linux-arm64) wait_load; platform_job "$TARGET" ;;
  windows-x64) mkdir -p "$OUT/windows-x64"; commit > "$OUT/windows-x64/commit"
               if [ -n "$AZURE" ] && standing_name >/dev/null; then run_windows_standing
               elif [ -n "$AZURE" ]; then run_windows_azure; else run_windows; fi ;;
  archives) heavy 900 archives run_archives ;;
  record) record; verdict=$? ;;
  require) require ;;
  lock-status) sh "$ROOT/ci/lock.sh" status ;;
  lock-waits) sh "$ROOT/ci/lock.sh" waits ;;
  network) heavy 900 network run_network ;;
  secrets) limited 900 secrets run_secrets ;;
  index) run_index ;;
  summary) summary ;;
  stamp) note_parts; stamp_from_parts; verdict=$? ;;
  plan) plan ;;
  shipped) plan; limited 900 shipped run_shipped ;;
  selected)
    plan
    case "$PLAN_CLASS" in
      green) exit 0 ;;
      runtime) exec sh "$0" all ${AZURE:+--azure} ${HOST:+--host "$HOST"} ${KEY:+--key "$KEY"} ;;
    esac
    wanted=" $(targets_of "$PLAN_CLASS") "
    wpid=
    case "$wanted" in *" windows-x64 "*)
      mkdir -p "$OUT/windows-x64"
      CI_PARENT=$$ sh "$0" windows-x64 ${AZURE:+--azure} ${HOST:+--host "$HOST"} ${KEY:+--key "$KEY"} > "$OUT/windows-x64.run.log" 2>&1 & wpid=$!
      say "windows-x64 started (ci/out/windows-x64.run.log)" ;;
    esac
    acquire_lock "plugin $TARGET at $(git -C "$ROOT" rev-parse --short HEAD)"
    for t in $wanted; do
      case "$t" in
        secrets) limited 900 secrets run_secrets ;;
        archives) heavy 900 archives run_archives ;;
        shipped) limited 900 shipped run_shipped ;;
        network) heavy 900 network run_network ;;
      esac
    done
    shims=; for t in $wanted; do case "$t" in *:shim) shims="$shims ${t%:shim}" ;; esac; done
    # shellcheck disable=SC2086
    [ -z "$shims" ] || platform_jobs shim $shims
    release_lock
    if [ -n "$wpid" ]; then say "waiting for windows-x64 (the shared lock is released)"; wait "$wpid"; wpid=; mv "$OUT/windows-x64.run.log" "$OUT/windows-x64/run.log" 2>/dev/null; fi
    summary
    record_selected; verdict=$? ;;
  all)
    # Windows runs remotely from the start (it is the longest), the local jobs one at a time beside it.
    wpid=
    if [ -n "$AZURE$HOST" ]; then
      mkdir -p "$OUT/windows-x64"
      CI_PARENT=$$ sh "$0" windows-x64 ${AZURE:+--azure} ${HOST:+--host "$HOST"} ${KEY:+--key "$KEY"} > "$OUT/windows-x64.run.log" 2>&1 & wpid=$!
      say "windows-x64 started (ci/out/windows-x64.run.log)"
    else
      result windows-x64 shim not-run; result windows-x64 runtime not-run
    fi
    acquire_lock "plugin $TARGET at $(git -C "$ROOT" rev-parse --short HEAD)"
    limited 900 secrets run_secrets
    platform_jobs macos-arm64 macos-x64 linux-x64 linux-arm64
    heavy 900 network run_network
    heavy 900 archives run_archives
    # The local heavy jobs are done: the lock is released now, so the other repositories' runners do not wait on a
    # Windows job that runs on its own VM (the VM's deletion stays with that job's own trap).
    release_lock
    if [ -n "$wpid" ]; then say "waiting for windows-x64 (the shared lock is released)"; wait "$wpid"; wpid=; mv "$OUT/windows-x64.run.log" "$OUT/windows-x64/run.log" 2>/dev/null; fi
    run_index
    summary
    record; verdict=$?
    # the stamp may stand on an earlier run's green record of a row that did not pass in this run: say so, and exit
    # non-zero all the same
    [ -z "$bad" ] || { say "not pass in this run: ${bad% }"; verdict=1; } ;;
  *) sed -n '2,24p' "$0"; exit 64 ;;
esac
# A target run alone (a rerun after an outside failure) adds its record and writes the stamp when it completes the set.
case "$TARGET" in
  macos-arm64|macos-x64|linux-x64|linux-arm64|windows-x64|network|archives|secrets)
    [ -n "${CI_PARENT:-}" ] || { note_parts; stamp_from_parts || true; } ;;
esac
# The exit status says what the results say (see `passed`).
case "$TARGET" in
  macos-arm64|macos-x64|linux-x64|linux-arm64|windows-x64)
    if [ -n "${CI_SHIM_ONLY:-}" ]; then passed "$TARGET/shim"; elif [ "${CI_JOBS:-}" = runtime ]; then passed "$TARGET/runtime"
    else passed "$TARGET/shim" "$TARGET/runtime"; fi ;;
  network) passed network/job ;;
  secrets) passed secrets/scan ;;
  archives) passed archives/build ;;
  index) passed index/build ;;
  shipped) passed shipped/check ;;
  record|stamp|selected|all) [ "$verdict" -eq 0 ] ;;
esac
exit $?
