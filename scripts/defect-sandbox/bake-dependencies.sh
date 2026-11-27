#!/bin/sh
# Installs a repository's Node and NuGet dependencies into a test-room image at build time, so the
# room can run tests without internet (S11-02). Nothing here names a project: it finds what to
# install the way scripts/defect-runner/run-tests.ps1 finds what to run.
#
#   Node  every folder with package.json and package-lock.json: `npm ci` once per lock file into
#         $VISIONIQ_NODE_CACHE/<first 16 hex of the lock's SHA-256, upper case>/node_modules,
#         the key run-tests.ps1 looks for.
#   .NET  every *.sln (and *.csproj no solution covers): `dotnet restore` into $NUGET_PACKAGES.
#
# The optional second argument bakes only node or only dotnet, so each can be its own image layer.
# .NET is restored the way run-tests.ps1 builds it on Linux: a project that targets Windows
# (net*-windows) with EnableWindowsTargeting, and tests pinned to a Windows runtime (win-x64) with that
# runtime cleared, so they build portable.
# NUGET_FEED_PAT, when set, signs in to every Azure DevOps feed a nuget.config names. It lives only
# in this process's environment: it is never written to a file.
set -u
repo=${1:?usage: bake-dependencies.sh <repository checkout> [node|dotnet]}
only=${2:-}
skip='-name node_modules -o -name bin -o -name obj -o -name .git -o -name dist -o -name packages'
restore_limit=${BAKE_RESTORE_TIMEOUT:-900}
failed=0

pinned_to_windows() {
  grep -qsE '<RuntimeIdentifiers?>[^<]*win-' "$1" && return 0
  dir=$(dirname "$1")
  while :; do
    grep -qsE '<RuntimeIdentifiers?>[^<]*win-' "$dir/Directory.Build.props" && return 0
    [ "$dir" = "$repo" ] || [ "$dir" = / ] || [ "$dir" = . ] && return 1
    dir=$(dirname "$dir")
  done
}

# The restore options for a solution or project, as run-tests.ps1 builds it: the runtime is cleared only
# when its tests are all pinned to Windows, and not where publishing needs it.
restore_options() {
  folder=$(dirname "$1")
  if grep -rqsE --include='*.csproj' --include='*.props' --include='*.targets' --exclude-dir=bin \
    --exclude-dir=obj --exclude-dir=node_modules '<(SelfContained|PublishSingleFile|PublishAot)>[[:space:]]*true' "$folder"; then
    echo "-p:EnableWindowsTargeting=true"; return
  fi
  case $1 in
    *.csproj) tests=$1 ;;
    *) tests=$(find "$folder" \( $skip \) -prune -o -name '*.csproj' -print | xargs -r grep -l 'Microsoft.NET.Test.Sdk') ;;
  esac
  [ -n "$tests" ] || { echo "-p:EnableWindowsTargeting=true"; return; }
  for test in $tests; do
    pinned_to_windows "$test" || { echo "-p:EnableWindowsTargeting=true"; return; }
  done
  echo "-p:EnableWindowsTargeting=true -p:RuntimeIdentifier="
}

[ "$only" = dotnet ] || find "$repo" \( $skip \) -prune -o -name package-lock.json -print | while read -r lock; do
  dir=$(dirname "$lock")
  [ -f "$dir/package.json" ] || continue
  key=$(sha256sum "$lock" | cut -c1-16 | tr 'a-f' 'A-F')
  target="$VISIONIQ_NODE_CACHE/$key"
  [ -f "$target/node_modules/.package-lock.json" ] && continue
  echo "bake: npm ci for ${dir#"$repo"/} ($key)"
  mkdir -p "$target"
  cp "$dir/package.json" "$lock" "$target/"
  (cd "$target" && npm ci --no-audit --no-fund) || { echo "bake: npm ci failed in $dir" >&2; rm -rf "$target"; }
done
[ "$only" = node ] && exit 0

if [ -n "${NUGET_FEED_PAT:-}" ]; then
  feeds=$(find "$repo" \( $skip \) -prune -o -iname nuget.config -print \
    | xargs -r grep -hoiE '<add[^>]*key="[A-Za-z0-9_]+"[^>]*value="https://[^"]*(pkgs\.dev\.azure\.com|pkgs\.visualstudio\.com)[^"]*"' \
    | sed -E 's/.*key="([A-Za-z0-9_]+)".*/\1/' | sort -u)
  for feed in $feeds; do
    export "NuGetPackageSourceCredentials_${feed}=Username=visioniq;Password=${NUGET_FEED_PAT}"
    echo "bake: signed in to feed $feed"
  done
fi

solutions=$(find "$repo" \( $skip \) -prune -o -name '*.sln' -print)
for sln in $solutions; do
  echo "bake: dotnet restore ${sln#"$repo"/}"
  timeout "$restore_limit" dotnet restore "$sln" --disable-parallel $(restore_options "$sln") \
    || { echo "bake: restore failed for $sln (skipped)" >&2; failed=1; }
done
find "$repo" \( $skip \) -prune -o -name '*.csproj' -print | while read -r project; do
  covered=0
  for sln in $solutions; do
    case $project in "$(dirname "$sln")"/*) covered=1 ;; esac
  done
  [ "$covered" = 1 ] && continue
  grep -q 'Microsoft.NET.Test.Sdk' "$project" || continue
  echo "bake: dotnet restore ${project#"$repo"/}"
  timeout "$restore_limit" dotnet restore "$project" --disable-parallel $(restore_options "$project") \
    || echo "bake: restore failed for $project (skipped)" >&2
done

dotnet build-server shutdown >/dev/null 2>&1
[ "$failed" = 1 ] && echo "bake: some .NET solutions could not be restored on Linux" >&2
exit 0
